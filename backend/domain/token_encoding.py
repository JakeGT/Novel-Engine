"""Shared base62 encoding and CRC32 checksum helpers for prefixed opaque tokens."""

from __future__ import annotations

import zlib

BASE62_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def encode_base62(number: int, width: int) -> str:
    """Encode a non-negative integer as a zero-padded fixed-width base62 string."""
    digits: list[str] = []
    while number:
        number, digit = divmod(number, 62)
        digits.append(BASE62_ALPHABET[digit])
    return "".join(reversed(digits)).rjust(width, "0")


def crc32_checksum(payload: str, width: int) -> str:
    """Compute a fixed-width base62 CRC32 checksum over an ASCII token body."""
    return encode_base62(zlib.crc32(payload.encode("ascii")), width)


__all__ = ["BASE62_ALPHABET", "crc32_checksum", "encode_base62"]
