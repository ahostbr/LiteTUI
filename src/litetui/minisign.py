"""Checking a minisign signature (Basalt signs its release.json) with the standard library only.

Verification only, over public data, so plain Python arithmetic (RFC 8032's) is enough: there is
no secret here to leak through timing.
"""
from __future__ import annotations

import base64
import hashlib

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, -1, _P) % _P


def _add(a, b):
    x = (a[1] - a[0]) * (b[1] - b[0]) % _P
    y = (a[1] + a[0]) * (b[1] + b[0]) % _P
    z = 2 * a[3] * b[3] * _D % _P
    w = 2 * a[2] * b[2] % _P
    e, f, g, h = y - x, w - z, w + z, y + x
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s, point):
    total = (0, 1, 1, 0)
    while s:
        if s & 1:
            total = _add(total, point)
        point = _add(point, point)
        s >>= 1
    return total


def _x_of(y, sign):
    x2 = (y * y - 1) * pow(_D * y * y + 1, -1, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * pow(2, (_P - 1) // 4, _P) % _P
    if (x * x - x2) % _P:
        return None
    return _P - x if (x & 1) != sign else x


def _point(raw: bytes):
    y = int.from_bytes(raw, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _x_of(y, sign) if y < _P else None
    return None if x is None else (x, y, 1, x * y % _P)


_BY = 4 * pow(5, -1, _P) % _P
_B = (_x_of(_BY, 0), _BY, 1, _x_of(_BY, 0) * _BY % _P)


def _verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    a, r = _point(public), _point(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if a is None or r is None or s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % _L
    left, right = _mul(s, _B), _add(r, _mul(k, a))
    return not (left[0] * right[2] - right[0] * left[2]) % _P and not (left[1] * right[2] - right[1] * left[2]) % _P


def verify(data: bytes, signature_file: str, public_key: str) -> bool:
    """Is `signature_file` (a .minisig's text) a signature of `data` by `public_key` (base64)?"""
    try:
        key = base64.b64decode(public_key)
        lines = signature_file.splitlines()
        sig = base64.b64decode(lines[1])
        comment = lines[2].removeprefix("trusted comment: ")
        whole = base64.b64decode(lines[3])
    except (ValueError, IndexError):
        return False
    if len(key) != 42 or len(sig) != 74 or sig[2:10] != key[2:10] or sig[:2] not in (b"Ed", b"ED"):
        return False
    message = hashlib.blake2b(data).digest() if sig[:2] == b"ED" else data
    return _verify(key[10:], message, sig[10:]) and _verify(key[10:], sig[10:] + comment.encode("utf-8"), whole)
