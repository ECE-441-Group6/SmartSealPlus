"""Build Gateway/keys.json from one or more seal firmware secrets.h files.

The key and nonce prefix in keys.json must match each seal's secrets.h
exactly; this copies them so they cannot be mistyped. Nothing secret is
printed.

    python tests/manual/make_keys_json.py path/to/SmartSeal_Encrypted/secrets.h [more secrets.h ...]

Writes Gateway/keys.json (replacing it). Then copy that file to the Pi's
Gateway folder and run:  chmod 600 Gateway/keys.json
"""

import json
from pathlib import Path
import re
import sys

OUTPUT = Path(__file__).resolve().parents[2] / "Gateway" / "keys.json"


def read_secrets(path):
    text = Path(path).read_text(encoding="utf-8")
    seal_id = int(re.search(r"SEAL_ID\s*=\s*(\d+)", text).group(1))

    def byte_array(name, length):
        body = re.search(name + r"\s*\[\s*\d+\s*\]\s*=\s*\{([^}]*)\}", text).group(1)
        values = [int(value, 16) for value in re.findall(r"0x([0-9A-Fa-f]{1,2})", body)]
        if len(values) != length:
            raise SystemExit(f"{path}: {name} should have {length} bytes, found {len(values)}.")
        return bytes(values)

    key = byte_array("AES_KEY", 16)
    prefix = byte_array("NONCE_PREFIX", 9)
    if len(set(key)) == 1:
        raise SystemExit(f"{path}: AES_KEY is all the same byte (the example placeholder?).")
    return seal_id, key.hex(), prefix.hex()


def main(paths):
    if not paths:
        raise SystemExit(__doc__)
    seals = {}
    for path in paths:
        seal_id, key, prefix = read_secrets(path)
        if str(seal_id) in seals:
            raise SystemExit(f"Seal ID {seal_id} appears in more than one secrets.h.")
        seals[str(seal_id)] = {"SMARTSEAL_AES_KEY": key, "SMARTSEAL_NONCE_PREFIX": prefix}
        print(f"Seal {seal_id}: read from {path}")
    OUTPUT.write_text(json.dumps({"seals": seals}, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUTPUT} for seal(s) {', '.join(sorted(seals, key=int))}.")


if __name__ == "__main__":
    main(sys.argv[1:])
