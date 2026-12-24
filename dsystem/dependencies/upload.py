from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import unquote

from fastapi import HTTPException, UploadFile

from dsystem.public_storage import upload_public_bytes
from dsystem.storage import upload_bytes

_log = logging.getLogger(__name__)

IMAGE_TYPES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
    }
)

DOCUMENT_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
)

PROOF_TYPES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "application/pdf",
    }
)

PERMISSIVE_PREFIXES: tuple[str, ...] = (
    "image/",
    "application/pdf",
    "application/msword",
    "application/vnd.",
)

PERMISSIVE_EXACT: frozenset[str] = frozenset(
    {
        "text/plain",
        "text/csv",
        "application/zip",
    }
)

MAX_BYTES_TINY: int = 2 * 1024 * 1024
MAX_BYTES_SMALL: int = 10 * 1024 * 1024
MAX_BYTES_LARGE: int = 25 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class UploadResult:
    """`name` is the name to show (`shown_name`); `url` ends in the Latin-only name the object is stored under."""

    name: str
    url: str
    mime_type: str
    size_bytes: int


MAX_FILENAME: int = 255

_FILENAME_KEEP = re.compile(r"[^A-Za-z0-9._\-]+")


def safe_filename(name: str | None) -> str:
    raw = (name or "file").strip()
    cleaned = _FILENAME_KEEP.sub("_", raw).replace("..", "_").lstrip(".") or "file"
    return cleaned[:MAX_FILENAME]


def _unescaped(name: str) -> str:
    """React Native and Expo send a file's name percent-encoded, a browser as it is. A name holding letters past ASCII
    was not encoded, and one that does not decode to UTF-8 is left alone."""
    if not name.isascii():
        return name
    try:
        return unquote(name, errors="strict")
    except UnicodeDecodeError:
        return name


def shown_name(name: str | None) -> str:
    """The name as the person gave it, Cyrillic and all, for a `files` row: no folders, no control characters, plain
    spaces, its end kept when too long. The stored object's own name is `safe_filename`'s."""
    last = unicodedata.normalize("NFC", _unescaped(name or "")).replace("\\", "/").rsplit("/", 1)[-1]
    spaced = (" " if unicodedata.category(ch) == "Zs" else ch for ch in last)
    return "".join(ch for ch in spaced if ch.isprintable()).strip()[-MAX_FILENAME:] or "file"


def _check_mime(content_type: str, exact: frozenset[str], prefixes: tuple[str, ...]) -> None:
    if not exact and not prefixes:
        return
    if content_type in exact:
        return
    if any(content_type.startswith(p) for p in prefixes):
        return
    raise HTTPException(415, f"Unsupported MIME type: {content_type}")


_MARKUP_PREFIXES: tuple[bytes, ...] = (
    b"<?xml",
    b"<!doctype",
    b"<html",
    b"<svg",
    b"<script",
    b"<!--",
    b"<?php",
)


def _sniff(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"%PDF-"):
        return "application/pdf"
    if raw.startswith(b"PK\x03\x04"):
        return "application/zip"
    if raw.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "application/msword"
    return None


_BYTE_ORDER_MARKS: tuple[tuple[bytes, str], ...] = (
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)
_MARKUP_TYPES: frozenset[str] = frozenset(
    {"image/svg+xml", "text/html", "application/xhtml+xml", "text/xml", "application/xml"}
)


def _looks_like_markup(raw: bytes) -> bool:
    head = raw[:1024]
    for mark, encoding in _BYTE_ORDER_MARKS:
        if head.startswith(mark):
            head = head[len(mark) :].decode(encoding, errors="ignore").encode()
            break
    return head.lstrip().lower().startswith(_MARKUP_PREFIXES)


def _resolve_mime(raw: bytes, declared: str, exact: frozenset[str], prefixes: tuple[str, ...]) -> str:
    sniffed = _sniff(raw)
    if sniffed is None:
        if declared.partition(";")[0].strip().lower() in _MARKUP_TYPES or _looks_like_markup(raw):
            raise HTTPException(415, "Markup and script uploads are not accepted")
        _check_mime(declared, exact, prefixes)
        return declared
    if sniffed == "application/zip" and (declared == "application/zip" or declared.startswith("application/vnd.")):
        _check_mime(declared, exact, prefixes)
        return declared
    _check_mime(sniffed, exact, prefixes)
    return sniffed


PathBuilder = Callable[[str, str], str]


async def upload_to_storage(
    file: UploadFile,
    *,
    path_builder: PathBuilder,
    allowed_exact: frozenset[str] = frozenset(),
    allowed_prefixes: tuple[str, ...] = (),
    max_bytes: int = MAX_BYTES_SMALL,
    public: bool = False,
) -> UploadResult:
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file")
    if len(raw) > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise HTTPException(413, f"File exceeds {limit_mb} MB limit")

    declared = file.content_type or "application/octet-stream"
    content_type = _resolve_mime(raw, declared, allowed_exact, allowed_prefixes)

    name = shown_name(file.filename)
    safe = safe_filename(name)
    storage_path = path_builder(safe, content_type)

    writer = upload_public_bytes if public else upload_bytes
    try:
        url = await asyncio.to_thread(writer, storage_path, raw, content_type)
    except Exception as exc:
        _log.error("object storage upload failed for %s: %s", storage_path, exc)
        raise HTTPException(502, "Object storage unavailable") from exc
    return UploadResult(name=name, url=url, mime_type=content_type, size_bytes=len(raw))
