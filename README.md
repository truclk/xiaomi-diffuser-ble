# xiaomi-diffuser-ble

Reverse-engineered **MIoT BLE Spec-v2** client and Home Assistant bridge for the
Xiaomi Mijia smart diffuser **`xiaomi.diffuser.xw002`**.

[中文说明](docs/protocol-xw002-zh.md) · [逆向方法](docs/reverse-engineering-xw002.md)

## What this is

The diffuser is sold as a BLE Mesh capable device, but it also exposes the
standard Xiaomi MIoT BLE point-to-point GATT service. That means it can be
controlled directly over Bluetooth LE without a Mesh gateway.

This project documents and implements:

* GATT service/characteristic discovery for the `0xFE95` MIoT BLE service
* The security-chip login handshake (`0x50` -> ECDH + HKDF + AES-CCM -> `0x51`)
* The AES-CCM session data channel
* MIoT Spec-v2 property get/set and `PropertyChanged` notifications
* A BLE -> MQTT -> Home Assistant bridge with MQTT Discovery

## Status

Verified on real hardware:

| Step | Result |
| --- | --- |
| MCU / MTU exchange | ok |
| `0x50` login + ECDH + `gatt_ltmk` | `0x51` login ok |
| `F0` protocol exchange | device replies with version 2 |
| `GetProperty` | reads back known values |
| `SetProperty` | `SetPropertyResp code=0`, matching `PropertyChanged` |
| Ambient light on/off + brightness | verified round trip |
| Home Assistant via MQTT Discovery | verified |

Also verified on the contributor's own unit (reads, plus writes returning `code=0`):

| Step | Result |
| --- | --- |
| Login with `gatt_ltmk` | ok |
| Ambient light on/off + brightness (`demo_light.py`, `demo_light_on.py`) | ok |
| Diffuser on/off, siid 2 piid 2 (`demo_onoff.py`) | ok, observed on the device |

Not verified: spray time/interval (2.3/2.4), siid 4 settings, quick spray.
Fragrance on/off in the bridge is opt-in: set `ENABLE_FRAGRANCE=1`.

Not included / not finished:

* A native Android app port (the protocol layer is reusable, the BLE plumbing is not)
* A full independent implementation of every MIoT Spec-v2 opcode

## Architecture

```mermaid
flowchart LR
  A[Home Assistant] -->|MQTT Discovery + commands| B[bridge.py]
  B -->|Bleak / Bluetooth GATT| C[MIoT BLE service 0xFE95]
  C -->|0x50 login, AES-CCM data channel| D[Xiaomi diffuser XW002]
  D -->|PropertyChanged| C
```

## Quick start

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install bleak cryptography "paho-mqtt<2"   # bridge.py is written for paho-mqtt 1.x
```

Get the 32-byte `gatt_ltmk` from your own Xiaomi cloud session
(`POST /v2/blemesh/query_dev`); [tools/get_ltmk.py](tools/README.md) can do it (community-contributed). Store it **outside** the repository:

```bash
mkdir -p ~/.config/xiaomi-diffuser
echo <GATT_LTMK_HEX> > ~/.config/xiaomi-diffuser/ltmk.txt
chmod 600 ~/.config/xiaomi-diffuser/ltmk.txt
```

Ambient-light demo (never touches fragrance properties):

```bash
export MIOT_ADDR="<BLE_ADDRESS_OR_UUID>"
export MIOT_LTMK_FILE="$HOME/.config/xiaomi-diffuser/ltmk.txt"
python3 python/demo_light.py
```

Home Assistant bridge:

```bash
export MIOT_ADDR="<BLE_ADDRESS_OR_UUID>"
export MIOT_LTMK_FILE="$HOME/.config/xiaomi-diffuser/ltmk.txt"
export MQTT_HOST="<MQTT_HOST>"
export MQTT_USER="<MQTT_USER>"
export MQTT_PASS="<MQTT_PASSWORD>"
python3 python/bridge.py
```

All credentials are read from the environment. Nothing is hard-coded.

## Repository layout

```text
python/
  channel.py            MNG handshake + CTR package transport
  miot_ble_specv2.py    login, AES-CCM channel, MIoT Spec-v2 codec
  bridge.py             BLE -> MQTT -> Home Assistant bridge
  demo_light.py         ambient light only demo
  status.py             bridge / MQTT status helper
docs/
  protocol-xw002-zh.md          protocol reference (Chinese)
  reverse-engineering-xw002.md  how the protocol was recovered
spec/
  spec-xiaomi-xw002.json        official MIoT spec snapshot
```

## Key findings

* Login request is `0x50 00 00 00`, not the older `0x20` command.
* The login key is `gatt_ltmk` from `/v2/blemesh/query_dev`, **not**
  `askbluetoothkey` and not the cloud device-list `token`.
* Session key:
  `okm = HKDF-SHA256(ECDH_shared || gatt_ltmk, "miot-mesh-login-salt", "miot-mesh-login-info", 64)`
* Data channel is AES-CCM with tag length 4, separate keys and IVs per direction.
* After login you must send the `F0` protocol exchange immediately, and you must
  ACK every received data frame with `00 00 03 00`.
* `BOOL` is type `0` when writing, even though the device reports the same
  property as `UINT8` type `1`.

See [docs/protocol-xw002-zh.md](docs/protocol-xw002-zh.md) for the full frame
and message reference, and
[docs/reverse-engineering-xw002.md](docs/reverse-engineering-xw002.md) for the
methodology (HCI snoop capture, APK decompilation, cloud API discovery).

## Security and privacy

No device identifiers, keys, tokens, account sessions, MQTT credentials or LAN
addresses are included in this repository. See [SECURITY.md](SECURITY.md).

This is interoperability research for devices you own. Do not use it against
devices or accounts you do not control.

## License

MIT. See [LICENSE](LICENSE).
