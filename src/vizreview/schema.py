"""Zero-dependency strict v1 validator for ReviewPayload and ReviewFeedback."""

from __future__ import annotations

import re
from collections import deque
from datetime import datetime
from typing import Any, cast

from vizreview.errors import (
    SchemaValidationError,
    ValidationIssue,
    parse_strict_json,
)
from vizreview.types import (
    Annotation,
    AnnotationStatus,
    ArchitectureBody,
    BrainstormBody,
    ChangeType,
    Component,
    ComponentFile,
    Decision,
    DecisionGroup,
    DecisionOption,
    Diagram,
    EffortLevel,
    EstimateSize,
    GitContext,
    GlobalGate,
    Invariant,
    OpenQuestion,
    PlanBody,
    PlanTask,
    PlanWave,
    Resolution,
    ResolutionAction,
    ReviewBody,
    ReviewFeedback,
    ReviewPayload,
    SelectionMode,
    Stage,
)

__all__ = [
    "BLOCK_ID_RE",
    "collect_block_ids",
    "parse_strict_json",
    "validate_feedback",
    "validate_payload",
]

BLOCK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}\Z")
UTC_RFC3339_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")

STAGES: frozenset[str] = frozenset({"brainstorm", "architecture", "plan"})
SELECTION_MODES: frozenset[str] = frozenset({"single", "multi"})
EFFORT_LEVELS: frozenset[str] = frozenset({"low", "medium", "high"})
CHANGE_TYPES: frozenset[str] = frozenset({"unchanged", "modified", "added", "removed"})
ESTIMATE_SIZES: frozenset[str] = frozenset({"XS", "S", "M", "L", "XL"})
RESOLUTION_ACTIONS: frozenset[str] = frozenset({"accepted", "adapted", "pushed_back"})
DECISIONS: frozenset[str] = frozenset({"approve", "revise", "reject"})
ANNOTATION_STATUSES: frozenset[str] = frozenset({"approve", "revise", "reject", "question"})


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_unknown_keys(
    obj: dict[str, Any],
    allowed: frozenset[str],
    path: str,
    issues: list[ValidationIssue],
) -> None:
    for key in sorted(obj.keys()):
        if key not in allowed:
            issues.append(
                ValidationIssue(
                    path=f"{path}.{key}",
                    code="unknown_field",
                    message=f"Unknown field '{key}' is not allowed in schema v1.0",
                )
            )


def _req_str(
    obj: dict[str, Any],
    key: str,
    path: str,
    issues: list[ValidationIssue],
    *,
    non_empty: bool = False,
) -> str:
    field_path = f"{path}.{key}"
    if key not in obj:
        issues.append(ValidationIssue(field_path, "missing_field", f"Missing required '{key}'"))
        return ""
    val = obj[key]
    if not isinstance(val, str):
        issues.append(ValidationIssue(field_path, "invalid_type", f"Expected string for '{key}'"))
        return ""
    if non_empty and not val:
        issues.append(ValidationIssue(field_path, "empty_string", f"'{key}' must not be empty"))
    return str(val)


def _req_enum(
    obj: dict[str, Any],
    key: str,
    allowed: frozenset[str],
    path: str,
    issues: list[ValidationIssue],
) -> str:
    val = _req_str(obj, key, path, issues, non_empty=True)
    if val and val not in allowed:
        opts = ", ".join(sorted(allowed))
        issues.append(
            ValidationIssue(
                f"{path}.{key}",
                "invalid_enum",
                f"Invalid value '{val}'; expected one of: {opts}",
            )
        )
    return val


def _req_block_id(
    obj: dict[str, Any],
    key: str,
    path: str,
    issues: list[ValidationIssue],
    *,
    seen_ids: set[str] | None = None,
) -> str:
    val = _req_str(obj, key, path, issues, non_empty=True)
    if not val:
        return ""
    if not BLOCK_ID_RE.match(val):
        issues.append(
            ValidationIssue(
                f"{path}.{key}",
                "invalid_id",
                f"ID '{val}' must match {BLOCK_ID_RE.pattern}",
            )
        )
        return val
    if seen_ids is not None:
        if val in seen_ids:
            issues.append(
                ValidationIssue(
                    f"{path}.{key}",
                    "duplicate_id",
                    f"Duplicate block ID '{val}'",
                )
            )
        else:
            seen_ids.add(val)
    return val


def _req_str_list(
    obj: dict[str, Any],
    key: str,
    path: str,
    issues: list[ValidationIssue],
    *,
    optional: bool = False,
    non_empty_items: bool = False,
) -> tuple[str, ...]:
    field_path = f"{path}.{key}"
    if key not in obj:
        if optional:
            return ()
        issues.append(ValidationIssue(field_path, "missing_field", f"Missing required '{key}'"))
        return ()
    val = obj[key]
    if not isinstance(val, list):
        issues.append(ValidationIssue(field_path, "invalid_type", f"Expected list for '{key}'"))
        return ()
    out: list[str] = []
    for idx, item in enumerate(val):
        item_path = f"{field_path}[{idx}]"
        if not isinstance(item, str):
            issues.append(ValidationIssue(item_path, "invalid_type", "Expected string"))
        elif non_empty_items and not item:
            issues.append(ValidationIssue(item_path, "empty_string", "String must not be empty"))
        else:
            out.append(item)
    return tuple(out)


