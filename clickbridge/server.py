"""OpenBikeControl device side: mDNS advertisement + TCP server.

MyWhoosh discovers `_openbikecontrol._tcp.local.`, connects over TCP, may send
an app-info message (0x04) and then receives button messages (0x01).
"""

from __future__ import annotations

import asyncio
import hashlib
import socket
import sys
import time
import uuid

from zeroconf import IPVersion, NonUniqueNameException, ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

from . import obc

STATUS_INTERVAL_S = 30.0


class Log:
    def __init__(self, logfile=None) -> None:
        self.t0 = time.monotonic()
        self.logfile = logfile

    def __call__(self, text: str) -> None:
        out = f"{time.strftime('%H:%M:%S')} +{time.monotonic() - self.t0:7.1f}s [  obc] {text}"
        print(out, flush=True)
        if self.logfile:
            self.logfile.write(out + "\n")
            self.logfile.flush()


def local_ipv4s() -> list[str]:
    """LAN IPv4 addresses to advertise (primary route first)."""
    ips: dict[str, None] = {}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent; picks the default-route interface
            ips[s.getsockname()[0]] = None
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith(("127.", "169.254.")):
                ips.setdefault(ip, None)
    except OSError:
        pass
    return list(ips)


def stable_device_id() -> str:
    """Same id across restarts (so MyWhoosh remembers the pairing) without exposing the MAC."""
    return hashlib.sha256(f"click-bridge-{uuid.getnode()}".encode()).hexdigest()[:12]


class AppSession:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, log: Log, debug: bool) -> None:
        self.reader, self.writer, self.log, self.debug = reader, writer, log, debug
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.app_info: obc.AppInfo | None = None
        self.closed = False
        self.connected_at = time.monotonic()
        self.last_heartbeat: float | None = None
        self.heartbeats = 0

    async def send(self, msg: bytes) -> None:
        if self.closed:
            return
        if self.debug:
            self.log(f"tx {self.peer} {msg.hex(' ')}")
        try:
            self.writer.write(msg)
            await self.writer.drain()
        except (ConnectionError, OSError) as exc:
            await self.close(f"write of {msg.hex(' ')} failed: {exc!r}")

    async def read_loop(self) -> None:
        parser = obc.AppStreamParser()
        reason = "app closed the connection"
        try:
            while data := await self.reader.read(1024):
                if self.debug:
                    self.log(f"rx {self.peer} {data.hex(' ')}")
                for msg in parser.feed(data):
                    if msg == obc.HEARTBEAT:
                        self.heartbeats += 1
                        self.last_heartbeat = time.monotonic()
                    elif isinstance(msg, obc.AppInfo):
                        self.app_info = msg
                        self.log(f"APP INFO from {self.peer}: {msg.describe()}")
                    elif isinstance(msg, obc.Haptic):
                        self.log(f"haptic request: pattern={msg.pattern} duration={msg.duration * 10}ms "
                                 f"intensity={msg.intensity} (ignored)")
                    else:
                        self.log(f"unknown bytes from {self.peer}: {msg.hex(' ')}")
        except (ConnectionError, OSError) as exc:
            reason = f"read error {exc!r}"
        finally:
            await self.close(reason)

    async def close(self, reason: str = "bridge closed it") -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.writer.close()
        except Exception:
            pass
        now = time.monotonic()
        hb = (f"{self.heartbeats} heartbeats, last {now - self.last_heartbeat:.1f}s ago"
              if self.last_heartbeat else "no heartbeats")
        self.log(f"app disconnected ({self.peer}) after {now - self.connected_at:.0f}s: {reason}; {hb}")


