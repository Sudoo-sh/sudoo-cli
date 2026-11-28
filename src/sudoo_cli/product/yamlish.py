"""A small YAML reader for `sudoo-product.yaml`, with Python's standard library only.

`sudoo` has no dependencies (it also runs as one zipapp file), so it cannot use PyYAML. This module reads the part
of YAML that a manifest needs, with the same results as PyYAML's `safe_load` for it:

* block mappings (`key: value`) and block sequences (`- item`), nested by indentation (spaces, never tabs);
* plain, 'single-quoted' and "double-quoted" scalars, typed like YAML 1.1 (null, true/false/yes/no/on/off,
  integers, floats with a dot; so `19.0` is a number and `"19.0"` a text);
* flow collections on one line: `[a, b]` and `{en: Notes, ar: ملاحظات}`;
* literal (`|`) and folded (`>`) block scalars with the `-` and `+` chomping indicators;
* comments (`# ...`) and a leading `---`.

Anchors, aliases, tags, several documents and plain scalars spread over several lines are refused with a clear
message and the line number, instead of being read differently from PyYAML.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Plain scalars YAML 1.1 (PyYAML) reads as something else than a text.
_NULLS = {"", "~", "null", "Null", "NULL"}
_TRUE = {"true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"}
_FALSE = {"false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF"}
_INT = re.compile(r"^[-+]?(0|[1-9][0-9_]*)$")
_FLOAT = re.compile(r"^[-+]?([0-9][0-9_]*)?\.[0-9_]*([eE][-+][0-9]+)?$")


class YamlError(ValueError):
    """The text is not YAML this reader understands.

    Attributes:
        line: The 1-based line number where the problem is.
        message: What is wrong, for people.
    """

    def __init__(self, line: int, message: str) -> None:
        """Create the error.

        Args:
            line: The 1-based line number.
            message: What is wrong.
        """
        super().__init__(f"line {line}: {message}")
        self.line = line
        self.message = message


def loads(text: str) -> Any:
    """Read a YAML document.

    Args:
        text: The document.

    Returns:
        The value: dicts, lists, str, int, float, bool or None. An empty document gives None.

    Raises:
        YamlError: When the text is not valid, or uses a YAML feature this reader does not support.
    """
    return _Parser(text).document()


def _resolve(plain: str) -> Any:
    """Give a plain (unquoted) scalar its YAML 1.1 type.

    Args:
        plain: The scalar's text, without surrounding spaces.

    Returns:
        None, a bool, an int, a float or the text itself.
    """
    if plain in _NULLS:
        return None
    if plain in _TRUE:
        return True
    if plain in _FALSE:
        return False
    if _INT.match(plain):
        return int(plain.replace("_", ""))
    if _FLOAT.match(plain) and plain not in (".", "+.", "-."):
        return float(plain.replace("_", ""))
    return plain


def _strip_comment(text: str) -> str:
    """Remove a trailing comment (a `#` at the start or after a space, outside quotes).

    Args:
        text: A line, or the part of it after a key.

    Returns:
        The text without the comment and without trailing spaces.
    """
    quote = ""
    escaped = False
    for index, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = ""
        elif char in "'\"" and (index == 0 or text[index - 1] in " \t[{,:" or text[index - 1] == char):
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in " \t"):
            return text[:index].rstrip()
    return text.rstrip()


class _Flow:
    """Reads a flow collection or a scalar written on one line: `[a, "b"]`, `{en: x}`, `'text'`, `plain`."""

    def __init__(self, text: str, line: int) -> None:
        """Start reading.

        Args:
            text: The text, comment already removed.
            line: Its line number, for errors.
        """
        self.text = text
        self.pos = 0
        self.line = line

    def error(self, message: str) -> YamlError:
        """Make an error for this line.

        Args:
            message: What is wrong.

        Returns:
            The error, to be raised.
        """
        return YamlError(self.line, message)

    def whole(self) -> Any:
        """Read the whole text as one value.

        Returns:
            The value.

        Raises:
            YamlError: When something follows the value, or the value is not valid.
        """
        value = self.value(top=True)
        self.spaces()
        if self.pos != len(self.text):
            raise self.error(f"unexpected text after the value: {self.text[self.pos :]!r}")
        return value

    def spaces(self) -> None:
        """Skip spaces."""
        while self.pos < len(self.text) and self.text[self.pos] in " \t":
            self.pos += 1

    def value(self, top: bool = False, key: bool = False) -> Any:
        """Read one value at the current position.

        Args:
            top: True outside any flow collection (then `,`, `]` and `}` are ordinary characters).
            key: True when reading a key of a flow mapping (then a `:` followed by a space ends it).

        Returns:
            The value.

        Raises:
            YamlError: When the value is not valid or uses an unsupported feature.
        """
        self.spaces()
        if self.pos >= len(self.text):
            return None
        char = self.text[self.pos]
        if char == "[":
            return self.sequence()
        if char == "{":
            return self.mapping()
        if char in "'\"":
            return self.quoted()
        if char in "&*!":
            raise self.error("anchors (&), aliases (*) and tags (!) are not supported; write the value out")
        if char in "|>" and top:
            raise self.error("a block scalar (| or >) must be the last thing on its line")
        if char in "%@`":
            raise self.error(f"a plain value cannot start with {char!r}; put it in quotes")
        start = self.pos
        stops = "" if top else ",]}"
        while self.pos < len(self.text):
            here = self.text[self.pos]
            if here in stops:
                break
            if not top and here == ":" and (self.pos + 1 == len(self.text) or self.text[self.pos + 1] in " ,]}"):
                break
            if top and here == ":" and (self.pos + 1 == len(self.text) or self.text[self.pos + 1] == " "):
                raise self.error("a ': ' inside a plain value; put the value in quotes")
            self.pos += 1
        return _resolve(self.text[start : self.pos].strip())

    def quoted(self) -> str:
        """Read a single- or double-quoted scalar.

        Returns:
            The text, with escapes applied.

        Raises:
            YamlError: When the closing quote is missing or an escape is not valid.
        """
        quote = self.text[self.pos]
        start = self.pos
        self.pos += 1
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if quote == "'" and char == "'":
                if self.text[self.pos + 1 : self.pos + 2] == "'":
                    self.pos += 2
                    continue
                self.pos += 1
                return self.text[start + 1 : self.pos - 1].replace("''", "'")
            if quote == '"' and char == "\\":
                self.pos += 2
                continue
            if quote == '"' and char == '"':
                self.pos += 1
                raw = self.text[start : self.pos]
                try:
                    return str(json.loads(raw.replace("\\/", "/").replace("\t", "\\t")))
                except json.JSONDecodeError as error:
                    raise self.error(f"a double-quoted text has an escape this reader does not know: {raw}") from error
            self.pos += 1
        raise self.error("a quoted text is not closed on its line (texts over several lines need | or >)")

    def sequence(self) -> list[Any]:
        """Read `[a, b, ...]`.

        Returns:
            The list.

        Raises:
            YamlError: When the list is not closed or not valid.
        """
        self.pos += 1
        items: list[Any] = []
        while True:
            self.spaces()
            if self.pos >= len(self.text):
                raise self.error("a [ list ] is not closed on its line")
            if self.text[self.pos] == "]":
                self.pos += 1
                return items
            items.append(self.value())
            self.spaces()
            if self.pos < len(self.text) and self.text[self.pos] == ",":
                self.pos += 1
            elif self.pos < len(self.text) and self.text[self.pos] != "]":
                raise self.error(f"expected ',' or ']' in a list, found {self.text[self.pos]!r}")

    def mapping(self) -> dict[Any, Any]:
        """Read `{key: value, ...}`.

        Returns:
            The dict.

        Raises:
            YamlError: When the mapping is not closed, a key repeats or the syntax is not valid.
        """
        self.pos += 1
        result: dict[Any, Any] = {}
        while True:
            self.spaces()
            if self.pos >= len(self.text):
                raise self.error("a { mapping } is not closed on its line")
            if self.text[self.pos] == "}":
                self.pos += 1
                return result
            key = self.value(key=True)
            self.spaces()
            value: Any = None
            if self.pos < len(self.text) and self.text[self.pos] == ":":
                self.pos += 1
                value = self.value()
            if not isinstance(key, (str, int, float, bool)) and key is not None:
                raise self.error("a mapping key must be a plain value")
            if key in result:
                raise self.error(f"the key {key!r} is given twice")
            result[key] = value
            self.spaces()
            if self.pos < len(self.text) and self.text[self.pos] == ",":
                self.pos += 1
            elif self.pos < len(self.text) and self.text[self.pos] != "}":
                raise self.error(f"expected ',' or '}}' in a mapping, found {self.text[self.pos]!r}")


class _Parser:
    """Reads block structure line by line.

    Attributes:
        lines: The document's lines; a line may be rewritten in place to read `- key: value` as a mapping.
        index: The index of the next line to read.
    """

    def __init__(self, text: str) -> None:
        """Split the text into lines.

        Args:
            text: The document.
        """
        self.lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if self.lines and self.lines[0].startswith("﻿"):
            self.lines[0] = self.lines[0][1:]
        self.index = 0

    def document(self) -> Any:
        """Read the whole document.

        Returns:
            The value at the top, or None for an empty document.

        Raises:
            YamlError: When the document is not valid or not supported.
        """
        first = self.peek()
        if first is not None and self.lines[self.index].rstrip() == "---":
            self.index += 1
            first = self.peek()
        if first is None:
            return None
        if first[0] != 0:
            raise YamlError(self.index + 1, "the document must start at the beginning of the line")
        value = self.node(0)
        rest = self.peek()
        if rest is not None:
            line = self.lines[self.index].strip()
            if line in ("---", "..."):
                raise YamlError(self.index + 1, "only one YAML document is supported")
            raise YamlError(self.index + 1, "this line is not indented like the lines before it")
        return value

    def peek(self) -> tuple[int, str] | None:
        """Skip blank and comment lines and look at the next line with content.

        Returns:
            (indentation, content without the comment), or None at the end of the document.

        Raises:
            YamlError: When the line is indented with tabs or starts a directive.
        """
        while self.index < len(self.lines):
            raw = self.lines[self.index]
            stripped = raw.lstrip(" ")
            if stripped.startswith("\t"):
                raise YamlError(self.index + 1, "indentation must use spaces, not tabs")
            content = _strip_comment(stripped)
            if content:
                if content.startswith("%"):
                    raise YamlError(self.index + 1, "YAML directives (%) are not supported")
                return len(raw) - len(stripped), content
            self.index += 1
        return None

    def node(self, indent: int) -> Any:
        """Read the block that starts at the next line, indented `indent` spaces.

        Args:
            indent: The block's indentation.

        Returns:
            The block's value.
        """
        _, content = self.peek() or (indent, "")
        if content == "-" or content.startswith("- "):
            return self.sequence(indent)
        if self.key_of(content) is not None:
            return self.mapping(indent)
        line = self.index + 1
        self.index += 1
        value = _Flow(content, line).whole()
        after = self.peek()
        if after is not None and after[0] > indent:
            raise YamlError(self.index + 1, "a plain value goes on over several lines; use | or > for long texts")
        return value

    def key_of(self, content: str) -> tuple[Any, str] | None:
        """Split `key: rest` when the line is a mapping entry.

        Args:
            content: The line's content, comment removed.

        Returns:
            (key, the text after the colon), or None when the line is not a mapping entry.

        Raises:
            YamlError: For complex keys (`? `), and for keys that are not plain values.
        """
        if content.startswith("? "):
            raise YamlError(self.index + 1, "complex mapping keys (?) are not supported")
        if content[0] in "'\"":
            flow = _Flow(content, self.index + 1)
            key: Any = flow.quoted()
            rest = content[flow.pos :]
            if rest == ":" or rest.startswith(": "):
                return key, rest[1:].strip()
            return None
        if content[0] in "[{&*!|>":
            return None
        match = re.match(r"^([^:]*?(?::[^ ][^:]*?)*?)\s*:(?: |$)(.*)$", content)
        if not match:
            return None
        return _resolve(match.group(1).strip()), match.group(2).strip()

    def mapping(self, indent: int) -> dict[Any, Any]:
        """Read block mapping entries indented `indent` spaces.

        Args:
            indent: The entries' indentation.

        Returns:
            The dict.

        Raises:
            YamlError: When a key repeats, a line is badly indented or a value is not valid.
        """
        result: dict[Any, Any] = {}
        while True:
            here = self.peek()
            if here is None or here[0] < indent:
                return result
            if here[0] > indent:
                raise YamlError(self.index + 1, "this line is indented more than the lines before it")
            split = self.key_of(here[1])
            if split is None:
                if here[1] in ("---", "...") or here[1] == "-" or here[1].startswith("- "):
                    return result
                raise YamlError(self.index + 1, "expected 'key: value' here")
            key, rest = split
            line = self.index + 1
            if isinstance(key, (list, dict)):
                raise YamlError(line, "a mapping key must be a plain value")
            if key in result:
                raise YamlError(line, f"the key {key!r} is given twice")
            self.index += 1
            result[key] = self.value_after(indent, rest, line, in_mapping=True)

    def sequence(self, indent: int) -> list[Any]:
        """Read block sequence items (`- ...`) indented `indent` spaces.

        Args:
            indent: The items' indentation.

        Returns:
            The list.

        Raises:
            YamlError: When a line is badly indented or a value is not valid.
        """
        items: list[Any] = []
        while True:
            here = self.peek()
            if here is None or here[0] < indent:
                return items
            content = here[1]
            if here[0] > indent:
                raise YamlError(self.index + 1, "this line is indented more than the lines before it")
            if not (content == "-" or content.startswith("- ")):
                return items
            rest = content[1:].lstrip(" ")
            column = indent + len(content) - len(rest)
            line = self.index + 1
            if rest and (rest == "-" or rest.startswith("- ") or self.key_of(rest) is not None):
                # "- key: value" or "- - x": read the rest of the line as a block starting at its own column
                self.lines[self.index] = " " * column + self.lines[self.index].lstrip(" ")[len(content) - len(rest) :]
                items.append(self.node(column))
                continue
            self.index += 1
            items.append(self.value_after(indent, rest, line, in_mapping=False))

    def value_after(self, indent: int, rest: str, line: int, in_mapping: bool) -> Any:
        """Read the value that follows `key:` or `-`.

        Args:
            indent: The indentation of the key or the dash.
            rest: What follows the colon or the dash on the same line (comment removed).
            line: That line's number.
            in_mapping: True after a key: then a sequence may start at the key's own indentation.

        Returns:
            The value.

        Raises:
            YamlError: When the value is not valid.
        """
        if rest.startswith(("|", ">")):
            return self.block_scalar(indent, rest, line)
        if rest:
            value = _Flow(rest, line).whole()
            after = self.peek()
            if after is not None and after[0] > indent:
                raise YamlError(self.index + 1, "a plain value goes on over several lines; use | or > for long texts")
            return value
        after = self.peek()
        if after is None:
            return None
        if after[0] > indent:
            return self.node(after[0])
        if in_mapping and after[0] == indent and (after[1] == "-" or after[1].startswith("- ")):
            return self.sequence(indent)
        return None

    def block_scalar(self, indent: int, header: str, line: int) -> str:
        """Read a literal (`|`) or folded (`>`) block scalar.

        Args:
            indent: The indentation of the key or dash that owns the scalar.
            header: The header: `|` or `>`, then optionally `-` or `+`, then optionally an indentation digit.
            line: The header's line number.

        Returns:
            The text.

        Raises:
            YamlError: When the header is not valid.
        """
        match = re.fullmatch(r"([|>])([-+]?)([1-9]?)([-+]?)", header)
        if not match:
            raise YamlError(line, f"a block scalar header must be like |, |-, >, >-; found {header!r}")
        style, chomp, digit = match.group(1), match.group(2) or match.group(4), match.group(3)
        raw: list[str] = []
        block_indent = indent + int(digit) if digit else 0
        while self.index < len(self.lines):
            text = self.lines[self.index]
            if not text.strip():
                raw.append("")
                self.index += 1
                continue
            spaces = len(text) - len(text.lstrip(" "))
            if not block_indent:
                if spaces <= indent:
                    break
                block_indent = spaces
            if spaces < block_indent:
                break
            raw.append(text[block_indent:])
            self.index += 1
        # trailing blank lines belong to chomping, not to the content
        content = raw[:]
        trailing = 0
        while content and content[-1] == "":
            content.pop()
            trailing += 1
        if style == "|":
            body = "\n".join(content)
        else:
            body = ""
            for position, piece in enumerate(content):
                if position == 0:
                    body = piece
                elif piece == "" or piece.startswith(" ") or content[position - 1].startswith(" "):
                    body += "\n" + piece
                elif content[position - 1] == "":
                    body += piece
                else:
                    body += " " + piece
        if not content:
            return "\n" * trailing if chomp == "+" else ""
        if chomp == "-":
            return body
        if chomp == "+":
            return body + "\n" + "\n" * trailing
        return body + "\n"