def _validate_brainstorm_body(
    raw: Any,
    path: str,
    issues: list[ValidationIssue],
    seen_ids: set[str],
) -> BrainstormBody:
    if not isinstance(raw, dict):
        issues.append(ValidationIssue(path, "invalid_type", "body must be an object"))
        return BrainstormBody("", (), (), ())

    allowed = frozenset({"problem_statement", "constraints", "decision_groups", "open_questions"})
    _check_unknown_keys(raw, allowed, path, issues)

    problem = _req_str(raw, "problem_statement", path, issues, non_empty=True)
    constraints = _req_str_list(raw, "constraints", path, issues, non_empty_items=True)

    groups: list[DecisionGroup] = []
    raw_groups = raw.get("decision_groups")
    if "decision_groups" not in raw:
        issues.append(
            ValidationIssue(
                f"{path}.decision_groups", "missing_field", "Missing required 'decision_groups'"
            )
        )
    elif not isinstance(raw_groups, list) or len(raw_groups) == 0:
        issues.append(
            ValidationIssue(
                f"{path}.decision_groups",
                "invalid_value",
                "'decision_groups' must be a non-empty array",
            )
        )
    else:
        group_allowed = frozenset({"id", "title", "selection_mode", "options"})
        opt_allowed = frozenset(
            {"id", "title", "summary", "recommended", "effort", "pros", "cons", "tradeoffs"}
        )
        for g_idx, g in enumerate(raw_groups):
            g_path = f"{path}.decision_groups[{g_idx}]"
            if not isinstance(g, dict):
                issues.append(ValidationIssue(g_path, "invalid_type", "Expected object"))
                continue
            _check_unknown_keys(g, group_allowed, g_path, issues)
            g_id = _req_block_id(g, "id", g_path, issues, seen_ids=seen_ids)
            g_title = _req_str(g, "title", g_path, issues, non_empty=True)
            g_mode = _req_enum(g, "selection_mode", SELECTION_MODES, g_path, issues)

            opts: list[DecisionOption] = []
            raw_opts = g.get("options")
            if "options" not in g:
                issues.append(
                    ValidationIssue(f"{g_path}.options", "missing_field", "Missing 'options'")
                )
            elif not isinstance(raw_opts, list) or len(raw_opts) == 0:
                issues.append(
                    ValidationIssue(
                        f"{g_path}.options", "invalid_value", "'options' must be a non-empty array"
                    )
                )
            else:
                for o_idx, o in enumerate(raw_opts):
                    o_path = f"{g_path}.options[{o_idx}]"
                    if not isinstance(o, dict):
                        issues.append(ValidationIssue(o_path, "invalid_type", "Expected object"))
                        continue
                    _check_unknown_keys(o, opt_allowed, o_path, issues)
                    o_id = _req_block_id(o, "id", o_path, issues, seen_ids=seen_ids)
                    o_title = _req_str(o, "title", o_path, issues, non_empty=True)
                    o_summary = _req_str(o, "summary", o_path, issues)
                    o_pros = _req_str_list(o, "pros", o_path, issues)
                    o_cons = _req_str_list(o, "cons", o_path, issues)

                    o_rec = False
                    if "recommended" in o:
                        if isinstance(o["recommended"], bool):
                            o_rec = o["recommended"]
                        else:
                            issues.append(
                                ValidationIssue(
                                    f"{o_path}.recommended", "invalid_type", "Expected boolean"
                                )
                            )

                    o_effort: EffortLevel | None = None
                    if "effort" in o:
                        eff = _req_enum(o, "effort", EFFORT_LEVELS, o_path, issues)
                        if eff in EFFORT_LEVELS:
                            o_effort = cast(EffortLevel, eff)

                    o_tradeoffs: dict[str, str] = {}
                    if "tradeoffs" in o:
                        raw_tf = o["tradeoffs"]
                        if not isinstance(raw_tf, dict):
                            issues.append(
                                ValidationIssue(
                                    f"{o_path}.tradeoffs", "invalid_type", "Expected object"
                                )
                            )
                        else:
                            for tk, tv in raw_tf.items():
                                if not isinstance(tk, str) or not isinstance(tv, str):
                                    issues.append(
                                        ValidationIssue(
                                            f"{o_path}.tradeoffs.{tk}",
                                            "invalid_type",
                                            "Tradeoff keys and values must be strings",
                                        )
                                    )
                                else:
                                    o_tradeoffs[tk] = tv

                    opts.append(
                        DecisionOption(
                            id=o_id,
                            title=o_title,
                            summary=o_summary,
                            pros=o_pros,
                            cons=o_cons,
                            recommended=o_rec,
                            effort=o_effort,
                            tradeoffs=o_tradeoffs,
                        )
                    )

            mode_typed = cast(SelectionMode, g_mode) if g_mode in SELECTION_MODES else "single"
            groups.append(
                DecisionGroup(
                    id=g_id,
                    title=g_title,
                    selection_mode=mode_typed,
                    options=tuple(opts),
                )
            )

    questions: list[OpenQuestion] = []
    if "open_questions" in raw:
        raw_qs = raw["open_questions"]
        if not isinstance(raw_qs, list):
            issues.append(
                ValidationIssue(
                    f"{path}.open_questions", "invalid_type", "'open_questions' must be an array"
                )
            )
        else:
            q_allowed = frozenset({"id", "prompt", "default_answer"})
            for q_idx, q in enumerate(raw_qs):
                q_path = f"{path}.open_questions[{q_idx}]"
                if not isinstance(q, dict):
                    issues.append(ValidationIssue(q_path, "invalid_type", "Expected object"))
                    continue
                _check_unknown_keys(q, q_allowed, q_path, issues)
                q_id = _req_block_id(q, "id", q_path, issues, seen_ids=seen_ids)
                q_prompt = _req_str(q, "prompt", q_path, issues, non_empty=True)
                q_default = ""
                if "default_answer" in q:
                    q_default = _req_str(q, "default_answer", q_path, issues)
                questions.append(OpenQuestion(id=q_id, prompt=q_prompt, default_answer=q_default))

    return BrainstormBody(
        problem_statement=problem,
        constraints=constraints,
        decision_groups=tuple(groups),
        open_questions=tuple(questions),
    )


