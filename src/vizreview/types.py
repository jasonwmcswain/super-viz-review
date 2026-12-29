"""Frozen dataclasses mirroring v1 JSON contracts (1:1 Go struct parity)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Stage = Literal["brainstorm", "architecture", "plan"]
SelectionMode = Literal["single", "multi"]
EffortLevel = Literal["low", "medium", "high"]
ChangeType = Literal["unchanged", "modified", "added", "removed"]
EstimateSize = Literal["XS", "S", "M", "L", "XL"]
ResolutionAction = Literal["accepted", "adapted", "pushed_back"]
Decision = Literal["approve", "revise", "reject"]
AnnotationStatus = Literal["approve", "revise", "reject", "question"]
ServerMode = Literal["live", "view"]


@dataclass(frozen=True, slots=True)
class GitContext:
    branch: str
    base_sha: str


@dataclass(frozen=True, slots=True)
class Resolution:
    prior_block_id: str
    action: ResolutionAction
    note: str


@dataclass(frozen=True, slots=True)
class DecisionOption:
    id: str
    title: str
    summary: str
    pros: tuple[str, ...]
    cons: tuple[str, ...]
    recommended: bool = False
    effort: EffortLevel | None = None
    tradeoffs: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DecisionGroup:
    id: str
    title: str
    selection_mode: SelectionMode
    options: tuple[DecisionOption, ...]


@dataclass(frozen=True, slots=True)
class OpenQuestion:
    id: str
    prompt: str
    default_answer: str = ""


@dataclass(frozen=True, slots=True)
class BrainstormBody:
    problem_statement: str
    constraints: tuple[str, ...]
    decision_groups: tuple[DecisionGroup, ...]
    open_questions: tuple[OpenQuestion, ...] = ()


@dataclass(frozen=True, slots=True)
class Diagram:
    id: str
    title: str
    format: Literal["mermaid"]
    source: str
    fallback_summary: str


@dataclass(frozen=True, slots=True)
class ComponentFile:
    path: str
    change: ChangeType


@dataclass(frozen=True, slots=True)
class Component:
    id: str
    name: str
    change_type: ChangeType
    baseline: str
    delta: str
    files: tuple[ComponentFile, ...]
    risks: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Invariant:
    id: str
    description: str


@dataclass(frozen=True, slots=True)
class ArchitectureBody:
    components: tuple[Component, ...]
    diagrams: tuple[Diagram, ...] = ()
    invariants: tuple[Invariant, ...] = ()


@dataclass(frozen=True, slots=True)
class PlanTask:
    id: str
    title: str
    depends_on: tuple[str, ...]
    files: tuple[str, ...]
    verification_gate: str
    estimate: EstimateSize
    details: str


@dataclass(frozen=True, slots=True)
class PlanWave:
    id: str
    title: str
    parallel: bool
    tasks: tuple[PlanTask, ...]


@dataclass(frozen=True, slots=True)
class GlobalGate:
    id: str
    command: str


@dataclass(frozen=True, slots=True)
class PlanBody:
    waves: tuple[PlanWave, ...]
    global_gates: tuple[GlobalGate, ...] = ()


ReviewBody = BrainstormBody | ArchitectureBody | PlanBody


@dataclass(frozen=True, slots=True)
class ReviewPayload:
    schema_version: Literal["1.0"]
    review_id: str
    round: int
    stage: Stage
    title: str
    summary: str
    body: ReviewBody
    git_context: GitContext | None = None
    resolutions: tuple[Resolution, ...] = ()


@dataclass(frozen=True, slots=True)
class Annotation:
    block_id: str
    status: AnnotationStatus
    comment: str


@dataclass(frozen=True, slots=True)
class ReviewFeedback:
    schema_version: Literal["1.0"]
    review_id: str
    round: int
    decision: Decision
    submitted_at: str
    selections: dict[str, list[str]]
    question_answers: dict[str, str]
    annotations: tuple[Annotation, ...]
    global_comment: str


@dataclass(frozen=True, slots=True)
class RuntimeState:
    pid: int
    port: int
    token: str
    url: str
    payload_path: str
    feedback_path: str
    mode: ServerMode
    started_at: str
    expires_at: str
    detached: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "port": self.port,
            "token": self.token,
            "url": self.url,
            "payload_path": self.payload_path,
            "feedback_path": self.feedback_path,
            "mode": self.mode,
            "started_at": self.started_at,
            "expires_at": self.expires_at,
            "detached": self.detached,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RuntimeState:
        return cls(
            pid=int(data["pid"]),
            port=int(data["port"]),
            token=str(data["token"]),
            url=str(data["url"]),
            payload_path=str(data["payload_path"]),
            feedback_path=str(data["feedback_path"]),
            mode=data["mode"],
            started_at=str(data["started_at"]),
            expires_at=str(data["expires_at"]),
            detached=bool(data.get("detached", False)),
        )


@dataclass(frozen=True, slots=True)
class SessionSummary:
    review_id: str
    directory: str
    latest_round: int
    stage: str
    title: str
    status: str
    payload_path: str
    feedback_path: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "review_id": self.review_id,
            "directory": self.directory,
            "latest_round": self.latest_round,
            "stage": self.stage,
            "title": self.title,
            "status": self.status,
            "payload_path": self.payload_path,
            "feedback_path": self.feedback_path,
        }
