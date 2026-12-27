"""TF1 meter frame validation."""
import asyncio

from rcp import INPUT_METER, RcpClient, parse_meter


def test_meter():
    header = f"NOTIFY mtr {INPUT_METER} level "
    body = "23 3e 43 2e 49 20 49 1f 3a 1f 3d 1d 26 20 1c 3b 00 00 7f 00 00 7f 56 00 7f 00 00 00 00 7f 00 00"
    assert parse_meter(header + body) == (INPUT_METER, bytes.fromhex(body))
    for bad in (body[:-3], body + " 00", "gg" + body[2:], body[1:]):
        assert parse_meter(header + bad) is None
    assert parse_meter(header.replace("PreHPF", "PostOn") + body) is None


def test_output_widths():
    assert parse_meter("NOTIFY mtr MIXER:Current/St/PostOn level 46 46")[1] == bytes([70, 70])
    assert parse_meter("NOTIFY mtr MIXER:Current/St/PostOn level 46") is None
    assert parse_meter("NOTIFY mtr MIXER:Current/Mix/PostOn level 46 46") is None


def test_shared_stream():
    async def check():
        client = RcpClient("localhost", 49280)
        client._connected = True
        commands = []

        class Sink:
            def write(self, data):
                commands.append(data.decode().strip())

            def is_closing(self):
                return False

        client._writer = Sink()
        client._reader = asyncio.StreamReader()
        bank = "MIXER:Current/St/PostOn"
        left, right, ordinary = [], [], []
        client.add_listener(lambda: ordinary.append(True))
        first = client.subscribe_meter(bank, left.append)
        second = client.subscribe_meter(bank, right.append)
        client._reader.feed_data(b"NOTIFY mtr MIXER:Current/St/PostOn level 46 46\n")
        client._reader.feed_eof()
        await client._read_loop()
        assert not ordinary and not client.state
        assert left == right == [bytes([70, 70])]
        first()
        first()
        assert commands == [f"mtrstart {bank} 100"]
        second()
        assert commands == [f"mtrstart {bank} 100", f"mtrstop {bank}"]

    asyncio.run(check())
