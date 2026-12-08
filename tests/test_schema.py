# SPDX-License-Identifier: AGPL-3.0-or-later
"""The validator (hivesos/schema.py) and the record schemas derived from HIVESOS.md section 7."""
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from hivesos import schema, specgen

ROOT = Path(__file__).resolve().parent.parent
SPEC = (ROOT / "HIVESOS.md").read_text(encoding="utf-8")
SCHEMAS = specgen.build_schemas(SPEC)  # {filename: document}


def errs(doc, instance, **kw):
    return schema.validate(instance, doc, **kw)


class ValidatorTypeTests(unittest.TestCase):
    def test_integer_is_not_a_boolean_and_not_a_float(self) -> None:
        s = {"type": "integer"}
        self.assertEqual(errs(s, 3), [])
        self.assertTrue(errs(s, True))
        self.assertTrue(errs(s, 1.0))  # stricter than JSON Schema, which accepts 1.0: floats are banned everywhere

    def test_any_float_is_rejected_even_without_a_type(self) -> None:
        self.assertTrue(errs({}, {"a": [0.5]}))

    def test_string_boolean_null_and_type_lists(self) -> None:
        self.assertEqual(errs({"type": "string"}, "x"), [])
        self.assertTrue(errs({"type": "string"}, 1))
        self.assertEqual(errs({"type": "boolean"}, False), [])
        self.assertTrue(errs({"type": "boolean"}, 0))
        self.assertEqual(errs({"type": ["integer", "null"]}, None), [])
        self.assertTrue(errs({"type": ["integer", "null"]}, "x"))

    def test_number_type_is_not_supported(self) -> None:
        with self.assertRaises(schema.SchemaError):
            errs({"type": "number"}, 1)


class ValidatorKeywordTests(unittest.TestCase):
    def test_object_required_properties_and_additional(self) -> None:
        s = {"type": "object", "required": ["a"], "properties": {"a": {"type": "integer"}}, "additionalProperties": False}
        self.assertEqual(errs(s, {"a": 1}), [])
        self.assertIn("$.a", errs(s, {"a": "x"})[0])
        self.assertIn("'a'", errs(s, {})[0])
        self.assertIn("'b'", errs(s, {"a": 1, "b": 2})[0])
        t = {"type": "object", "additionalProperties": {"type": "string"}}
        self.assertEqual(errs(t, {"k": "v"}), [])
        self.assertTrue(errs(t, {"k": 1}))

    def test_enum_const_pattern_length(self) -> None:
        self.assertTrue(errs({"enum": ["a", "b"]}, "c"))
        self.assertEqual(errs({"enum": ["a", "b"]}, "b"), [])
        self.assertTrue(errs({"const": 1}, 2))
        self.assertTrue(errs({"enum": [1]}, True))  # True == 1 in Python, not in JSON
        self.assertEqual(errs({"pattern": "ab"}, "xaby"), [])  # unanchored, as in JSON Schema
        self.assertTrue(errs({"pattern": "^ab$"}, "xaby"))
        self.assertTrue(errs({"type": "string", "minLength": 2}, "a"))
        self.assertEqual(errs({"type": "string", "minLength": 2}, "ab"), [])

    def test_arrays_and_ranges(self) -> None:
        s = {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 10}, "minItems": 1, "uniqueItems": True}
        self.assertEqual(errs(s, [1, 2]), [])
        self.assertEqual(errs(s, [0]), [])
        self.assertEqual(errs(s, [10]), [])  # both bounds are inclusive
        self.assertTrue(errs(s, []))
        self.assertTrue(errs(s, [1, 1]))
        self.assertTrue(errs(s, [11]))
        self.assertTrue(errs(s, [-1]))
        self.assertEqual(errs({"type": "array", "uniqueItems": True}, [1, True]), [])  # 1 and true are different values in JSON
        self.assertTrue(errs({"type": "array", "uniqueItems": True}, [{"a": 1}, {"a": 1}]))

    def test_unknown_keywords_fail_closed_but_annotations_are_ignored(self) -> None:
        with self.assertRaises(schema.SchemaError):
            errs({"oneOf": []}, 1)
        self.assertEqual(errs({"title": "t", "description": "d", "$comment": "c", "x-anything": 1, "$schema": "s", "$defs": {}}, 1), [])

    def test_refs_local_cross_file_and_missing(self) -> None:
        s = {"$defs": {"n": {"type": "integer"}}, "properties": {"a": {"$ref": "#/$defs/n"}}}
        self.assertTrue(errs(s, {"a": "x"}))
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "c.schema.json").write_text(json.dumps({"$defs": {"id": {"type": "string", "pattern": "^a$"}}}), encoding="utf-8")
            r = {"$ref": "c.schema.json#/$defs/id"}
            self.assertEqual(errs(r, "a", schema_dir=Path(tmp)), [])
            self.assertTrue(errs(r, "b", schema_dir=Path(tmp)))
            with self.assertRaises(schema.SchemaError):
                errs({"$ref": "c.schema.json#/$defs/missing"}, "a", schema_dir=Path(tmp))
            inner = Path(tmp, "inner")
            inner.mkdir()
            Path(tmp, "escape.schema.json").write_text("{}", encoding="utf-8")  # exists, so only the name rule can refuse it
            for bad in ("../escape.schema.json#/", "sub/x.schema.json#/", "/etc/x.schema.json#/", "http://x/y.schema.json#/"):
                with self.assertRaises(schema.SchemaError, msg=bad):
                    errs({"$ref": bad}, "a", schema_dir=inner)


