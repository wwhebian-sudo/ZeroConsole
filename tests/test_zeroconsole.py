from __future__ import annotations

import os
import queue
import re
import sys
import tempfile
import threading
import time
import unittest
from typing import List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fb_ui import ZeroConsoleFBApp, _rgb888_to_rgb565
from serial_mgr import SerialManager
from term_buf import TerminalBuffer, clean_serial_text
from vendors import load_vendors
from web_export import LogExportServer
import urllib.request
import urllib.error


class FakeSwitchSerial:
    """In-memory serial simulator emulating Cisco IOS, Ruijie RGOS, and Huawei VRP."""

    def __init__(self, vendor: str) -> None:
        self.vendor = vendor
        self._rx_q: queue.Queue[bytes] = queue.Queue()
        self._line_buf = ""
        self._in_more = False
        self._more_pages: List[str] = []
        self.space_count = 0
        self.break_count = 0
        self.closed = False
        self.hostname = {"cisco": "SW-CISCO-01", "ruijie": "RG-SW-01", "huawei": "HW-CORE-01"}[vendor]
        self.paging_enabled = True
        self.in_config = False

    def _emit(self, text: str, chunk_size: int = 16) -> None:
        data = text.encode("utf-8")
        for i in range(0, len(data), chunk_size):
            self._rx_q.put(data[i : i + chunk_size])

    def _prompt(self) -> str:
        if self.vendor == "huawei":
            return f"[{self.hostname}]" if self.in_config else f"<{self.hostname}>"
        return f"{self.hostname}(config)#" if self.in_config else f"{self.hostname}#"

    def write(self, data: bytes) -> int:
        if self.closed:
            raise OSError("serial closed")
        text = data.decode("utf-8", errors="replace")
        for ch in text:
            if self._in_more:
                if ch == " ":
                    self.space_count += 1
                    nxt = self._more_pages.pop(0)
                    marker = "---- More ----" if self.vendor == "huawei" else "--More--"
                    if self._more_pages:
                        self._emit(f"\x08\x08\x08\x08\x08\x08\x08\x08        \x08\x08\x08\x08\x08\x08\x08\x08{nxt}\r\n{marker}")
                    else:
                        self._in_more = False
                        self._emit(f"\x08\x08\x08\x08\x08\x08\x08\x08        \x08\x08\x08\x08\x08\x08\x08\x08{nxt}\r\n{self._prompt()}")
                elif ch.lower() == "q":
                    self._in_more = False
                    self._more_pages.clear()
                    self._emit(f"\r\n{self._prompt()}")
                continue

            if ch in ("\r", "\n"):
                cmd = self._line_buf.strip()
                self._line_buf = ""
                self._handle_cmd(cmd)
            else:
                self._line_buf += ch
        return len(data)

    def _handle_cmd(self, cmd: str) -> None:
        self._emit(f"{cmd}\r\n")
        if not cmd:
            self._emit(self._prompt())
            return

        if cmd == "BAD_CMD_TEST":
            if self.vendor == "huawei":
                self._emit("          ^\r\nError: Unrecognized command found at '^' position.\r\n")
            else:
                self._emit("          ^\r\n% Invalid input detected at '^' marker.\r\n")
            self._emit(self._prompt())
            return

        if cmd in ("terminal length 0", "screen-length 0 temporary"):
            self.paging_enabled = False
            self._emit(self._prompt())
            return
        if cmd in ("terminal length 24", "screen-length 24 temporary"):
            self.paging_enabled = True
            self._emit(self._prompt())
            return
        if cmd in ("configure terminal", "system-view"):
            self.in_config = True
            self._emit(self._prompt())
            return
        if cmd in ("end", "return"):
            self.in_config = False
            self._emit(self._prompt())
            return
        if cmd == "SLOW_CMD":
            # Simulate RSA keygen delay in a thread so write() returns immediately
            def reply():
                time.sleep(0.55)
                self._emit(f"Generating 2048 bit RSA keys... OK\r\n{self._prompt()}")
            threading.Thread(target=reply, daemon=True).start()
            return
        if cmd in ("show running-config", "display current-configuration"):
            p1 = "!\r\nversion 15.2\r\nhostname " + self.hostname + "\r\n!\r\ninterface Vlan10\r\n ip address 192.168.10.2 255.255.255.0\r\n"
            p2 = "interface GigabitEthernet1/0/1\r\n switchport mode access\r\n switchport access vlan 10\r\n!\r\n"
            p3 = "interface GigabitEthernet1/0/24\r\n switchport mode trunk\r\nend"
            if self.paging_enabled:
                marker = "---- More ----" if self.vendor == "huawei" else "--More--"
                self._in_more = True
                self._more_pages = [p2, p3]
                self._emit(f"\x1b[32m{p1}\x1b[0m{marker}")
            else:
                self._emit(f"\x1b[32m{p1}{p2}{p3}\x1b[0m\r\n{self._prompt()}")
            return
        self._emit(f"OK: {cmd}\r\n{self._prompt()}")

    def flush(self) -> None:
        pass

    def read(self, size: int = 1024) -> bytes:
        try:
            return self._rx_q.get(timeout=0.05)
        except queue.Empty:
            return b""

    def send_break(self, duration: float = 0.4) -> None:
        self.break_count += 1
        self._emit("\r\nrommon 1 > ")

    def close(self) -> None:
        self.closed = True


