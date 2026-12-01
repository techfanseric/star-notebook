"""Sign local launcher tickets and separate, longer-lived browser sessions."""

import hashlib
import hmac
import re
import time

from . import local


def local_key():
    try:
        key = (local.DATA / "guide.key").read_text(encoding="ascii").strip()
    except (FileNotFoundError, UnicodeDecodeError):
        return ""
    return key if re.fullmatch(r"[A-Za-z0-9_-]{40,128}", key) else ""


def sign(key, purpose, expires):
    signature = hmac.new(
        key.encode(), f"guide-{purpose}:{expires}".encode(), hashlib.sha256
    )
    return f"{expires}.{signature.hexdigest()}"


def valid(token, key, purpose):
    if (
        not key
        or not isinstance(token, str)
        or not re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", token)
    ):
        return False
    expires = int(token.split(".", 1)[0])
    return expires > time.time() and hmac.compare_digest(
        token, sign(key, purpose, expires)
    )
