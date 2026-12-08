import asyncio

import pytest

from clickbridge import obc
from clickbridge.server import Log, ObcServer


def test_encode_buttons():
    assert obc.encode_buttons([(0x01, 1)]) == bytes([0x01, 0x01, 0x01])
    assert obc.encode_buttons([(0x02, 0)]) == bytes([0x01, 0x02, 0x00])
    assert obc.encode_buttons([(0x01, 1), (0x02, 0)]) == bytes([0x01, 0x01, 0x01, 0x02, 0x00])
    with pytest.raises(ValueError):
        obc.encode_buttons([])
    with pytest.raises(ValueError):
        obc.encode_buttons([(0x100, 1)])


def test_encode_status():
    assert obc.encode_status(85, True) == bytes([0x02, 0x55, 0x01])
    assert obc.encode_status(None, True) == bytes([0x02, 0xFF, 0x01])
    assert obc.encode_status(120, False) == bytes([0x02, 100, 0x00])


def test_parse_app_info_spec_example():
    # Example from MDNS.md
    msg = bytes([0x04, 0x01, 0x05]) + b"zwift" + bytes([0x06]) + b"1.52.0" + bytes([0x04, 0x01, 0x02, 0x10, 0x14])
    [info] = obc.AppStreamParser().feed(msg)
    assert info == obc.AppInfo(1, "zwift", "1.52.0", (0x01, 0x02, 0x10, 0x14))
    assert obc.encode_app_info("zwift", "1.52.0", [0x01, 0x02, 0x10, 0x14]) == msg


def test_parser_handles_split_and_concatenated_messages():
    app = obc.encode_app_info("mywhoosh", "5.7.0", [])
    haptic = bytes([0x03, 0x01, 0x0A, 0x80])
    stream = app + haptic + app
    p = obc.AppStreamParser()
    out = []
    for b in stream:  # one byte at a time
        out += p.feed(bytes([b]))
    assert out == [obc.AppInfo(1, "mywhoosh", "5.7.0", ()), obc.Haptic(1, 10, 0x80),
                   obc.AppInfo(1, "mywhoosh", "5.7.0", ())]
    assert p.buf == bytearray()


def test_parser_heartbeat_mixed_with_app_info():
    app = obc.encode_app_info("mywhoosh", "5.7.0", [0x01])
    out = obc.AppStreamParser().feed(b"\x00" + app + b"\x00\x00")
    assert out == [obc.HEARTBEAT, obc.AppInfo(1, "mywhoosh", "5.7.0", (0x01,)), obc.HEARTBEAT, obc.HEARTBEAT]


def test_parser_returns_unknown_bytes_raw():
    assert obc.AppStreamParser().feed(bytes([0x7E, 0x01])) == [bytes([0x7E, 0x01])]


def test_server_loopback():
    async def run():
        server = ObcServer(port=0, name="test", log=Log(), advertise=False)
        await server.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
            assert await reader.readexactly(3) == bytes([0x02, 0xFF, 0x01])  # status on connect
            writer.write(obc.encode_app_info("mywhoosh", "5.7", [0x01, 0x02]))
            await writer.drain()
            await asyncio.sleep(0.05)
            [session] = server.sessions
            assert session.app_info.buttons == (0x01, 0x02)
            await server.send_buttons([(0x01, obc.PRESSED)])
            await server.send_buttons([(0x01, obc.RELEASED)])
            assert await reader.readexactly(6) == bytes([0x01, 0x01, 0x01, 0x01, 0x01, 0x00])
            writer.close()
        finally:
            await server.stop()

    asyncio.run(run())
