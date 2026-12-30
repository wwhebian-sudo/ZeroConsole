from __future__ import annotations

import io
import os
import tarfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
PKG_NAME = "zeroconsole"
VERSION = "0.3.0"
ARCH = "arm64"
OUT_DEB = os.path.join(ROOT, f"{PKG_NAME}_{VERSION}_{ARCH}.deb")
APP_INSTALL_PREFIX = "./usr/share/ZeroConsole"


def _ar_member(name: str, data: bytes) -> bytes:
    header = (
        f"{name:<16}"
        f"{int(time.time()):<12}"
        f"{0:<6}"
        f"{0:<6}"
        f"{'100644':<8}"
        f"{len(data):<10}"
        f"`\n"
    ).encode("ascii")
    out = header + data
    if len(data) % 2 == 1:
        out += b"\n"
    return out


def _add_dir(tf: tarfile.TarFile, arcname: str, mode: int = 0o755) -> None:
    ti = tarfile.TarInfo(name=arcname.rstrip("/") + "/")
    ti.type = tarfile.DIRTYPE
    ti.size = 0
    ti.mode = mode
    ti.uid = 0
    ti.gid = 0
    ti.mtime = int(time.time())
    tf.addfile(ti)


def _add_bytes(tf: tarfile.TarFile, arcname: str, data: bytes, mode: int = 0o644) -> None:
    ti = tarfile.TarInfo(name=arcname)
    ti.size = len(data)
    ti.mode = mode
    ti.uid = 0
    ti.gid = 0
    ti.mtime = int(time.time())
    tf.addfile(ti, io.BytesIO(data))


def _read_lf(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read().replace(b"\r\n", b"\n")


def _read_bin(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def build() -> str:
    # 1. control.tar.gz
    control_buf = io.BytesIO()
    with tarfile.open(fileobj=control_buf, mode="w:gz") as tf:
        control_txt = (
            f"Package: {PKG_NAME}\n"
            f"Version: {VERSION}\n"
            f"Section: net\n"
            f"Priority: optional\n"
            f"Architecture: {ARCH}\n"
            f"Maintainer: ZeroConsole <zeroconsole@local>\n"
            f"Depends: python3, python3-serial, python3-pil, python3-yaml, python3-evdev\n"
            f"Description: Pocket Console tool for CardputerZero\n"
            f" Multi-vendor (Cisco / Ruijie / Huawei) USB serial console tool\n"
            f" with 320x170 framebuffer UI, YAML templates, auto backup, LAN export,\n"
            f" config persistence, and multi-user XDG storage.\n"
        ).encode("utf-8")
        _add_bytes(tf, "./control", control_txt, 0o644)

        postinst = (
            "#!/bin/sh\n"
            "set -e\n"
            "chmod 755 /usr/share/ZeroConsole/run.sh\n"
            "exit 0\n"
        ).encode("utf-8")
        _add_bytes(tf, "./postinst", postinst, 0o755)
    control_gz = control_buf.getvalue()

    # 2. data.tar.gz (100% user-agnostic under /usr/share/ZeroConsole with explicit dirs for dpkg)
    data_buf = io.BytesIO()
    with tarfile.open(fileobj=data_buf, mode="w:gz") as tf:
        for d in (
            "./usr",
            "./usr/share",
            f"{APP_INSTALL_PREFIX}",
            f"{APP_INSTALL_PREFIX}/templates",
            f"{APP_INSTALL_PREFIX}/share",
            f"{APP_INSTALL_PREFIX}/share/images",
            "./usr/share/APPLaunch",
            "./usr/share/APPLaunch/applications",
            "./usr/share/APPLaunch/share",
            "./usr/share/APPLaunch/share/images",
        ):
            _add_dir(tf, d)
        for fname in ("main.py", "fb_ui.py", "serial_mgr.py", "term_buf.py", "vendors.py", "web_export.py", "README.md"):
            _add_bytes(tf, f"{APP_INSTALL_PREFIX}/{fname}", _read_lf(os.path.join(ROOT, fname)), 0o644)
        _add_bytes(tf, f"{APP_INSTALL_PREFIX}/run.sh", _read_lf(os.path.join(ROOT, "run.sh")), 0o755)
        for yname in ("cisco.yaml", "ruijie.yaml", "huawei.yaml"):
            _add_bytes(tf, f"{APP_INSTALL_PREFIX}/templates/{yname}", _read_lf(os.path.join(ROOT, "templates", yname)), 0o644)
        icon_bytes = _read_bin(os.path.join(ROOT, "share", "images", "zeroconsole.png"))
        _add_bytes(tf, f"{APP_INSTALL_PREFIX}/share/images/zeroconsole.png", icon_bytes, 0o644)
        _add_bytes(tf, "./usr/share/APPLaunch/share/images/zeroconsole.png", icon_bytes, 0o644)
        _add_bytes(tf, "./usr/share/APPLaunch/applications/zeroconsole.desktop", _read_lf(os.path.join(ROOT, "zeroconsole.desktop")), 0o644)
    data_gz = data_buf.getvalue()

    # 3. Assemble Debian .deb ar archive
    deb = b"!<arch>\n"
    deb += _ar_member("debian-binary", b"2.0\n")
    deb += _ar_member("control.tar.gz", control_gz)
    deb += _ar_member("data.tar.gz", data_gz)

    with open(OUT_DEB, "wb") as f:
        f.write(deb)
    print(f"Built: {OUT_DEB} ({len(deb):,} bytes)")
    return OUT_DEB


if __name__ == "__main__":
    build()
