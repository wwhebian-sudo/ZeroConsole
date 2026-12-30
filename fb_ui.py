from __future__ import annotations

import json
import os
import select
import threading
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

try:
    import numpy as np
except ImportError:
    np = None

from serial_mgr import BAUD_RATES, SerialManager, scan_serial_ports
from term_buf import TerminalBuffer
from vendors import ConfigTemplate, VendorProfile
from web_export import LogExportServer

WIDTH = 320
HEIGHT = 170
STATUS_H = 16
HINT_H = 14
TERM_Y = STATUS_H + 1
TERM_H = HEIGHT - STATUS_H - HINT_H - 2
LINE_H = 11
TERM_ROWS = TERM_H // LINE_H  # 12 rows
TERM_COLS = 52

# Palette (GitHub Dark / Network Engineer Console theme)
BG = (13, 17, 23)
PANEL_BG = (22, 27, 34)
BAR_BG = (19, 25, 35)
BORDER = (48, 54, 61)
FG = (230, 237, 243)
FG_DIM = (139, 148, 158)
ACCENT = (88, 166, 255)
SEL_BG = (31, 61, 102)
GREEN = (63, 185, 80)
AMBER = (210, 153, 34)
RED = (248, 81, 73)


def _find_font(candidates: List[str], size: int) -> ImageFont.FreeTypeFont:
    for p in candidates:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _rgb888_to_rgb565(img: Image.Image) -> bytes:
    if np is not None:
        arr = np.asarray(img.convert("RGB"), dtype=np.uint16)
        r = (arr[:, :, 0] & 0xF8) << 8
        g = (arr[:, :, 1] & 0xFC) << 3
        b = arr[:, :, 2] >> 3
        return (r | g | b).astype("<u2").tobytes()
    out = bytearray()
    for r, g, b in img.convert("RGB").getdata():
        val = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        out.extend((val & 0xFF, (val >> 8) & 0xFF))
    return bytes(out)


def _read_battery() -> Optional[int]:
    base = "/sys/class/power_supply"
    if not os.path.isdir(base):
        return None
    for entry in os.listdir(base):
        cap = os.path.join(base, entry, "capacity")
        if os.path.isfile(cap):
            try:
                with open(cap, "r", encoding="utf-8") as f:
                    val = int(f.read().strip())
                return max(0, min(100, val))
            except Exception:
                pass
    return None


