"""Shared extraction result, limits and bounded ZIP access for local document readers."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, TypedDict
import zipfile


class _RequiredPage(TypedDict):
    page: int
    method: str
    text: str


class ExtractedPage(_RequiredPage, total=False):
    title: str


class Extraction(TypedDict):
    extractor: str
    totalPages: int
    truncated: bool
    pages: list[ExtractedPage]


class Extractor(Protocol):
    def __call__(self, path: Path, /, *, max_pages: int) -> Extraction: ...


DEFAULT_MAX_PAGES = 50
MAX_PAGES_LIMIT = 200
MAX_ZIP_MEMBER_BYTES = 16 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 48 * 1024 * 1024


def safe_zip_read(zf: zipfile.ZipFile, name: str, budget: list[int], max_member: int = MAX_ZIP_MEMBER_BYTES) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > max_member:
        raise ValueError(f"Внутренний файл архива слишком большой: {name}")
    if budget[0] + info.file_size > MAX_ZIP_TOTAL_BYTES:
        raise ValueError("Суммарный распакованный объём архива превышает допустимый предел.")
    with zf.open(info, "r") as stream:
        data = stream.read(max_member + 1)
    if len(data) > max_member:
        raise ValueError(f"Внутренний файл архива слишком большой: {name}")
    budget[0] += len(data)
    if budget[0] > MAX_ZIP_TOTAL_BYTES:
        raise ValueError("Суммарный распакованный объём архива превышает допустимый предел.")
    return data
