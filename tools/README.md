# get_ltmk.py: fetch the BLE login key for your own diffuser

Community-contributed, lightly tested. Prints nothing secret; saves the key to `~/.config/xiaomi-diffuser/ltmk.txt` (mode 600).

1. Download `token_extractor.py` (and keep its MIT licence) from
   https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor into this folder.
2. `pip install requests pycryptodome Pillow colorama charset-normalizer`
3. `python get_ltmk.py`, log in (password or QR), choose your region, choose the diffuser.

The `POST /v2/blemesh/query_dev` request format comes from `docs/reverse-engineering-xw002.md`.
Xiaomi limits login attempts per day. Never share the key or commit it.
