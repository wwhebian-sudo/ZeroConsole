from __future__ import annotations

import glob
import os
import threading
import time
from datetime import datetime
from typing import Callable, List, Optional, Tuple

import serial
from serial.tools import list_ports

from term_buf import clean_serial_text
from vendors import VendorProfile

BAUD_RATES = [9600, 19200, 38400, 57600, 115200]


def scan_serial_ports() -> List[Tuple[str, str]]:
    """Return list of (device_path, description) prioritizing USB/ACM serial ports."""
    results: List[Tuple[str, str]] = []
    seen = set()
    try:
        for info in list_ports.comports():
            dev = info.device
            if dev.startswith(("/dev/ttyUSB", "/dev/ttyACM")):
                desc = info.description or os.path.basename(dev)
                if info.manufacturer:
                    desc = f"{info.manufacturer} {desc}".strip()
                results.append((dev, desc[:28]))
                seen.add(dev)
    except Exception:
        pass

    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*"):
        for dev in sorted(glob.glob(pattern)):
            if dev not in seen:
                results.append((dev, os.path.basename(dev)))
                seen.add(dev)
    return results


class SerialManager:
    """Thread-safe serial manager with session logging, break signal, and safe script runner."""

    def __init__(
        self,
        log_dir: str,
        on_data: Callable[[bytes], None],
        on_status: Callable[[str], None],
    ) -> None:
        self.log_dir = log_dir
        os.makedirs(self.log_dir, exist_ok=True)
        self.on_data = on_data
        self.on_status = on_status

        self._ser: Optional[serial.Serial] = None
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._reader: Optional[threading.Thread] = None

        self.port: Optional[str] = None
        self.baud: int = 9600
        self.connected: bool = False
        self.last_error: str = ""

        self.logging_enabled: bool = True
        self._log_file = None
        self.log_path: str = ""

        # Capture buffer for backup/inspect/error checking
        self._cap_lock = threading.Lock()
        self._capturing: bool = False
        self._cap_buf: bytearray = bytearray()

        # Runner state
        self.runner_active: bool = False
        self.runner_cancel: bool = False

    def connect(self, port: str, baud: int = 9600) -> bool:
        self.disconnect()
        try:
            ser = serial.Serial(
                port=port,
                baudrate=baud,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.05,
                write_timeout=1.5,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            )
        except Exception as exc:
            self.last_error = str(exc)
            self.connected = False
            self.on_status(f"连接失败: {exc}")
            return False

        with self._lock:
            self._ser = ser
            self.port = port
            self.baud = baud
            self.connected = True
            self.last_error = ""
            self._stop_evt.clear()

        if self.logging_enabled:
            self._open_log(port)

        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self.on_status(f"已连接 {os.path.basename(port)} @ {baud}")
        return True

    def disconnect(self) -> None:
        self.runner_cancel = True
        self._stop_evt.set()
        if self._reader and self._reader.is_alive():
            self._reader.join(timeout=0.6)
        self._reader = None
        with self._lock:
            if self._ser:
                try:
                    self._ser.close()
                except Exception:
                    pass
                self._ser = None
            self.connected = False
        self._close_log()

    def _open_log(self, port: str) -> None:
        self._close_log()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        short = os.path.basename(port)
        self.log_path = os.path.join(self.log_dir, f"{ts}_{short}.log")
        try:
            self._log_file = open(self.log_path, "ab", buffering=0)
            header = f"\n=== ZeroConsole Session {ts} {port} {self.baud} 8N1 ===\n"
            self._log_file.write(header.encode("utf-8", errors="replace"))
        except Exception:
            self._log_file = None

    def _close_log(self) -> None:
        if self._log_file:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

    def toggle_logging(self) -> bool:
        self.logging_enabled = not self.logging_enabled
        if self.logging_enabled and self.connected and self.port:
            self._open_log(self.port)
        elif not self.logging_enabled:
            self._close_log()
        return self.logging_enabled

    def write(self, data: bytes) -> bool:
        with self._lock:
            ser = self._ser
            if not ser or not self.connected:
                return False
            try:
                ser.write(data)
                ser.flush()
                return True
            except Exception as exc:
                self.last_error = str(exc)
                self.connected = False
                self.on_status(f"写入断开: {exc}")
                return False

    def write_line(self, line: str) -> bool:
        return self.write((line + "\r").encode("utf-8", errors="replace"))

    def send_break(self, duration: float = 0.4) -> bool:
        with self._lock:
            ser = self._ser
            if not ser or not self.connected:
                return False
            try:
                ser.send_break(duration=duration)
                self.on_status("已发送 BREAK 信号")
                return True
            except Exception as exc:
                self.last_error = str(exc)
                self.on_status(f"BREAK 失败: {exc}")
                return False

    def _read_loop(self) -> None:
        while not self._stop_evt.is_set():
            ser = self._ser
            if not ser:
                break
            try:
                chunk = ser.read(1024)
            except Exception as exc:
                self.last_error = str(exc)
                self.connected = False
                self.on_status(f"串口已断开: {exc}")
                break
            if chunk:
                if self._log_file:
                    try:
                        self._log_file.write(chunk)
                    except Exception:
                        pass
                with self._cap_lock:
                    if self._capturing:
                        self._cap_buf.extend(chunk)
                self.on_data(chunk)
            else:
                time.sleep(0.01)

    def start_capture(self) -> None:
        with self._cap_lock:
            self._cap_buf.clear()
            self._capturing = True

    def stop_capture(self) -> str:
        with self._cap_lock:
            self._capturing = False
            raw = bytes(self._cap_buf)
            self._cap_buf.clear()
        return raw.decode("utf-8", errors="replace")

    def read_capture_snapshot(self) -> str:
        with self._cap_lock:
            return self._cap_buf.decode("utf-8", errors="replace")

    def save_text_file(self, prefix: str, hostname: str, content: str, ext: str = "cfg") -> str:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_host = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in (hostname or "device"))
        fname = f"{ts}_{prefix}_{safe_host}.{ext}"
        path = os.path.join(self.log_dir, fname)
        cleaned = clean_serial_text(content)
        with open(path, "w", encoding="utf-8", errors="replace") as f:
            f.write(cleaned)
        return path

    def run_commands(
        self,
        commands: List[str],
        vendor: VendorProfile,
        delay: float = 0.35,
        idle_wait: float = 0.45,
        max_wait_per_cmd: float = 12.0,
        stop_on_error: bool = True,
        on_progress: Optional[Callable[[int, int, str, Optional[str]], None]] = None,
    ) -> Tuple[bool, str, Optional[str]]:
        """Execute commands line-by-line with adaptive wait and error pause."""
        self.runner_active = True
        self.runner_cancel = False
        collected: List[str] = []
        total = len(commands)
        ok = True
        hit_error: Optional[str] = None

        try:
            for idx, cmd in enumerate(commands, start=1):
                if self.runner_cancel or not self.connected:
                    ok = False
                    hit_error = "已取消或串口断开"
                    break
                self.start_capture()
                if not self.write_line(cmd):
                    ok = False
                    hit_error = "写入失败"
                    break
                if on_progress:
                    on_progress(idx, total, cmd, None)

                # Wait adaptively: at least `delay`, longer if switch is still printing
                t0 = time.time()
                last_len = 0
                last_change = t0
                time.sleep(max(0.05, delay))
                while time.time() - t0 < max_wait_per_cmd:
                    if self.runner_cancel or not self.connected:
                        break
                    with self._cap_lock:
                        cur_len = len(self._cap_buf)
                    if cur_len != last_len:
                        last_len = cur_len
                        last_change = time.time()
                        time.sleep(0.08)
                    elif time.time() - last_change >= idle_wait:
                        break
                    else:
                        time.sleep(0.06)

                resp = self.stop_capture()
                collected.append(resp)
                if stop_on_error:
                    err = vendor.has_error(resp)
                    if err:
                        ok = False
                        hit_error = f"行 {idx} 报错 ({err}): {cmd}"
                        if on_progress:
                            on_progress(idx, total, cmd, hit_error)
                        break
        finally:
            self.runner_active = False
            self._capturing = False
        return ok, "".join(collected), hit_error

    def capture_command_output(
        self,
        vendor: VendorProfile,
        commands: List[str],
        idle_wait: float = 1.2,
        max_wait: float = 25.0,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Send commands, auto-advance paging cleanly, wait until idle, and return captured text."""
        self.runner_active = True
        self.runner_cancel = False
        self.start_capture()
        paging_sent_at_len = -1
        try:
            for cmd in commands:
                if self.runner_cancel or not self.connected:
                    break
                if on_status:
                    on_status(f"执行: {cmd[:28]}")
                self.write_line(cmd)
                t0 = time.time()
                with self._cap_lock:
                    last_len = len(self._cap_buf)
                last_change = t0
                while time.time() - t0 < max_wait:
                    if self.runner_cancel or not self.connected:
                        break
                    time.sleep(0.12)
                    with self._cap_lock:
                        cur_len = len(self._cap_buf)
                    if cur_len != last_len:
                        last_len = cur_len
                        last_change = time.time()
                        tail = self.read_capture_snapshot()[-40:]
                        if any(mk in tail for mk in vendor.paging_markers) and cur_len != paging_sent_at_len:
                            self.write(b" ")
                            paging_sent_at_len = cur_len
                    elif time.time() - last_change >= idle_wait:
                        break
        finally:
            self.runner_active = False
        return self.stop_capture()