class KeyboardReader:
    """Reads keyboard events directly from CardputerZero tca8418c via evdev."""

    def __init__(
        self,
        on_key: Callable[[str, str], None],
        on_mods: Optional[Callable[[bool, bool, bool, bool], None]] = None,
    ) -> None:
        self.on_key = on_key
        self.on_mods = on_mods
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._dev = None

    def start(self) -> bool:
        try:
            import evdev
            from evdev import ecodes
        except Exception:
            return False

        target = None
        for path in evdev.list_devices():
            try:
                d = evdev.InputDevice(path)
                name = (d.name or "").lower()
                if "tca8418" in name:
                    target = d
                    break
                caps = d.capabilities()
                if ecodes.EV_KEY in caps and ecodes.KEY_A in caps[ecodes.EV_KEY]:
                    if target is None:
                        target = d
            except Exception:
                pass

        if target is None:
            return False

        self._dev = target
        try:
            self._dev.grab()
        except Exception:
            pass
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._dev is not None:
            try:
                self._dev.ungrab()
            except Exception:
                pass
            try:
                self._dev.close()
            except Exception:
                pass
            self._dev = None
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)

    def _loop(self) -> None:
        import evdev
        from evdev import ecodes

        shift = False
        ctrl = False
        alt = False
        caps = False
        esc_down_at: Optional[float] = None
        esc_long_fired = False

        unshifted = {
            ecodes.KEY_A: "a", ecodes.KEY_B: "b", ecodes.KEY_C: "c", ecodes.KEY_D: "d",
            ecodes.KEY_E: "e", ecodes.KEY_F: "f", ecodes.KEY_G: "g", ecodes.KEY_H: "h",
            ecodes.KEY_I: "i", ecodes.KEY_J: "j", ecodes.KEY_K: "k", ecodes.KEY_L: "l",
            ecodes.KEY_M: "m", ecodes.KEY_N: "n", ecodes.KEY_O: "o", ecodes.KEY_P: "p",
            ecodes.KEY_Q: "q", ecodes.KEY_R: "r", ecodes.KEY_S: "s", ecodes.KEY_T: "t",
            ecodes.KEY_U: "u", ecodes.KEY_V: "v", ecodes.KEY_W: "w", ecodes.KEY_X: "x",
            ecodes.KEY_Y: "y", ecodes.KEY_Z: "z",
            ecodes.KEY_1: "1", ecodes.KEY_2: "2", ecodes.KEY_3: "3", ecodes.KEY_4: "4",
            ecodes.KEY_5: "5", ecodes.KEY_6: "6", ecodes.KEY_7: "7", ecodes.KEY_8: "8",
            ecodes.KEY_9: "9", ecodes.KEY_0: "0",
            ecodes.KEY_MINUS: "-", ecodes.KEY_EQUAL: "=",
            ecodes.KEY_LEFTBRACE: "[", ecodes.KEY_RIGHTBRACE: "]",
            ecodes.KEY_BACKSLASH: "\\", ecodes.KEY_SEMICOLON: ";",
            ecodes.KEY_APOSTROPHE: "'", ecodes.KEY_GRAVE: "`",
            ecodes.KEY_COMMA: ",", ecodes.KEY_DOT: ".", ecodes.KEY_SLASH: "/",
            ecodes.KEY_SPACE: " ",
        }
        shifted = {
            ecodes.KEY_1: "!", ecodes.KEY_2: "@", ecodes.KEY_3: "#", ecodes.KEY_4: "$",
            ecodes.KEY_5: "%", ecodes.KEY_6: "^", ecodes.KEY_7: "&", ecodes.KEY_8: "*",
            ecodes.KEY_9: "(", ecodes.KEY_0: ")",
            ecodes.KEY_MINUS: "_", ecodes.KEY_EQUAL: "+",
            ecodes.KEY_LEFTBRACE: "{", ecodes.KEY_RIGHTBRACE: "}",
            ecodes.KEY_BACKSLASH: "|", ecodes.KEY_SEMICOLON: ":",
            ecodes.KEY_APOSTROPHE: '"', ecodes.KEY_GRAVE: "~",
            ecodes.KEY_COMMA: "<", ecodes.KEY_DOT: ">", ecodes.KEY_SLASH: "?",
            ecodes.KEY_SPACE: " ",
        }
        specials = {
            ecodes.KEY_ENTER: "ENTER",
            ecodes.KEY_KPENTER: "ENTER",
            ecodes.KEY_BACKSPACE: "BACKSPACE",
            ecodes.KEY_TAB: "TAB",
            ecodes.KEY_ESC: "ESC",
            ecodes.KEY_UP: "UP",
            ecodes.KEY_DOWN: "DOWN",
            ecodes.KEY_LEFT: "LEFT",
            ecodes.KEY_RIGHT: "RIGHT",
            ecodes.KEY_HOME: "HOME",
            ecodes.KEY_END: "END",
            ecodes.KEY_PAGEUP: "PGUP",
            ecodes.KEY_PAGEDOWN: "PGDN",
            ecodes.KEY_DELETE: "DEL",
            ecodes.KEY_F1: "F1",
            ecodes.KEY_F2: "F2",
        }

        while not self._stop.is_set():
            dev = self._dev
            if dev is None:
                break
            try:
                r, _, _ = select.select([dev.fd], [], [], 0.05)
                if esc_down_at is not None and not esc_long_fired:
                    held = time.monotonic() - esc_down_at
                    if held >= 2.0:
                        esc_long_fired = True
                        self.on_key("LONG_ESC", "")
                    elif held >= 0.35:
                        self.on_key("ESC_HOLD", f"{held:.1f}")
                if not r:
                    continue
                for ev in dev.read():
                    if ev.type != ecodes.EV_KEY:
                        continue
                    code = ev.code
                    val = ev.value  # 0=up, 1=down, 2=repeat
                    if code in (ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT):
                        shift = val != 0
                        if self.on_mods:
                            self.on_mods(shift, ctrl, alt, caps)
                        continue
                    if code in (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL):
                        ctrl = val != 0
                        if self.on_mods:
                            self.on_mods(shift, ctrl, alt, caps)
                        continue
                    if code in (ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT):
                        alt = val != 0
                        if self.on_mods:
                            self.on_mods(shift, ctrl, alt, caps)
                        continue
                    if code == ecodes.KEY_CAPSLOCK and val == 1:
                        caps = not caps
                        if self.on_mods:
                            self.on_mods(shift, ctrl, alt, caps)
                        continue
                    if code == ecodes.KEY_ESC:
                        if val == 1:
                            esc_down_at = time.monotonic()
                            esc_long_fired = False
                        elif val == 0:
                            if esc_down_at is not None and not esc_long_fired:
                                self.on_key("ESC", "")
                            esc_down_at = None
                            esc_long_fired = False
                        continue
                    if val == 0:
                        continue
                    if code in specials:
                        key_name = specials[code]
                        if shift and key_name == "UP":
                            self.on_key("PGUP", "")
                        elif shift and key_name == "DOWN":
                            self.on_key("PGDN", "")
                        else:
                            self.on_key(key_name, "")
                        continue
                    if code in unshifted:
                        ch = unshifted[code]
                        if ctrl and ch.isalpha():
                            self.on_key("CTRL_" + ch.upper(), "")
                        elif alt and ch.isalpha():
                            self.on_key("ALT_" + ch.upper(), "")
                        elif ch.isalpha():
                            if shift ^ caps:
                                ch = ch.upper()
                            self.on_key("CHAR", ch)
                        else:
                            if shift and code in shifted:
                                ch = shifted[code]
                            self.on_key("CHAR", ch)
            except OSError:
                break
            except Exception:
                time.sleep(0.05)


