"""click-bridge CLI. Step 1: `scan` and `monitor`."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="click-bridge", description="Zwift Click v2 -> MyWhoosh (OBC) bridge")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="list Zwift controllers that are advertising")
    s.add_argument("--timeout", type=float, default=10.0, help="scan seconds (default 10)")

    m = sub.add_parser("monitor", help="connect to the pods and print every frame")
    m.add_argument("--scan-timeout", type=float, default=15.0)
    m.add_argument("--only", choices=["left", "right"], help="connect to one pod only")
    m.add_argument("--duration", type=float, help="stop after N seconds (default: run until Ctrl-C)")
    m.add_argument("--debug", action="store_true", help="also log idle frames, repeats and writes")
    m.add_argument("--no-follow-ups", action="store_true", help="skip the optional 00 08 00 / 00 08 10 writes")
    m.add_argument("--log", type=Path, help="log file (default logs/monitor-<time>.log)")

    g = sub.add_parser("gui", help="status window (runs the bridge)")
    g.add_argument("--fake", action="store_true", help="random presses, no Bluetooth (to check the window)")

    v = sub.add_parser("serve", help="OpenBikeControl server for MyWhoosh")
    v.add_argument("--demo", action="store_true", help="send buttons from the keyboard (no Click needed)")
    v.add_argument("--port", type=int, default=21587)
    v.add_argument("--name", default="Click Bridge", help="name shown in MyWhoosh")
    v.add_argument("--debug", action="store_true", help="log every byte sent and received")
    v.add_argument("--log", type=Path, help="log file (default logs/serve-<time>.log)")
    v.add_argument("--mapping", type=Path, default=Path("mapping.toml"), help="button mapping file")
    v.add_argument("--only", choices=["left", "right"], help="connect to one pod only")
    v.add_argument("--scan-timeout", type=float, default=15.0)
    v.add_argument("--no-follow-ups", action="store_true", help="skip the optional 00 08 00 / 00 08 10 writes")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.cmd == "gui":
        from . import gui
        return gui.main(["--fake"] if args.fake else [])

    if args.cmd == "serve":
        from . import server
        path = args.log or Path("logs") / f"serve-{time.strftime('%Y%m%d-%H%M%S')}.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not args.demo:
            from .mapping import MappingError, load_mapping
            try:
                load_mapping(args.mapping)  # fail fast, before touching BLE
            except MappingError as exc:
                print(f"mapping error: {exc}")
                return 2
        with path.open("a") as fh:
            print(f"logging to {path}")
            try:
                if args.demo:
                    return asyncio.run(server.run_demo(args.port, args.name, args.debug, fh))
                from .bridge import run_bridge
                return asyncio.run(run_bridge(
                    port=args.port, name=args.name, mapping_path=args.mapping, only=args.only,
                    scan_timeout=args.scan_timeout, debug=args.debug,
                    follow_ups=not args.no_follow_ups, logfile=fh))
            except KeyboardInterrupt:
                return 130

    from . import monitor  # imported late so --help works without bleak

    if args.cmd == "scan":
        return asyncio.run(monitor.run_scan(args.timeout))

    path = args.log or Path("logs") / f"monitor-{time.strftime('%Y%m%d-%H%M%S')}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        print(f"logging to {path}")
        try:
            return asyncio.run(monitor.run_monitor(
                args.scan_timeout, args.only, args.duration, args.debug, not args.no_follow_ups, fh))
        except KeyboardInterrupt:
            return 130


if __name__ == "__main__":
    sys.exit(main())