def _validate_architecture_body(
    raw: Any,
    path: str,
    issues: list[ValidationIssue],
    seen_ids: set[str],
) -> ArchitectureBody:
    if not isinstance(raw, dict):
        issues.append(ValidationIssue(path, "invalid_type", "body must be an object"))
        return ArchitectureBody((), (), ())

    allowed = frozenset({"diagrams", "components", "invariants"})
    _check_unknown_keys(raw, allowed, path, issues)

    diagrams: list[Diagram] = []
    if "diagrams" in raw:
        raw_diags = raw["diagrams"]
        if not isinstance(raw_diags, list):
            issues.append(ValidationIssue(f"{path}.diagrams", "invalid_type", "Expected array"))
        else:
            d_allowed = frozenset({"id", "title", "format", "source", "fallback_summary"})
            for idx, d in enumerate(raw_diags):
                d_path = f"{path}.diagrams[{idx}]"
                if not isinstance(d, dict):
                    issues.append(ValidationIssue(d_path, "invalid_type", "Expected object"))
                    continue
                _check_unknown_keys(d, d_allowed, d_path, issues)
                d_id = _req_block_id(d, "id", d_path, issues, seen_ids=seen_ids)
                d_title = _req_str(d, "title", d_path, issues, non_empty=True)
                _req_enum(d, "format", frozenset({"mermaid"}), d_path, issues)
                d_src = _req_str(d, "source", d_path, issues, non_empty=True)
                d_fb = _req_str(d, "fallback_summary", d_path, issues, non_empty=True)
                diagrams.append(
                    Diagram(
                        id=d_id,
                        title=d_title,
                        format="mermaid",
                        source=d_src,
                        fallback_summary=d_fb,
                    )
                )

    components: list[Component] = []
    raw_comps = raw.get("components")
    if "components" not in raw:
        issues.append(
            ValidationIssue(f"{path}.components", "missing_field", "Missing 'components'")
        )
    elif not isinstance(raw_comps, list) or len(raw_comps) == 0:
        issues.append(
            ValidationIssue(
                f"{path}.components", "invalid_value", "'components' must be a non-empty array"
            )
        )
    else:
        c_allowed = frozenset({"id", "name", "change_type", "baseline", "delta", "files", "risks"})
        f_allowed = frozenset({"path", "change"})
        for idx, c in enumerate(raw_comps):
            c_path = f"{path}.components[{idx}]"
            if not isinstance(c, dict):
                issues.append(ValidationIssue(c_path, "invalid_type", "Expected object"))
                continue
            _check_unknown_keys(c, c_allowed, c_path, issues)
            c_id = _req_block_id(c, "id", c_path, issues, seen_ids=seen_ids)
            c_name = _req_str(c, "name", c_path, issues, non_empty=True)
            c_change = _req_enum(c, "change_type", CHANGE_TYPES, c_path, issues)
            c_base = _req_str(c, "baseline", c_path, issues)
            c_delta = _req_str(c, "delta", c_path, issues)
            c_risks = _req_str_list(c, "risks", c_path, issues, optional=True)

            files: list[ComponentFile] = []
            raw_files = c.get("files")
            if "files" not in c:
                issues.append(
                    ValidationIssue(f"{c_path}.files", "missing_field", "Missing 'files'")
                )
            elif not isinstance(raw_files, list):
                issues.append(ValidationIssue(f"{c_path}.files", "invalid_type", "Expected array"))
            else:
                for f_idx, f_item in enumerate(raw_files):
                    f_path = f"{c_path}.files[{f_idx}]"
                    if not isinstance(f_item, dict):
                        issues.append(ValidationIssue(f_path, "invalid_type", "Expected object"))
                        continue
                    _check_unknown_keys(f_item, f_allowed, f_path, issues)
                    fp = _req_str(f_item, "path", f_path, issues, non_empty=True)
                    fc = _req_enum(f_item, "change", CHANGE_TYPES, f_path, issues)
                    fc_typed = cast(ChangeType, fc) if fc in CHANGE_TYPES else "modified"
                    files.append(ComponentFile(path=fp, change=fc_typed))

            ct_typed = cast(ChangeType, c_change) if c_change in CHANGE_TYPES else "modified"
            components.append(
                Component(
                    id=c_id,
                    name=c_name,
                    change_type=ct_typed,
                    baseline=c_base,
                    delta=c_delta,
                    files=tuple(files),
                    risks=c_risks,
                )
            )

    invariants: list[Invariant] = []
    if "invariants" in raw:
        raw_invs = raw["invariants"]
        if not isinstance(raw_invs, list):
            issues.append(ValidationIssue(f"{path}.invariants", "invalid_type", "Expected array"))
        else:
            inv_allowed = frozenset({"id", "description"})
            for idx, inv in enumerate(raw_invs):
                i_path = f"{path}.invariants[{idx}]"
                if not isinstance(inv, dict):
                    issues.append(ValidationIssue(i_path, "invalid_type", "Expected object"))
                    continue
                _check_unknown_keys(inv, inv_allowed, i_path, issues)
                i_id = _req_block_id(inv, "id", i_path, issues, seen_ids=seen_ids)
                i_desc = _req_str(inv, "description", i_path, issues, non_empty=True)
                invariants.append(Invariant(id=i_id, description=i_desc))

    return ArchitectureBody(
        components=tuple(components),
        diagrams=tuple(diagrams),
        invariants=tuple(invariants),
    )


