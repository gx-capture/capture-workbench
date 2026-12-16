"""Decode native byte payloads preserved in UnicodeDecodeError chains."""

from __future__ import annotations

import locale

MAX_NATIVE_ERROR_TEXT_LENGTH = 2000


def _find_unicode_decode_error(error: BaseException) -> UnicodeDecodeError | None:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, UnicodeDecodeError) and isinstance(current.object, bytes):
            return current
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return None


def _decode_native_bytes(raw: bytes) -> str:
    encoding = locale.getencoding() or "utf-8"
    try:
        return raw.decode(encoding, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def native_error_text(error: BaseException) -> str:
    """Return a bounded, human-readable description of ``error``.

    When ``error`` or an exception in its ``__cause__`` / ``__context__`` chain is a
    ``UnicodeDecodeError`` carrying raw ``bytes``, those bytes are decoded with the
    system ANSI code page (falling back to UTF-8) using ``errors="replace"`` so native
    error messages are preserved instead of the UTF-8 decode failure.
    """

    decode_error = _find_unicode_decode_error(error)
    if decode_error is not None:
        detail = _decode_native_bytes(decode_error.object).strip()
        text = f"{type(error).__name__}: {detail}".strip()
    else:
        text = f"{type(error).__name__}: {error}".strip()
    return text[:MAX_NATIVE_ERROR_TEXT_LENGTH]
