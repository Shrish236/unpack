"""Makes a signed release of the laptop program.

    python packaging/release.py keygen KEYFILE                 once; keep KEYFILE offline
    python packaging/release.py sign KEYFILE WHEEL [--percent 10] > release.json
    python packaging/release.py stop RELEASE.json              nobody else gets this version

The public key goes into cli/updater.py. Only the holder of KEYFILE can make a laptop install anything.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli.updater import signed_text

RAW = (serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def keygen(path: Path) -> str:
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        fh.write(base64.b64encode(raw).decode() + "\n")
    return base64.b64encode(key.public_key().public_bytes(*RAW)).decode()


def sign(key_file: Path, wheel: Path, percent: int) -> dict[str, object]:
    m = re.fullmatch(r"unpack_cli-(\d+\.\d+\.\d+)-py3-none-any\.whl", wheel.name)
    if not m:
        raise SystemExit("that is not an Unpack wheel")
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(key_file.read_text()))
    sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
    return {"version": m[1], "url": f"/cli/{wheel.name}", "sha256": sha, "signature": base64.b64encode(key.sign(signed_text(m[1], sha))).decode(),
            "rollout_pct": percent, "stopped": False}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="do", required=True)
    sub.add_parser("keygen").add_argument("key", type=Path)
    s = sub.add_parser("sign")
    s.add_argument("key", type=Path)
    s.add_argument("wheel", type=Path)
    s.add_argument("--percent", type=int, default=100, choices=range(101), metavar="0-100")
    sub.add_parser("stop").add_argument("release", type=Path)
    a = p.parse_args()
    if a.do == "keygen":
        print("Put this into RELEASE_KEY in cli/updater.py:", keygen(a.key))
    elif a.do == "sign":
        print(json.dumps(sign(a.key, a.wheel, a.percent), indent=2))
    else:
        data = json.loads(a.release.read_text())
        a.release.write_text(json.dumps(data | {"stopped": True}, indent=2) + "\n")


if __name__ == "__main__":
    main()
