"""Zwift Click v2 wire protocol: pure functions, no BLE (unit-testable).

Facts come from community reverse engineering (see README references) and are
not yet verified on this hardware.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

ZWIFT_COMPANY_ID = 0x094A

SERVICE_UUID = "00000001-19ca-4651-86e5-fa29dcdd09d1"
SERVICE_UUID_16 = "0000fc82-0000-1000-8000-00805f9b34fb"
CHAR_ASYNC = "00000002-19ca-4651-86e5-fa29dcdd09d1"   # notify: buttons, 0xFF frames
CHAR_SYNC_RX = "00000003-19ca-4651-86e5-fa29dcdd09d1"  # write: commands
CHAR_SYNC_TX = "00000004-19ca-4651-86e5-fa29dcdd09d1"  # indicate: handshake reply

RIDE_ON = b"RideOn"
HANDSHAKE = RIDE_ON + bytes((0x02, 0x03))
FOLLOW_UPS = (bytes((0x00, 0x08, 0x00)), bytes((0x00, 0x08, 0x10)))
KEEPALIVE = RIDE_ON

MSG_KEYPAD = 0x23
MSG_IDLE = (0x15, 0x19)
MSG_LOG = 0x2A
MSG_DEVICE = 0xFF


class PodKind(Enum):
    LEFT = 0x0B
    RIGHT = 0x0A
    CLICK_V1 = 0x09

    @property
    def label(self) -> str:
        return {PodKind.LEFT: "left", PodKind.RIGHT: "right", PodKind.CLICK_V1: "click-v1"}[self]


def pod_kind(manufacturer_data: dict[int, bytes]) -> PodKind | None:
    """Pod type from the advertisement's Zwift manufacturer record, if any."""
    data = manufacturer_data.get(ZWIFT_COMPANY_ID)
    if not data:
        return None
    try:
        return PodKind(data[0])
    except ValueError:
        return None


# Bitmap bits, inverse logic: bit CLEARED means pressed.
BUTTONS: dict[int, str] = {
    0x0001: "left",
    0x0002: "up",
    0x0004: "right",
    0x0008: "down",
    0x0010: "A",
    0x0020: "B",
    0x0040: "Y",
    0x0080: "Z",
    0x0100: "shift_left",
    0x1000: "shift_right",
}
ALL_RELEASED = 0xFFFFFFFF


def read_varint(buf: bytes, i: int) -> tuple[int, int]:
    """Decode a protobuf varint at buf[i]; returns (value, next index)."""
    value = shift = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7
    raise ValueError("truncated varint")


def decode_keypad(frame: bytes) -> int | None:
    """Return the 32-bit button bitmap of a 0x23 frame, or None if not one.

    Layout: 0x23, then protobuf; field 1 (varint) is the bitmap.
    """
    if len(frame) < 2 or frame[0] != MSG_KEYPAD:
        return None
    i = 1
    try:
        while i < len(frame):
            tag, i = read_varint(frame, i)
            field, wire = tag >> 3, tag & 7
            if wire == 0:
                value, i = read_varint(frame, i)
                if field == 1:
                    return value & 0xFFFFFFFF
            elif wire == 2:
                length, i = read_varint(frame, i)
                i += length
            elif wire == 5:
                i += 4
            elif wire == 1:
                i += 8
            else:
                return None
    except ValueError:
        return None
    return None


def pressed_bits(bitmap: int) -> int:
    return (~bitmap) & 0xFFFFFFFF


def button_name(bit: int) -> str:
    return BUTTONS.get(bit, f"bit_{bit:#x}")


def pressed_names(bitmap: int) -> list[str]:
    down = pressed_bits(bitmap)
    return [button_name(1 << i) for i in range(32) if down & (1 << i)]


@dataclass(frozen=True)
class Edge:
    button: str
    pressed: bool


class EdgeTracker:
    """Turns repeated bitmap frames into press/release edges (one pod)."""

    def __init__(self) -> None:
        self.prev = ALL_RELEASED

    def reset(self) -> list[Edge]:
        """Forget state (e.g. on disconnect); returns releases for held buttons."""
        edges = self.update(ALL_RELEASED)
        return edges

    def update(self, bitmap: int) -> list[Edge]:
        bitmap &= 0xFFFFFFFF
        changed = bitmap ^ self.prev
        if not changed:
            return []
        now_down = pressed_bits(bitmap)
        releases, presses = [], []
        for i in range(32):
            bit = 1 << i
            if changed & bit:
                (presses if now_down & bit else releases).append(Edge(button_name(bit), now_down & bit != 0))
        self.prev = bitmap
        # Releases first so a freed button is seen before a new one arms.
        return releases + presses


class FrameKind(Enum):
    KEYPAD = "keypad"
    IDLE = "idle"
    LOG = "log"
    LOCK_CHALLENGE = "lock_challenge"   # FF 03 ...
    DEVICE = "device"                    # other FF xx frames
    RIDE_ON_ECHO = "ride_on_echo"
    UNKNOWN = "unknown"


def classify(frame: bytes) -> FrameKind:
    if not frame:
        return FrameKind.UNKNOWN
    if frame.startswith(RIDE_ON):
        return FrameKind.RIDE_ON_ECHO
    first = frame[0]
    if first == MSG_KEYPAD:
        return FrameKind.KEYPAD
    if first in MSG_IDLE:
        return FrameKind.IDLE
    if first == MSG_LOG:
        return FrameKind.LOG
    if first == MSG_DEVICE:
        if len(frame) > 1 and frame[1] == 0x03:
            return FrameKind.LOCK_CHALLENGE
        return FrameKind.DEVICE
    return FrameKind.UNKNOWN


def log_text(frame: bytes) -> str:
    """Best-effort printable text of a 0x2A firmware log frame."""
    return "".join(chr(b) if 32 <= b < 127 else "." for b in frame[1:]).strip(".")
