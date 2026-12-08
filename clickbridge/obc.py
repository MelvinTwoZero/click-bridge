"""OpenBikeControl message framing (pure, unit-testable).

Spec: https://github.com/OpenBikeControl/openbikecontrol-protocol (PROTOCOL.md, MDNS.md)

  device -> app : 0x01 button state  [01, id, state, id, state, ...]
                  0x02 device status [02, battery|FF, connected]
  app -> device : 0x03 haptic        [03, pattern, duration, intensity]
                  0x04 app info      [04, ver, idlen, id.., verlen, ver.., n, ids..]
"""

from __future__ import annotations

from dataclasses import dataclass

SERVICE_TYPE = "_openbikecontrol._tcp.local."
OBC_SERVICE_UUID = "d273f680-d548-419d-b9d1-fa0472345229"
DEFAULT_PORT = 21587

# Not in the spec: MyWhoosh 5.7.0 sends a lone 0x00 every 4 s (observed 2026-12-08).
MSG_HEARTBEAT = 0x00
HEARTBEAT = "heartbeat"
MSG_BUTTONS = 0x01
MSG_STATUS = 0x02
MSG_HAPTIC = 0x03
MSG_APP_INFO = 0x04

PRESSED = 0x01
RELEASED = 0x00
BATTERY_UNKNOWN = 0xFF

BUTTON_NAMES: dict[int, str] = {
    0x01: "shift_up", 0x02: "shift_down", 0x03: "gear_set", 0x04: "chainring_set", 0x05: "cassette_set",
    0x10: "nav_up", 0x11: "nav_down", 0x12: "nav_left", 0x13: "nav_right",
    0x14: "select", 0x15: "back", 0x16: "menu", 0x17: "home",
    0x18: "steer_left", 0x19: "steer_right", 0x1A: "brake", 0x1B: "steering_angle",
    0x20: "emote", 0x21: "push_to_talk", 0x24: "screenshot",
    0x30: "difficulty_up", 0x31: "difficulty_down", 0x32: "skip_interval", 0x33: "pause",
    0x34: "resume", 0x35: "lap", 0x36: "prev_interval", 0x37: "u_turn", 0x38: "change_mode",
    0x39: "take_break", 0x3A: "join_rider", 0x3B: "change_route", 0x3C: "cruise_control",
    0x40: "camera_view", 0x44: "hud_toggle", 0x45: "map_toggle", 0x46: "spectate",
    0x50: "powerup_1", 0x51: "powerup_2", 0x52: "powerup_3",
}


def button_label(button_id: int) -> str:
    return f"{BUTTON_NAMES.get(button_id, 'unknown')}({button_id:#04x})"


def encode_buttons(pairs: list[tuple[int, int]]) -> bytes:
    """[(button_id, state), ...] -> 0x01 message."""
    if not pairs:
        raise ValueError("no buttons")
    out = bytearray((MSG_BUTTONS,))
    for button_id, state in pairs:
        if not (0 <= button_id <= 0xFF and 0 <= state <= 0xFF):
            raise ValueError(f"out of range: {button_id}, {state}")
        out += bytes((button_id, state))
    return bytes(out)


def encode_status(battery: int | None, connected: bool) -> bytes:
    level = BATTERY_UNKNOWN if battery is None else max(0, min(100, battery))
    return bytes((MSG_STATUS, level, 1 if connected else 0))


@dataclass(frozen=True)
class AppInfo:
    version: int
    app_id: str
    app_version: str
    buttons: tuple[int, ...]   # empty = app supports all buttons

    def describe(self) -> str:
        ids = ", ".join(button_label(b) for b in self.buttons) if self.buttons else "all (none listed)"
        return f"app={self.app_id!r} version={self.app_version!r} format=v{self.version} supported: {ids}"


@dataclass(frozen=True)
class Haptic:
    pattern: int
    duration: int
    intensity: int


def encode_app_info(app_id: str, app_version: str, buttons: list[int]) -> bytes:
    """App-side message; used in tests and the loopback client."""
    a, v = app_id.encode(), app_version.encode()
    return bytes((MSG_APP_INFO, 1, len(a))) + a + bytes((len(v),)) + v + bytes((len(buttons),)) + bytes(buttons)


class AppStreamParser:
    """Incremental parser for the app -> device TCP byte stream.

    TCP has no message boundaries, so bytes are buffered until a whole message
    is present. An unknown type byte cannot be framed; it is reported and the
    buffer is dropped (the caller logs the raw bytes).
    """

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[AppInfo | Haptic | bytes | str]:
        self.buf += data
        out: list[AppInfo | Haptic | bytes | str] = []
        while self.buf:
            kind = self.buf[0]
            if kind == MSG_HEARTBEAT:
                out.append(HEARTBEAT)
                del self.buf[:1]
            elif kind == MSG_HAPTIC:
                if len(self.buf) < 4:
                    break
                out.append(Haptic(self.buf[1], self.buf[2], self.buf[3]))
                del self.buf[:4]
            elif kind == MSG_APP_INFO:
                n = self._app_info_len()
                if n is None:
                    break
                out.append(self._parse_app_info(bytes(self.buf[:n])))
                del self.buf[:n]
            else:
                out.append(bytes(self.buf))  # unframeable: hand back raw
                self.buf.clear()
        return out

    def _app_info_len(self) -> int | None:
        b = self.buf
        i = 3
        if len(b) < i:
            return None
        i += b[2]                    # app id
        if len(b) < i + 1:
            return None
        i += 1 + b[i]                # version string
        if len(b) < i + 1:
            return None
        i += 1 + b[i]                # button ids
        return i if len(b) >= i else None

    @staticmethod
    def _parse_app_info(msg: bytes) -> AppInfo:
        i = 3 + msg[2]
        app_id = msg[3:i].decode("utf-8", "replace")
        vlen = msg[i]
        app_version = msg[i + 1:i + 1 + vlen].decode("utf-8", "replace")
        i += 1 + vlen
        count = msg[i]
        return AppInfo(msg[1], app_id, app_version, tuple(msg[i + 1:i + 1 + count]))