def _check_task_dag(
    tasks: list[tuple[str, str, tuple[str, ...]]],
    issues: list[ValidationIssue],
) -> None:
    """Validate task dependency references and detect cycles using Kahn's algorithm."""
    task_ids = {tid for tid, _, _ in tasks if tid}
    in_degree: dict[str, int] = {tid: 0 for tid in task_ids}
    dependents: dict[str, list[str]] = {tid: [] for tid in task_ids}

    for tid, t_path, deps in tasks:
        if not tid:
            continue
        for d_idx, dep in enumerate(deps):
            if dep == tid:
                issues.append(
                    ValidationIssue(
                        f"{t_path}.depends_on[{d_idx}]",
                        "dependency_cycle",
                        f"Task '{tid}' cannot depend on itself",
                    )
                )
            elif dep not in task_ids:
                issues.append(
                    ValidationIssue(
                        f"{t_path}.depends_on[{d_idx}]",
                        "missing_dependency",
                        f"Task '{tid}' depends on unknown task '{dep}'",
                    )
                )
            else:
                dependents[dep].append(tid)
                in_degree[tid] += 1

    queue: deque[str] = deque(tid for tid, deg in in_degree.items() if deg == 0)
    visited = 0
    while queue:
        node = queue.popleft()
        visited += 1
        for nxt in dependents[node]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if visited < len(task_ids):
        cyclic = sorted(tid for tid, deg in in_degree.items() if deg > 0)
        issues.append(
            ValidationIssue(
                "$.body.waves",
                "dependency_cycle",
                f"Cyclic task dependency detected among: {', '.join(cyclic)}",
            )
        )


