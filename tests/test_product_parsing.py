"""`sudoo product check`'s readers: the YAML reader, the schema validator and the image reader."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

import pytest

from sudoo_cli.product import images, schema, yamlish

from .product_fixtures import LOGO_SVG, manifest_text, png

# ----- YAML -----


def test_yaml_reads_a_manifest() -> None:
    """Test: the template-like manifest reads as PyYAML would read it."""
    data = yamlish.loads(manifest_text())
    assert data["schema"] == 1
    assert data["name"] == {"en": "Acme Notes", "ar": "ملاحظات أكمي"}
    assert data["description"]["en"] == "**Acme Notes** keeps notes.\n"
    assert data["versions"] == {"19.0": "19.0", "20.0": "20.0"}
    assert data["tags"] == ["notes"]
    assert data["depends"] == {"products": [], "odoo": []}
    assert data["starter_data"] == [{"id": "sample", "path": "starter-data/sample.yaml"}]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a: 19.0\n", {"a": 19.0}),
        ('a: "19.0"\n', {"a": "19.0"}),
        ("a: 'it''s'\n", {"a": "it's"}),
        ('a: "x # y" # comment\n', {"a": "x # y"}),
        ("a: https://x.example/a#b\n", {"a": "https://x.example/a#b"}),
        ("a:\n", {"a": None}),
        ("a: yes\nb: off\nc: ~\nd: 1_000\ne: -1.5\n", {"a": True, "b": False, "c": None, "d": 1000, "e": -1.5}),
        ("a: [x, 'y', {k: v}]\n", {"a": ["x", "y", {"k": "v"}]}),
        ("a:\n- x\n- y\n", {"a": ["x", "y"]}),
        ("- a: 1\n  b: 2\n- - x\n  - y\n", [{"a": 1, "b": 2}, ["x", "y"]]),
        ("a: |-\n  one\n  two\n", {"a": "one\ntwo"}),
        ("a: >\n  one\n  two\n\n  three\n", {"a": "one two\nthree\n"}),
        ("a: |+\n  keep\n\nb: 1\n", {"a": "keep\n\n", "b": 1}),
        ("---\na: 1\n", {"a": 1}),
        ("", None),
        ('a: "tab\\tquote\\"é"\n', {"a": 'tab\tquote"é'}),
    ],
)
def test_yaml_values(text: str, expected: Any) -> None:
    """Test: scalars, flow and block collections, block scalars and comments."""
    assert yamlish.loads(text) == expected


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("a: &x 1\n", "anchors"),
        ("a: b\n  c\n", "several lines"),
        ("a: 1\na: 2\n", "given twice"),
        ("a:\n\tb: 1\n", "tabs"),
        ("a: [1, 2\n", "not closed"),
        ("a: x: y\n", "put the value in quotes"),
        ("a: 1\n---\nb: 2\n", "one YAML document"),
        ("  a: 1\n", "beginning of the line"),
        ("a: 'open\n", "not closed"),
        ("%YAML 1.2\na: 1\n", "directives"),
        ("? a\n", "complex"),
        ("a: 1\n b: 2\n", "several lines"),
    ],
)
def test_yaml_errors(text: str, words: str) -> None:
    """Test: unsupported or invalid YAML is refused with a line number."""
    with pytest.raises(yamlish.YamlError) as caught:
        yamlish.loads(text)
    assert words in caught.value.message
    assert caught.value.line >= 1


# ----- schema -----


def test_schema_accepts_the_valid_manifest() -> None:
    """Test: the fixture manifest matches the panel's schema."""
    assert schema.validate(yamlish.loads(manifest_text())) == []


def test_schema_problems_are_clear() -> None:
    """Test: missing, unknown, wrongly typed and badly formed fields."""
    data = yamlish.loads(manifest_text(slug="Acme Notes", category="games", schema="2"))
    data.pop("modules")
    data["versions"] = {19.0: "19.0"}
    data["extra"] = 1
    problems = {p.path: p.message for p in schema.validate(data)}
    assert problems["modules"] == "is missing"
    assert problems["schema"] == "must be 1"
    assert "does not have the expected form" in problems["slug"]
    assert "is not allowed" in problems["category"]
    assert 'put it in quotes: "19.0"' in problems["versions.19.0"]
    assert "is not a known field" in problems["extra"]


