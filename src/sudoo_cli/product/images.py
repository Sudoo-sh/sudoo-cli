"""Reads the format and the size in pixels of a Product's images, with Python's standard library only.

PNG, JPEG and WebP are read from their headers (the image is never decoded). SVG is read as XML: its size comes from
`width`/`height` or the `viewBox`, and it is refused when it holds scripts, event handlers or external references,
because the store shows it on its pages.
"""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ImageInfo:
    """What was read from an image file.

    Attributes:
        format: "png", "jpeg", "webp" or "svg"; None when the file is none of them.
        width: Width in pixels (for SVG: the width it declares, None when it only has a viewBox ratio).
        height: Height in pixels (same rule).
        problems: Reasons the file cannot be used (unsafe SVG, damaged header, ...).
    """

    format: str | None = None
    width: int | None = None
    height: int | None = None
    problems: list[str] = field(default_factory=list)


def read(path: Path) -> ImageInfo:
    """Read an image's format and size.

    Args:
        path: The image file.

    Returns:
        The `ImageInfo`. A file that is not a supported image gives format None.
    """
    data = path.read_bytes()
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return _png(data)
    if data.startswith(b"\xff\xd8"):
        return _jpeg(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _webp(data)
    head = data[:1024].lstrip().lower()
    if head.startswith((b"<?xml", b"<svg", b"<!--")) and b"<svg" in data[:4096].lower():
        return _svg(data)
    return ImageInfo()


def _png(data: bytes) -> ImageInfo:
    """Size from the PNG IHDR chunk.

    Args:
        data: The file's bytes.

    Returns:
        The `ImageInfo`.
    """
    if len(data) < 24 or data[12:16] != b"IHDR":
        return ImageInfo("png", problems=["the PNG header is damaged"])
    width, height = struct.unpack(">II", data[16:24])
    return ImageInfo("png", width, height)


def _jpeg(data: bytes) -> ImageInfo:
    """Size from the first JPEG start-of-frame segment.

    Args:
        data: The file's bytes.

    Returns:
        The `ImageInfo`.
    """
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        (length,) = struct.unpack(">H", data[pos + 2 : pos + 4])
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if pos + 9 > len(data):
                break
            height, width = struct.unpack(">HH", data[pos + 5 : pos + 9])
            return ImageInfo("jpeg", width, height)
        pos += 2 + length
    return ImageInfo("jpeg", problems=["the JPEG has no readable size (damaged file?)"])


def _webp(data: bytes) -> ImageInfo:
    """Size from a WebP file's VP8, VP8L or VP8X chunk.

    Args:
        data: The file's bytes.

    Returns:
        The `ImageInfo`.
    """
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return ImageInfo("webp", width, height)
    if chunk == b"VP8L" and len(data) >= 25:
        bits = int.from_bytes(data[21:25], "little")
        return ImageInfo("webp", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    if chunk == b"VP8 " and len(data) >= 30:
        width, height = struct.unpack("<HH", data[26:30])
        return ImageInfo("webp", width & 0x3FFF, height & 0x3FFF)
    return ImageInfo("webp", problems=["the WebP header is damaged"])


def _length(value: str | None) -> float | None:
    """A length attribute in pixels: "512", "512px" or "512.5". Percentages and other units give None.

    Args:
        value: The attribute's value.

    Returns:
        The number, or None.
    """
    if not value:
        return None
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*(px)?\s*", value)
    return float(match.group(1)) if match else None


def _svg(data: bytes) -> ImageInfo:
    """Check that an SVG is well-formed and safe, and read its size.

    Args:
        data: The file's bytes.

    Returns:
        The `ImageInfo`; `problems` lists scripts, event handlers, external references or XML errors.
    """
    info = ImageInfo("svg")
    if b"<!ENTITY" in data or b"<!DOCTYPE" in data.upper():
        info.problems.append("the SVG declares a DOCTYPE or entities; export it without them")
        return info
    try:
        root = ET.fromstring(data)  # noqa: S314 - no DOCTYPE or entities (refused above)
    except ET.ParseError as error:
        info.problems.append(f"the SVG is not well-formed XML ({error})")
        return info
    if root.tag.rsplit("}", 1)[-1] != "svg":
        info.problems.append("the file's root element is not <svg>")
        return info
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1].lower()
        if tag in ("script", "foreignobject"):
            info.problems.append(f"the SVG contains <{tag}>; remove it")
        for name, value in element.attrib.items():
            local = name.rsplit("}", 1)[-1].lower()
            if local.startswith("on"):
                info.problems.append(f"the SVG has an event handler ({local}); remove it")
            if local == "href" and not value.startswith(("#", "data:image/")):
                info.problems.append(f"the SVG links to an outside file ({value}); embed it or remove it")
    width, height = _length(root.get("width")), _length(root.get("height"))
    box = (root.get("viewBox") or "").replace(",", " ").split()
    if width is None and height is None and len(box) == 4:
        try:
            width, height = float(box[2]), float(box[3])
        except ValueError:
            width = height = None
    if width is None or height is None:
        info.problems.append("the SVG has no size: give it a viewBox (or width and height)")
    else:
        info.width, info.height = round(width), round(height)
    return info
