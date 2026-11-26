import pytest

from scripts.jsonschema_lite import SchemaError, check_schema, validate


def test_types_required_and_additional_properties():
    schema = {"type": "object", "required": ["a"], "additionalProperties": False,
              "properties": {"a": {"type": "integer", "minimum": 1, "maximum": 3}}}
    assert validate({"a": 2}, schema) == []
    errors = validate({"b": 1}, schema)
    assert any("missing required property 'a'" in e for e in errors)
    assert any("unexpected property 'b'" in e for e in errors)
    assert validate({"a": True}, schema)  # booleans are not integers
    assert validate({"a": 0}, schema) and validate({"a": 4}, schema)


def test_strings_arrays_enum_const_and_formats():
    schema = {"type": "array", "minItems": 1, "maxItems": 2, "uniqueItems": True,
              "items": {"type": "string", "pattern": "^L-", "minLength": 3, "maxLength": 5}}
    assert validate(["L-1"], schema) == []
    assert validate([], schema)
    assert validate(["L-1", "L-1"], schema)
    assert validate(["L-1", "L-2", "L-3"], schema)
    assert validate(["X-1"], schema)
    assert validate(["L-123456"], schema)
    assert validate("x", {"enum": ["a"]}) and validate("x", {"const": "a"})
    assert validate("2026-11-26T10:00:00Z", {"type": "string", "format": "date-time"}) == []
    assert validate("yesterday", {"type": "string", "format": "date-time"})
    assert validate("2026-11-26", {"type": "string", "format": "date"}) == []
    assert validate("26.11.2026", {"type": "string", "format": "date"})
    assert validate("https://x.io/a", {"type": "string", "format": "uri"}) == []
    assert validate("x.io", {"type": "string", "format": "uri"})


def test_composition_ref_and_conditionals():
    schema = {
        "$defs": {"id": {"type": "string", "pattern": "^L-"}},
        "type": "object",
        "properties": {"id": {"$ref": "#/$defs/id"}, "n": {"oneOf": [{"type": "null"}, {"type": "integer"}]}},
        "patternProperties": {"^x-": {"type": "boolean"}},
        "propertyNames": {"pattern": "^[a-z-]+$"},
        "minProperties": 1,
        "allOf": [{"if": {"properties": {"id": {"const": "L-0"}}}, "then": {"required": ["n"]}}],
        "anyOf": [{"required": ["id"]}, {"required": ["n"]}],
        "not": {"required": ["forbidden"]},
    }
    assert validate({"id": "L-1"}, schema) == []
    assert validate({"id": "Q"}, schema)
    assert validate({"id": "L-0"}, schema)  # then-branch requires n
    assert validate({"id": "L-1", "x-flag": "no"}, schema)
    assert validate({"id": "L-1", "Bad": 1}, schema)
    assert validate({}, schema)
    assert validate({"id": "L-1", "forbidden": 1}, schema)
    assert validate({"n": "a"}, {"properties": {"n": {"oneOf": [{"type": "string"}, {"minLength": 0}]}}})


def test_else_branch_and_boolean_schemas():
    schema = {"if": {"type": "string"}, "then": {"minLength": 2}, "else": {"type": "integer"}}
    assert validate("ab", schema) == [] and validate("a", schema)
    assert validate(3, schema) == [] and validate(3.5, schema)
    assert validate(1, True) == []
    assert validate(1, {"items": False, "type": "integer"}) == []
    assert validate({"a": 1}, {"additionalProperties": False})


def test_check_schema_rejects_unsupported_keywords_and_refs():
    with pytest.raises(SchemaError):
        check_schema({"type": "object", "dependentRequired": {}})
    with pytest.raises(SchemaError):
        check_schema({"type": "string", "format": "email"})
    with pytest.raises(SchemaError):
        check_schema({"properties": {"a": []}})
    with pytest.raises(SchemaError):
        validate(1, {"$ref": "other.json#/x"})
    check_schema({"oneOf": [True, {"not": {"type": "null"}}], "items": {"type": "string"}})
