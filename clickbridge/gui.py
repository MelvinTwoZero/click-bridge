"""Small status window for the bridge: pod/app state, live presses, open log.

Tk runs on the main thread; the bridge (bleak + OBC server) runs on its own
asyncio loop in a worker thread and reports through a queue.
"""

from __future__ import annotations

import asyncio
import math
import queue
import random
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

from . import obc
from .mapping import MappingError, load_mapping

PROJECT = Path(__file__).resolve().parents[1]
LOG_DIR = PROJECT / "logs"
MAPPING = PROJECT / "mapping.toml"

# palette taken from the product photo
ORANGE = "#F26A1B"
INK = "#161616"
TAB = "#1B1B1B"
BODY = "#232323"
RIM = "#2C2C2C"
PAD = "#191919"
PAD_EDGE = "#3A3A3A"
DOT = "#353535"
CYAN = "#3EE6EE"
AMBER = "#FFC23D"
OFF = "#4A4A4A"
WHITE = "#F4F4F4"
FACE = {"Y": "#1BA6C9", "Z": "#F0632B", "A": "#2FB64B", "B": "#DD3592"}
FACE_LIT = {"Y": "#7FE3FF", "Z": "#FFB08A", "A": "#8EF2A0", "B": "#FF95D0"}

LEFT_BUTTONS = ("up", "down", "left", "right", "shift_left")
RIGHT_BUTTONS = ("Y", "Z", "A", "B", "shift_right")
SYMBOL = {"shift_right": "+", "shift_left": "−", "up": "▲", "down": "▼", "left": "◀", "right": "▶"}

W, H = 800, 620
APP_NAMES = {"mywhoosh": "MyWhoosh"}


def app_label(app: dict) -> str:
    name = app.get("name")
    return APP_NAMES.get(name, name) if name else "app"
FONT = "Helvetica Neue"


def _rounded(w: float, h: float, r: float, angle: float = 0.0, cx: float = 0.0, cy: float = 0.0,
             steps: int = 6) -> list[float]:
    """Polygon points of a rounded rectangle, rotated by `angle` degrees."""
    pts = []
    corners = ((w / 2 - r, -h / 2 + r, -90), (w / 2 - r, h / 2 - r, 0),
               (-w / 2 + r, h / 2 - r, 90), (-w / 2 + r, -h / 2 + r, 180))
    for ox, oy, start in corners:
        for i in range(steps + 1):
            a = math.radians(start + 90 * i / steps)
            pts.append((ox + r * math.cos(a), oy + r * math.sin(a)))
    ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    out: list[float] = []
    for x, y in pts:
        out += [cx + x * ca - y * sa, cy + x * sa + y * ca]
    return out


