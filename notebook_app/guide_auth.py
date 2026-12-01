"""Sign local launcher tickets and separate, longer-lived browser sessions."""

import hashlib
import hmac
import re
import secrets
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


def sign_ticket(key, purpose, expires, nonce=None):
    """Create a short-lived, non-reusable launcher ticket.

    The nonce is part of the signed payload and is carried in the token so the
    guide can reject a copied ticket after its first use.  The existing
    two-part ``sign`` format remains available for the long-lived guide
    session used by the auxiliary page.
    """
    nonce = nonce or secrets.token_urlsafe(24)
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", nonce):
        raise ValueError("invalid ticket nonce")
    signature = hmac.new(
        key.encode(), f"guide-{purpose}:{expires}:{nonce}".encode(), hashlib.sha256
    ).hexdigest()
    return f"{expires}.{nonce}.{signature}"


def valid_ticket(token, key, purpose, now=None):
    if (
        not key
        or not isinstance(token, str)
        or not re.fullmatch(
            r"[0-9]{1,12}\.[A-Za-z0-9_-]{16,64}\.[0-9a-f]{64}", token
        )
    ):
        return False
    expires, nonce, _ = token.split(".", 2)
    expires = int(expires)
    if expires <= (time.time() if now is None else now):
        return False
    return hmac.compare_digest(token, sign_ticket(key, purpose, expires, nonce))
