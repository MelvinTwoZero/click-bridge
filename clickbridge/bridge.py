"""`serve`: Click pods over BLE -> OpenBikeControl server for MyWhoosh."""

from __future__ import annotations

import asyncio
import signal
import time
from pathlib import Path
from typing import Any, Callable

from . import obc
from . import protocol as p
from .mapping import PodMerger, describe, load_mapping
from .monitor import Found, PodMonitor, Recorder, scan
from .server import ObcServer

RESCAN_INTERVAL_S = 10.0
SUMMARY_INTERVAL_S = 300.0


async def run_bridge(*, port: int, name: str, mapping_path: Path, only: str | None, scan_timeout: float,
                     debug: bool, follow_ups: bool, logfile,
                     on_event: Callable[[str, dict[str, Any]], None] | None = None,
                     stop: asyncio.Event | None = None) -> int:
    """Run until `stop` is set (or SIGINT/SIGTERM when run from the CLI).

    `on_event(kind, data)` is for the GUI: "edges" (raw Click presses per pod),
    "sent" (OBC ids sent), "state" (snapshot every 0.25 s and on change), "log".
    It is called on the bridge's event loop thread.
    """
    emit = on_event or (lambda kind, data: None)
    rec = Recorder(logfile, on_line=(lambda line: emit("log", {"line": line})) if on_event else None)

    def log(text: str) -> None:
        rec.line("-", text)

    mapping = load_mapping(mapping_path)
    log(f"mapping from {mapping_path if mapping_path.exists() else 'built-in defaults'}:")
    for line in describe(mapping):
        log("  " + line)

    merger = PodMerger(mapping)
    server = ObcServer(port=port, name=name, log=lambda t: rec.line("obc", t), debug=debug)
    server.controller_ready = False
    await server.start()

    if stop is None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError, ValueError):
                pass

    outbox: asyncio.Queue[list[tuple[int, int]]] = asyncio.Queue()
    monitors: dict[p.PodKind, PodMonitor] = {}
    tasks: list[asyncio.Task] = []
    last_press = [0.0]

    def snapshot() -> dict[str, Any]:
        pods = {}
        for kind in wanted:
            m = monitors.get(kind)
            pods[kind.label] = {
                "state": "searching" if m is None else ("connected" if m.connected else "connecting"),
                "battery": m.battery if m else None,
                "locks": m.stats.lock_count if m else 0,
            }
        apps = [{"peer": s.peer, "name": s.app_info.app_id if s.app_info else None,
                 "version": s.app_info.app_version if s.app_info else None}
                for s in server.sessions if not s.closed]
        return {"pods": pods, "apps": apps, "port": server.port, "name": name}

    def on_edges(pod: str, edges: list[p.Edge]) -> None:
        emit("edges", {"pod": pod, "edges": [(e.button, e.pressed) for e in edges]})
        if any(e.pressed for e in edges):
            last_press[0] = time.monotonic()
        changes = merger.apply(pod, edges)
        if changes:
            outbox.put_nowait(changes)

    def on_lost(pod: str) -> None:
        changes = merger.pod_lost(pod)
        if changes:
            outbox.put_nowait(changes)

    def on_change() -> None:
        ready = any(m.connected for m in monitors.values())
        levels = [m.battery for m in monitors.values() if m.connected and m.battery is not None]
        battery = min(levels) if levels else None
        if (ready, battery) != (server.controller_ready, server.battery):
            server.controller_ready, server.battery = ready, battery
            rec.line("obc", f"controller {'ready' if ready else 'NOT ready (no pod connected)'}"
                            f", battery {battery if battery is not None else '?'}%")
            asyncio.ensure_future(server.broadcast(obc.encode_status(battery, ready)))

    async def sender() -> None:
        while True:
            changes = await outbox.get()
            await server.send_buttons(changes)
            emit("sent", {"changes": changes, "apps": sum(not s.closed for s in server.sessions)})

    async def reporter() -> None:
        last = None
        while True:
            snap = snapshot()
            if snap != last:
                emit("state", snap)
                last = snap
            await asyncio.sleep(0.25)

    def start_pod(f: Found) -> None:
        m = PodMonitor(f, rec, debug, follow_ups, bridge=True,
                       on_edges=on_edges, on_lost=on_lost, on_change=on_change)
        monitors[f.kind] = m
        tasks.append(asyncio.create_task(m.run(stop)))

    async def finder(wanted: set[p.PodKind]) -> None:
        """Find each pod once; PodMonitor handles reconnects after that."""
        timeout = scan_timeout
        announced = False
        while not stop.is_set():
            missing = wanted - monitors.keys()
            if not missing:
                return
            if not announced:
                log(f"looking for {', '.join(sorted(k.label for k in missing))} pod(s); press a button to wake them")
                announced = True
            found = await scan(timeout, missing)
            for f in sorted(found.values(), key=lambda f: f.label):
                if f.kind in missing and f.kind not in monitors:
                    log(f"found {f.label} pod {f.device.address} rssi={f.adv.rssi}")
                    start_pod(f)
                    if len(monitors) < len(wanted):
                        await asyncio.sleep(1.0)  # stagger connects
            timeout = RESCAN_INTERVAL_S

    wanted = {p.PodKind.LEFT, p.PodKind.RIGHT}
    if only:
        wanted = {p.PodKind.LEFT if only == "left" else p.PodKind.RIGHT}

    helpers = [asyncio.create_task(sender()), asyncio.create_task(finder(wanted))]
    if on_event:
        helpers.append(asyncio.create_task(reporter()))
    log("running; Ctrl-C to stop")
    started = time.monotonic()
    try:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), SUMMARY_INTERVAL_S)
            except asyncio.TimeoutError:
                pass
            if stop.is_set():
                break
            now = time.monotonic()
            pods = ", ".join(f"{m.name} {'up' if m.connected else 'DOWN'}"
                             f" ({m.battery if m.battery is not None else '?'}%, lock challenges {m.stats.lock_count})"
                             for m in monitors.values()) or "none"
            apps = [s for s in server.sessions if not s.closed]
            press = f"{now - last_press[0]:.0f}s ago" if last_press[0] else "never"
            log(f"status after {(now - started) / 60:.0f} min: pods {pods}; apps {len(apps)}; last press {press}")
    finally:
        stop.set()
        for t in helpers:
            t.cancel()
        await asyncio.gather(*helpers, *tasks, return_exceptions=True)  # pod tasks end on `stop`
        await server.stop()
        log(f"stopped after {(time.monotonic() - started) / 60:.1f} min")
    return 0