class PodView:
    """Draws one Click pod (left: arrows and −, right: YZAB and +)."""

    def __init__(self, canvas: tk.Canvas, cx: float, cy: float, side: str) -> None:
        self.c, self.cx, self.cy, self.side = canvas, cx, cy, side
        self.tag = f"pod_{side}"

    def P(self, x: float, y: float) -> tuple[float, float]:
        return self.cx + x, self.cy + y

    def pts(self, flat: list[float]) -> list[float]:
        return [v + (self.cx if i % 2 == 0 else self.cy) for i, v in enumerate(flat)]

    def draw(self, pressed: set[str], state: str, blink: bool, battery, locks: int) -> None:
        c, t = self.c, self.tag
        c.delete(t)
        # shadow
        c.create_oval(*self.P(-120, 132), *self.P(120, 172), fill="#D85A12", outline="", tags=t)
        # clip tabs at the four diagonals
        for ang, (tx, ty) in ((45, (-112, -92)), (-45, (112, -92)), (-45, (-112, 92)), (45, (112, 92))):
            c.create_polygon(self.pts(_rounded(62, 40, 10, ang, tx, ty)), fill=TAB, outline="", tags=t)
        # body: rounded blob with a chin at the bottom
        body = [0, -128, 78, -122, 124, -78, 134, 0, 122, 70, 84, 104, 64, 146, 0, 160,
                -64, 146, -84, 104, -122, 70, -134, 0, -124, -78, -78, -122]
        c.create_polygon(self.pts(body), smooth=True, splinesteps=24, fill=BODY, outline=RIM, width=2, tags=t)
        # speaker grill dots on the chin
        for row, y in enumerate(range(100, 150, 9)):
            half = 44 - row * 5
            for x in range(-half, half + 1, 9):
                if abs(x) < 16 and 112 <= y <= 132:
                    continue  # leave room for the +/− symbol
                c.create_oval(*self.P(x - 1.6, y - 1.6), *self.P(x + 1.6, y + 1.6), fill=DOT, outline="", tags=t)
        # status LED
        led = {"connected": CYAN, "connecting": AMBER if blink else OFF, "searching": AMBER if blink else OFF}.get(state, OFF)
        c.create_line(*self.P(-9, -108), *self.P(9, -108), fill=led, width=6, capstyle=tk.ROUND, tags=t)
        # diamond panel
        c.create_polygon(self.pts(_rounded(150, 150, 30, 45, 0, -6)), fill=PAD_EDGE, outline="", tags=t)
        c.create_polygon(self.pts(_rounded(136, 136, 26, 45, 0, -6)), fill=PAD, outline="", tags=t)
        if self.side == "left":
            self._arrows(pressed)
        else:
            self._faces(pressed)
        self._shifter(pressed)
        # caption
        label = "LEFT" if self.side == "left" else "RIGHT"
        sub = {"connected": f"{battery}%" if battery is not None else "connected",
               "connecting": "connecting…", "searching": "searching…"}.get(state, "off")
        if state == "connected" and locks:
            sub += f" · lock {locks}"
        c.create_text(*self.P(0, 192), text=label, fill=INK, font=(FONT, 14, "bold"), tags=t)
        c.create_text(*self.P(0, 212), text=sub, fill=INK, font=(FONT, 12), tags=t)

    def _arrows(self, pressed: set[str]) -> None:
        c, t = self.c, self.tag
        dirs = {"up": (0, -58, 0), "down": (0, 46, 180), "left": (-52, -6, 270), "right": (52, -6, 90)}
        for name, (x, y, rot) in dirs.items():
            on = name in pressed
            if on:
                c.create_oval(*self.P(x - 20, y - 20), *self.P(x + 20, y + 20), fill="#2E3B3C", outline=CYAN,
                              width=2, tags=t)
            pts = []
            for px, py in ((-9, 4), (0, -5), (9, 4)):
                a = math.radians(rot)
                pts += [self.cx + x + px * math.cos(a) - py * math.sin(a), self.cy + y + px * math.sin(a) + py * math.cos(a)]
            c.create_line(pts, fill=CYAN if on else WHITE, width=4 if on else 3, capstyle=tk.ROUND,
                          joinstyle=tk.ROUND, tags=t)

    def _faces(self, pressed: set[str]) -> None:
        c, t = self.c, self.tag
        for name, (x, y) in {"Y": (0, -52), "Z": (-46, -6), "A": (46, -6), "B": (0, 40)}.items():
            on = name in pressed
            r = 22
            dy = 2 if on else 0
            if on:
                c.create_oval(*self.P(x - r - 6, y - r - 6 + dy), *self.P(x + r + 6, y + r + 6 + dy),
                              outline=CYAN, width=3, tags=t)
            else:
                c.create_oval(*self.P(x - r, y - r + 3), *self.P(x + r, y + r + 3), fill="#0E0E0E", outline="", tags=t)
            c.create_oval(*self.P(x - r, y - r + dy), *self.P(x + r, y + r + dy),
                          fill=FACE_LIT[name] if on else FACE[name], outline="", tags=t)
            c.create_text(*self.P(x, y + dy), text=name, fill=INK if on else WHITE,
                          font=(FONT, 17, "bold"), tags=t)

    def _shifter(self, pressed: set[str]) -> None:
        c, t = self.c, self.tag
        name = "shift_left" if self.side == "left" else "shift_right"
        on = name in pressed
        if on:
            c.create_oval(*self.P(-20, 102), *self.P(20, 142), fill="#2E3B3C", outline=CYAN, width=2, tags=t)
        c.create_line(*self.P(-9, 122), *self.P(9, 122), fill=CYAN if on else WHITE, width=4, capstyle=tk.ROUND, tags=t)
        if self.side == "right":
            c.create_line(*self.P(0, 113), *self.P(0, 131), fill=CYAN if on else WHITE, width=4,
                          capstyle=tk.ROUND, tags=t)


