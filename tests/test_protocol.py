from clickbridge import protocol as p


def keypad(bitmap: int) -> bytes:
    """Encode a 0x23 frame: type byte, field-1 varint tag (0x08), varint bitmap."""
    out = bytearray([p.MSG_KEYPAD, 0x08])
    v = bitmap
    while True:
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def released_except(*bits: int) -> int:
    m = p.ALL_RELEASED
    for b in bits:
        m &= ~b
    return m & 0xFFFFFFFF


def test_varint_roundtrip():
    for v in (0, 1, 127, 128, 300, 0xFFFFFFFF):
        frame = keypad(v)
        assert p.read_varint(frame, 2)[0] == v


def test_decode_all_released():
    assert p.decode_keypad(keypad(0xFFFFFFFF)) == 0xFFFFFFFF
    assert p.pressed_names(0xFFFFFFFF) == []


def test_decode_each_button():
    for bit, name in p.BUTTONS.items():
        bitmap = p.decode_keypad(keypad(released_except(bit)))
        assert p.pressed_names(bitmap) == [name]


def test_decode_skips_other_fields():
    # field 2 varint (tag 0x10) before field 1
    frame = bytes([0x23, 0x10, 0x05]) + keypad(released_except(0x1000))[1:]
    assert p.pressed_names(p.decode_keypad(frame)) == ["shift_right"]


def test_decode_rejects_non_keypad_and_truncated():
    assert p.decode_keypad(bytes([0x15, 0x08, 0x00])) is None
    assert p.decode_keypad(bytes([0x23])) is None
    assert p.decode_keypad(bytes([0x23, 0x08, 0xFF])) is None  # truncated varint


def test_edges_press_repeat_release():
    t = p.EdgeTracker()
    down = released_except(0x1000)
    assert t.update(down) == [p.Edge("shift_right", True)]
    assert t.update(down) == []  # repeated frame: no edge
    assert t.update(down) == []
    assert t.update(p.ALL_RELEASED) == [p.Edge("shift_right", False)]
    assert t.update(p.ALL_RELEASED) == []


def test_edges_release_before_press_in_same_frame():
    t = p.EdgeTracker()
    t.update(released_except(0x10))       # A down
    edges = t.update(released_except(0x20))  # A up, B down, one frame
    assert edges == [p.Edge("A", False), p.Edge("B", True)]


def test_edges_reset_releases_held():
    t = p.EdgeTracker()
    t.update(released_except(0x100, 0x2))
    assert sorted(t.reset(), key=lambda e: e.button) == [
        p.Edge("shift_left", False), p.Edge("up", False)]
    assert t.reset() == []


def test_unknown_bit_named():
    t = p.EdgeTracker()
    assert t.update(released_except(0x2000)) == [p.Edge("bit_0x2000", True)]


def test_classify():
    assert p.classify(keypad(0xFFFFFFFF)) is p.FrameKind.KEYPAD
    assert p.classify(bytes([0x15])) is p.FrameKind.IDLE
    assert p.classify(bytes([0x19, 0x01])) is p.FrameKind.IDLE
    assert p.classify(bytes([0xFF, 0x03, 0x00, 0x0A])) is p.FrameKind.LOCK_CHALLENGE
    assert p.classify(bytes([0xFF, 0x05, 0x00])) is p.FrameKind.DEVICE
    assert p.classify(b"RideOn\x02\x03") is p.FrameKind.RIDE_ON_ECHO
    assert p.classify(bytes([0x2A]) + b"Batt. Volt. 2945 mV") is p.FrameKind.LOG
    assert p.classify(b"") is p.FrameKind.UNKNOWN


def test_pod_kind():
    assert p.pod_kind({0x094A: bytes([0x0B, 0x01])}) is p.PodKind.LEFT
    assert p.pod_kind({0x094A: bytes([0x0A])}) is p.PodKind.RIGHT
    assert p.pod_kind({0x094A: bytes([0x09])}) is p.PodKind.CLICK_V1
    assert p.pod_kind({0x094A: bytes([0x42])}) is None
    assert p.pod_kind({0x004C: bytes([0x0B])}) is None


def test_handshake_bytes():
    assert p.HANDSHAKE == bytes.fromhex("52 69 64 65 4f 6e 02 03")
