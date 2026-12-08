from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


SCHEMA_VERSION = "1.0"
CONTRACT_VERSION = "1.0"
MISSION_STATES = frozenset({
    "PENDING", "PLANNED", "WAITING_APPROVAL", "AUTHORIZED", "DISPATCHING", "RUNNING",
    "WAITING_VERIFICATION", "COMPLETED", "CORRECTING", "PAUSED", "FAILED", "CANCELLED",
    "WAITING_RECONCILIATION", "BLOCKED",
})
EFFECT_STATES = frozenset({"RESERVED", "STARTED", "COMPLETED", "NOT_EXECUTED_CONFIRMED", "UNKNOWN", "RECONCILED"})
MISSION_TRANSITIONS = {
    "PENDING": {"PENDING", "PLANNED", "RUNNING", "PAUSED", "CANCELLED", "WAITING_RECONCILIATION", "BLOCKED"},
    "PLANNED": {"PLANNED", "WAITING_APPROVAL", "AUTHORIZED", "CORRECTING", "PAUSED", "CANCELLED", "BLOCKED"},
    "WAITING_APPROVAL": {"WAITING_APPROVAL", "AUTHORIZED", "COMPLETED", "CANCELLED", "BLOCKED"},
    "AUTHORIZED": {"AUTHORIZED", "DISPATCHING", "RUNNING", "PAUSED", "CANCELLED", "BLOCKED"},
    "DISPATCHING": {"DISPATCHING", "RUNNING", "FAILED", "CANCELLED", "WAITING_RECONCILIATION", "BLOCKED"},
    "RUNNING": {"RUNNING", "WAITING_VERIFICATION", "COMPLETED", "CORRECTING", "FAILED", "CANCELLED", "WAITING_RECONCILIATION", "BLOCKED", "WAITING_APPROVAL"},
    "WAITING_VERIFICATION": {"WAITING_VERIFICATION", "COMPLETED", "CORRECTING", "FAILED", "WAITING_RECONCILIATION", "BLOCKED"},
    "CORRECTING": {"CORRECTING", "PLANNED", "WAITING_APPROVAL", "FAILED", "PAUSED", "BLOCKED"},
    "PAUSED": {"PAUSED", "PLANNED", "AUTHORIZED", "CANCELLED", "BLOCKED"},
    "FAILED": {"FAILED", "CORRECTING", "PAUSED"},
    "WAITING_RECONCILIATION": {"WAITING_RECONCILIATION", "COMPLETED", "FAILED", "CANCELLED", "BLOCKED"},
    "COMPLETED": {"COMPLETED"},
    "CANCELLED": {"CANCELLED"},
    "BLOCKED": {"BLOCKED"},
}
EFFECT_TRANSITIONS = {
    "RESERVED": {"RESERVED", "STARTED", "NOT_EXECUTED_CONFIRMED", "UNKNOWN"},
    "STARTED": {"STARTED", "COMPLETED", "NOT_EXECUTED_CONFIRMED", "UNKNOWN"},
    "COMPLETED": {"COMPLETED", "RECONCILED"},
    "NOT_EXECUTED_CONFIRMED": {"NOT_EXECUTED_CONFIRMED", "RECONCILED"},
    "UNKNOWN": {"UNKNOWN", "COMPLETED", "NOT_EXECUTED_CONFIRMED", "RECONCILED"},
    "RECONCILED": {"RECONCILED"},
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _require_id(value: str, name: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{1,255}", value):
        raise ValueError(f"{name} must be a stable non-empty identifier")
    return value


def _require_version(value: str, name: str = "version") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty version")
    return value


def _require_int(value: Any, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _require_contract_version(value: str) -> str:
    if value != CONTRACT_VERSION:
        raise ValueError(f"unsupported contract version: {value}")
    return value


def validate_mission_transition(current: str, target: str) -> None:
    if not isinstance(current, str) or not isinstance(target, str) or current not in MISSION_STATES or target not in MISSION_STATES:
        raise ValueError(f"unknown mission state transition: {current} -> {target}")
    if target not in MISSION_TRANSITIONS[current]:
        raise ValueError(f"invalid mission state transition: {current} -> {target}")


def validate_effect_transition(current: str, target: str) -> None:
    if not isinstance(current, str) or not isinstance(target, str) or current not in EFFECT_STATES or target not in EFFECT_STATES:
        raise ValueError(f"unknown effect state transition: {current} -> {target}")
    if target not in EFFECT_TRANSITIONS[current]:
        raise ValueError(f"invalid effect state transition: {current} -> {target}")


def stable_effect_id(operation_id: str, effect_key: str = "default") -> str:
    _require_id(operation_id, "operation_id")
    if not isinstance(effect_key, str) or not effect_key.strip():
        raise ValueError("effect_key must be non-empty")
    identity = {"operation_id": operation_id, "effect_key": effect_key}
    return f"effect_{fingerprint(identity)[:32]}"


@dataclass
class PluginManifest:
    plugin_id: str
    version: str
    purpose: str
    permissions: list[str]
    capabilities: list[dict[str, Any]]
    entrypoint: str
    schema_version: str = SCHEMA_VERSION
    contract_version: str = "1.0"
    runtime: str = "python3.11"
    code_hash: str | None = None
    dependencies: list[str] = field(default_factory=list)
    external_resources: list[str] = field(default_factory=list)
    timeout_seconds: int = 30
    max_output_bytes: int = 1000000
    requires_verification: bool = False
    trust: str = "untrusted"

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PluginManifest":
        required = ("plugin_id", "version", "purpose", "permissions", "capabilities", "entrypoint")
        missing = [key for key in required if key not in raw]
        if missing:
            raise ValueError(f"plugin manifest missing fields: {', '.join(missing)}")
        contract_version = raw.get("contract_version", raw.get("schema_version", "1.0"))
        if contract_version not in {"1.0", "2.0"}:
            raise ValueError("unsupported plugin contract version")
        if not isinstance(raw["capabilities"], list) or not raw["capabilities"]:
            raise ValueError("plugin manifest must expose capabilities")
        ids = [item.get("id") for item in raw["capabilities"]]
        if any(not item for item in ids) or len(ids) != len(set(ids)):
            raise ValueError("plugin capability ids must be unique")
        return cls(
            plugin_id=raw["plugin_id"],
            version=raw["version"],
            purpose=raw["purpose"],
            permissions=list(raw["permissions"]),
            capabilities=list(raw["capabilities"]),
            entrypoint=raw["entrypoint"],
            schema_version=raw.get("schema_version", contract_version),
            contract_version=contract_version,
            runtime=raw.get("runtime", "python3.11"),
            code_hash=raw.get("code_hash"),
            dependencies=list(raw.get("dependencies", [])),
            external_resources=list(raw.get("external_resources", [])),
            timeout_seconds=int(raw.get("timeout_seconds", 30)),
            max_output_bytes=int(raw.get("max_output_bytes", 1000000)),
            requires_verification=bool(raw.get("requires_verification", False)),
            trust=raw.get("trust", "untrusted"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "plugin_id": self.plugin_id,
            "version": self.version,
            "purpose": self.purpose,
            "permissions": self.permissions,
            "capabilities": self.capabilities,
            "entrypoint": self.entrypoint,
            "contract_version": self.contract_version,
            "runtime": self.runtime,
            "code_hash": self.code_hash,
            "dependencies": self.dependencies,
            "external_resources": self.external_resources,
            "timeout_seconds": self.timeout_seconds,
            "max_output_bytes": self.max_output_bytes,
            "requires_verification": self.requires_verification,
            "trust": self.trust,
        }

    def capability(self, capability_id: str) -> dict[str, Any] | None:
        return next((item for item in self.capabilities if item["id"] == capability_id), None)


@dataclass
class Mission:
    mission_id: str
    objective: str
    acceptance_criteria: list[dict[str, Any]]
    status: str = "PENDING"
    plan_version: int = 0
    attempts: int = 0
    state: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    schema_version: str = CONTRACT_VERSION

    def __post_init__(self) -> None:
        _require_contract_version(self.schema_version)
        _require_id(self.mission_id, "mission_id")
        if not isinstance(self.objective, str) or not self.objective.strip():
            raise ValueError("mission objective is required")
        if not isinstance(self.acceptance_criteria, list) or not all(isinstance(item, dict) for item in self.acceptance_criteria):
            raise ValueError("mission acceptance_criteria must be a list of objects")
        if not isinstance(self.status, str) or self.status not in MISSION_STATES:
            raise ValueError(f"unknown mission state: {self.status}")
        _require_int(self.plan_version, "plan_version")
        _require_int(self.attempts, "attempts")
        if not isinstance(self.state, dict) or not isinstance(self.created_at, str) or not isinstance(self.updated_at, str):
            raise ValueError("mission state and timestamps are invalid")

    @classmethod
    def create(cls, objective: str, acceptance_criteria: list[dict[str, Any]], **state: Any) -> "Mission":
        return cls(new_id("mission"), objective, acceptance_criteria, state=state)

    def to_record(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "objective": self.objective,
            "acceptance_criteria": self.acceptance_criteria,
            "status": self.status,
            "plan_version": self.plan_version,
            "attempts": self.attempts,
            "state": self.state,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "Mission":
        return cls(
            mission_id=record["mission_id"],
            objective=record["objective"],
            acceptance_criteria=record["acceptance_criteria"],
            status=record["status"],
            plan_version=record["plan_version"],
            attempts=record["attempts"],
            state=record["state"],
            created_at=record["created_at"],
            updated_at=record["updated_at"],
            schema_version=record.get("schema_version", CONTRACT_VERSION),
        )


@dataclass(frozen=True)
class Operation:
    operation_id: str
    mission_id: str
    capability_id: str
    arguments: dict[str, Any]
    plan_version: int
    policy_fingerprint: str
    effect_key: str = "default"
    schema_version: str = CONTRACT_VERSION

    def __post_init__(self) -> None:
        _require_contract_version(self.schema_version)
        _require_id(self.operation_id, "operation_id")
        _require_id(self.mission_id, "mission_id")
        _require_id(self.capability_id, "capability_id")
        if not isinstance(self.effect_key, str) or not self.effect_key.strip():
            raise ValueError("effect_key must be non-empty")
        if not isinstance(self.arguments, dict):
            raise ValueError("operation arguments and plan_version are invalid")
        _require_int(self.plan_version, "plan_version")
        if not isinstance(self.policy_fingerprint, str) or not self.policy_fingerprint:
            raise ValueError("operation policy_fingerprint is required")

    @classmethod
    def create(cls, mission_id: str, capability_id: str, arguments: dict[str, Any], plan_version: int, policy_fingerprint: str, effect_key: str = "default") -> "Operation":
        return cls(new_id("operation"), mission_id, capability_id, arguments, plan_version, policy_fingerprint, effect_key)

    @property
    def effect_id(self) -> str:
        return stable_effect_id(self.operation_id, self.effect_key)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Effect:
    effect_id: str
    operation_id: str
    mission_id: str
    status: str = "RESERVED"
    idempotent: bool = False
    external_ids: dict[str, str] = field(default_factory=dict)
    schema_version: str = CONTRACT_VERSION
    effect_key: str = "default"

    def __post_init__(self) -> None:
        _require_contract_version(self.schema_version)
        _require_id(self.effect_id, "effect_id")
        _require_id(self.operation_id, "operation_id")
        _require_id(self.mission_id, "mission_id")
        if not isinstance(self.status, str) or self.status not in EFFECT_STATES or not isinstance(self.idempotent, bool) or not isinstance(self.external_ids, dict):
            raise ValueError("effect contract is invalid")
        if not isinstance(self.effect_key, str) or not self.effect_key.strip():
            raise ValueError("effect_key must be non-empty")
        if self.effect_id != stable_effect_id(self.operation_id, self.effect_key):
            raise ValueError("effect_id is not bound to operation_id/effect_key")

    @classmethod
    def from_operation(cls, operation: Operation, idempotent: bool = False, external_ids: dict[str, str] | None = None) -> "Effect":
        return cls(operation.effect_id, operation.operation_id, operation.mission_id, idempotent=idempotent, external_ids=external_ids or {}, effect_key=operation.effect_key)

    def transition(self, status: str) -> "Effect":
        validate_effect_transition(self.status, status)
        return Effect(self.effect_id, self.operation_id, self.mission_id, status, self.idempotent, dict(self.external_ids), self.schema_version, self.effect_key)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    operation_id: str
    ordinal: int
    executor_id: str
    schema_version: str = CONTRACT_VERSION

    def __post_init__(self) -> None:
        _require_contract_version(self.schema_version)
        _require_id(self.attempt_id, "attempt_id")
        _require_id(self.operation_id, "operation_id")
        _require_id(self.executor_id, "executor_id")
        _require_int(self.ordinal, "attempt ordinal", 1)

    @classmethod
    def create(cls, operation: Operation, executor_id: str, ordinal: int) -> "Attempt":
        return cls(new_id("attempt"), operation.operation_id, ordinal, executor_id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Executor:
    executor_id: str
    version: str
    external_ids: dict[str, str] = field(default_factory=dict)
    schema_version: str = CONTRACT_VERSION

    def __post_init__(self) -> None:
        _require_contract_version(self.schema_version)
        _require_id(self.executor_id, "executor_id")
        _require_version(self.version)
        if not isinstance(self.external_ids, dict):
            raise ValueError("executor external_ids must be an object")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Specialty:
    specialty_id: str
    version: str
    description: str
    capabilities: list[str]
    executor_ref: str
    tools: list[str] = field(default_factory=list)
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    permissions: list[str] = field(default_factory=list)
    limits: dict[str, Any] = field(default_factory=dict)
    validation: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    schema_version: str = CONTRACT_VERSION

    def __post_init__(self) -> None:
        _require_contract_version(self.schema_version)
        _require_id(self.specialty_id, "specialty_id")
        _require_version(self.version)
        _require_id(self.executor_ref, "executor_ref")
        if not isinstance(self.description, str) or not self.description.strip() or not isinstance(self.capabilities, list) or not self.capabilities or not all(isinstance(item, str) and item for item in self.capabilities):
            raise ValueError("specialty description and capabilities are required")
        for name in ("tools", "permissions"):
            values = getattr(self, name)
            if not isinstance(values, list) or not all(isinstance(item, str) and item for item in values):
                raise ValueError(f"specialty {name} must contain strings")
        for name in ("input_schema", "output_schema", "limits", "validation", "provenance"):
            if not isinstance(getattr(self, name), dict):
                raise ValueError(f"specialty {name} must be an object")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExecutionEnvelope:
    mission_id: str
    operation_id: str
    effect_id: str
    attempt_id: str
    executor: Executor
    specialty: Specialty
    prompt_text: str
    tool_allowlist: list[str] = field(default_factory=list)
    mcp_servers: list[dict[str, Any]] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)
    schema_version: str = CONTRACT_VERSION
    effect_key: str = "default"

    def __post_init__(self) -> None:
        _require_contract_version(self.schema_version)
        for name, value in (("mission_id", self.mission_id), ("operation_id", self.operation_id), ("effect_id", self.effect_id), ("attempt_id", self.attempt_id)):
            _require_id(value, name)
        if not isinstance(self.executor, Executor) or not isinstance(self.specialty, Specialty):
            raise ValueError("execution executor and specialty are invalid")
        if not isinstance(self.prompt_text, str) or not self.prompt_text.strip():
            raise ValueError("execution prompt_text is required")
        if not isinstance(self.tool_allowlist, list) or not isinstance(self.mcp_servers, list) or not isinstance(self.provenance, dict):
            raise ValueError("execution envelope collections are invalid")
        if not all(isinstance(item, str) and item for item in self.tool_allowlist) or not all(isinstance(item, dict) for item in self.mcp_servers):
            raise ValueError("execution allowlists are invalid")
        if not isinstance(self.effect_key, str) or not self.effect_key.strip():
            raise ValueError("effect_key must be non-empty")
        if self.effect_id != stable_effect_id(self.operation_id, self.effect_key):
            raise ValueError("effect_id is not bound to operation_id")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AuthorizationDecision:
    status: str
    reason: str
    operation_fingerprint: str
    approval_id: str | None = None


@dataclass
class ExecutionResult:
    status: str
    output: dict[str, Any]
    evidence: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    duration_ms: int = 0
    operation_id: str | None = None
    effect_id: str | None = None
    attempt_id: str | None = None
    schema_version: str = CONTRACT_VERSION

    def __post_init__(self) -> None:
        _require_contract_version(self.schema_version)
        if not isinstance(self.status, str) or not isinstance(self.output, dict) or not isinstance(self.evidence, list):
            raise ValueError("execution result fields have invalid types")
        _require_int(self.duration_ms, "duration_ms")
        for name, value in (("operation_id", self.operation_id), ("effect_id", self.effect_id), ("attempt_id", self.attempt_id)):
            if value is not None:
                _require_id(value, name)


@dataclass
class Evaluation:
    decision: str
    reason: str
    correction: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

