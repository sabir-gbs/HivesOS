# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small JSON Schema validator for HivesOS records (HIVESOS.md sections 7 and 11), standard library only.

It implements a strict subset of JSON Schema draft 2020-12
(https://json-schema.org/draft/2020-12/json-schema-validation, read 2026-12-02) and fails closed:

- A keyword it does not implement raises SchemaError, so a schema never passes by being partly ignored.
  Annotations ($schema, $comment, title, description, default, examples, $defs and any "x-" key) are ignored.
- Floats are rejected everywhere, even 1.0 (the standard accepts 1.0 as an integer). Budgets and counts are
  exact (spec section 6), so a record may carry integers and strings only. There is no "number" type.
- Booleans are never integers, and True != 1 in enum, const and uniqueItems (Python's == would merge them).
- "pattern" is an unanchored search, as in the standard. Python's re and ECMA-262 differ in places, so the
  patterns in schemas/ stay inside the common subset: anchors, classes, groups and counted quantifiers.
- "$ref" is "#/pointer" in the same file or "name.schema.json#/pointer" in the schema directory. No other
  file name, path or URL is followed.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schemas"
TYPES = {"string", "integer", "boolean", "null", "object", "array"}
ANNOTATIONS = {"$schema", "$comment", "title", "description", "default", "examples", "$defs"}
APPLIED = {"$ref", "type", "enum", "const", "pattern", "minLength", "minimum", "maximum", "minItems",
           "uniqueItems", "items", "properties", "required", "additionalProperties"}
FILE_REF = re.compile(r"^[A-Za-z0-9._-]+\.schema\.json$")
RECORD_TYPE = re.compile(r"^[a-z]+(-[a-z]+)*$")


class SchemaError(Exception):
    """The schema itself is unusable (unsupported keyword, bad reference). Never a validation result."""


def _same(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return a == b


def _is(t: str, v: Any) -> bool:
    if t == "string":
        return isinstance(v, str)
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "null":
        return v is None
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    raise SchemaError(f"unsupported type {t!r}")


def _floats(v: Any, path: str, out: list[str]) -> None:
    if isinstance(v, float):
        out.append(f"{path}: floats are not allowed, use an integer or a string")
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _floats(x, f"{path}[{i}]", out)
    elif isinstance(v, dict):
        for k, x in v.items():
            _floats(x, f"{path}.{k}", out)


class _Ctx:
    def __init__(self, schema_dir: Path, root: Any) -> None:
        self.dir, self.root, self.files = schema_dir, root, {}

    def load(self, name: str) -> Any:
        if name not in self.files:
            path = self.dir / name
            if not path.is_file():
                raise SchemaError(f"schema file not found: {name}")
            self.files[name] = json.loads(path.read_text(encoding="utf-8"))
        return self.files[name]


def _pointer(doc: Any, fragment: str, ref: str) -> Any:
    if fragment in ("", "/"):
        return doc
    if not fragment.startswith("/"):
        raise SchemaError(f"unsupported reference {ref!r}")
    for tok in fragment[1:].split("/"):
        tok = tok.replace("~1", "/").replace("~0", "~")
        if not isinstance(doc, dict) or tok not in doc:
            raise SchemaError(f"reference not found: {ref!r}")
        doc = doc[tok]
    return doc


def resolve(ref: str, schema_dir: Path | None = None, root: Any = None) -> Any:
    """Return the schema a $ref points to. A bare '#/...' needs the document it appears in as root."""
    ctx = _Ctx(schema_dir or SCHEMA_DIR, root)
    return _resolve(ref, ctx)[0]


def _resolve(ref: str, ctx: _Ctx) -> tuple[Any, _Ctx]:
    name, _, fragment = ref.partition("#")
    if not name:
        return _pointer(ctx.root, fragment, ref), ctx
    if not FILE_REF.match(name):
        raise SchemaError(f"unsupported reference {ref!r}")
    doc = ctx.load(name)
    sub = _Ctx(ctx.dir, doc)
    sub.files = ctx.files
    return _pointer(doc, fragment, ref), sub


def _check(v: Any, s: Any, path: str, ctx: _Ctx, out: list[str]) -> None:
    if s is True:
        return
    if s is False:
        out.append(f"{path}: no value is allowed here")
        return
    if not isinstance(s, dict):
        raise SchemaError(f"a schema must be an object or a boolean, got {type(s).__name__}")
    for k in s:
        if k not in APPLIED and k not in ANNOTATIONS and not k.startswith("x-"):
            raise SchemaError(f"unsupported keyword {k!r}")
    if "$ref" in s:
        target, sub = _resolve(s["$ref"], ctx)
        _check(v, target, path, sub, out)
    if "type" in s:
        types = s["type"] if isinstance(s["type"], list) else [s["type"]]
        if not types or any(t not in TYPES for t in types):
            raise SchemaError(f"unsupported type {s['type']!r}")
        if not any(_is(t, v) for t in types):
            out.append(f"{path}: expected {' or '.join(types)}, got {type(v).__name__}")
            return
    if "enum" in s and not any(_same(v, e) for e in s["enum"]):
        out.append(f"{path}: {v!r} is not one of {s['enum']!r}")
    if "const" in s and not _same(v, s["const"]):
        out.append(f"{path}: expected the constant {s['const']!r}")
    if isinstance(v, str):
        if "pattern" in s:
            try:
                matched = re.search(s["pattern"], v) is not None
            except re.error as e:
                raise SchemaError(f"bad pattern {s['pattern']!r}: {e}") from e
            if not matched:
                out.append(f"{path}: {v!r} does not match {s['pattern']!r}")
        if "minLength" in s and len(v) < s["minLength"]:
            out.append(f"{path}: shorter than {s['minLength']}")
    if isinstance(v, int) and not isinstance(v, bool):
        if "minimum" in s and v < s["minimum"]:
            out.append(f"{path}: {v} is below {s['minimum']}")
        if "maximum" in s and v > s["maximum"]:
            out.append(f"{path}: {v} is above {s['maximum']}")
    if isinstance(v, list):
        if "minItems" in s and len(v) < s["minItems"]:
            out.append(f"{path}: fewer than {s['minItems']} items")
        if s.get("uniqueItems") and any(_same(a, b) for i, a in enumerate(v) for b in v[i + 1:]):
            out.append(f"{path}: items are not unique")
        if "items" in s:
            for i, x in enumerate(v):
                _check(x, s["items"], f"{path}[{i}]", ctx, out)
    if isinstance(v, dict):
        for k in s.get("required", []):
            if k not in v:
                out.append(f"{path}: missing required property '{k}'")
        props = s.get("properties", {})
        for k, sub in props.items():
            if k in v:
                _check(v[k], sub, f"{path}.{k}", ctx, out)
        if "additionalProperties" in s:
            for k in v:
                if k not in props:
                    if s["additionalProperties"] is False:
                        out.append(f"{path}: unexpected property '{k}'")
                    else:
                        _check(v[k], s["additionalProperties"], f"{path}.{k}", ctx, out)


def validate(instance: Any, schema_doc: Any, *, schema_dir: Path | None = None) -> list[str]:
    """Return every violation as '$.path: message'. An empty list means the instance is valid."""
    out: list[str] = []
    _floats(instance, "$", out)
    _check(instance, schema_doc, "$", _Ctx(schema_dir or SCHEMA_DIR, schema_doc), out)
    return out


def validate_record(instance: Any, *, schema_dir: Path | None = None) -> list[str]:
    """Pick the schema from the record's own record_type and validate against it."""
    d = schema_dir or SCHEMA_DIR
    if not isinstance(instance, dict):
        return ["$: a record must be an object"]
    if "record_type" not in instance:
        return ["$: missing required property 'record_type'"]
    kind = instance["record_type"]
    if not isinstance(kind, str) or not RECORD_TYPE.match(kind) or kind == "common":
        return [f"$: unknown record_type {kind!r}"]
    path = d / f"{kind}.schema.json"
    if not path.is_file():
        return [f"$: unknown record_type {kind!r}"]
    return validate(instance, json.loads(path.read_text(encoding="utf-8")), schema_dir=d)