# ---- record schemas ----

def sample(doc, base):
    """Smallest valid instance of a schema, built from the schema itself."""
    if "$ref" in doc:
        return sample(schema.resolve(doc["$ref"], base), base)
    if "const" in doc:
        return doc["const"]
    if "enum" in doc:
        return doc["enum"][0]
    t = doc.get("type")
    t = [x for x in (t if isinstance(t, list) else [t]) if x != "null"][0]
    if t == "string":
        return {specgen.SHA256_PATTERN: "0" * 64, specgen.TIMESTAMP_PATTERN: "2026-12-02T00:00:00Z",
                specgen.ID_PATTERN: "id-1"}.get(doc.get("pattern"), "text")
    if t == "integer":
        return doc.get("minimum", 0)
    if t == "boolean":
        return True
    if t == "array":
        return [sample(doc["items"], base)] if "items" in doc else []
    return {k: sample(doc["properties"][k], base) for k in doc.get("required", [])}


class RecordSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.records = {n: d for n, d in SCHEMAS.items() if n != "common.schema.json"}

    def test_files_match_the_layout_list_in_section_11(self) -> None:
        layout = re.search(r"schemas/\{([^}]+)\}\.schema\.json", SPEC).group(1).split(",")
        self.assertEqual(sorted(n.removesuffix(".schema.json") for n in self.records), sorted(layout))
        self.assertEqual(len(layout), 11)

    def test_committed_files_equal_the_generated_ones(self) -> None:
        for name, doc in SCHEMAS.items():
            on_disk = (ROOT / "schemas" / name).read_bytes()
            self.assertEqual(on_disk, specgen.as_json(doc).encode("utf-8"), name)
            self.assertNotIn(b"\r", on_disk)

    def test_every_spec_field_is_a_required_property(self) -> None:
        rows = specgen.parse_records(SPEC)
        self.assertEqual(len(rows), 11)
        for record, phrases in rows.items():
            doc = self.records[specgen.RECORD_FILES[record] + ".schema.json"]
            self.assertEqual(doc["x-spec-fields"], phrases, record)
            for p in phrases:
                key = specgen.field_key(p)
                self.assertIn(key, doc["properties"], f"{record}: {p}")
                if "where applicable" in p:
                    self.assertNotIn(key, doc["required"], f"{record}: {p}")
                else:
                    self.assertIn(key, doc["required"], f"{record}: {p}")

    def test_shared_metadata_is_on_every_record(self) -> None:
        meta = {"schema_version", "record_type", "root_id", "round", "snapshot_sha256", "created_at",
                "producer_invocation", "actual_model", "actual_effort", "references"}
        for name, doc in self.records.items():
            self.assertTrue(meta <= set(doc["required"]), name)
            self.assertEqual(doc["properties"]["record_type"], {"const": name.removesuffix(".schema.json")})

    def test_a_sample_of_every_record_validates_and_dispatches(self) -> None:
        for name, doc in self.records.items():
            inst = sample(doc, ROOT / "schemas")
            self.assertEqual(errs(doc, inst, schema_dir=ROOT / "schemas"), [], name)
            self.assertEqual(schema.validate_record(inst), [], name)

    def test_removing_any_required_field_is_rejected_by_name(self) -> None:
        for name, doc in self.records.items():
            inst = sample(doc, ROOT / "schemas")
            for key in doc["required"]:
                bad = copy.deepcopy(inst)
                del bad[key]
                found = schema.validate_record(bad)
                self.assertTrue(any(f"'{key}'" in e for e in found), f"{name}: {key}")

    def test_an_unknown_field_or_wrong_record_type_is_rejected(self) -> None:
        doc = self.records["finding.schema.json"]
        inst = sample(doc, ROOT / "schemas")
        self.assertTrue(schema.validate_record({**inst, "extra": 1}))
        self.assertTrue(schema.validate_record({**inst, "record_type": "nonsense"}))
        self.assertTrue(schema.validate_record({**inst, "record_type": "common"}))
        self.assertTrue(schema.validate_record({**inst, "record_type": "../finding"}))
        self.assertTrue(schema.validate_record({k: v for k, v in inst.items() if k != "record_type"}))
        self.assertTrue(schema.validate_record([]))

    def test_metadata_formats_are_enforced(self) -> None:
        inst = sample(self.records["task.schema.json"], ROOT / "schemas")
        for key, bad in (("snapshot_sha256", "abc"), ("created_at", "2026-12-02 00:00:00"), ("round", 4), ("round", 0),
                         ("schema_version", 2), ("root_id", "has space")):
            self.assertTrue(schema.validate_record({**inst, key: bad}), key)
        for key in ("round", "producer_invocation", "actual_model", "actual_effort"):
            self.assertEqual(schema.validate_record({**inst, key: None}), [], key)

    def test_enums_come_from_the_spec(self) -> None:
        def enum(file, key):
            return self.records[file]["properties"][key]["enum"]
        self.assertEqual(enum("finding.schema.json", "type"), ["gap", "defect", "risk", "optimization"])
        self.assertEqual(enum("calculation.schema.json", "label"), ["verified", "sourced", "unknown"])
        self.assertEqual(enum("api-reference.schema.json", "verdict"), ["matches", "differs", "unavailable"])
        self.assertEqual(enum("scan-record.schema.json", "verifier_comparison_result"), ["within", "outside", "unchanged-unexplained"])
        verdicts = re.search(r"Judge verdict enum: ([^.]+)\.", SPEC).group(1)
        self.assertEqual(enum("verdict.schema.json", "decision"), re.findall(r"`([a-z-]+)`", verdicts))

    def test_typed_fields(self) -> None:
        p = lambda f, k: self.records[f]["properties"][k]  # noqa: E731
        self.assertEqual(p("eval.schema.json", "mandatory_flag"), {"type": "boolean"})
        self.assertEqual(p("evidence.schema.json", "exit_code_where_applicable".replace("_where_applicable", "")), {"type": ["integer", "null"]})
        self.assertEqual(p("work-package.schema.json", "locked_eval_hashes")["items"], {"$ref": "common.schema.json#/$defs/sha256"})
        self.assertEqual(p("verdict.schema.json", "score_per_criterion")["items"], {"type": "integer", "minimum": 0, "maximum": 10})
        searches = p("scan-record.schema.json", "searches_run")["items"]
        self.assertEqual(searches["properties"]["result_count"], {"type": "integer", "minimum": 0})
        sha = {"$ref": "common.schema.json#/$defs/sha256"}
        for f, k in (("eval.schema.json", "approval_lock_hash"), ("api-reference.schema.json", "content_sha_256"),
                     ("evidence.schema.json", "raw_output_screenshot_source_hash"), ("calculation.schema.json", "raw_output_hash")):
            self.assertEqual(p(f, k), sha, f"{f} {k}")
        self.assertEqual(p("evidence.schema.json", "timestamp"), {"$ref": "common.schema.json#/$defs/timestamp"})

    def test_the_scan_record_checks_reach_the_work_package(self) -> None:
        self.assertIn("scan_record_id", self.records["work-package.schema.json"]["required"])


