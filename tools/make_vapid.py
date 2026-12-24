"""Make a VAPID key pair for owner phone push alerts.

Run on the server with the project venv:
  .venv/bin/python tools/make_vapid.py /var/www/thecg.net/vapid_private.pem
It writes the private key PEM to the given path and prints the public key
(base64url) for CARDER_VAPID_PUBLIC_KEY in site.env.
"""

import base64
import os
import stat
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: make_vapid.py <private-key-path>")
        return 2
    path = sys.argv[1]
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    with open(path, "wb") as fh:
        fh.write(pem)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    public = key.public_key().public_bytes(serialization.Encoding.X962,
                                           serialization.PublicFormat.UncompressedPoint)
    print(base64.urlsafe_b64encode(public).rstrip(b"=").decode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
