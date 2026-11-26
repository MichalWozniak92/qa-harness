"""A small JSON Schema validator for the subset of draft 2020-12 the harness schemas use.

Standard library only, so deployments need no packages. `check_schema` rejects keywords
outside the subset, because an unsupported keyword would otherwise be ignored silently.
"""
from __future__ import annotations

import re
from datetime import date, datetime

ANNOTATIONS = {"$schema", "$id", "$comment", "title", "description", "default", "examples", "deprecated"}
SUPPORTED = ANNOTATIONS | {
    "type", "properties", "required", "additionalProperties", "patternProperties", "propertyNames",
    "items", "enum", "const", "pattern", "minLength", "maxLength", "minimum", "maximum",
    "minItems", "maxItems", "uniqueItems", "$ref", "$defs", "oneOf", "anyOf", "allOf", "not", "format",
    "minProperties", "if", "then", "else",
}
TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


class SchemaError(ValueError):
    """The schema itself uses something this validator does not support."""


def _format_ok(fmt: str, value: str) -> bool:
    try:
        if fmt == "date-time":
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        elif fmt == "date":
            date.fromisoformat(value)
        elif fmt == "uri":
            return re.match(r"^[a-z][a-z0-9+.-]*://\S+$", value, re.I) is not None
        else:
            raise SchemaError(f"unsupported format {fmt!r}")
    except (TypeError, ValueError) as exc:
        if isinstance(exc, SchemaError):
            raise
        return False
    return True


def check_schema(schema, path: str = "#") -> None:
    """Raise SchemaError when a schema uses keywords or formats outside the supported subset."""
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise SchemaError(f"{path}: schema must be an object or boolean")
    unknown = set(schema) - SUPPORTED
    if unknown:
        raise SchemaError(f"{path}: unsupported keywords {sorted(unknown)}")
    if "format" in schema and schema["format"] not in {"date-time", "date", "uri"}:
        raise SchemaError(f"{path}: unsupported format {schema['format']!r}")
    for key in ("properties", "patternProperties", "$defs"):
        for name, sub in (schema.get(key) or {}).items():
            check_schema(sub, f"{path}/{key}/{name}")
    for key in ("items", "additionalProperties", "propertyNames", "not", "if", "then", "else"):
        if isinstance(schema.get(key), (dict, bool)):
            check_schema(schema[key], f"{path}/{key}")
    for key in ("oneOf", "anyOf", "allOf"):
        for index, sub in enumerate(schema.get(key) or []):
            check_schema(sub, f"{path}/{key}/{index}")


def _resolve(ref: str, root: dict):
    if not ref.startswith("#/"):
        raise SchemaError(f"only local $ref is supported, got {ref!r}")
    node = root
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def _errors(value, schema, root, path):
    if schema is True:
        return
    if schema is False:
        yield f"{path}: not allowed"
        return
    if "$ref" in schema:
        yield from _errors(value, _resolve(schema["$ref"], root), root, path)
    if "type" in schema:
        allowed = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(TYPES[name](value) for name in allowed):
            yield f"{path}: expected {' or '.join(allowed)}, got {type(value).__name__}"
            return
    if "enum" in schema and value not in schema["enum"]:
        yield f"{path}: {value!r} is not one of {schema['enum']}"
    if "const" in schema and value != schema["const"]:
        yield f"{path}: must be {schema['const']!r}"
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            yield f"{path}: shorter than {schema['minLength']}"
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            yield f"{path}: longer than {schema['maxLength']}"
        if "pattern" in schema and not re.search(schema["pattern"], value):
            yield f"{path}: {value!r} does not match {schema['pattern']}"
        if "format" in schema and not _format_ok(schema["format"], value):
            yield f"{path}: {value!r} is not a valid {schema['format']}"
    if TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            yield f"{path}: below minimum {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            yield f"{path}: above maximum {schema['maximum']}"
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            yield f"{path}: fewer than {schema['minItems']} items"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            yield f"{path}: more than {schema['maxItems']} items"
        if schema.get("uniqueItems"):
            seen = []
            for item in value:
                if item in seen:
                    yield f"{path}: duplicate item {item!r}"
                    break
                seen.append(item)
        if "items" in schema:
            for index, item in enumerate(value):
                yield from _errors(item, schema["items"], root, f"{path}/{index}")
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                yield f"{path}: missing required property {name!r}"
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            yield f"{path}: fewer than {schema['minProperties']} properties"
        properties = schema.get("properties", {})
        patterns = schema.get("patternProperties", {})
        for name, item in value.items():
            if "propertyNames" in schema:
                yield from _errors(name, schema["propertyNames"], root, f"{path}/{name}(name)")
            matched = False
            if name in properties:
                matched = True
                yield from _errors(item, properties[name], root, f"{path}/{name}")
            for pattern, sub in patterns.items():
                if re.search(pattern, name):
                    matched = True
                    yield from _errors(item, sub, root, f"{path}/{name}")
            if not matched and "additionalProperties" in schema:
                extra = schema["additionalProperties"]
                if extra is False:
                    yield f"{path}: unexpected property {name!r}"
                elif isinstance(extra, dict):
                    yield from _errors(item, extra, root, f"{path}/{name}")
    for sub in schema.get("allOf", []):
        yield from _errors(value, sub, root, path)
    if "anyOf" in schema and not any(not list(_errors(value, sub, root, path)) for sub in schema["anyOf"]):
        yield f"{path}: does not match any allowed shape"
    if "oneOf" in schema:
        matches = sum(1 for sub in schema["oneOf"] if not list(_errors(value, sub, root, path)))
        if matches != 1:
            yield f"{path}: must match exactly one allowed shape (matched {matches})"
    if "not" in schema and not list(_errors(value, schema["not"], root, path)):
        yield f"{path}: matches a forbidden shape"
    if "if" in schema:
        branch = "then" if not list(_errors(value, schema["if"], root, path)) else "else"
        if branch in schema:
            yield from _errors(value, schema[branch], root, path)


def validate(value, schema) -> list[str]:
    """Return a list of human-readable errors; empty means valid."""
    check_schema(schema)
    return list(_errors(value, schema, schema, "$"))
