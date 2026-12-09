#!/usr/bin/env python3
"""Test: ambient light ON for 5 seconds, then OFF (siid 3 only).

"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from miot_ble_specv2 import Client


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

    await one("light ON (3,1) bool=1", client.set_pkt(0x7401, [(3, 1, 0x0001, b"\x01")]), 1)
    print("-- light on for 5 s --")
    await asyncio.sleep(5)
    await one("read (3,1)", client.get_pkt(0x7402, [(3, 1)]), 2)
    await one("light OFF (3,1) bool=0", client.set_pkt(0x7403, [(3, 1, 0x0001, b"\x00")]), 3)
    await client.close()


if __name__ == "__main__":
    asyncio.run(main())
