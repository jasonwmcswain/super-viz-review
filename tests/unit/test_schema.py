"""Unit tests for vizreview.schema strict validation and DAG checks."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from vizreview.errors import PayloadInputError, SchemaValidationError
from vizreview.schema import (
    collect_block_ids,
    parse_strict_json,
    validate_feedback,
    validate_payload,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def _load(rel: str) -> Any:
    return parse_strict_json((FIXTURES / rel).read_text(encoding="utf-8"))


class TestStrictJsonParsing:
    def test_rejects_nan_fixture(self) -> None:
        raw = (FIXTURES / "invalid/nan_value.payload.json").read_text(encoding="utf-8")
        with pytest.raises(PayloadInputError, match=r"NaN|constant"):
            parse_strict_json(raw)

    def test_rejects_infinity(self) -> None:
        with pytest.raises(PayloadInputError):
            parse_strict_json('{"a": Infinity}')

    def test_rejects_malformed_json(self) -> None:
        with pytest.raises(PayloadInputError):
            parse_strict_json("{not json")


class TestPayloadValidation:
    @pytest.mark.parametrize(
        "fixture_path,expected_stage",
        [
            ("valid/brainstorm.payload.json", "brainstorm"),
            ("valid/architecture.payload.json", "architecture"),
            ("valid/plan.payload.json", "plan"),
            ("session/2026-12-29-auth-refactor/r1.payload.json", "architecture"),
            ("session/2026-12-29-auth-refactor/r2.payload.json", "architecture"),
        ],
    )
    def test_valid_golden_payloads_pass(self, fixture_path: str, expected_stage: str) -> None:
        data = _load(fixture_path)
        payload = validate_payload(data)
        assert payload.stage == expected_stage
        assert payload.schema_version == "1.0"

    def test_rejects_bad_block_id(self) -> None:
        data = _load("invalid/bad_id.payload.json")
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_payload(data)
        codes = {issue.code for issue in exc_info.value.issues}
        assert "invalid_id" in codes

    def test_rejects_unknown_field(self) -> None:
        data = _load("invalid/unknown_field.payload.json")
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_payload(data)
        assert any(
            i.code == "unknown_field" and "unexpected_extra" in i.path
            for i in exc_info.value.issues
        )

    def test_rejects_duplicate_block_ids(self) -> None:
        data = _load("invalid/duplicate_id.payload.json")
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_payload(data)
        assert any(i.code == "duplicate_id" for i in exc_info.value.issues)

    def test_rejects_cyclic_task_dependencies(self) -> None:
        data = _load("invalid/cyclic_depends_on.payload.json")
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_payload(data)
        assert any(i.code == "dependency_cycle" for i in exc_info.value.issues)

    def test_rejects_missing_task_dependency(self) -> None:
        data = _load("invalid/missing_dep.payload.json")
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_payload(data)
        assert any(i.code == "missing_dependency" for i in exc_info.value.issues)

    def test_rejects_bool_as_round_int(self) -> None:
        data = _load("valid/architecture.payload.json")
        data["round"] = True
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_payload(data)
        assert any(i.path == "$.round" for i in exc_info.value.issues)

    def test_validates_resolutions_against_prev_payload(self) -> None:
        r1 = _load("session/2026-12-29-auth-refactor/r1.payload.json")
        r2 = _load("session/2026-12-29-auth-refactor/r2.payload.json")
        validate_payload(r2, prev_payload=r1)

        bad_r2 = copy.deepcopy(r2)
        bad_r2["resolutions"][0]["prior_block_id"] = "comp-nonexistent"
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_payload(bad_r2, prev_payload=r1)
        assert any(i.code == "unknown_prior_block_id" for i in exc_info.value.issues)

    def test_collect_block_ids_covers_all_stages(self) -> None:
        bs = _load("valid/brainstorm.payload.json")
        assert {"dg-token-strategy", "opt-jwt-sqlite", "opt-opaque-sqlite", "q-mobile-ttl"} == (
            collect_block_ids(bs)
        )
        arch = _load("valid/architecture.payload.json")
        assert {"diag-auth-flow", "comp-session-store", "inv-api-headers"} == (
            collect_block_ids(arch)
        )
        plan = _load("valid/plan.payload.json")
        assert {
            "wave-1",
            "wave-2",
            "task-1",
            "task-2",
            "task-3",
            "gate-lint",
            "gate-test",
        } == collect_block_ids(plan)


class TestFeedbackValidation:
    def test_valid_golden_feedback_passes(self) -> None:
        bs = _load("valid/brainstorm.payload.json")
        fb = _load("valid/feedback.json")
        parsed = validate_feedback(fb, payload=bs)
        assert parsed.decision == "revise"
        assert parsed.selections["dg-token-strategy"] == ["opt-jwt-sqlite"]

    def test_rejects_bad_timestamp(self) -> None:
        fb = _load("valid/feedback.json")
        fb["submitted_at"] = "2026-02-31T12:00:00Z"
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_feedback(fb)
        assert any(i.path == "$.submitted_at" for i in exc_info.value.issues)

    def test_rejects_multiple_selections_for_single_mode(self) -> None:
        bs = _load("valid/brainstorm.payload.json")
        fb = _load("valid/feedback.json")
        fb["selections"]["dg-token-strategy"] = ["opt-jwt-sqlite", "opt-opaque-sqlite"]
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_feedback(fb, payload=bs)
        assert any(i.code == "invalid_selection_count" for i in exc_info.value.issues)

    def test_rejects_unknown_annotation_block_id(self) -> None:
        bs = _load("valid/brainstorm.payload.json")
        fb = _load("valid/feedback.json")
        fb["annotations"].append({"block_id": "missing-block", "status": "revise", "comment": "x"})
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_feedback(fb, payload=bs)
        assert any(i.code == "unknown_block_id" for i in exc_info.value.issues)

    def test_rejects_mismatched_review_id_or_round(self) -> None:
        bs = _load("valid/brainstorm.payload.json")
        fb = _load("valid/feedback.json")
        fb["round"] = 99
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_feedback(fb, payload=bs)
        assert any(i.code == "round_mismatch" for i in exc_info.value.issues)

    def test_rejects_unknown_feedback_field(self) -> None:
        fb = json.loads((FIXTURES / "valid/feedback.json").read_text(encoding="utf-8"))
        fb["extra"] = 1
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_feedback(fb)
        assert any(i.code == "unknown_field" for i in exc_info.value.issues)

    def test_rejects_trailing_newline_in_block_id_and_timestamp(self) -> None:
        arch = _load("valid/architecture.payload.json")
        arch["body"]["components"][0]["id"] = "comp-session-store\n"
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_payload(arch)
        assert any(i.code == "invalid_id" for i in exc_info.value.issues)

        fb = _load("valid/feedback.json")
        fb["submitted_at"] = "2026-12-29T07:45:12Z\n"
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_feedback(fb)
        assert any(i.code == "invalid_timestamp" for i in exc_info.value.issues)

    def test_rejects_selections_and_answers_on_non_brainstorm_stage(self) -> None:
        arch = _load("valid/architecture.payload.json")
        fb = {
            "schema_version": "1.0",
            "review_id": arch["review_id"],
            "round": arch["round"],
            "decision": "approve",
            "submitted_at": "2026-12-29T08:00:00Z",
            "selections": {"dg-fake": ["opt-fake"]},
            "question_answers": {"q-fake": "nope"},
            "annotations": [],
            "global_comment": "",
        }
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_feedback(fb, payload=arch)
        codes = {i.code for i in exc_info.value.issues}
        assert "unexpected_selection" in codes
        assert "unexpected_question_answer" in codes

    def test_rejects_duplicate_selection_options_and_duplicate_annotations(self) -> None:
        bs = _load("valid/brainstorm.payload.json")
        bs["body"]["decision_groups"][0]["selection_mode"] = "multi"
        fb = _load("valid/feedback.json")
        fb["selections"]["dg-token-strategy"] = ["opt-jwt-sqlite", "opt-jwt-sqlite"]
        fb["annotations"].append(
            {"block_id": "opt-jwt-sqlite", "status": "approve", "comment": "duplicate"}
        )
        with pytest.raises(SchemaValidationError) as exc_info:
            validate_feedback(fb, payload=bs)
        codes = {i.code for i in exc_info.value.issues}
        assert "duplicate_selection" in codes
        assert "duplicate_annotation" in codes

    def test_feedback_json_schema_has_property_names(self) -> None:
        schema_path = Path(__file__).resolve().parents[2] / "schemas/feedback.v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        assert schema["properties"]["selections"].get("propertyNames") == {
            "$ref": "#/$defs/blockId"
        }
        assert schema["properties"]["question_answers"].get("propertyNames") == {
            "$ref": "#/$defs/blockId"
        }

    def test_companion_skill_metadata_and_bundled_schema(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        skill_dir = repo_root / "skills/visualized-review"
        skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        assert skill_md.startswith("---\n")
        frontmatter = skill_md.split("---\n", 2)[1]
        assert "name: visualized-review\n" in frontmatter
        assert "description:" in frontmatter
        bundled = (skill_dir / "references/payload.v1.schema.json").read_text(encoding="utf-8")
        canonical = (repo_root / "schemas/payload.v1.schema.json").read_text(encoding="utf-8")
        assert bundled == canonical
