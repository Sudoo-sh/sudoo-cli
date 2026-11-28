"""Checks a value against the Product manifest's JSON Schema, with Python's standard library only.

It supports the JSON Schema (draft 2020-12) keywords that `sudoo-product.schema.json` uses: type, enum, const,
required, properties, additionalProperties, propertyNames, minProperties, maxProperties, items, minItems, maxItems,
uniqueItems, minLength, maxLength, pattern, minimum, maximum, format (email and uri, loosely) and local `$ref`
(`#/$defs/...`). Annotations (title, description, $id, ...) are ignored. Any other keyword is refused, so the schema
cannot silently use a rule this module would skip.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any

# The file name of the schema inside this package.
SCHEMA_FILE = "sudoo-product.schema.json"

# Keywords that only describe; they never make a value invalid.
_ANNOTATIONS = {"$schema", "$id", "$defs", "$comment", "title", "description", "examples", "default"}
# Keywords this module checks.
_SUPPORTED = {
    "type",
    "enum",
    "const",
    "required",
    "properties",
    "additionalProperties",
    "propertyNames",
    "minProperties",
    "maxProperties",
    "items",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minLength",
    "maxLength",
    "pattern",
    "minimum",
    "maximum",
    "format",
    "$ref",
}
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URI = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/]+\S*$")


@dataclass(frozen=True)
class Problem:
    """One way the value does not match the schema.

    Attributes:
        path: Where, as a dotted path such as `name.ar` or `screenshots[1].file` (empty for the whole value).
        message: What is wrong, for people.
    """

    path: str
    message: str


@cache
def product_schema() -> dict[str, Any]:
    """The Product manifest's schema shipped with this package.

    Returns:
        The schema as a dict.
    """
    text = resources.files(__package__).joinpath(SCHEMA_FILE).read_text(encoding="utf-8")
    schema: dict[str, Any] = json.loads(text)
    return schema


def _type_name(value: Any) -> str:
    """The JSON type name of a value, as people read it.

    Args:
        value: A value read from YAML.

    Returns:
        "text", "number", "whole number", "true/false", "nothing", "list" or "mapping".
    """
    if value is None:
        return "nothing"
    if isinstance(value, bool):
        return "true/false"
    if isinstance(value, int):
        return "whole number"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "mapping"
    return type(value).__name__


def _is_type(value: Any, name: str) -> bool:
    """Whether a value has a JSON Schema type.

    Args:
        value: The value.
        name: A JSON Schema type name.

    Returns:
        True when it matches. Booleans are not numbers; whole floats are not integers (YAML keeps them apart).
    """
    checks: dict[str, bool] = {
        "string": isinstance(value, str),
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "boolean": isinstance(value, bool),
        "null": value is None,
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
    }
    return checks.get(name, False)


_TYPE_WORDS = {
    "string": "a text",
    "object": "a mapping (key: value lines)",
    "array": "a list",
    "boolean": "true or false",
    "null": "empty",
    "integer": "a whole number",
    "number": "a number",
}


def _join(path: str, key: Any) -> str:
    """Add a key or an index to a dotted path.

    Args:
        path: The path so far.
        key: A mapping key (str) or a list index (int).

    Returns:
        The longer path.
    """
    if isinstance(key, int):
        return f"{path}[{key}]"
    return f"{path}.{key}" if path else str(key)


def validate(value: Any, schema: dict[str, Any] | None = None) -> list[Problem]:
    """Check a value against a schema.

    Args:
        value: The value, as read from YAML or JSON.
        schema: The schema; the Product manifest's schema when None.

    Returns:
        Every problem found, in document order (an empty list when the value is valid).

    Raises:
        ValueError: When the schema uses a keyword this module does not support, or a `$ref` it cannot follow.
    """
    root = schema if schema is not None else product_schema()
    problems: list[Problem] = []
    _check(value, root, root, "", problems)
    return problems


def _resolve_ref(root: dict[str, Any], ref: str) -> dict[str, Any]:
    """Follow a local `$ref`.

    Args:
        root: The whole schema.
        ref: A reference such as `#/$defs/text`.

    Returns:
        The referenced schema.

    Raises:
        ValueError: When the reference is not local or does not exist.
    """
    if not ref.startswith("#/"):
        raise ValueError(f"only local $ref values are supported, not {ref!r}")
    target: Any = root
    for part in ref[2:].split("/"):
        if not isinstance(target, dict) or part not in target:
            raise ValueError(f"$ref {ref!r} points to nothing")
        target = target[part]
    if not isinstance(target, dict):
        raise ValueError(f"$ref {ref!r} is not a schema")
    return target


def _check(value: Any, schema: dict[str, Any], root: dict[str, Any], path: str, out: list[Problem]) -> None:
    """Check one value against one schema and add the problems to `out`.

    Args:
        value: The value.
        schema: The schema that applies to it.
        root: The whole schema, for `$ref`.
        path: Where the value is.
        out: The list problems are added to.

    Raises:
        ValueError: When the schema uses an unsupported keyword.
    """
    unknown = set(schema) - _SUPPORTED - _ANNOTATIONS
    if unknown:
        raise ValueError(f"unsupported schema keyword(s) at {path or 'the top'}: {', '.join(sorted(unknown))}")
    before = len(out)
    if "$ref" in schema:
        _check(value, _resolve_ref(root, schema["$ref"]), root, path, out)
        if len(out) > before:
            return  # the referenced shape is wrong: the rules next to $ref would only repeat it
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, name) for name in types):
            wanted = " or ".join(_TYPE_WORDS.get(str(name), str(name)) for name in types)
            hint = ""
            if "string" in types and isinstance(value, (int, float)) and not isinstance(value, bool):
                hint = f'; put it in quotes: "{value}"'
            out.append(Problem(path, f"must be {wanted}, not {_type_name(value)}{hint}"))
            return
    if "enum" in schema and value not in schema["enum"]:
        choices = ", ".join(json.dumps(choice, ensure_ascii=False) for choice in schema["enum"])
        out.append(Problem(path, f"{json.dumps(value, ensure_ascii=False)} is not allowed; use one of: {choices}"))
    if "const" in schema and value != schema["const"]:
        out.append(Problem(path, f"must be {json.dumps(schema['const'])}"))
    if isinstance(value, str):
        _check_string(value, schema, path, out)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            out.append(Problem(path, f"must be at least {schema['minimum']}"))
        if "maximum" in schema and value > schema["maximum"]:
            out.append(Problem(path, f"must be at most {schema['maximum']}"))
    elif isinstance(value, list):
        _check_array(value, schema, root, path, out)
    elif isinstance(value, dict):
        _check_object(value, schema, root, path, out)


def _check_string(value: str, schema: dict[str, Any], path: str, out: list[Problem]) -> None:
    """The string rules: length, pattern and format.

    Args:
        value: The text.
        schema: Its schema.
        path: Where it is.
        out: The list problems are added to.
    """
    if "minLength" in schema and len(value) < schema["minLength"]:
        out.append(Problem(path, f"is too short ({len(value)} characters; at least {schema['minLength']})"))
    if "maxLength" in schema and len(value) > schema["maxLength"]:
        out.append(Problem(path, f"is too long ({len(value)} characters; at most {schema['maxLength']})"))
    if "pattern" in schema and not re.search(schema["pattern"], value):
        out.append(Problem(path, f"{json.dumps(value, ensure_ascii=False)} does not have the expected form"))
    fmt = schema.get("format")
    if fmt == "email" and not _EMAIL.match(value):
        out.append(Problem(path, f"{value!r} is not an e-mail address"))
    if fmt == "uri" and not _URI.match(value):
        out.append(Problem(path, f"{value!r} is not a full address such as https://example.com"))


def _check_array(value: list[Any], schema: dict[str, Any], root: dict[str, Any], path: str, out: list[Problem]) -> None:
    """The list rules: size, unique items and the items' schema.

    Args:
        value: The list.
        schema: Its schema.
        root: The whole schema.
        path: Where it is.
        out: The list problems are added to.
    """
    if "minItems" in schema and len(value) < schema["minItems"]:
        out.append(Problem(path, f"needs at least {schema['minItems']} item(s)"))
    if "maxItems" in schema and len(value) > schema["maxItems"]:
        out.append(Problem(path, f"has {len(value)} items; at most {schema['maxItems']}"))
    if schema.get("uniqueItems"):
        seen: list[str] = []
        for index, item in enumerate(value):
            key = json.dumps(item, sort_keys=True, ensure_ascii=False)
            if key in seen:
                out.append(Problem(_join(path, index), f"{key} is listed twice"))
            seen.append(key)
    if isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            _check(item, schema["items"], root, _join(path, index), out)


def _check_object(
    value: dict[Any, Any], schema: dict[str, Any], root: dict[str, Any], path: str, out: list[Problem]
) -> None:
    """The mapping rules: required keys, known keys, key names and the values' schemas.

    Args:
        value: The mapping.
        schema: Its schema.
        root: The whole schema.
        path: Where it is.
        out: The list problems are added to.
    """
    for name in schema.get("required", []):
        if name not in value:
            out.append(Problem(_join(path, name), "is missing"))
    if "minProperties" in schema and len(value) < schema["minProperties"]:
        out.append(
            Problem(
                path, f"needs at least {schema['minProperties']} entr{'y' if schema['minProperties'] == 1 else 'ies'}"
            )
        )
    if "maxProperties" in schema and len(value) > schema["maxProperties"]:
        out.append(Problem(path, f"has too many entries (at most {schema['maxProperties']})"))
    properties: dict[str, Any] = schema.get("properties", {})
    extra = schema.get("additionalProperties", True)
    for key, item in value.items():
        where = _join(path, key)
        if not isinstance(key, str):
            hint = f'; put it in quotes: "{key}"' if isinstance(key, (int, float)) else ""
            out.append(Problem(where, f"the key must be a text, not {_type_name(key)}{hint}"))
            continue
        if "propertyNames" in schema:
            names: list[Problem] = []
            _check(key, schema["propertyNames"], root, where, names)
            out.extend(Problem(where, f"the key {p.message}") for p in names)
        if key in properties:
            _check(item, properties[key], root, where, out)
        elif extra is False:
            known = ", ".join(sorted(properties)) or "none"
            out.append(Problem(where, f"is not a known field (known: {known})"))
        elif isinstance(extra, dict):
            _check(item, extra, root, where, out)
