"""Fetch the BLE login key (gatt_ltmk) for ONE of your own Xiaomi diffusers.

Uses the login code of Piotr Machowski's Xiaomi-cloud-tokens-extractor (MIT,
https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor). Download its
token_extractor.py into this folder first (see tools/README.md). This script adds one request:
    POST /v2/blemesh/query_dev   (endpoint taken from the xiaomi-diffuser-ble notes; not verified by the author of this script)

Your password is typed here, on your computer, and goes only to Xiaomi.
The key is saved to a private file and NEVER printed.
"""
import json, os, stat, sys

_argv = sys.argv
sys.argv = [_argv[0]]            # token_extractor parses sys.argv at import time
try:
    import token_extractor as te  # noqa: E402
except ModuleNotFoundError:
    sys.exit("Put token_extractor.py from PiotrMachowski/Xiaomi-cloud-tokens-extractor next to this script.")
sys.argv = _argv

OUT = os.path.expanduser("~/.config/xiaomi-diffuser/ltmk.txt")


def query_ltmk(conn, server, did):
    url = conn.get_api_url(server) + "/v2/blemesh/query_dev"
    last = None
    for params in ({"data": json.dumps({"did": did})}, {"did": did}):
        r = conn.execute_api_call_encrypted(url, dict(params))
        last = r
        key = ((r or {}).get("result") or {}).get("gatt_ltmk")
        if key:
            return key, r
    return None, last


def list_devices(conn, server):
    homes = []
    h = conn.get_homes(server)
    if h:
        homes += [{"home_id": x["id"], "home_owner": conn.userId} for x in h["result"]["homelist"]]
    c = conn.get_dev_cnt(server)
    if c:
        homes += [{"home_id": x["home_id"], "home_owner": x["home_owner"]}
                  for x in c["result"]["share"]["share_family"]]
    out = []
    for home in homes:
        d = conn.get_devices(server, home["home_id"], home["home_owner"])
        for dev in ((d or {}).get("result") or {}).get("device_info") or []:
            out.append(dev)
    return out


def save(key):
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    fd = os.open(OUT, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w") as f:
        f.write(key.strip())


def main():
    method = ""
    while method not in ("P", "Q"):
        method = input("Log in with password (p) or QR code (q)? ").strip().upper()
    conn = te.PasswordXiaomiCloudConnector() if method == "P" else te.QrCodeXiaomiCloudConnector()
    if not conn.login():
        sys.exit("Login failed.")
    print("Logged in.")
    servers = ", ".join(te.SERVERS)
    server = input(f"Region of your Mi Home account ({servers}): ").strip()
    if server not in te.SERVERS:
        sys.exit("Unknown region.")
    devices = list_devices(conn, server)
    if not devices:
        sys.exit("No devices found on that region.")
    print()
    for i, d in enumerate(devices, 1):
        print(f"{i:3}. {d.get('name')}  model={d.get('model')}  mac={d.get('mac')}")
    pick = devices[int(input("\nNumber of your diffuser: ")) - 1]
    key, resp = query_ltmk(conn, server, pick["did"])
    if not key:
        code = (resp or {}).get("code")
        msg = (resp or {}).get("message") or (resp or {}).get("desc")
        sys.exit(f"No gatt_ltmk returned (code={code}, message={msg}). Wrong device or region?")
    if len(key) != 64:
        print(f"Warning: key has {len(key)} hex characters, expected 64.")
    save(key)
    print(f"\nSaved key ({len(key)} hex chars) to {OUT}")
    print(f"Diffuser Bluetooth MAC (Mi Home): {pick.get('mac')}")


if __name__ == "__main__":
    main()
