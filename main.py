from __future__ import annotations

import argparse
import os
import sys

from vendors import load_vendors


def _default_data_dir() -> str:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        return os.path.join(xdg, "ZeroConsole")
    return os.path.join(os.path.expanduser("~"), ".local", "share", "ZeroConsole")


def main() -> int:
    parser = argparse.ArgumentParser(description="ZeroConsole - CardputerZero Network Console Tool")
    parser.add_argument("--fb", action="store_true", help="Run directly on /dev/fb0 framebuffer (CardputerZero)")
    parser.add_argument("--fb-dev", default="/dev/fb0", help="Framebuffer device path")
    parser.add_argument("--data-dir", default="", help="Override user data directory (logs & config)")
    parser.add_argument("--screenshot", default="", help="Render a demo screenshot PNG and exit")
    parser.add_argument("--view", default="terminal", help="Demo view for --screenshot (terminal/menu/templates/wizard)")
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    templates_dir = os.path.join(base_dir, "templates")
    data_dir = args.data_dir or _default_data_dir()
    log_dir = os.path.join(data_dir, "logs")
    config_path = os.path.join(data_dir, "config.json")
    os.makedirs(log_dir, exist_ok=True)

    vendors = load_vendors(templates_dir)
    if not vendors:
        print("Error: No vendor YAML templates found in", templates_dir, file=sys.stderr)
        return 1

    if args.screenshot:
        from fb_ui import ZeroConsoleFBApp

        app = ZeroConsoleFBApp(vendors=vendors, log_dir=log_dir, config_path=config_path)
        app.hostname = "SW-CORE-01"
        app.term.append_info("SW-CORE-01>enable")
        app.term.append_info("SW-CORE-01#show ip int brief")
        app.term.append_info("Interface        IP-Address      Status   Proto")
        app.term.append_info("Vlan10           192.168.10.2    up       up")
        app.term.append_info("Gi1/0/1          unassigned      up       up")
        app.term.append_info("Gi1/0/24         unassigned      up       up")
        app.term.append_info("SW-CORE-01#")
        if args.view == "menu":
            app._enter_view("menu")
        elif args.view == "templates":
            app._enter_view("templates")
        elif args.view == "wizard":
            app.active_template = app.vendor.templates[0]
            app.wizard_values = {f.name: f.default for f in app.active_template.fields}
            app.view = "wizard"
        img = app.render_frame()
        img.save(args.screenshot)
        print("Saved screenshot:", args.screenshot)
        return 0

    if args.fb or os.path.exists(args.fb_dev):
        from fb_ui import ZeroConsoleFBApp

        app = ZeroConsoleFBApp(vendors=vendors, log_dir=log_dir, fb_path=args.fb_dev, config_path=config_path)
        app.run_fb()
        return 0

    print("ZeroConsole: /dev/fb0 not found. Use --screenshot <out.png> on PC.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
