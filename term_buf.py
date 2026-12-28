from __future__ import annotations

import re
import threading
from collections import deque
from typing import List

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[@-Z\\-_]")
MORE_ERASE_RE = re.compile(r"(?:--More--|---- More ----)?\x08+\s+\x08+")


def clean_serial_text(raw_text: str) -> str:
    """Clean ANSI codes, CR, and --More-- erase sequences for saved backups/logs."""
    text = ANSI_RE.sub("", raw_text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"---- More ----\s*", "", text)
    text = re.sub(r"--More--\s*", "", text)
    # Collapse backspace erase pairs cleanly
    out_chars: List[str] = []
    for ch in text:
        if ch in ("\x08", "\x7f"):
            if out_chars and out_chars[-1] != "\n":
                out_chars.pop()
        elif ch == "\n" or ch == "\t" or ord(ch) >= 32:
            out_chars.append(ch)
    return "".join(out_chars)


class TerminalBuffer:
    """Compact ANSI-stripping scrollable terminal buffer tuned for 320x170 LCD."""

    def __init__(self, cols: int = 52, max_lines: int = 1500) -> None:
        self.cols = cols
        self.lines: deque[str] = deque(maxlen=max_lines)
        self.current: str = ""
        self.scroll_offset: int = 0
        self.lock = threading.Lock()
        self._esc_buf: str = ""
        self._in_esc: bool = False

    def clear(self) -> None:
        with self.lock:
            self.lines.clear()
            self.current = ""
            self.scroll_offset = 0
            self._esc_buf = ""
            self._in_esc = False

    def append_info(self, text: str) -> None:
        with self.lock:
            for line in text.splitlines():
                self._push_line(line)
            self.scroll_offset = 0

    def _strip_ansi_streaming(self, chunk: str) -> str:
        """Strip ANSI escape sequences even when split across multiple read() chunks."""
        out: List[str] = []
        for ch in chunk:
            if self._in_esc:
                self._esc_buf += ch
                if len(self._esc_buf) == 2 and ch not in ("[", "]"):
                    # Single-char ESC sequence like ESC = or ESC >
                    self._in_esc = False
                    self._esc_buf = ""
                elif self._esc_buf.startswith("\x1b["):
                    if "@" <= ch <= "~" and len(self._esc_buf) >= 3:
                        self._in_esc = False
                        self._esc_buf = ""
                    elif len(self._esc_buf) > 24:
                        self._in_esc = False
                        self._esc_buf = ""
                elif self._esc_buf.startswith("\x1b]"):
                    if ch == "\x07" or self._esc_buf.endswith("\x1b\\") or len(self._esc_buf) > 64:
                        self._in_esc = False
                        self._esc_buf = ""
                elif len(self._esc_buf) > 24:
                    self._in_esc = False
                    self._esc_buf = ""
            elif ch == "\x1b":
                self._in_esc = True
                self._esc_buf = ch
            else:
                out.append(ch)
        return "".join(out)

    def feed(self, raw: bytes) -> str:
        decoded = raw.decode("utf-8", errors="replace")
        text = self._strip_ansi_streaming(decoded)
        pushed = 0
        with self.lock:
            for ch in text:
                if ch == "\r":
                    continue
                if ch == "\n":
                    self._push_line(self.current)
                    self.current = ""
                    pushed += 1
                elif ch in ("\x08", "\x7f"):
                    if self.current:
                        self.current = self.current[:-1]
                elif ch == "\t":
                    spaces = 4 - (len(self.current) % 4)
                    self.current += " " * spaces
                elif ord(ch) >= 32:
                    self.current += ch
                    if len(self.current) >= self.cols:
                        self._push_line(self.current)
                        self.current = ""
                        pushed += 1
            if self.scroll_offset > 0 and pushed > 0:
                max_off = max(0, len(self.lines))
                self.scroll_offset = min(max_off, self.scroll_offset + pushed)
        return text

    def _push_line(self, line: str) -> None:
        if len(line) <= self.cols:
            self.lines.append(line)
        else:
            for i in range(0, len(line), self.cols):
                self.lines.append(line[i : i + self.cols])

    def scroll(self, delta: int, view_rows: int) -> None:
        with self.lock:
            total = len(self.lines) + 1
            max_off = max(0, total - view_rows)
            self.scroll_offset = max(0, min(max_off, self.scroll_offset + delta))

    def get_visible(self, view_rows: int) -> List[str]:
        with self.lock:
            all_lines = list(self.lines)
            all_lines.append(self.current)
            end = len(all_lines) - self.scroll_offset
            start = max(0, end - view_rows)
            return all_lines[start:end]

    def last_line(self) -> str:
        with self.lock:
            return self.current

    def recent_text(self, n: int = 12) -> str:
        with self.lock:
            tail = list(self.lines)[-n:]
            tail.append(self.current)
            return "\n".join(tail)

    def has_paging(self, markers: List[str]) -> bool:
        tail = self.recent_text(2)
        return any(m in tail for m in markers)
