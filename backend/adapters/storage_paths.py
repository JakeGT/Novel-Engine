"""Shared filesystem/object-key path component validation."""

from __future__ import annotations

import re

_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9._-]+$")


def safe_storage_component(value: str, *, label: str = "storage") -> str:
    """Reject empty, traversal, or non-alphanumeric path segments."""
    if not value or value in {".", ".."} or not _SAFE_COMPONENT.match(value):
        raise ValueError(f"unsafe {label} path component: {value!r}")
    return value


__all__ = ["safe_storage_component"]