class ZeroConsoleFBApp:
    """Framebuffer UI app for M5Stack CardputerZero (320x170 RGB565)."""

    def __init__(
        self,
        vendors: List[VendorProfile],
        log_dir: str,
        fb_path: str = "/dev/fb0",
        config_path: str = "",
    ) -> None:
        self.vendors = vendors
        self.vendor_idx = 0
        self.log_dir = log_dir
        self.fb_path = fb_path
        self.config_path = config_path

        self.mono = _find_font(
            [
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
                "C:/Windows/Fonts/consola.ttf",
            ],
            10,
        )
        self.ui_font = _find_font(
            [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "C:/Windows/Fonts/msyh.ttc",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            ],
            11,
        )
        self.ui_small = _find_font(
            [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "C:/Windows/Fonts/msyh.ttc",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            ],
            10,
        )
        self.ui_bold = _find_font(
            [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                "C:/Windows/Fonts/msyhbd.ttc",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            ],
            11,
        )

        self.term = TerminalBuffer(cols=TERM_COLS, max_lines=1500)
        self.serial = SerialManager(
            log_dir=log_dir,
            on_data=self._on_serial_data,
            on_status=self._set_toast,
        )

        self.hostname: str = ""
        self.toast_msg: str = ""
        self.toast_until: float = 0.0
        self.dirty = True
        self.running = True

        # View state machine:
        # terminal | menu | ports | vendors | snippets | templates | wizard | preview | progress | logs
        self.view: str = "terminal"
        self.sel: int = 0
        self.list_scroll: int = 0

        self.ports_cache: List[Tuple[str, str]] = []
        self.selected_baud_idx: int = 0
        self.active_template: Optional[ConfigTemplate] = None
        self.wizard_values: Dict[str, str] = {}
        self.wizard_field_idx: int = 0
        self.preview_cmds: List[str] = []
        self.progress_info: Tuple[int, int, str, Optional[str]] = (0, 0, "", None)
        self.logs_cache: List[str] = []
        self.logview_name: str = ""
        self.logview_lines: List[str] = []
        self._pending_delete: str = ""
        self._pending_delete_until: float = 0.0

        self.mods: Tuple[bool, bool, bool, bool] = (False, False, False, False)
        self.exporter = LogExportServer(log_dir=log_dir, port=8080)
        self._known_ports: set[str] = set()
        self._last_port_scan: float = 0.0

        self._bat_val: Optional[int] = _read_battery()
        self._bat_ts: float = time.time()
        self._fb = None
        self._kb = KeyboardReader(self._on_key, on_mods=self._on_mods)

        self._lock = threading.Lock()
        self._load_config()

        # Welcome banner in terminal (pure ASCII for crisp monospace alignment)
        self.term.append_info("ZeroConsole v0.3 - CardputerZero Console Tool")
        self.term.append_info("Vendors: Cisco / Ruijie / Huawei (9600 8N1)")
        self.term.append_info("ESC:Menu  Hold ESC 2s:Exit  Nav:F/Z/X/C")
        self.term.append_info("")

    def _load_config(self) -> None:
        if not self.config_path or not os.path.isfile(self.config_path):
            return
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            vid = cfg.get("vendor_id", "")
            for i, v in enumerate(self.vendors):
                if v.id == vid:
                    self.vendor_idx = i
                    break
            baud = int(cfg.get("baud", self.vendor.default_baud))
            if baud in BAUD_RATES:
                self.selected_baud_idx = BAUD_RATES.index(baud)
            if "logging_enabled" in cfg:
                self.serial.logging_enabled = bool(cfg["logging_enabled"])
        except Exception:
            pass

    def _save_config(self) -> None:
        if not self.config_path:
            return
        try:
            os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
            cfg = {
                "vendor_id": self.vendor.id,
                "baud": BAUD_RATES[self.selected_baud_idx],
                "logging_enabled": self.serial.logging_enabled,
            }
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _on_mods(self, shift: bool, ctrl: bool, alt: bool, caps: bool) -> None:
        new_mods = (shift, ctrl, alt, caps)
        if new_mods != self.mods:
            self.mods = new_mods
            self.dirty = True

    def _check_hotplug(self) -> None:
        ports = scan_serial_ports()
        cur = {dev for dev, _ in ports}
        if self._last_port_scan > 0:
            added = sorted(cur - self._known_ports)
            removed = sorted(self._known_ports - cur)
            if added:
                self._set_toast(f"检测到串口: {os.path.basename(added[0])} (Enter连接)", 4.0)
            elif removed:
                if self.serial.port in removed and self.serial.connected:
                    self.serial.disconnect()
                self._set_toast(f"串口已拔出: {os.path.basename(removed[0])}", 3.5)
        self._known_ports = cur
        self.ports_cache = ports
        self._last_port_scan = time.time()

    @property
    def vendor(self) -> VendorProfile:
        return self.vendors[self.vendor_idx]

    def _set_toast(self, msg: str, duration: float = 3.0) -> None:
        self.toast_msg = msg
        self.toast_until = time.time() + duration
        self.dirty = True

    def _on_serial_data(self, chunk: bytes) -> None:
        self.term.feed(chunk)
        recent = self.term.recent_text(6)
        name = self.vendor.extract_hostname(recent)
        if name:
            self.hostname = name
        self.dirty = True

    def _auto_connect(self) -> None:
        ports = scan_serial_ports()
        self.ports_cache = ports
        if ports:
            dev, _ = ports[0]
            self.term.append_info(f"[AUTO] Connecting {dev} @ {self.vendor.default_baud}...")
            self.serial.connect(dev, self.vendor.default_baud)
        else:
            self.term.append_info("[INFO] No USB serial found. Plug console cable")
            self.term.append_info("       then press [ESC] -> 串口连接.")

    # ---------------- Key Handling ----------------
    def _on_key(self, kind: str, ch: str) -> None:
        with self._lock:
            try:
                self._handle_key(kind, ch)
            except Exception as exc:
                self._set_toast(f"按键异常: {exc}")
            self.dirty = True

    def _menu_items(self) -> List[Tuple[str, str]]:
        return [
            ("ports", "1. 串口选择 / 波特率 / 重连"),
            ("vendors", f"2. 切换厂商 ({self.vendor.name})"),
            ("snippets", "3. 常用命令片段 (Snippets)"),
            ("templates", "4. 配置模板向导 (Wizard)"),
            ("backup", "5. 一键备份配置 (.cfg)"),
            ("inspect", "6. 一键巡检并保存报告"),
            ("break", "7. 发送 BREAK (密码恢复)"),
            ("log_toggle", f"8. 会话日志: {'开启' if self.serial.logging_enabled else '关闭'}"),
            ("logs", "9. 查看已保存日志/备份"),
            ("export", "A. 网页导出日志 (局域网)"),
            ("exit", "0. 退出 ZeroConsole"),
        ]

    def _enter_view(self, view: str) -> None:
        self.view = view
        self.sel = 0
        self.list_scroll = 0
        if view == "ports":
            self.ports_cache = scan_serial_ports()
        elif view == "logs":
            try:
                files = sorted(os.listdir(self.log_dir), reverse=True)
                self.logs_cache = files[:40]
            except Exception:
                self.logs_cache = []

    @staticmethod
    def _nav_dir(kind: str, ch: str) -> str:
        """Map bare keys (f/z/x/c and ;/,/./) to arrow directions in menu/list views without Fn."""
        if kind in ("UP", "DOWN", "LEFT", "RIGHT"):
            return kind
        if kind == "CHAR":
            c = ch.lower()
            if c in ("f", ";"):
                return "UP"
            if c in ("x", "."):
                return "DOWN"
            if c in ("z", ","):
                return "LEFT"
            if c in ("c", "/"):
                return "RIGHT"
        return kind

    def _handle_key(self, kind: str, ch: str) -> None:
        if kind in ("CTRL_Q", "LONG_ESC"):
            self.running = False
            return
        if kind == "ESC_HOLD":
            try:
                rem = max(0.0, 2.0 - float(ch))
                self._set_toast(f"继续长按 ESC {rem:.1f}s 退出...", 0.25)
            except Exception:
                pass
            return
        if self.view == "terminal":
            if kind in ("ESC", "F1", "CTRL_A"):
                self._enter_view("menu")
                return
            if kind == "CTRL_B":
                self.serial.send_break()
                return
            if kind == "CTRL_L":
                self.term.clear()
                return
            if kind == "PGUP":
                self.term.scroll(4, TERM_ROWS)
                return
            if kind == "PGDN":
                self.term.scroll(-4, TERM_ROWS)
                return
            if kind == "CTRL_C":
                self.serial.write(b"\x03")
                return
            if kind == "CTRL_Z":
                self.serial.write(b"\x1a")
                return
            if kind == "CTRL_D":
                self.serial.write(b"\x04")
                return
            if not self.serial.connected:
                if kind == "ENTER":
                    self._auto_connect()
                elif kind == "CHAR":
                    self._set_toast("未连接串口，按 Enter 自动连接 / ESC 菜单", 2.0)
                return
            self.term.scroll_offset = 0
            mapping = {
                "ENTER": b"\r",
                "BACKSPACE": b"\x7f",
                "TAB": b"\t",
                "UP": b"\x1b[A",
                "DOWN": b"\x1b[B",
                "RIGHT": b"\x1b[C",
                "LEFT": b"\x1b[D",
                "HOME": b"\x1b[H",
                "END": b"\x1b[F",
                "DEL": b"\x1b[3~",
            }
            if kind in mapping:
                self.serial.write(mapping[kind])
            elif kind == "CHAR":
                self.serial.write(ch.encode("utf-8", errors="replace"))
            return

        if self.view == "menu":
            nav = self._nav_dir(kind, ch)
            items = self._menu_items()
            if kind in ("ESC", "F1", "BACKSPACE") or nav == "LEFT":
                self.view = "terminal"
            elif nav == "UP":
                self.sel = (self.sel - 1) % len(items)
            elif nav == "DOWN":
                self.sel = (self.sel + 1) % len(items)
            elif kind == "CHAR" and ch in "1234567890":
                idx = 9 if ch == "0" else int(ch) - 1
                if ch == "0":
                    idx = len(items) - 1
                if 0 <= idx < len(items):
                    self._activate_menu(items[idx][0])
            elif kind == "CHAR" and ch.lower() == "a":
                self._activate_menu("export")
            elif kind == "ENTER" or nav == "RIGHT":
                self._activate_menu(items[self.sel][0])
            return

        if self.view == "ports":
            nav = self._nav_dir(kind, ch)
            baud = BAUD_RATES[self.selected_baud_idx]
            total = len(self.ports_cache) + 2  # ports + baud toggle + disconnect
            if kind in ("ESC", "BACKSPACE") or nav == "LEFT":
                self._enter_view("menu")
            elif nav == "UP":
                self.sel = (self.sel - 1) % total
            elif nav == "DOWN":
                self.sel = (self.sel + 1) % total
            elif kind == "CHAR" and ch == "b":
                self.selected_baud_idx = (self.selected_baud_idx + 1) % len(BAUD_RATES)
                self._save_config()
            elif kind == "ENTER" or nav == "RIGHT":
                if self.sel < len(self.ports_cache):
                    dev, _ = self.ports_cache[self.sel]
                    self.serial.connect(dev, baud)
                    self._save_config()
                    self.view = "terminal"
                elif self.sel == len(self.ports_cache):
                    self.selected_baud_idx = (self.selected_baud_idx + 1) % len(BAUD_RATES)
                    self._save_config()
                else:
                    self.serial.disconnect()
                    self._set_toast("已断开串口")
                    self.view = "terminal"
            return

        if self.view == "vendors":
            nav = self._nav_dir(kind, ch)
            n = len(self.vendors)
            if kind in ("ESC", "BACKSPACE") or nav == "LEFT":
                self._enter_view("menu")
            elif nav == "UP":
                self.sel = (self.sel - 1) % n
            elif nav == "DOWN":
                self.sel = (self.sel + 1) % n
            elif kind == "ENTER" or nav == "RIGHT":
                self.vendor_idx = self.sel
                self._save_config()
                self._set_toast(f"已切换厂商: {self.vendor.name}")
                self.view = "terminal"
            return

        if self.view == "snippets":
            nav = self._nav_dir(kind, ch)
            snips = self.vendor.snippets
            if not snips:
                self._enter_view("menu")
                return
            if kind in ("ESC", "BACKSPACE") or nav == "LEFT":
                self._enter_view("menu")
            elif nav == "UP":
                self.sel = (self.sel - 1) % len(snips)
            elif nav == "DOWN":
                self.sel = (self.sel + 1) % len(snips)
            elif kind == "ENTER" or nav == "RIGHT":
                cmd = snips[self.sel]["cmd"]
                if self.serial.connected:
                    self.serial.write_line(cmd)
                    self._set_toast(f"已发送: {cmd[:24]}")
                else:
                    self._set_toast("请先连接串口")
                self.view = "terminal"
            return

        if self.view == "templates":
            nav = self._nav_dir(kind, ch)
            tmpls = self.vendor.templates
            if not tmpls:
                self._enter_view("menu")
                return
            if kind in ("ESC", "BACKSPACE") or nav == "LEFT":
                self._enter_view("menu")
            elif nav == "UP":
                self.sel = (self.sel - 1) % len(tmpls)
            elif nav == "DOWN":
                self.sel = (self.sel + 1) % len(tmpls)
            elif kind == "ENTER" or nav == "RIGHT":
                t = tmpls[self.sel]
                self.active_template = t
                self.wizard_values = {f.name: f.default for f in t.fields}
                self.wizard_field_idx = 0
                self.view = "wizard"
            return

        if self.view == "wizard":
            t = self.active_template
            if not t:
                self._enter_view("templates")
                return
            fld = t.fields[self.wizard_field_idx]
            val = self.wizard_values.get(fld.name, "")
            if kind == "ESC":
                self._enter_view("templates")
            elif kind == "UP":
                self.wizard_field_idx = max(0, self.wizard_field_idx - 1)
            elif kind == "DOWN":
                self.wizard_field_idx = min(len(t.fields) - 1, self.wizard_field_idx + 1)
            elif kind == "BACKSPACE":
                self.wizard_values[fld.name] = val[:-1]
            elif kind in ("DEL", "CTRL_U"):
                self.wizard_values[fld.name] = ""
            elif kind == "CHAR":
                self.wizard_values[fld.name] = val + ch
            elif kind == "ENTER":
                if self.wizard_field_idx < len(t.fields) - 1:
                    self.wizard_field_idx += 1
                else:
                    self.preview_cmds = t.render(self.wizard_values)
                    self.list_scroll = 0
                    self.view = "preview"
            return

        if self.view == "preview":
            nav = self._nav_dir(kind, ch)
            if kind in ("ESC", "BACKSPACE") or nav == "LEFT":
                self.view = "wizard"
            elif nav == "UP":
                self.list_scroll = max(0, self.list_scroll - 1)
            elif nav == "DOWN":
                max_s = max(0, len(self.preview_cmds) - 7)
                self.list_scroll = min(max_s, self.list_scroll + 1)
            elif kind == "ENTER":
                if not self.serial.connected:
                    self._set_toast("未连接串口，无法下发")
                    self.view = "terminal"
                    return
                cmds = list(self.preview_cmds)
                self.view = "progress"
                self.progress_info = (0, len(cmds), "准备下发...", None)
                threading.Thread(target=self._run_template_thread, args=(cmds,), daemon=True).start()
            return

        if self.view == "progress":
            if kind == "ESC":
                if self.serial.runner_active:
                    self.serial.runner_cancel = True
                    self._set_toast("正在取消...")
                else:
                    self.view = "terminal"
            elif kind == "ENTER" and not self.serial.runner_active:
                self.view = "terminal"
            return

        if self.view == "logs":
            nav = self._nav_dir(kind, ch)
            if kind in ("DEL",) or (kind == "CHAR" and ch.lower() == "d"):
                if self.logs_cache:
                    fname = self.logs_cache[self.sel]
                    now = time.time()
                    if self._pending_delete == fname and now < self._pending_delete_until:
                        path = os.path.join(self.log_dir, fname)
                        try:
                            os.remove(path)
                            self._set_toast(f"已删除: {fname[:22]}")
                        except Exception as exc:
                            self._set_toast(f"删除失败: {exc}")
                        self._pending_delete = ""
                        try:
                            self.logs_cache = sorted(os.listdir(self.log_dir), reverse=True)[:40]
                        except Exception:
                            self.logs_cache = []
                        if self.logs_cache:
                            self.sel = min(self.sel, len(self.logs_cache) - 1)
                        else:
                            self.sel = 0
                    else:
                        self._pending_delete = fname
                        self._pending_delete_until = now + 4.0
                        self._set_toast(f"再按一次 D 删除: {fname[:20]}", 4.0)
                return
            self._pending_delete = ""
            if kind in ("ESC", "BACKSPACE") or nav == "LEFT":
                self._enter_view("menu")
            elif nav == "UP":
                self.sel = max(0, self.sel - 1)
            elif nav == "DOWN":
                if self.logs_cache:
                    self.sel = min(len(self.logs_cache) - 1, self.sel + 1)
            elif (kind == "ENTER" or nav == "RIGHT") and self.logs_cache:
                fname = self.logs_cache[self.sel]
                path = os.path.join(self.log_dir, fname)
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read(128 * 1024)
                    self.logview_name = fname
                    self.logview_lines = []
                    for raw_line in content.replace("\r", "").splitlines():
                        if not raw_line:
                            self.logview_lines.append("")
                        else:
                            for i in range(0, len(raw_line), 44):
                                self.logview_lines.append(raw_line[i : i + 44])
                    if not self.logview_lines:
                        self.logview_lines = ["(空文件)"]
                    self.list_scroll = 0
                    self.view = "logview"
                except Exception as exc:
                    self._set_toast(f"读取失败: {exc}")
            return

        if self.view == "export":
            if kind in ("ESC", "ENTER", "BACKSPACE") or self._nav_dir(kind, ch) == "LEFT":
                self.exporter.stop()
                self._set_toast("已关闭网页导出服务")
                self._enter_view("menu")
            return

        if self.view == "logview":
            nav = self._nav_dir(kind, ch)
            max_s = max(0, len(self.logview_lines) - 8)
            if kind in ("ESC", "BACKSPACE") or nav == "LEFT":
                self.view = "logs"
            elif nav == "UP":
                self.list_scroll = max(0, self.list_scroll - 1)
            elif nav == "DOWN":
                self.list_scroll = min(max_s, self.list_scroll + 1)
            elif kind == "PGUP":
                self.list_scroll = max(0, self.list_scroll - 8)
            elif kind == "PGDN":
                self.list_scroll = min(max_s, self.list_scroll + 8)
            elif kind == "HOME":
                self.list_scroll = 0
            elif kind == "END":
                self.list_scroll = max_s
            return

    def _activate_menu(self, action: str) -> None:
        if action in ("ports", "vendors", "snippets", "templates", "logs"):
            self._enter_view(action)
        elif action == "break":
            self.serial.send_break()
            self.view = "terminal"
        elif action == "log_toggle":
            on = self.serial.toggle_logging()
            self._save_config()
            self._set_toast("日志已开启" if on else "日志已关闭")
            self.view = "terminal"
        elif action == "backup":
            if not self.serial.connected:
                self._set_toast("请先连接串口")
                self.view = "terminal"
                return
            self.view = "terminal"
            self._set_toast("正在备份配置...", 5.0)
            threading.Thread(target=self._backup_thread, daemon=True).start()
        elif action == "inspect":
            if not self.serial.connected:
                self._set_toast("请先连接串口")
                self.view = "terminal"
                return
            self.view = "terminal"
            self._set_toast("正在巡检...", 5.0)
            threading.Thread(target=self._inspect_thread, daemon=True).start()
        elif action == "export":
            ok = self.exporter.start()
            if ok:
                self.view = "export"
                self._set_toast(f"服务已启动: {self.exporter.url}", 4.0)
            else:
                self._set_toast(f"启动失败: {self.exporter.last_error}")
                self.view = "terminal"
        elif action == "exit":
            self.running = False

    def _run_template_thread(self, cmds: List[str]) -> None:
        def prog(i: int, n: int, cmd: str, err: Optional[str]) -> None:
            self.progress_info = (i, n, cmd, err)
            self.dirty = True

        ok, _, err = self.serial.run_commands(
            cmds,
            self.vendor,
            delay=0.35,
            stop_on_error=True,
            on_progress=prog,
        )
        if ok:
            self.progress_info = (len(cmds), len(cmds), "全部执行完成!", None)
            self._set_toast("模板下发完成!")
        else:
            self.progress_info = (self.progress_info[0], len(cmds), self.progress_info[2], err or "执行失败")
            self._set_toast("下发已暂停: 有报错", 4.0)
        self.dirty = True

    def _backup_thread(self) -> None:
        v = self.vendor
        cmds = list(v.disable_paging) + [v.show_run_cmd] + list(v.enable_paging)
        text = self.serial.capture_command_output(
            v, cmds, idle_wait=1.3, max_wait=30.0, on_status=lambda m: self._set_toast(m, 3.0)
        )
        path = self.serial.save_text_file("backup", self.hostname or v.id, text, ext="cfg")
        self.term.append_info(f"[BACKUP] Saved: {os.path.basename(path)} ({len(text)} chars)")
        self._set_toast(f"备份完成: {os.path.basename(path)[:20]}", 4.0)

    def _inspect_thread(self) -> None:
        v = self.vendor
        text = self.serial.capture_command_output(
            v, v.inspect_cmds, idle_wait=1.0, max_wait=35.0, on_status=lambda m: self._set_toast(m, 3.0)
        )
        path = self.serial.save_text_file("inspect", self.hostname or v.id, text, ext="txt")
        self.term.append_info(f"[INSPECT] Saved: {os.path.basename(path)} ({len(text)} chars)")
        self._set_toast(f"巡检完成: {os.path.basename(path)[:20]}", 4.0)

    # ---------------- Rendering ----------------
    def render_frame(self) -> Image.Image:
        img = Image.new("RGB", (WIDTH, HEIGHT), BG)
        d = ImageDraw.Draw(img)

        self._draw_status_bar(d)
        self._draw_terminal(d)

        if self.view != "terminal":
            self._draw_overlay(d)

        self._draw_hint_bar(d)
        return img

    def _draw_status_bar(self, d: ImageDraw.ImageDraw) -> None:
        d.rectangle((0, 0, WIDTH, STATUS_H), fill=BAR_BG)
        d.line((0, STATUS_H, WIDTH, STATUS_H), fill=BORDER)

        # Vendor badge
        badge_col = {"cisco": (26, 95, 168), "ruijie": (160, 62, 48), "huawei": (166, 40, 60)}.get(
            self.vendor.id, (60, 70, 90)
        )
        d.rectangle((2, 2, 30, 13), fill=badge_col)
        d.text((5, 2), self.vendor.short, font=self.ui_small, fill=(255, 255, 255))

        # Port & status dot
        dot_col = GREEN if self.serial.connected else RED
        d.ellipse((35, 5, 41, 11), fill=dot_col)
        if self.serial.connected and self.serial.port:
            p_short = os.path.basename(self.serial.port).replace("tty", "")
            port_txt = f"{p_short} {self.serial.baud}"
        else:
            port_txt = "未连接"
        d.text((45, 1), port_txt, font=self.ui_small, fill=FG)

        # Battery + clock (right-aligned using real font width)
        if time.time() - self._bat_ts > 30:
            self._bat_val = _read_battery()
            self._bat_ts = time.time()
        right_txt = datetime.now().strftime("%H:%M")
        if self._bat_val is not None:
            right_txt = f"{self._bat_val}% {right_txt}"
        right_w = int(d.textlength(right_txt, font=self.ui_small))
        right_x = WIDTH - right_w - 4
        d.text((right_x, 2), right_txt, font=self.ui_small, fill=FG_DIM)

        # LOG tag
        if self.serial.logging_enabled:
            d.text((138, 2), "LOG", font=self.ui_small, fill=GREEN)

        # Modifier key badges (Shift / Ctrl / Alt / Caps)
        mod_tags = []
        sh, ct, al, cp = self.mods
        if sh:
            mod_tags.append(("S", (210, 153, 34)))
        if ct:
            mod_tags.append(("C", (248, 81, 73)))
        if al:
            mod_tags.append(("A", (88, 166, 255)))
        if cp:
            mod_tags.append(("K", (63, 185, 80)))
        mx = right_x - 3
        for lbl, col in reversed(mod_tags):
            mx -= 11
            d.rectangle((mx, 3, mx + 9, 13), fill=col)
            d.text((mx + 2, 2), lbl, font=self.ui_small, fill=(13, 17, 23))

        # Hostname clipped so it never overlaps modifier badges / battery / clock
        if self.hostname:
            max_host_w = max(0, mx - 170)
            host_show = self.hostname[:14]
            while host_show and d.textlength(host_show, font=self.ui_small) > max_host_w:
                host_show = host_show[:-1]
            if host_show:
                d.text((166, 1), host_show, font=self.ui_small, fill=ACCENT)

    def _draw_terminal(self, d: ImageDraw.ImageDraw) -> None:
        lines = self.term.get_visible(TERM_ROWS)
        y = TERM_Y + 1
        for i, line in enumerate(lines):
            col = FG
            if line.startswith("[BACKUP]") or line.startswith("[INSPECT]"):
                col = GREEN
            elif line.startswith("[AUTO]") or line.startswith("[INFO]"):
                col = ACCENT
            elif self.vendor.has_error(line):
                col = RED
            line_font = self.mono if line.isascii() else self.ui_small
            d.text((3, y), line[:TERM_COLS], font=line_font, fill=col)
            if i == len(lines) - 1 and self.view == "terminal" and self.term.scroll_offset == 0:
                if int(time.time() * 2) % 2 == 0:
                    cx = min(WIDTH - 6, 3 + len(line[:TERM_COLS]) * 6)
                    d.rectangle((cx, y + 1, cx + 5, y + 9), fill=ACCENT)
            y += LINE_H

    def _draw_hint_bar(self, d: ImageDraw.ImageDraw) -> None:
        y0 = HEIGHT - HINT_H
        d.rectangle((0, y0, WIDTH, HEIGHT), fill=BAR_BG)
        d.line((0, y0, WIDTH, y0), fill=BORDER)

        if self.toast_msg and time.time() < self.toast_until:
            d.text((4, y0 + 1), self.toast_msg[:46], font=self.ui_small, fill=AMBER)
            return

        if self.view == "terminal" and self.term.has_paging(self.vendor.paging_markers):
            d.text((4, y0 + 1), "MORE! 空格:翻页   q:退出   ESC:菜单", font=self.ui_small, fill=AMBER)
            return

        if self.view == "terminal":
            tail_low = self.term.recent_text(2).lower()
            if any(p in tail_low for p in ("[y/n]", "[yes/no]", "(y/n)", "continue?")):
                d.text((4, y0 + 1), "确认提示! y:继续   n:取消   ESC:菜单", font=self.ui_small, fill=AMBER)
                return

        hints = {
            "terminal": "ESC:菜单 长按2s:退出  ^C:中断  ^B:Break  Enter:连串口",
            "menu": "F/X/;/.;上下 Z/C:退/进 数字:直达 长按ESC:退出",
            "ports": "↑↓:选择  b:切波特率  Enter:连接/执行  ESC:返回",
            "vendors": "↑↓:选择厂商  Enter:确认  ESC:返回",
            "snippets": "↑↓:选择命令  Enter:立即发送  ESC:返回",
            "templates": "↑↓:选择模板  Enter:填写参数  ESC:返回",
            "wizard": "↑↓:切字段  ^U/Del:清空  Enter:下项/预览  ESC:返回",
            "preview": "↑↓:滚动  Enter:确认下发  ESC:返回修改",
            "progress": "ESC:取消/返回   Enter:完成后返回",
            "logs": "↑↓:浏览  Enter:查看  D/Del:删除  ESC:返回",
            "logview": "↑↓/PgUp/Dn:翻页  Home/End:首尾  ESC:返回",
            "export": "浏览器打开上方地址下载  Enter/ESC:关闭服务",
        }
        txt = hints.get(self.view, "ESC:返回")
        d.text((4, y0 + 1), txt, font=self.ui_small, fill=FG_DIM)

    def _draw_box(self, d: ImageDraw.ImageDraw, title: str, x0: int = 8, y0: int = 20, x1: int = WIDTH - 8, y1: int = HEIGHT - 18) -> Tuple[int, int, int, int]:
        d.rectangle((x0, y0, x1, y1), fill=PANEL_BG, outline=BORDER, width=1)
        d.rectangle((x0 + 1, y0 + 1, x1 - 1, y0 + 16), fill=(30, 38, 50))
        d.text((x0 + 6, y0 + 1), title, font=self.ui_bold, fill=ACCENT)
        return x0 + 6, y0 + 20, x1 - 6, y1 - 4

    def _draw_list(self, d: ImageDraw.ImageDraw, items: List[str], sel: int, x: int, y: int, h: int, row_h: int = 15) -> None:
        max_vis = max(1, h // row_h)
        start = max(0, min(sel - max_vis + 2, max(0, len(items) - max_vis)))
        for idx in range(start, min(len(items), start + max_vis)):
            ry = y + (idx - start) * row_h
            if idx == sel:
                d.rectangle((x - 2, ry, WIDTH - 12, ry + row_h - 1), fill=SEL_BG)
                col = (255, 255, 255)
            else:
                col = FG
            d.text((x + 2, ry + 1), items[idx][:44], font=self.ui_small, fill=col)

    def _draw_overlay(self, d: ImageDraw.ImageDraw) -> None:
        if self.view == "menu":
            x, y, x1, y1 = self._draw_box(d, f"ZeroConsole 菜单  [{self.vendor.name}]")
            labels = [lbl for _, lbl in self._menu_items()]
            self._draw_list(d, labels, self.sel, x, y, y1 - y, row_h=14)
        elif self.view == "ports":
            baud = BAUD_RATES[self.selected_baud_idx]
            x, y, x1, y1 = self._draw_box(d, f"串口选择  (当前波特率: {baud})")
            rows = []
            for dev, desc in self.ports_cache:
                mark = "* " if (self.serial.connected and self.serial.port == dev) else "  "
                rows.append(f"{mark}{os.path.basename(dev)}  ({desc[:20]})")
            if not rows:
                rows_display = [f"[切换波特率] -> {baud}", "[断开当前连接]"]
                d.text((x + 2, y), "未检测到 ttyUSB/ttyACM 串口线", font=self.ui_small, fill=AMBER)
                self._draw_list(d, rows_display, self.sel, x, y + 18, y1 - y - 18, row_h=15)
            else:
                rows.append(f"[切换波特率] -> {baud}")
                rows.append("[断开当前连接]")
                self._draw_list(d, rows, self.sel, x, y, y1 - y, row_h=15)
        elif self.view == "vendors":
            x, y, x1, y1 = self._draw_box(d, "选择目标设备厂商")
            rows = [f"{v.short}  {v.name}  (默认 {v.default_baud})" for v in self.vendors]
            self._draw_list(d, rows, self.sel, x, y, y1 - y, row_h=18)
        elif self.view == "snippets":
            x, y, x1, y1 = self._draw_box(d, f"常用命令 [{self.vendor.short}]")
            rows = [f"{s['label']}  >  {s['cmd']}" for s in self.vendor.snippets]
            self._draw_list(d, rows, self.sel, x, y, y1 - y, row_h=14)
        elif self.view == "templates":
            x, y, x1, y1 = self._draw_box(d, f"配置模板向导 [{self.vendor.short}]")
            rows = [f"{t.name} - {t.desc}" for t in self.vendor.templates]
            self._draw_list(d, rows, self.sel, x, y, y1 - y, row_h=16)
        elif self.view == "wizard" and self.active_template:
            t = self.active_template
            x, y, x1, y1 = self._draw_box(d, f"填写参数: {t.name}")
            max_vis = 6
            start = max(0, min(self.wizard_field_idx - max_vis + 2, max(0, len(t.fields) - max_vis)))
            for i in range(start, min(len(t.fields), start + max_vis)):
                fld = t.fields[i]
                ry = y + (i - start) * 16
                active = i == self.wizard_field_idx
                if active:
                    d.rectangle((x - 2, ry, x1 + 2, ry + 15), fill=SEL_BG)
                d.text((x + 2, ry + 1), f"{fld.label}:", font=self.ui_small, fill=ACCENT if active else FG_DIM)
                val = self.wizard_values.get(fld.name, "")
                cursor = "_" if active and int(time.time() * 2) % 2 == 0 else ""
                d.text((x + 76, ry + 1), (val + cursor)[:30], font=self.mono, fill=FG)
        elif self.view == "preview":
            end_i = min(len(self.preview_cmds), self.list_scroll + 8)
            start_i = self.list_scroll + 1 if self.preview_cmds else 0
            x, y, x1, y1 = self._draw_box(d, f"预览下发 ({start_i}-{end_i}/{len(self.preview_cmds)}) Enter确认")
            vis = self.preview_cmds[self.list_scroll : self.list_scroll + 8]
            for i, line in enumerate(vis):
                ry = y + i * 12
                d.text((x + 2, ry), f"{self.list_scroll + i + 1:2d}| {line[:42]}", font=self.mono, fill=FG)
        elif self.view == "progress":
            idx, total, cmd, err = self.progress_info
            x, y, x1, y1 = self._draw_box(d, f"模板执行进度  {idx}/{total}")
            pct = (idx / total) if total else 0
            bar_w = x1 - x - 4
            d.rectangle((x + 2, y + 6, x + 2 + bar_w, y + 18), outline=BORDER, fill=BG)
            if pct > 0:
                fill_col = RED if err else (GREEN if idx == total and not self.serial.runner_active else ACCENT)
                d.rectangle((x + 3, y + 7, x + 2 + int(bar_w * pct), y + 17), fill=fill_col)
            d.text((x + 2, y + 28), f"当前: {cmd[:40]}", font=self.mono, fill=FG)
            if err:
                d.text((x + 2, y + 48), err[:44], font=self.ui_small, fill=RED)
            elif not self.serial.runner_active and idx == total:
                d.text((x + 2, y + 48), "全部命令执行完毕，按 Enter 返回终端", font=self.ui_small, fill=GREEN)
        elif self.view == "logs":
            x, y, x1, y1 = self._draw_box(d, "会话日志 / 配置备份 (logs/)")
            if not self.logs_cache:
                d.text((x + 4, y + 8), "暂无保存的日志或备份文件", font=self.ui_small, fill=FG_DIM)
            else:
                self._draw_list(d, self.logs_cache, self.sel, x, y, y1 - y, row_h=14)
        elif self.view == "logview":
            end_i = min(len(self.logview_lines), self.list_scroll + 8)
            start_i = self.list_scroll + 1 if self.logview_lines else 0
            title = f"{self.logview_name[:18]} ({start_i}-{end_i}/{len(self.logview_lines)})"
            x, y, x1, y1 = self._draw_box(d, title)
            vis = self.logview_lines[self.list_scroll : self.list_scroll + 8]
            for i, line in enumerate(vis):
                d.text((x + 2, y + i * 12), line[:44], font=self.mono, fill=FG)
        elif self.view == "export":
            x, y, x1, y1 = self._draw_box(d, "局域网网页导出日志 / 配置")
            d.text((x + 4, y + 6), "在同一 Wi-Fi / 网段浏览器打开：", font=self.ui_small, fill=FG_DIM)
            d.rectangle((x + 4, y + 26, x1 - 4, y + 48), fill=BG, outline=ACCENT, width=1)
            d.text((x + 12, y + 31), self.exporter.url, font=self.mono, fill=GREEN)
            d.text((x + 4, y + 60), "点击文件名即可下载 .cfg / .log", font=self.ui_small, fill=FG)
            d.text((x + 4, y + 78), "按 Enter 或 ESC 关闭服务并返回", font=self.ui_small, fill=AMBER)

    def _open_fb(self) -> None:
        self._fb = open(self.fb_path, "wb", buffering=0)

    def _blit(self, img: Image.Image) -> None:
        if not self._fb:
            return
        raw = _rgb888_to_rgb565(img)
        self._fb.seek(0)
        self._fb.write(raw)

    def run_fb(self) -> None:
        self._open_fb()
        kb_ok = self._kb.start()
        if not kb_ok:
            self.term.append_info("[WARN] evdev keyboard not found")
        self._auto_connect()

        last_blink = 0.0
        try:
            while self.running:
                now = time.time()
                if now - self._last_port_scan >= 2.0:
                    self._check_hotplug()
                if now - last_blink >= 0.5:
                    last_blink = now
                    self.dirty = True
                if self.dirty:
                    with self._lock:
                        img = self.render_frame()
                        self.dirty = False
                    self._blit(img)
                time.sleep(0.03)
        finally:
            self._save_config()
            self.exporter.stop()
            self._kb.stop()
            self.serial.disconnect()
            if self._fb:
                try:
                    self._fb.close()
                except Exception:
                    pass