def test_schema_types_lengths_and_lists() -> None:
    """Test: type, length, list size and uniqueness rules."""
    rules = {
        "type": "object",
        "properties": {
            "n": {"type": "integer", "minimum": 1, "maximum": 3},
            "s": {"type": "string", "minLength": 2, "maxLength": 3, "format": "email"},
            "u": {"type": "string", "format": "uri"},
            "l": {"type": "array", "minItems": 1, "maxItems": 2, "uniqueItems": True},
            "o": {"type": "object", "minProperties": 1, "maxProperties": 1},
            "e": {"enum": ["x"]},
            "t": {"type": ["string", "null"]},
        },
    }
    value = {"n": 5, "s": "abcd", "u": "nope", "l": [1, 1, 1], "o": {}, "e": "y", "t": None}
    messages = [f"{p.path}: {p.message}" for p in schema.validate(value, rules)]
    assert "n: must be at most 3" in messages
    assert any(m.startswith("s: is too long") for m in messages)
    assert any("is not an e-mail address" in m for m in messages)
    assert any("is not a full address" in m for m in messages)
    assert "l: has 3 items; at most 2" in messages
    assert any("is listed twice" in m for m in messages)
    assert any(m.startswith("o: needs at least 1") for m in messages)
    assert any(m.startswith("e: ") for m in messages)
    assert not any(m.startswith("t:") for m in messages)
    assert schema.validate(True, {"type": "integer"})[0].message == "must be a whole number, not true/false"


def test_schema_refuses_keywords_it_does_not_check() -> None:
    """Test: a schema keyword the validator does not know is an error, never silently skipped."""
    with pytest.raises(ValueError, match="unsupported schema keyword"):
        schema.validate(1, {"oneOf": []})
    with pytest.raises(ValueError, match="local"):
        schema.validate(1, {"$ref": "https://example.com/x.json"})


# ----- images -----


def test_png_size(tmp_path: Path) -> None:
    """Test: PNG width and height."""
    file = tmp_path / "a.png"
    file.write_bytes(png(320, 200))
    info = images.read(file)
    assert (info.format, info.width, info.height, info.problems) == ("png", 320, 200, [])


def test_jpeg_size(tmp_path: Path) -> None:
    """Test: JPEG size from the start-of-frame segment, after other segments."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, 400, 1600, 1) + b"\x01\x11\x00"
    file = tmp_path / "a.jpg"
    file.write_bytes(b"\xff\xd8" + app0 + sof + b"\xff\xd9")
    info = images.read(file)
    assert (info.format, info.width, info.height) == ("jpeg", 1600, 400)
    file.write_bytes(b"\xff\xd8\xff\xd9")
    assert images.read(file).problems


@pytest.mark.parametrize(
    ("chunk", "size"),
    [
        (b"VP8X" + b"\x00" * 8 + (1599).to_bytes(3, "little") + (399).to_bytes(3, "little"), (1600, 400)),
        (b"VP8L" + b"\x00" * 5 + ((1279) | (719 << 14)).to_bytes(4, "little"), (1280, 720)),
        (b"VP8 " + b"\x00" * 10 + struct.pack("<HH", 640, 480), (640, 480)),
    ],
)
def test_webp_sizes(tmp_path: Path, chunk: bytes, size: tuple[int, int]) -> None:
    """Test: WebP size from its VP8X, VP8L and VP8 chunks."""
    file = tmp_path / "a.webp"
    file.write_bytes(b"RIFF" + b"\x00" * 4 + b"WEBP" + chunk + b"\x00" * 8)
    info = images.read(file)
    assert (info.format, info.width, info.height) == ("webp", *size)


def test_svg_size_and_safety(tmp_path: Path) -> None:
    """Test: an SVG's size comes from its viewBox; scripts, handlers, outside links and entities are refused."""
    file = tmp_path / "a.svg"
    file.write_text(LOGO_SVG)
    info = images.read(file)
    assert (info.format, info.width, info.height, info.problems) == ("svg", 512, 512, [])
    file.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="64px" height="32"/>')
    assert (images.read(file).width, images.read(file).height) == (64, 32)
    bad = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink" viewBox="0 0 1 1" '
        'onload="x()"><script>x()</script><image x:href="https://evil.example/a.png"/></svg>'
    )
    file.write_text(bad)
    problems = " ".join(images.read(file).problems)
    assert "<script>" in problems and "event handler" in problems and "outside file" in problems
    file.write_text('<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "b">]><svg>&a;</svg>')
    assert "DOCTYPE" in images.read(file).problems[0]
    file.write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect></svg>')
    assert "not well-formed" in images.read(file).problems[0]
    file.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    assert "no size" in images.read(file).problems[0]


def test_not_an_image(tmp_path: Path) -> None:
    """Test: other files have no format; a damaged PNG says so."""
    file = tmp_path / "a.png"
    file.write_text("hello")
    assert images.read(file).format is None
    file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4)
    assert images.read(file).problems == ["the PNG header is damaged"]
