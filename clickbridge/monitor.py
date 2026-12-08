"""`scan` and `monitor`: find the Click v2 pods and watch what they send.

Monitor is observation only. It does the plain RideOn handshake and keepalive,
then logs every frame. It never answers the left pod's FF 03 lock challenge;
the point of this step is to see whether that lock shows up at all.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Callable

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from . import protocol as p

log = logging.getLogger("clickbridge")

BATTERY_CHAR = "00002a19-0000-1000-8000-00805f9b34fb"
SILENCE_WARN_S = 20.0
MIRROR_WINDOW_S = 0.25


# ---------------------------------------------------------------- scanning

@dataclass
class Found:
    device: BLEDevice
    adv: AdvertisementData
    kind: p.PodKind | None

    @property
    def label(self) -> str:
        return self.kind.label if self.kind else "unknown"


def _is_zwift(device: BLEDevice, adv: AdvertisementData) -> bool:
    name = (adv.local_name or device.name or "").lower()
    services = {u.lower() for u in adv.service_uuids}
    return (
        p.ZWIFT_COMPANY_ID in adv.manufacturer_data
        or p.SERVICE_UUID in services
        or p.SERVICE_UUID_16 in services
        or "zwift" in name
    )


async def scan(timeout: float, want: set[p.PodKind] | None = None) -> dict[str, Found]:
    """Scan up to `timeout` s. Stops early once every kind in `want` is seen."""
    found: dict[str, Found] = {}
    done = asyncio.Event()

    def on_adv(device: BLEDevice, adv: AdvertisementData) -> None:
        if not _is_zwift(device, adv):
            return
        found[device.address] = Found(device, adv, p.pod_kind(adv.manufacturer_data))
        if want and want <= {f.kind for f in found.values()}:
            done.set()

    async with BleakScanner(detection_callback=on_adv):
        try:
            await asyncio.wait_for(done.wait(), timeout)
        except asyncio.TimeoutError:
            pass
    return found


async def run_scan(timeout: float) -> int:
    print(f"Scanning {timeout:.0f} s for Zwift controllers (wake the pods by pressing a button)...")
    found = await scan(timeout)
    if not found:
        print("Nothing found. Press a button on each pod so it advertises, and check that")
        print("your terminal app has Bluetooth permission (System Settings > Privacy & Security > Bluetooth).")
        return 1
    for f in sorted(found.values(), key=lambda f: f.label):
        mfg = f.adv.manufacturer_data.get(p.ZWIFT_COMPANY_ID, b"")
        print(f"- {f.label:8} name={f.adv.local_name or f.device.name!r} addr={f.device.address} "
              f"rssi={f.adv.rssi} mfg[0x094A]={mfg.hex() or '-'}")
        for u in sorted(f.adv.service_uuids):
            print(f"    service {u}")
    kinds = {f.kind for f in found.values()}
    for k in (p.PodKind.LEFT, p.PodKind.RIGHT):
        if k not in kinds:
            print(f"! {k.label} pod not seen")
    return 0


# ---------------------------------------------------------------- monitoring

class Recorder:
    """Timestamped output to stdout and a log file; spots mirrored presses."""

    def __init__(self, logfile, on_line=None) -> None:
        self.t0 = time.monotonic()
        self.logfile = logfile
        self.on_line = on_line
        self._last_edge: dict[tuple[str, bool], tuple[float, str]] = {}

    def line(self, pod: str, text: str) -> None:
        t = time.monotonic() - self.t0
        stamp = time.strftime("%H:%M:%S")
        out = f"{stamp} +{t:7.1f}s [{pod:>5}] {text}"
        print(out, flush=True)
        if self.logfile:
            self.logfile.write(out + "\n")
            self.logfile.flush()
        if self.on_line:
            self.on_line(out)

    def mirror_note(self, pod: str, edge: p.Edge) -> str:
        now = time.monotonic()
        key = (edge.button, edge.pressed)
        prev = self._last_edge.get(key)
        self._last_edge[key] = (now, pod)
        if prev and prev[1] != pod and now - prev[0] <= MIRROR_WINDOW_S:
            return f"  (same edge from {prev[1]} pod {1000 * (now - prev[0]):.0f} ms earlier: relay/mirror)"
        return ""


@dataclass
class PodStats:
    connects: int = 0
    connected_at: float | None = None
    last_frame: float | None = None
    last_button: float | None = None
    first_lock: float | None = None
    lock_count: int = 0
    silent_logged: bool = False
    disconnects: list[float] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    edges: int = 0
    echo_seen: bool = False


class PodMonitor:
    """One pod's BLE session with reconnects.

    Used by `monitor` (raw frames printed) and by the bridge (bridge=True:
    compact output, edges passed to on_edges, on_lost when the session ends).
    """

    def __init__(self, found: Found, rec: Recorder, debug: bool, follow_ups: bool, *,
                 bridge: bool = False,
                 on_edges: Callable[[str, list[p.Edge]], None] | None = None,
                 on_lost: Callable[[str], None] | None = None,
                 on_change: Callable[[], None] | None = None) -> None:
        self.found = found
        self.name = found.label
        self.rec = rec
        self.debug = debug
        self.follow_ups = follow_ups
        self.bridge = bridge
        self.on_edges = on_edges or (lambda pod, edges: None)
        self.on_lost = on_lost or (lambda pod: None)
        self.on_change = on_change or (lambda: None)
        self.stats = PodStats()
        self.tracker = p.EdgeTracker()
        self.client: BleakClient | None = None
        self.connected = False
        self.battery: int | None = None
        self._echo_logged = False

    def _lost(self) -> None:
        for e in self.tracker.reset():
            if not self.bridge or self.debug:
                self._say(f"    release {e.button} (forced: connection lost)")
        self.on_lost(self.name)
        self.on_change()

    # -- helpers
    def _say(self, text: str) -> None:
        self.rec.line(self.name, text)

    def _since_connect(self) -> str:
        if self.stats.connected_at is None:
            return "?"
        return f"{time.monotonic() - self.stats.connected_at:.1f}s after connect"

    async def _write(self, data: bytes) -> None:
        assert self.client is not None
        if self.debug:
            self._say(f"tx 0003 {data.hex(' ')}")
        try:
            await self.client.write_gatt_char(p.CHAR_SYNC_RX, data, response=False)
        except Exception:
            await self.client.write_gatt_char(p.CHAR_SYNC_RX, data, response=True)

    # -- notifications
    def _on_async(self, _char, data: bytearray) -> None:
        frame = bytes(data)
        now = time.monotonic()
        st = self.stats
        st.last_frame = now
        if st.silent_logged:
            st.silent_logged = False
            self._say("frames resumed")
        kind = p.classify(frame)
        st.counts[kind.value] = st.counts.get(kind.value, 0) + 1

        if kind is p.FrameKind.KEYPAD:
            bitmap = p.decode_keypad(frame)
            if bitmap is None:
                self._say(f"rx 0002 {frame.hex(' ')}  (keypad frame, could not decode)")
                return
            edges = self.tracker.update(bitmap)
            if not edges:
                if self.debug:
                    self._say(f"rx 0002 {frame.hex(' ')}  (repeat)")
                return
            st.last_button = now
            st.edges += len(edges)
            if self.bridge:
                if self.debug:
                    self._say(f"rx 0002 {frame.hex(' ')}  " + ", ".join(
                        f"{e.button} {'pressed' if e.pressed else 'released'}" for e in edges))
            else:
                self._say(f"rx 0002 {frame.hex(' ')}  bitmap={bitmap:08x} down={p.pressed_names(bitmap) or '[]'}")
                for e in edges:
                    self._say(f"    {'PRESS  ' if e.pressed else 'release'} {e.button}{self.rec.mirror_note(self.name, e)}")
            self.on_edges(self.name, edges)
        elif kind is p.FrameKind.LOCK_CHALLENGE:
            st.lock_count += 1
            if st.first_lock is None:
                st.first_lock = now
            self._say(f"LOCK CHALLENGE (FF 03) #{st.lock_count}, {self._since_connect()}: {frame.hex(' ')}")
        elif kind is p.FrameKind.IDLE:
            if self.debug:
                self._say(f"rx 0002 {frame.hex(' ')}  (idle)")
        elif kind in (p.FrameKind.LOG, p.FrameKind.DEVICE):
            # The left pod answers each keepalive with a 0x2A log and an FF 05 status frame.
            if self.debug:
                self._say(f"rx 0002 {frame.hex(' ')}  ({kind.value})")
        else:
            self._say(f"rx 0002 {frame.hex(' ')}  ({kind.value})")

    def _on_sync_tx(self, _char, data: bytearray) -> None:
        frame = bytes(data)
        self.stats.last_frame = time.monotonic()
        if frame.startswith(p.RIDE_ON):
            # Every keepalive is echoed; log the first one per session only.
            self.stats.echo_seen = True
            if self.debug or not self._echo_logged:
                self._echo_logged = True
                self._say("RideOn echo on 0004: session unlocked" if not self.debug else f"rx 0004 {frame.hex(' ')}")
        elif self.debug or not self.bridge:
            self._say(f"rx 0004 {frame.hex(' ')}")

    def _on_disconnect(self, _client) -> None:
        if self.connected:
            self.connected = False
            self.stats.disconnects.append(time.monotonic())
            self._say(f"DISCONNECTED, {self._since_connect()}")
            self._lost()

    # -- session
    async def _session(self, stop: asyncio.Event) -> None:
        dev = self.found.device
        self._say(f"connecting to {dev.address} ...")
        client = BleakClient(dev, disconnected_callback=self._on_disconnect, timeout=15.0)
        self.client = client
        await client.connect()
        self.connected = True
        st = self.stats
        st.connects += 1
        st.connected_at = time.monotonic()
        st.last_frame = st.connected_at
        st.silent_logged = False
        self._echo_logged = False
        self._say(f"connected (session #{st.connects})")
        try:
            chars = {c.uuid.lower() for s in client.services for c in s.characteristics}
            missing = {p.CHAR_ASYNC, p.CHAR_SYNC_RX, p.CHAR_SYNC_TX} - chars
            if self.debug or missing:
                for s in client.services:
                    self._say(f"service {s.uuid}: " + ", ".join(
                        f"{c.uuid[:8]}({'/'.join(c.properties)})" for c in s.characteristics))
            if missing:
                self._say(f"missing characteristics {sorted(missing)}; giving up on this pod")
                stop.set()
                return
            if BATTERY_CHAR in chars:
                try:
                    level = (await client.read_gatt_char(BATTERY_CHAR))[0]
                    self.battery = level
                    self._say(f"battery {level}%")
                except Exception as exc:
                    self._say(f"battery read failed: {exc}")

            await client.start_notify(p.CHAR_ASYNC, self._on_async)
            await client.start_notify(p.CHAR_SYNC_TX, self._on_sync_tx)
            await self._write(p.HANDSHAKE)
            if self.follow_ups:
                for frame in p.FOLLOW_UPS:
                    await asyncio.sleep(0.1)
                    await self._write(frame)
            self._say("handshake sent; ready" if self.bridge else "handshake sent; press buttons to see events")
            self.on_change()

            while self.connected and not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), 3.0)
                except asyncio.TimeoutError:
                    pass
                if stop.is_set() or not self.connected:
                    break
                await self._write(p.KEEPALIVE)
                age = time.monotonic() - (st.last_frame or st.connected_at)
                if age >= SILENCE_WARN_S and not st.silent_logged:
                    st.silent_logged = True
                    self._say(f"SILENT: no frame for {age:.0f}s ({self._since_connect()})")
        finally:
            was_connected = self.connected
            self.connected = False   # so the disconnect callback does not report it twice
            if was_connected:
                self._lost()
            if client.is_connected:
                try:
                    await client.disconnect()
                except Exception:
                    pass

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self._session(stop)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._say(f"session error: {exc!r}")
                self.connected = False
            if stop.is_set():
                break
            self._say("reconnecting in 2 s ...")
            try:
                await asyncio.wait_for(stop.wait(), 2.0)
                break
            except asyncio.TimeoutError:
                pass
            dev = await BleakScanner.find_device_by_address(self.found.device.address, timeout=10.0)
            if dev is not None:
                self.found.device = dev
            else:
                self._say("not advertising; will keep trying")

    def summary(self, t_end: float) -> list[str]:
        st = self.stats
        def ago(t):
            return "never" if t is None else f"{t_end - t:.0f}s before end"
        lines = [
            f"{self.name} pod ({self.found.device.address}):",
            f"  sessions: {st.connects}, disconnects: {len(st.disconnects)}",
            f"  RideOn echo on 0004: {'yes' if st.echo_seen else 'no'}",
            f"  frames by kind: {st.counts or '{}'}",
            f"  button edges: {st.edges}, last button: {ago(st.last_button)}, last frame: {ago(st.last_frame)}",
            f"  FF 03 lock challenges: {st.lock_count}"
            + (f", first {st.first_lock - st.connected_at:.0f}s after (last) connect"
               if st.first_lock and st.connected_at and st.first_lock >= st.connected_at else ""),
        ]
        return lines


async def run_monitor(scan_timeout: float, only: str | None, duration: float | None,
                      debug: bool, follow_ups: bool, logfile) -> int:
    rec = Recorder(logfile)
    want = {p.PodKind.LEFT, p.PodKind.RIGHT}
    if only:
        want = {p.PodKind.LEFT if only == "left" else p.PodKind.RIGHT}
    rec.line("-", f"scanning up to {scan_timeout:.0f}s for {', '.join(sorted(k.label for k in want))} pod(s) ...")
    found = await scan(scan_timeout, want)
    pods = [f for f in found.values() if f.kind in want]
    for f in found.values():
        rec.line("-", f"seen {f.label} {f.device.address} rssi={f.adv.rssi}")
    if not pods:
        rec.line("-", "no Click v2 pods found; press a button on each pod and retry")
        return 1
    for k in want - {f.kind for f in pods}:
        rec.line("-", f"{k.label} pod not found; monitoring the others")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    try:
        import signal
        loop.add_signal_handler(signal.SIGINT, stop.set)
        loop.add_signal_handler(signal.SIGTERM, stop.set)
    except (NotImplementedError, RuntimeError):
        pass  # Windows: Ctrl-C raises KeyboardInterrupt instead

    monitors = [PodMonitor(f, rec, debug, follow_ups) for f in sorted(pods, key=lambda f: f.label)]
    tasks = []
    for i, m in enumerate(monitors):
        if i:
            await asyncio.sleep(1.0)  # stagger connects; some stacks dislike parallel connects
        tasks.append(asyncio.create_task(m.run(stop)))

    end_note = "Ctrl-C to stop" if duration is None else f"stopping after {duration:.0f}s"
    rec.line("-", f"monitoring ({end_note}); status every 30s")
    started = time.monotonic()
    try:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), 30.0)
            except asyncio.TimeoutError:
                pass
            if duration is not None and time.monotonic() - started >= duration:
                stop.set()
            if stop.is_set():
                break
            now = time.monotonic()
            for m in monitors:
                st = m.stats
                frame_age = f"{now - st.last_frame:.0f}s" if st.last_frame else "-"
                button_age = f"{now - st.last_button:.0f}s" if st.last_button else "never"
                rec.line(m.name, f"status: {'connected' if m.connected else 'DOWN'}, "
                                 f"last frame {frame_age} ago, last button {button_age}, "
                                 f"lock challenges {st.lock_count}")
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        t_end = time.monotonic()
        rec.line("-", f"summary after {t_end - started:.0f}s:")
        for m in monitors:
            for line in m.summary(t_end):
                rec.line("-", line)
    return 0
