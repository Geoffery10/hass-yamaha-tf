"""Read-only TF input meter check: python tools/input_meters.py HOST."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "yamaha_tf"))
from rcp import INPUT_METER, RcpClient


async def main(host):
    frames = []
    client = RcpClient(host, 49280)
    client.subscribe_meter(INPUT_METER, frames.append)
    await client.async_start()
    try:
        await asyncio.sleep(6)
    finally:
        await client.async_stop()
    if not frames:
        raise SystemExit("No input meter data received")
    print(len(frames), "frames; raw PreHPF ranges (not dB)")
    for channel, samples in enumerate(zip(*frames), 1):
        print(f"CH{channel:02}: {min(samples)} to {max(samples)}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