def _validate_plan_body(
    raw: Any,
    path: str,
    issues: list[ValidationIssue],
    seen_ids: set[str],
) -> PlanBody:
    if not isinstance(raw, dict):
        issues.append(ValidationIssue(path, "invalid_type", "body must be an object"))
        return PlanBody((), ())

    allowed = frozenset({"waves", "global_gates"})
    _check_unknown_keys(raw, allowed, path, issues)

    waves: list[PlanWave] = []
    all_tasks: list[tuple[str, str, tuple[str, ...]]] = []
    raw_waves = raw.get("waves")
    if "waves" not in raw:
        issues.append(ValidationIssue(f"{path}.waves", "missing_field", "Missing 'waves'"))
    elif not isinstance(raw_waves, list) or len(raw_waves) == 0:
        issues.append(
            ValidationIssue(f"{path}.waves", "invalid_value", "'waves' must be a non-empty array")
        )
    else:
        w_allowed = frozenset({"id", "title", "parallel", "tasks"})
        t_allowed = frozenset(
            {"id", "title", "depends_on", "files", "verification_gate", "estimate", "details"}
        )
        for w_idx, w in enumerate(raw_waves):
            w_path = f"{path}.waves[{w_idx}]"
            if not isinstance(w, dict):
                issues.append(ValidationIssue(w_path, "invalid_type", "Expected object"))
                continue
            _check_unknown_keys(w, w_allowed, w_path, issues)
            w_id = _req_block_id(w, "id", w_path, issues, seen_ids=seen_ids)
            w_title = _req_str(w, "title", w_path, issues, non_empty=True)
            w_parallel = False
            if "parallel" not in w:
                issues.append(
                    ValidationIssue(f"{w_path}.parallel", "missing_field", "Missing 'parallel'")
                )
            elif not isinstance(w["parallel"], bool):
                issues.append(
                    ValidationIssue(f"{w_path}.parallel", "invalid_type", "Expected boolean")
                )
            else:
                w_parallel = w["parallel"]

            tasks: list[PlanTask] = []
            raw_tasks = w.get("tasks")
            if "tasks" not in w:
                issues.append(
                    ValidationIssue(f"{w_path}.tasks", "missing_field", "Missing 'tasks'")
                )
            elif not isinstance(raw_tasks, list) or len(raw_tasks) == 0:
                issues.append(
                    ValidationIssue(
                        f"{w_path}.tasks", "invalid_value", "'tasks' must be a non-empty array"
                    )
                )
            else:
                for t_idx, t in enumerate(raw_tasks):
                    t_path = f"{w_path}.tasks[{t_idx}]"
                    if not isinstance(t, dict):
                        issues.append(ValidationIssue(t_path, "invalid_type", "Expected object"))
                        continue
                    _check_unknown_keys(t, t_allowed, t_path, issues)
                    t_id = _req_block_id(t, "id", t_path, issues, seen_ids=seen_ids)
                    t_title = _req_str(t, "title", t_path, issues, non_empty=True)
                    t_deps = _req_str_list(t, "depends_on", t_path, issues, non_empty_items=True)
                    for d_idx, dep in enumerate(t_deps):
                        if not BLOCK_ID_RE.match(dep):
                            issues.append(
                                ValidationIssue(
                                    f"{t_path}.depends_on[{d_idx}]",
                                    "invalid_id",
                                    f"Dependency ID '{dep}' must match {BLOCK_ID_RE.pattern}",
                                )
                            )
                    t_files = _req_str_list(t, "files", t_path, issues, non_empty_items=True)
                    t_gate = _req_str(t, "verification_gate", t_path, issues, non_empty=True)
                    t_est = _req_enum(t, "estimate", ESTIMATE_SIZES, t_path, issues)
                    t_details = _req_str(t, "details", t_path, issues)
                    est_typed = cast(EstimateSize, t_est) if t_est in ESTIMATE_SIZES else "S"

                    tasks.append(
                        PlanTask(
                            id=t_id,
                            title=t_title,
                            depends_on=t_deps,
                            files=t_files,
                            verification_gate=t_gate,
                            estimate=est_typed,
                            details=t_details,
                        )
                    )
                    all_tasks.append((t_id, t_path, t_deps))

            waves.append(PlanWave(id=w_id, title=w_title, parallel=w_parallel, tasks=tuple(tasks)))

    _check_task_dag(all_tasks, issues)

    global_gates: list[GlobalGate] = []
    if "global_gates" in raw:
        raw_gates = raw["global_gates"]
        if not isinstance(raw_gates, list):
            issues.append(ValidationIssue(f"{path}.global_gates", "invalid_type", "Expected array"))
        else:
            g_allowed = frozenset({"id", "command"})
            for g_idx, g in enumerate(raw_gates):
                g_path = f"{path}.global_gates[{g_idx}]"
                if not isinstance(g, dict):
                    issues.append(ValidationIssue(g_path, "invalid_type", "Expected object"))
                    continue
                _check_unknown_keys(g, g_allowed, g_path, issues)
                g_id = _req_block_id(g, "id", g_path, issues, seen_ids=seen_ids)
                g_cmd = _req_str(g, "command", g_path, issues, non_empty=True)
                global_gates.append(GlobalGate(id=g_id, command=g_cmd))

    return PlanBody(waves=tuple(waves), global_gates=tuple(global_gates))


def collect_block_ids(payload: dict[str, Any]) -> set[str]:
    """Collect all block IDs from a ReviewPayload dict."""
    ids: set[str] = set()
    body = payload.get("body")
    if not isinstance(body, dict):
        return ids
    stage = payload.get("stage")
    if stage == "brainstorm":
        for group in body.get("decision_groups", []):
            if isinstance(group, dict):
                if isinstance(group.get("id"), str):
                    ids.add(group["id"])
                for opt in group.get("options", []):
                    if isinstance(opt, dict) and isinstance(opt.get("id"), str):
                        ids.add(opt["id"])
        for q in body.get("open_questions", []):
            if isinstance(q, dict) and isinstance(q.get("id"), str):
                ids.add(q["id"])
    elif stage == "architecture":
        for key in ("diagrams", "components", "invariants"):
            for item in body.get(key, []):
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    ids.add(item["id"])
    elif stage == "plan":
        for wave in body.get("waves", []):
            if isinstance(wave, dict):
                if isinstance(wave.get("id"), str):
                    ids.add(wave["id"])
                for task in wave.get("tasks", []):
                    if isinstance(task, dict) and isinstance(task.get("id"), str):
                        ids.add(task["id"])
        for gate in body.get("global_gates", []):
            if isinstance(gate, dict) and isinstance(gate.get("id"), str):
                ids.add(gate["id"])
    return ids