class App:
    def __init__(self, root: tk.Tk, fake: bool = False) -> None:
        self.root, self.fake = root, fake
        self.events: queue.Queue = queue.Queue()
        self.pressed: dict[str, set[str]] = {"left": set(), "right": set()}
        self.state: dict = {"pods": {"left": {"state": "searching", "battery": None, "locks": 0},
                                     "right": {"state": "searching", "battery": None, "locks": 0}},
                            "apps": []}
        self.feed: list[tuple[str, str, str]] = []
        self.ups = self.downs = 0
        self.error: str | None = None
        self.blink = False
        self.stopping = False
        try:
            self.mapping = load_mapping(MAPPING)
        except MappingError as exc:
            self.mapping, self.error = {}, f"mapping.toml: {exc}"
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.log_path = LOG_DIR / f"{'gui-fake' if fake else 'serve'}-{time.strftime('%Y%m%d-%H%M%S')}.log"

        root.title("Click Bridge")
        root.configure(bg=ORANGE)
        root.resizable(False, False)
        self.c = tk.Canvas(root, width=W, height=H, bg=ORANGE, highlightthickness=0)
        self.c.pack()
        self.c.bind("<Button-1>", self._click)
        self.pods = {"left": PodView(self.c, W / 2 - 170, 300, "left"),
                     "right": PodView(self.c, W / 2 + 170, 300, "right")}
        self.buttons: dict[str, tuple[float, float, float, float]] = {}
        root.protocol("WM_DELETE_WINDOW", self.quit)
        try:
            root.createcommand("tk::mac::Quit", self.quit)
        except tk.TclError:
            pass

        self.loop: asyncio.AbstractEventLoop | None = None
        self.stop_event: asyncio.Event | None = None
        self.thread = threading.Thread(target=self._run_fake if fake else self._run_bridge, daemon=True)
        if not self.error:
            self.thread.start()
        self.redraw()
        root.after(30, self._pump)
        root.after(500, self._tick)

    # ------------------------------------------------------------ bridge thread
    def _emit(self, kind: str, data: dict) -> None:
        self.events.put((kind, data))

    def _run_bridge(self) -> None:
        from .bridge import run_bridge

        async def main() -> None:
            self.loop = asyncio.get_running_loop()
            self.stop_event = asyncio.Event()
            with self.log_path.open("a") as fh:
                await run_bridge(port=obc.DEFAULT_PORT, name="Click Bridge", mapping_path=MAPPING, only=None,
                                 scan_timeout=15.0, debug=False, follow_ups=True, logfile=fh,
                                 on_event=self._emit, stop=self.stop_event)

        try:
            asyncio.run(main())
        except OSError as exc:
            msg = f"port {obc.DEFAULT_PORT} in use: is another bridge running?" if exc.errno == 48 else repr(exc)
            self._emit("error", {"text": msg})
        except Exception as exc:  # noqa: BLE001 - show anything in the window
            self._emit("error", {"text": f"bridge stopped: {exc!r}"})
        self._emit("ended", {})

    def _run_fake(self) -> None:
        """Random presses and state changes, for checking the window without Bluetooth."""
        self._emit("log", {"line": "fake mode: no Bluetooth, no OBC server"})
        time.sleep(1.0)
        self._emit("state", {"pods": {"left": {"state": "connected", "battery": 100, "locks": 1},
                                      "right": {"state": "connecting", "battery": None, "locks": 0}}, "apps": []})
        time.sleep(1.0)
        self._emit("state", {"pods": {"left": {"state": "connected", "battery": 100, "locks": 1},
                                      "right": {"state": "connected", "battery": 90, "locks": 0}},
                             "apps": [{"peer": "x", "name": "mywhoosh", "version": "5.7.0"}]})
        names = list(LEFT_BUTTONS + RIGHT_BUTTONS)
        while not self.stopping:
            b = random.choice(names + ["shift_right"] * 4 + ["shift_left"] * 3)
            pod = "left" if b in LEFT_BUTTONS else "right"
            self._emit("edges", {"pod": pod, "edges": [(b, True)]})
            ids = self.mapping.get(b, ())
            if ids:
                self._emit("sent", {"changes": [(i, 1) for i in ids], "apps": 1})
            time.sleep(0.18)
            self._emit("edges", {"pod": pod, "edges": [(b, False)]})
            time.sleep(random.uniform(0.2, 1.0))
        self._emit("ended", {})

    # --------------------------------------------------------------- UI events
    def _pump(self) -> None:
        changed = False
        try:
            while True:
                kind, data = self.events.get_nowait()
                changed |= self._handle(kind, data)
        except queue.Empty:
            pass
        if changed:
            self.redraw()
        if not (self.stopping and not self.thread.is_alive()):
            self.root.after(30, self._pump)

    def _handle(self, kind: str, data: dict) -> bool:
        if kind == "edges":
            before = self._union()
            held = self.pressed.setdefault(data["pod"], set())
            for button, down in data["edges"]:
                (held.add if down else held.discard)(button)
            for b in sorted(self._union() - before):
                action = ", ".join(obc.BUTTON_NAMES.get(i, hex(i)) for i in self.mapping.get(b, ())) or "not mapped"
                self.feed.insert(0, (time.strftime("%H:%M:%S"), SYMBOL.get(b, b), action))
            del self.feed[6:]
            return True
        if kind == "sent":
            for i, st in data["changes"]:
                if st:
                    self.ups += i == 0x01
                    self.downs += i == 0x02
            return True
        if kind == "state":
            self.state = data
            for pod, info in data["pods"].items():
                if info["state"] != "connected":
                    self.pressed[pod] = set()
            return True
        if kind == "error":
            self.error = data["text"]
            return True
        if kind == "ended" and self.stopping:
            self.root.destroy()
        return False

    def _union(self) -> set[str]:
        return set().union(*self.pressed.values())

    def _tick(self) -> None:
        self.blink = not self.blink
        if any(p["state"] != "connected" for p in self.state["pods"].values()):
            self.redraw()
        self.root.after(500, self._tick)

    def _click(self, ev) -> None:
        for name, (x0, y0, x1, y1) in self.buttons.items():
            if x0 <= ev.x <= x1 and y0 <= ev.y <= y1:
                if name == "log":
                    self.open_log()
                elif name == "folder":
                    subprocess.run(["open", str(LOG_DIR)], check=False)
                elif name == "mapping":
                    subprocess.run(["open", "-t", str(MAPPING)], check=False)

    def open_log(self) -> None:
        if not self.log_path.exists():
            self.log_path.touch()
        subprocess.run(["open", "-a", "Console", str(self.log_path)], check=False)

    def quit(self) -> None:
        if self.stopping:
            return
        self.stopping = True
        if self.loop and self.stop_event:
            self.loop.call_soon_threadsafe(self.stop_event.set)
        if not self.thread.is_alive():
            self.root.destroy()
        else:
            self.root.after(4000, self.root.destroy)  # don't hang on a stuck BLE disconnect

    # ------------------------------------------------------------------ drawing
    def _chip(self, x: float, y: float, dot: str, text: str) -> float:
        tid = self.c.create_text(x + 30, y, text=text, anchor="w", fill=WHITE, font=(FONT, 13), tags="ui")
        x1 = self.c.bbox(tid)[2] + 16
        self.c.create_polygon(_rounded(x1 - x, 34, 17, 0, (x + x1) / 2, y), fill=INK, outline="", tags="ui")
        self.c.create_oval(x + 12, y - 5, x + 22, y + 5, fill=dot, outline="", tags="ui")
        self.c.tag_raise(tid)
        return x1

    def _button(self, key: str, x: float, y: float, text: str) -> float:
        tid = self.c.create_text(x + 18, y, text=text, anchor="w", fill=INK, font=(FONT, 13, "bold"), tags="ui")
        x1 = self.c.bbox(tid)[2] + 18
        self.c.create_polygon(_rounded(x1 - x, 36, 18, 0, (x + x1) / 2, y), fill=WHITE, outline="", tags="ui")
        self.c.tag_raise(tid)
        self.buttons[key] = (x, y - 18, x1, y + 18)
        return x1

    def redraw(self) -> None:
        c = self.c
        c.delete("ui")
        pods, apps = self.state["pods"], self.state["apps"]
        union = self._union()

        # header
        c.create_text(32, 40, text="Click Bridge", anchor="w", fill=INK, font=(FONT, 26, "bold"), tags="ui")
        up = sum(p["state"] == "connected" for p in pods.values())
        if self.error:
            headline = self.error
        elif self.stopping:
            headline = "stopping…"
        elif up and apps:
            headline = f"Shifting into {app_label(apps[0])} {apps[0]['version'] or ''}".strip()
        elif up:
            headline = "Pods ready · open MyWhoosh and pair OpenBikeControl"
        else:
            headline = "Looking for the Clicks · press a button to wake them"
        c.create_text(32, 72, text=headline, anchor="w", fill=INK, font=(FONT, 14), tags="ui")
        c.create_text(W - 32, 40, text=f"▲ {self.ups}   ▼ {self.downs}", anchor="e", fill=INK,
                      font=(FONT, 20, "bold"), tags="ui")
        c.create_text(W - 32, 66, text="shifts this session", anchor="e", fill=INK, font=(FONT, 11), tags="ui")

        # status chips
        def pod_dot(info):
            return CYAN if info["state"] == "connected" else (AMBER if self.blink else OFF)
        x = 32
        for side in ("left", "right"):
            info = pods.get(side, {"state": "off", "battery": None})
            txt = f"{side.title()} pod" + (f"  {info['battery']}%" if info.get("battery") is not None else "")
            x = self._chip(x, 112, pod_dot(info) if side in pods else OFF, txt) + 10
        app_txt = f"{app_label(apps[0])} connected" if apps else "No app connected"
        self._chip(x, 112, CYAN if apps else OFF, app_txt)

        # pods
        for side, view in self.pods.items():
            info = pods.get(side, {"state": "off", "battery": None, "locks": 0})
            view.draw(union, info["state"], self.blink, info.get("battery"), info.get("locks", 0))

        # recent presses
        c.create_text(32, 552, text="Recent", anchor="w", fill=INK, font=(FONT, 12, "bold"), tags="ui")
        x = 96
        for stamp, sym, action in self.feed[:4]:
            tid = c.create_text(x, 552, text=f"{sym} {action}", anchor="w", fill=INK, font=(FONT, 12), tags="ui")
            x = c.bbox(tid)[2] + 18
        if not self.feed:
            c.create_text(x, 552, text="no presses yet", anchor="w", fill=INK, font=(FONT, 12), tags="ui")

        # footer buttons
        x = self._button("log", 32, 592, "Open log") + 10
        x = self._button("folder", x, 592, "Logs folder") + 10
        self._button("mapping", x, 592, "Edit mapping")
        c.create_text(W - 32, 592, text=self.log_path.name, anchor="e", fill=INK, font=(FONT, 11), tags="ui")
        c.tag_raise("ui")


def main(argv: list[str] | None = None) -> int:
    fake = "--fake" in (argv if argv is not None else sys.argv[1:])
    root = tk.Tk()
    App(root, fake=fake)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