class GeneratorFailsLoudlyTests(unittest.TestCase):
    def test_unknown_or_missing_records_in_the_spec_table_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            specgen.parse_records(SPEC.replace("| Scan record |", "| Surprise record |", 1))
        with self.assertRaises(ValueError):
            specgen.parse_records(SPEC.replace("| Record | Required fields beyond shared metadata |", "| Rec | Fields |", 1))

    def test_a_changed_shared_metadata_sentence_stops_generation(self) -> None:
        with self.assertRaises(ValueError):
            specgen.build_schemas(SPEC.replace("actual model/effort, and references", "actual model/effort", 1))

    def test_a_field_that_repeats_a_shared_or_earlier_field_is_rejected(self) -> None:
        for old, new in (("| Task | user objective,", "| Task | round, user objective,"),
                         ("| Task | user objective,", "| Task | user objective, user objective,")):
            with self.assertRaises(ValueError, msg=new):
                specgen.build_schemas(SPEC.replace(old, new, 1))

    def test_phrase_splitting_respects_parentheses_and_backticks(self) -> None:
        got = specgen.split_phrases("a, label (`x`, `y`), searches run (pattern, scope), b")
        self.assertEqual(got, ["a", "label (`x`, `y`)", "searches run (pattern, scope)", "b"])


if __name__ == "__main__":
    unittest.main()
