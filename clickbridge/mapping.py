"""Click button -> OBC button id mapping, and merging of the two pods.

mapping.toml:

    [buttons]
    shift_right = ["shift_up"]      # OBC names (see obc.BUTTON_NAMES) or numbers
    Z = ["menu"]                    # several ids per button are allowed
    A = []                          # empty list = button does nothing
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from . import obc
from . import protocol as p

CLICK_BUTTONS = tuple(p.BUTTONS.values())  # left, up, right, down, A, B, Y, Z, shift_left, shift_right

DEFAULT_MAPPING: dict[str, tuple[int, ...]] = {
    "shift_right": (0x01,),  # shift up
    "shift_left": (0x02,),   # shift down
    "up": (0x10,),
    "down": (0x11,),
    "left": (0x18,),         # steer left
    "right": (0x19,),        # steer right
    "A": (0x14,),            # select
    "B": (0x15,),            # back
    "Y": (0x40,),            # camera view
    "Z": (0x16,),            # menu (MyWhoosh 5.7.0 does not list emote 0x20)
}

_OBC_BY_NAME = {name: bid for bid, name in obc.BUTTON_NAMES.items()}


class MappingError(ValueError):
    pass


def _obc_id(value: object, where: str) -> int:
    if isinstance(value, bool):
        raise MappingError(f"{where}: {value!r} is not a button")
    if isinstance(value, int):
        if 0 <= value <= 0xFF:
            return value
        raise MappingError(f"{where}: {value} is outside 0..255")
    if isinstance(value, str):
        key = value.strip().lower()
        if key in _OBC_BY_NAME:
            return _OBC_BY_NAME[key]
        try:
            return _obc_id(int(key, 0), where)
        except ValueError:
            pass
    raise MappingError(f"{where}: unknown OBC button {value!r}; use one of {', '.join(sorted(_OBC_BY_NAME))} "
                       "or a number like 0x16")


def parse_mapping(data: dict) -> dict[str, tuple[int, ...]]:
    """Validate a parsed TOML document; unlisted Click buttons keep their default."""
    section = data.get("buttons", {})
    if not isinstance(section, dict):
        raise MappingError("[buttons] must be a table")
    mapping = dict(DEFAULT_MAPPING)
    for button, value in section.items():
        if button not in CLICK_BUTTONS:
            raise MappingError(f"unknown Click button {button!r}; use one of {', '.join(CLICK_BUTTONS)}")
        values = value if isinstance(value, list) else [value]
        mapping[button] = tuple(_obc_id(v, f"buttons.{button}") for v in values)
    return mapping


def load_mapping(path: Path) -> dict[str, tuple[int, ...]]:
    if not path.exists():
        return dict(DEFAULT_MAPPING)
    with path.open("rb") as fh:
        try:
            data = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise MappingError(f"{path}: {exc}") from exc
    return parse_mapping(data)


def describe(mapping: dict[str, tuple[int, ...]]) -> list[str]:
    return [f"{b:>11} -> {', '.join(obc.button_label(i) for i in ids) or '(nothing)'}"
            for b, ids in mapping.items()]


class PodMerger:
    """Combines both pods' button states into one set of OBC button states.

    The left pod repeats every right-pod press, so the same physical press
    arrives twice. An OBC button counts as pressed while ANY connected pod
    reports a Click button mapped to it, and is released only when none does.
    A pod that disconnects drops all of its state.
    """

    def __init__(self, mapping: dict[str, tuple[int, ...]]) -> None:
        self.mapping = mapping
        self.down: dict[str, set[str]] = {}   # pod -> Click buttons it reports pressed
        self.active: set[int] = set()          # OBC ids currently pressed

    def _recompute(self) -> list[tuple[int, int]]:
        now: set[int] = set()
        for buttons in self.down.values():
            for b in buttons:
                now.update(self.mapping.get(b, ()))
        released = sorted(self.active - now)
        pressed = sorted(now - self.active)
        self.active = now
        return [(i, obc.RELEASED) for i in released] + [(i, obc.PRESSED) for i in pressed]

    def apply(self, pod: str, edges: list[p.Edge]) -> list[tuple[int, int]]:
        state = self.down.setdefault(pod, set())
        for e in edges:
            (state.add if e.pressed else state.discard)(e.button)
        return self._recompute()

    def pod_lost(self, pod: str) -> list[tuple[int, int]]:
        self.down.pop(pod, None)
        return self._recompute()