def attach_fake_serial(mgr: SerialManager, fake: FakeSwitchSerial) -> None:
    mgr._ser = fake
    mgr.port = f"/dev/ttyFAKE_{fake.vendor}"
    mgr.baud = 9600
    mgr.connected = True
    mgr._stop_evt.clear()
    mgr._reader = threading.Thread(target=mgr._read_loop, daemon=True)
    mgr._reader.start()


class TestZeroConsole(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vendors = {v.id: v for v in load_vendors(os.path.join(ROOT, "templates"))}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_all_templates_render_cleanly(self) -> None:
        self.assertEqual(set(self.vendors.keys()), {"cisco", "ruijie", "huawei"})
        for vid, v in self.vendors.items():
            self.assertGreaterEqual(len(v.snippets), 8, vid)
            self.assertGreaterEqual(len(v.templates), 4, vid)
            for t in v.templates:
                vals = {f.name: f.default for f in t.fields}
                cmds = t.render(vals)
                self.assertTrue(len(cmds) >= 3, f"{vid}/{t.id}")
                for line in cmds:
                    self.assertIsNone(
                        re.search(r"\{[a-zA-Z_]+\}", line),
                        f"Unresolved placeholder in {vid}/{t.id}: {line}",
                    )

    def test_hostname_extraction_with_crlf(self) -> None:
        self.assertEqual(self.vendors["cisco"].extract_hostname("output\r\nSW-CORE-01#\r\n"), "SW-CORE-01")
        self.assertEqual(self.vendors["cisco"].extract_hostname("SW-EDGE-02(config-if)#\r\n"), "SW-EDGE-02")
        self.assertEqual(self.vendors["ruijie"].extract_hostname("RG-S2910-01>\r\n"), "RG-S2910-01")
        self.assertEqual(self.vendors["huawei"].extract_hostname("info\r\n<HW-S5720-CORE>\r\n"), "HW-S5720-CORE")
        self.assertEqual(self.vendors["huawei"].extract_hostname("[HW-S5720-CORE]\r\n"), "HW-S5720-CORE")

    def test_split_ansi_and_scroll_anchor(self) -> None:
        tb = TerminalBuffer(cols=52, max_lines=100)
        tb.feed(b"Hello \x1b[")
        tb.feed(b"32mWorld\x1b[0m\r\n")
        self.assertEqual(tb.get_visible(5)[-2], "Hello World")
        # Scroll anchor stays put as new lines arrive
        for i in range(20):
            tb.feed(f"line-{i}\r\n".encode())
        tb.scroll(5, 5)
        before = tb.get_visible(5)
        tb.feed(b"line-new\r\n")
        after = tb.get_visible(5)
        self.assertEqual(before, after)

    def test_simulated_switches_backup_paging_and_errors(self) -> None:
        for vid in ("cisco", "ruijie", "huawei"):
            v = self.vendors[vid]
            fake = FakeSwitchSerial(vid)
            buf = TerminalBuffer()
            mgr = SerialManager(self.tmp.name, on_data=buf.feed, on_status=lambda _: None)
            attach_fake_serial(mgr, fake)
            try:
                # 1. Test multi-page backup with --More-- / ---- More ---- auto-advance
                fake.paging_enabled = True
                raw_cfg = mgr.capture_command_output(v, [v.show_run_cmd], idle_wait=0.35, max_wait=5.0)
                saved = mgr.save_text_file("backup", fake.hostname, raw_cfg, ext="cfg")
                with open(saved, "r", encoding="utf-8") as f:
                    cleaned = f.read()
                self.assertIn(fake.hostname, cleaned)
                self.assertIn("interface GigabitEthernet1/0/24", cleaned)
                self.assertNotIn("--More--", cleaned)
                self.assertNotIn("---- More ----", cleaned)
                self.assertNotIn("\x1b[", cleaned)
                self.assertEqual(fake.space_count, 2, f"{vid} should send exactly 2 spaces for 3 pages")

                # 2. Test error pause on BAD_CMD_TEST
                ok, _, err = mgr.run_commands(
                    ["configure terminal", "BAD_CMD_TEST", "hostname NEVER-SET"],
                    v,
                    delay=0.1,
                    idle_wait=0.15,
                    max_wait_per_cmd=2.0,
                )
                self.assertFalse(ok, vid)
                self.assertIsNotNone(err, vid)
                self.assertIn("行 2", err or "")

                # 3. Test valid command list including slow command
                ok2, _, err2 = mgr.run_commands(
                    ["SLOW_CMD", "end"],
                    v,
                    delay=0.1,
                    idle_wait=0.2,
                    max_wait_per_cmd=3.0,
                )
                self.assertTrue(ok2, f"{vid}: {err2}")

                # 4. Test BREAK
                self.assertTrue(mgr.send_break(0.05))
                self.assertEqual(fake.break_count, 1)
            finally:
                mgr.disconnect()

    def test_all_ui_views_and_key_navigation(self) -> None:
        app = ZeroConsoleFBApp(list(self.vendors.values()), self.tmp.name)
        sample_log = os.path.join(self.tmp.name, "20261228_backup_SW-01.cfg")
        with open(sample_log, "w", encoding="utf-8") as f:
            f.write("!\nhostname SW-01\n" + "\n".join(f"interface Gi1/0/{i}" for i in range(1, 20)))

        # Walk through views via real key events
        app._on_key("CHAR", "a")  # disconnected toast
        app._on_key("ESC", "")    # menu
        self.assertEqual(app.view, "menu")
        img = app.render_frame()
        self.assertEqual(img.size, (320, 170))
        self.assertEqual(len(_rgb888_to_rgb565(img)), 320 * 170 * 2)

        app._on_key("CHAR", "2")  # vendors
        self.assertEqual(app.view, "vendors")
        app._on_key("DOWN", "")
        app._on_key("DOWN", "")   # Huawei
        app._on_key("ENTER", "")
        self.assertEqual(app.vendor.id, "huawei")

        app._on_key("ESC", "")
        app._on_key("CHAR", "4")  # templates
        self.assertEqual(app.view, "templates")
        app._on_key("ENTER", "")  # wizard
        self.assertEqual(app.view, "wizard")
        app._on_key("CTRL_U", "") # clear default field
        self.assertEqual(app.wizard_values[app.active_template.fields[0].name], "")
        for ch in "HW-TEST":
            app._on_key("CHAR", ch)
        self.assertEqual(app.wizard_values[app.active_template.fields[0].name], "HW-TEST")
        # Advance to preview
        for _ in range(len(app.active_template.fields)):
            app._on_key("ENTER", "")
        self.assertEqual(app.view, "preview")
        app._on_key("DOWN", "")
        app.render_frame()

        # Render logs + logview
        app._enter_view("logs")
        app.render_frame()
        app._on_key("ENTER", "")
        self.assertEqual(app.view, "logview")
        app._on_key("PGDN", "")
        app.render_frame()
        app._on_key("ESC", "")
        self.assertEqual(app.view, "logs")

        # Render remaining views including export + modifier badges + Y/N prompt hint
        app._on_mods(True, True, False, True)
        app.term.append_info("Are you sure to continue?[Y/N]:")
        for v in ("terminal", "ports", "snippets", "progress", "export"):
            app.view = v
            if v == "progress":
                app.progress_info = (2, 5, "interface Vlanif10", None)
            elif v == "export":
                app.exporter.url = "http://192.168.31.232:8080"
            frame = app.render_frame()
            self.assertEqual(frame.size, (320, 170))

    def test_bare_keys_and_long_esc(self) -> None:
        app = ZeroConsoleFBApp(list(self.vendors.values()), self.tmp.name)
        app._on_key("ESC", "")
        self.assertEqual(app.view, "menu")
        app._on_key("CHAR", "x")
        self.assertEqual(app.sel, 1)
        app._on_key("CHAR", ".")
        self.assertEqual(app.sel, 2)
        app._on_key("CHAR", "f")
        self.assertEqual(app.sel, 1)
        app._on_key("CHAR", ";")
        self.assertEqual(app.sel, 0)
        app._on_key("CHAR", "c")
        self.assertEqual(app.view, "ports")
        app._on_key("CHAR", "z")
        self.assertEqual(app.view, "menu")
        app._on_key("ESC_HOLD", "0.8")
        self.assertTrue(app.running)
        self.assertIn("1.2s", app.toast_msg)
        app._on_key("LONG_ESC", "")
        self.assertFalse(app.running)

    def test_web_export_server(self) -> None:
        test_file = os.path.join(self.tmp.name, "sample_backup.cfg")
        with open(test_file, "w", encoding="utf-8", newline="\n") as f:
            f.write("hostname SW-WEB-TEST\n")
        srv = LogExportServer(self.tmp.name, port=0)
        self.assertTrue(srv.start())
        try:
            base = f"http://127.0.0.1:{srv.port}"
            index_html = urllib.request.urlopen(base + "/", timeout=3).read().decode("utf-8")
            self.assertIn("sample_backup.cfg", index_html)
            dl = urllib.request.urlopen(base + "/dl/sample_backup.cfg", timeout=3).read().decode("utf-8")
            self.assertEqual(dl, "hostname SW-WEB-TEST\n")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(base + "/dl/..%2F..%2Fetc%2Fpasswd", timeout=3)
            self.assertEqual(ctx.exception.code, 404)
        finally:
            srv.stop()

    def test_config_persistence_and_two_step_log_delete(self) -> None:
        cfg_path = os.path.join(self.tmp.name, "config.json")
        log_dir = os.path.join(self.tmp.name, "logs")
        os.makedirs(log_dir, exist_ok=True)
        victim = os.path.join(log_dir, "old_session.log")
        with open(victim, "w", encoding="utf-8", newline="\n") as f:
            f.write("old data\n")

        # Save vendor=huawei, baud=115200, logging=False
        app1 = ZeroConsoleFBApp(list(self.vendors.values()), log_dir, config_path=cfg_path)
        app1._enter_view("vendors")
        app1._on_key("DOWN", "")
        app1._on_key("DOWN", "")
        app1._on_key("ENTER", "")
        app1.selected_baud_idx = 4  # 115200
        app1._activate_menu("log_toggle")
        self.assertEqual(app1.vendor.id, "huawei")
        self.assertFalse(app1.serial.logging_enabled)

        # Reload in fresh instance -> preferences restored!
        app2 = ZeroConsoleFBApp(list(self.vendors.values()), log_dir, config_path=cfg_path)
        self.assertEqual(app2.vendor.id, "huawei")
        self.assertEqual(app2.selected_baud_idx, 4)
        self.assertFalse(app2.serial.logging_enabled)

        # Two-step delete in logs view
        app2._enter_view("logs")
        self.assertEqual(app2.logs_cache, ["old_session.log"])
        app2._on_key("CHAR", "d")  # 1st press arms confirmation
        self.assertTrue(os.path.isfile(victim))
        app2._on_key("CHAR", "d")  # 2nd press deletes
        self.assertFalse(os.path.isfile(victim))
        self.assertEqual(app2.logs_cache, [])

    def test_clean_serial_text(self) -> None:
        raw = "\x1b[32mhostname SW\r\n--More--\x08\x08\x08\x08\x08\x08\x08\x08        \x08\x08\x08\x08\x08\x08\x08\x08line2\x1b[0m\r\n"
        cleaned = clean_serial_text(raw)
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("--More--", cleaned)
        self.assertNotIn("\r", cleaned)
        self.assertIn("hostname SW", cleaned)
        self.assertIn("line2", cleaned)


if __name__ == "__main__":
    unittest.main(verbosity=2)