def validate_payload(
    data: Any,
    *,
    prev_payload: dict[str, Any] | None = None,
) -> ReviewPayload:
    """Strictly validate a v1 ReviewPayload dict and return its typed dataclass."""
    issues: list[ValidationIssue] = []
    if not isinstance(data, dict):
        raise SchemaValidationError(
            [ValidationIssue("$", "invalid_type", "Payload root must be a JSON object")]
        )

    allowed = frozenset(
        {
            "schema_version",
            "review_id",
            "round",
            "stage",
            "title",
            "summary",
            "git_context",
            "resolutions",
            "body",
        }
    )
    _check_unknown_keys(data, allowed, "$", issues)

    schema_version = _req_str(data, "schema_version", "$", issues, non_empty=True)
    if schema_version and schema_version != "1.0":
        issues.append(
            ValidationIssue(
                "$.schema_version",
                "unsupported_version",
                f"Expected schema_version '1.0', got '{schema_version}'",
            )
        )

    review_id = _req_block_id(data, "review_id", "$", issues)

    round_num = 1
    if "round" not in data:
        issues.append(ValidationIssue("$.round", "missing_field", "Missing required 'round'"))
    elif not _is_int(data["round"]) or data["round"] < 1:
        issues.append(
            ValidationIssue("$.round", "invalid_value", "'round' must be an integer >= 1")
        )
    else:
        round_num = data["round"]

    stage_raw = _req_enum(data, "stage", STAGES, "$", issues)
    title = _req_str(data, "title", "$", issues, non_empty=True)
    summary = _req_str(data, "summary", "$", issues)

    git_ctx: GitContext | None = None
    if "git_context" in data:
        raw_gc = data["git_context"]
        if not isinstance(raw_gc, dict):
            issues.append(ValidationIssue("$.git_context", "invalid_type", "Expected object"))
        else:
            _check_unknown_keys(raw_gc, frozenset({"branch", "base_sha"}), "$.git_context", issues)
            gc_branch = _req_str(raw_gc, "branch", "$.git_context", issues, non_empty=True)
            gc_sha = _req_str(raw_gc, "base_sha", "$.git_context", issues, non_empty=True)
            git_ctx = GitContext(branch=gc_branch, base_sha=gc_sha)

    prev_ids = collect_block_ids(prev_payload) if prev_payload is not None else None
    resolutions: list[Resolution] = []
    if "resolutions" in data:
        raw_res = data["resolutions"]
        if not isinstance(raw_res, list):
            issues.append(ValidationIssue("$.resolutions", "invalid_type", "Expected array"))
        else:
            r_allowed = frozenset({"prior_block_id", "action", "note"})
            for idx, r in enumerate(raw_res):
                r_path = f"$.resolutions[{idx}]"
                if not isinstance(r, dict):
                    issues.append(ValidationIssue(r_path, "invalid_type", "Expected object"))
                    continue
                _check_unknown_keys(r, r_allowed, r_path, issues)
                pid = _req_block_id(r, "prior_block_id", r_path, issues)
                act = _req_enum(r, "action", RESOLUTION_ACTIONS, r_path, issues)
                note = _req_str(r, "note", r_path, issues)
                if prev_ids is not None and pid and pid not in prev_ids:
                    issues.append(
                        ValidationIssue(
                            f"{r_path}.prior_block_id",
                            "unknown_prior_block_id",
                            f"prior_block_id '{pid}' not found in previous round payload",
                        )
                    )
                act_typed = cast(ResolutionAction, act) if act in RESOLUTION_ACTIONS else "accepted"
                resolutions.append(Resolution(prior_block_id=pid, action=act_typed, note=note))

    seen_ids: set[str] = set()
    body: ReviewBody
    if "body" not in data:
        issues.append(ValidationIssue("$.body", "missing_field", "Missing required 'body'"))
        body = ArchitectureBody((), (), ())
    elif stage_raw == "brainstorm":
        body = _validate_brainstorm_body(data["body"], "$.body", issues, seen_ids)
    elif stage_raw == "architecture":
        body = _validate_architecture_body(data["body"], "$.body", issues, seen_ids)
    elif stage_raw == "plan":
        body = _validate_plan_body(data["body"], "$.body", issues, seen_ids)
    else:
        body = ArchitectureBody((), (), ())

    if issues:
        raise SchemaValidationError(issues)

    return ReviewPayload(
        schema_version="1.0",
        review_id=review_id,
        round=round_num,
        stage=cast(Stage, stage_raw),
        title=title,
        summary=summary,
        body=body,
        git_context=git_ctx,
        resolutions=tuple(resolutions),
    )


