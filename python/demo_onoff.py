#!/usr/bin/env python3
"""Test: switch the diffuser (siid 2 piid 2) ON for a few seconds, then OFF.

Stand next to the diffuser and watch it. Same setup as demo_light.py.
Only siid 2 piid 2 is written; spray time, interval and siid 4 are not touched.
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from miot_ble_specv2 import Client

HOLD_SECONDS = 15


async def main() -> None:
    address = os.environ.get("MIOT_ADDR")
    key_file = os.environ.get(
        "MIOT_LTMK_FILE", os.path.expanduser("~/.config/xiaomi-diffuser/ltmk.txt")
    )
    if not address:
        sys.exit("Set MIOT_ADDR first")
    with open(key_file, encoding="utf-8") as handle:
        ltmk = bytes.fromhex(handle.read().strip())

    client = Client(address, ltmk)
    client.log = lambda *a, **k: None
    await client.connect()

    async def one(label: str, packet: bytes, cnt: int, wait: float = 1.8) -> None:
        start = len(client.raw)
        await client.send(packet, cnt)
        await asyncio.sleep(wait)
        print("== %s ==" % label)
        for raw in client.raw[start:]:
            try:
                print("   ", client.parse(client.dec_frame(raw)[1]))
            except Exception:  # noqa: BLE001 - test script
                pass

    await one("read (2,2)", client.get_pkt(0x7301, [(2, 2)]), 1)
    await one("diffuser ON (2,2) bool=1", client.set_pkt(0x7302, [(2, 2, 0x0001, b"\x01")]), 2)
    print("-- on for %d s: watch the diffuser --" % HOLD_SECONDS)
    await asyncio.sleep(HOLD_SECONDS)
    await one("read (2,2)", client.get_pkt(0x7303, [(2, 2)]), 3)
    await one("diffuser OFF (2,2) bool=0", client.set_pkt(0x7304, [(2, 2, 0x0001, b"\x00")]), 4)
    await one("read (2,2)", client.get_pkt(0x7305, [(2, 2)]), 5)
    await client.close()


if __name__ == "__main__":
    asyncio.run(main())