class ObcServer:
    def __init__(self, *, port: int, name: str, log: Log, debug: bool = False, advertise: bool = True) -> None:
        self.port, self.name, self.log, self.debug, self.advertise = port, name, log, debug, advertise
        self.sessions: set[AppSession] = set()
        self.battery: int | None = None
        self.controller_ready = True
        self._server: asyncio.AbstractServer | None = None
        self._zc: AsyncZeroconf | None = None
        self._info: ServiceInfo | None = None
        self._status_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._on_connect, "0.0.0.0", self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        self.log(f"TCP listening on port {self.port}")
        self._status_task = asyncio.create_task(self._status_loop())
        if self.advertise:
            await self._register()

    async def _register(self) -> None:
        ips = local_ipv4s()
        props = {
            "version": "1",
            "id": stable_device_id(),
            "name": self.name,
            "service-uuids": obc.OBC_SERVICE_UUID,
            "manufacturer": "click-bridge",
            "model": "Zwift Click v2 bridge",
        }
        self._zc = AsyncZeroconf(ip_version=IPVersion.V4Only)
        host = socket.gethostname().split(".")[0]
        for n in range(1, 6):
            display = self.name if n == 1 else f"{self.name} ({n})"
            info = ServiceInfo(
                obc.SERVICE_TYPE, f"{display}.{obc.SERVICE_TYPE}",
                port=self.port, properties=props, server=f"{host}.local.",
                addresses=[socket.inet_aton(ip) for ip in ips] or None,
            )
            try:
                await self._zc.async_register_service(info)
            except NonUniqueNameException:
                continue
            self._info = info
            self.log(f"advertising '{display}' as {obc.SERVICE_TYPE} on {', '.join(ips) or 'all interfaces'}:{self.port}")
            self.log(f"TXT {props}")
            return
        self.log("could not register mDNS name (collisions); TCP still works")

    async def stop(self) -> None:
        if self._status_task:
            self._status_task.cancel()
        for s in list(self.sessions):
            await s.close()
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        if self._zc:
            if self._info:
                await self._zc.async_unregister_service(self._info)
            await self._zc.async_close()

    def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        session = AppSession(reader, writer, self.log, self.debug)
        try:
            writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except (OSError, AttributeError):
            pass
        self.sessions.add(session)
        self.log(f"app connected ({session.peer}); {len(self.sessions)} session(s)")
        asyncio.create_task(self._serve(session))

    async def _serve(self, session: AppSession) -> None:
        await session.send(obc.encode_status(self.battery, self.controller_ready))
        await session.read_loop()
        self.sessions.discard(session)

    async def _status_loop(self) -> None:
        while True:
            await asyncio.sleep(STATUS_INTERVAL_S)
            await self.broadcast(obc.encode_status(self.battery, self.controller_ready), quiet=True)

    async def broadcast(self, msg: bytes, quiet: bool = False) -> int:
        live = [s for s in self.sessions if not s.closed]
        for s in live:
            await s.send(msg)
        return len(live)

    async def send_buttons(self, pairs: list[tuple[int, int]]) -> None:
        msg = obc.encode_buttons(pairs)
        n = await self.broadcast(msg)
        desc = ", ".join(f"{obc.button_label(b)} {'pressed' if s else 'released'}" for b, s in pairs)
        unsupported = [b for b, _ in pairs for sess in self.sessions
                       if sess.app_info and sess.app_info.buttons and b not in sess.app_info.buttons]
        note = f"  (app did not list {', '.join(map(obc.button_label, set(unsupported)))})" if unsupported else ""
        self.log(f"-> {msg.hex(' ')}  {desc}  to {n} app(s){note}" if n else f"(no app connected) {desc}")


# ---------------------------------------------------------------- demo mode

DEMO_KEYS: dict[str, tuple[int, float]] = {
    # key: (OBC button id, hold seconds)
    "+": (0x01, 0.1), "=": (0x01, 0.1), "]": (0x01, 0.1),
    "-": (0x02, 0.1), "[": (0x02, 0.1),
    "w": (0x10, 0.1), "s": (0x11, 0.1),
    "a": (0x18, 0.5), "d": (0x19, 0.5),
    "\n": (0x14, 0.1), "\r": (0x14, 0.1), "b": (0x15, 0.1),
    "c": (0x40, 0.1), "e": (0x20, 0.1),
}
DEMO_HELP = ("keys: + or ] shift up | - or [ shift down | w/s nav up/down | a/d steer (0.5 s) | "
             "Enter select | b back | c camera | e emote | q quit")


async def run_demo(port: int, name: str, debug: bool, logfile) -> int:
    log = Log(logfile)
    server = ObcServer(port=port, name=name, log=log, debug=debug)
    await server.start()
    log(DEMO_HELP)
    log("Now open MyWhoosh > pairing screen and select this controller.")

    keys: asyncio.Queue[str] = asyncio.Queue()
    loop = asyncio.get_running_loop()
    fd = sys.stdin.fileno()
    restore = None
    if sys.stdin.isatty():
        import termios
        import tty
        old = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, old)  # noqa: E731
    loop.add_reader(fd, lambda: keys.put_nowait(sys.stdin.read(1) or "q"))

    try:
        while True:
            key = await keys.get()
            if key in ("q", "\x04"):
                break
            if key not in DEMO_KEYS:
                if key.strip():
                    log(f"unmapped key {key!r}; {DEMO_HELP}")
                continue
            button, hold = DEMO_KEYS[key]
            await server.send_buttons([(button, obc.PRESSED)])
            await asyncio.sleep(hold)  # a terminal gives no key-up, so release after a fixed hold
            await server.send_buttons([(button, obc.RELEASED)])
    finally:
        loop.remove_reader(fd)
        if restore:
            restore()
        await server.stop()
        log("stopped")
    return 0