def _validate_utc_timestamp(value: str, path: str, issues: list[ValidationIssue]) -> None:
    if not UTC_RFC3339_RE.match(value):
        issues.append(
            ValidationIssue(
                path,
                "invalid_timestamp",
                f"Expected UTC RFC 3339 timestamp YYYY-MM-DDTHH:MM:SSZ, got '{value}'",
            )
        )
        return
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        issues.append(
            ValidationIssue(
                path,
                "invalid_timestamp",
                f"Timestamp '{value}' is not a valid calendar date/time",
            )
        )


def validate_feedback(
    data: Any,
    *,
    payload: dict[str, Any] | None = None,
) -> ReviewFeedback:
    """Strictly validate a v1 ReviewFeedback dict, optionally against its ReviewPayload."""
    issues: list[ValidationIssue] = []
    if not isinstance(data, dict):
        raise SchemaValidationError(
            [ValidationIssue("$", "invalid_type", "Feedback root must be a JSON object")]
        )

    allowed = frozenset(
        {
            "schema_version",
            "review_id",
            "round",
            "decision",
            "submitted_at",
            "selections",
            "question_answers",
            "annotations",
            "global_comment",
        }
    )
    _check_unknown_keys(data, allowed, "$", issues)

    schema_version = _req_str(data, "schema_version", "$", issues, non_empty=True)
    if schema_version and schema_version != "1.0":
        issues.append(
            ValidationIssue(
                "$.schema_version",
                "unsupported_version",
                f"Expected schema_version '1.0', got '{schema_version}'",
            )
        )

    review_id = _req_block_id(data, "review_id", "$", issues)

    round_num = 1
    if "round" not in data:
        issues.append(ValidationIssue("$.round", "missing_field", "Missing required 'round'"))
    elif not _is_int(data["round"]) or data["round"] < 1:
        issues.append(
            ValidationIssue("$.round", "invalid_value", "'round' must be an integer >= 1")
        )
    else:
        round_num = data["round"]

    decision = _req_enum(data, "decision", DECISIONS, "$", issues)
    submitted_at = _req_str(data, "submitted_at", "$", issues, non_empty=True)
    if submitted_at:
        _validate_utc_timestamp(submitted_at, "$.submitted_at", issues)

    # Validate selections
    selections: dict[str, list[str]] = {}
    if "selections" not in data:
        issues.append(
            ValidationIssue("$.selections", "missing_field", "Missing required 'selections'")
        )
    elif not isinstance(data["selections"], dict):
        issues.append(ValidationIssue("$.selections", "invalid_type", "Expected object"))
    else:
        for gk, gv in data["selections"].items():
            g_path = f"$.selections.{gk}"
            if not isinstance(gk, str) or not BLOCK_ID_RE.match(gk):
                issues.append(
                    ValidationIssue(g_path, "invalid_id", f"Invalid decision group ID '{gk}'")
                )
            if not isinstance(gv, list):
                issues.append(ValidationIssue(g_path, "invalid_type", "Expected array of IDs"))
                continue
            cleaned: list[str] = []
            seen_opts: set[str] = set()
            for idx, opt_id in enumerate(gv):
                if not isinstance(opt_id, str) or not BLOCK_ID_RE.match(opt_id):
                    issues.append(
                        ValidationIssue(
                            f"{g_path}[{idx}]",
                            "invalid_id",
                            f"Invalid option ID '{opt_id}'",
                        )
                    )
                elif opt_id in seen_opts:
                    issues.append(
                        ValidationIssue(
                            f"{g_path}[{idx}]",
                            "duplicate_selection",
                            f"Duplicate option ID '{opt_id}' in group '{gk}'",
                        )
                    )
                else:
                    seen_opts.add(opt_id)
                    cleaned.append(opt_id)
            selections[gk] = cleaned

    # Validate question_answers
    question_answers: dict[str, str] = {}
    if "question_answers" not in data:
        issues.append(
            ValidationIssue(
                "$.question_answers", "missing_field", "Missing required 'question_answers'"
            )
        )
    elif not isinstance(data["question_answers"], dict):
        issues.append(ValidationIssue("$.question_answers", "invalid_type", "Expected object"))
    else:
        for qk, qv in data["question_answers"].items():
            q_path = f"$.question_answers.{qk}"
            if not isinstance(qk, str) or not BLOCK_ID_RE.match(qk):
                issues.append(ValidationIssue(q_path, "invalid_id", f"Invalid question ID '{qk}'"))
            if not isinstance(qv, str):
                issues.append(ValidationIssue(q_path, "invalid_type", "Expected string answer"))
            else:
                question_answers[qk] = qv

    # Validate annotations
    annotations: list[Annotation] = []
    seen_ann_blocks: set[str] = set()
    if "annotations" not in data:
        issues.append(
            ValidationIssue("$.annotations", "missing_field", "Missing required 'annotations'")
        )
    elif not isinstance(data["annotations"], list):
        issues.append(ValidationIssue("$.annotations", "invalid_type", "Expected array"))
    else:
        ann_allowed = frozenset({"block_id", "status", "comment"})
        for idx, ann in enumerate(data["annotations"]):
            a_path = f"$.annotations[{idx}]"
            if not isinstance(ann, dict):
                issues.append(ValidationIssue(a_path, "invalid_type", "Expected object"))
                continue
            _check_unknown_keys(ann, ann_allowed, a_path, issues)
            bid = _req_block_id(ann, "block_id", a_path, issues)
            if bid:
                if bid in seen_ann_blocks:
                    issues.append(
                        ValidationIssue(
                            f"{a_path}.block_id",
                            "duplicate_annotation",
                            f"Duplicate annotation for block_id '{bid}'",
                        )
                    )
                else:
                    seen_ann_blocks.add(bid)
            st = _req_enum(ann, "status", ANNOTATION_STATUSES, a_path, issues)
            cmt = _req_str(ann, "comment", a_path, issues)
            st_typed = cast(AnnotationStatus, st) if st in ANNOTATION_STATUSES else "revise"
            annotations.append(Annotation(block_id=bid, status=st_typed, comment=cmt))

    global_comment = _req_str(data, "global_comment", "$", issues)

    # Cross-check against payload when provided
    if payload is not None:
        if review_id and payload.get("review_id") != review_id:
            issues.append(
                ValidationIssue(
                    "$.review_id",
                    "review_id_mismatch",
                    f"Expected review_id '{payload.get('review_id')}', got '{review_id}'",
                )
            )
        if _is_int(data.get("round")) and payload.get("round") != round_num:
            issues.append(
                ValidationIssue(
                    "$.round",
                    "round_mismatch",
                    f"Expected round {payload.get('round')}, got {round_num}",
                )
            )

        valid_block_ids = collect_block_ids(payload)
        for idx, ann in enumerate(annotations):
            if ann.block_id and ann.block_id not in valid_block_ids:
                issues.append(
                    ValidationIssue(
                        f"$.annotations[{idx}].block_id",
                        "unknown_block_id",
                        f"block_id '{ann.block_id}' does not exist in payload",
                    )
                )

        if payload.get("stage") == "brainstorm":
            body = payload.get("body", {})
            group_map: dict[str, tuple[str, set[str]]] = {}
            for group in body.get("decision_groups", []):
                if isinstance(group, dict) and isinstance(group.get("id"), str):
                    opt_ids = {
                        o["id"]
                        for o in group.get("options", [])
                        if isinstance(o, dict) and isinstance(o.get("id"), str)
                    }
                    group_map[group["id"]] = (str(group.get("selection_mode", "single")), opt_ids)

            for gk, selected in selections.items():
                if gk not in group_map:
                    issues.append(
                        ValidationIssue(
                            f"$.selections.{gk}",
                            "unknown_decision_group",
                            f"Decision group '{gk}' does not exist in payload",
                        )
                    )
                    continue
                mode, opt_ids = group_map[gk]
                if mode == "single" and len(selected) > 1:
                    issues.append(
                        ValidationIssue(
                            f"$.selections.{gk}",
                            "invalid_selection_count",
                            f"Single-selection group '{gk}' allows at most 1 option",
                        )
                    )
                for idx, opt_id in enumerate(selected):
                    if opt_id not in opt_ids:
                        issues.append(
                            ValidationIssue(
                                f"$.selections.{gk}[{idx}]",
                                "unknown_option",
                                f"Option '{opt_id}' does not belong to group '{gk}'",
                            )
                        )

            valid_q_ids = {
                q["id"]
                for q in body.get("open_questions", [])
                if isinstance(q, dict) and isinstance(q.get("id"), str)
            }
            for qk in question_answers:
                if qk not in valid_q_ids:
                    issues.append(
                        ValidationIssue(
                            f"$.question_answers.{qk}",
                            "unknown_question",
                            f"Open question '{qk}' does not exist in payload",
                        )
                    )
        else:
            for gk in selections:
                issues.append(
                    ValidationIssue(
                        f"$.selections.{gk}",
                        "unexpected_selection",
                        f"Selections are not valid for stage '{payload.get('stage')}'",
                    )
                )
            for qk in question_answers:
                issues.append(
                    ValidationIssue(
                        f"$.question_answers.{qk}",
                        "unexpected_question_answer",
                        f"Question answers are not valid for stage '{payload.get('stage')}'",
                    )
                )

    if issues:
        raise SchemaValidationError(issues)

    return ReviewFeedback(
        schema_version="1.0",
        review_id=review_id,
        round=round_num,
        decision=cast(Decision, decision),
        submitted_at=submitted_at,
        selections=selections,
        question_answers=question_answers,
        annotations=tuple(annotations),
        global_comment=global_comment,
    )
