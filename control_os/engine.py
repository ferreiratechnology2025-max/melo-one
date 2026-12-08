from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path
from typing import Any

from .contracts import Evaluation, ExecutionResult, Mission, now_iso
from .database import MissionStore
from .governance import GovernanceKernel
from .plugins import PluginRegistry
from .provider import ModelProvider, ProviderError


class CognitiveEngine:
    def __init__(self, root: Path, store: MissionStore, registry: PluginRegistry, governance: GovernanceKernel, provider: ModelProvider):
        self.root = Path(root)
        self.store = store
        self.registry = registry
        self.governance = governance
        self.provider = provider
        self.workspace_root = self.root / "runs"
        self.workspace_root.mkdir(parents=True, exist_ok=True)

    def create_mission(self, objective: str, acceptance_criteria: list[dict[str, Any]], fault_injection: dict[str, Any] | None = None) -> Mission:
        mission = Mission.create(objective, acceptance_criteria, fault_injection=fault_injection, feedback="", decisions=[], evidence=[], plans=[])
        self.store.create_mission(mission)
        self.store.add_event(mission.mission_id, "MISSION_CREATED", {"objective": objective, "acceptance_criteria": acceptance_criteria})
        return mission

    def _set_status(self, mission: Mission, status: str, **state: Any) -> None:
        mission.status = status
        mission.state.update(state)
        self.store.save_mission(mission)

    def _apply_fault(self, arguments: dict[str, Any], mission: Mission, attempt: int) -> dict[str, Any]:
        fault = mission.state.get("fault_injection") or {}
        if fault.get("attempt") != attempt:
            return arguments
        patched = copy.deepcopy(arguments)
        for key, value in fault.get("set", {}).items():
            patched[key] = value
        for key in fault.get("remove", []):
            patched.pop(key, None)
        return patched

    def _execute(self, mission: Mission, attempt: int, capability_id: str, arguments: dict[str, Any]) -> ExecutionResult:
        idempotency_key = f"{mission.mission_id}:{mission.plan_version}:{capability_id}:{attempt}"
        existing = self.store.get_execution(idempotency_key)
        if existing:
            result = existing["result"]
            return ExecutionResult(result["status"], result.get("output", {}), result.get("evidence", []), result.get("error"), result.get("duration_ms", 0))
        if self.store.get_execution_intent(idempotency_key):
            self.store.set_execution_intent_status(idempotency_key, "RECONCILIATION_REQUIRED")
            return ExecutionResult("unknown", {}, error="execution intent exists without a recorded result; reconciliation required")
        self.store.add_execution_intent(idempotency_key, mission.mission_id, attempt, capability_id, arguments, self.governance.policy_fingerprint())
        started = now_iso()
        start_clock = time.perf_counter()
        capability = self.registry.capability(capability_id)
        result = self.registry.execute(capability_id, arguments, {"mission_id": mission.mission_id, "attempt": attempt, "workspace": str(self.workspace_root / mission.mission_id), "plugin_id": capability["plugin_id"], "plugin_version": capability["plugin_version"], "plugin_hash": capability["plugin_hash"]})
        result.duration_ms = int((time.perf_counter() - start_clock) * 1000)
        if os.environ.get("CONTROL_OS_TEST_CRASH_AFTER_EFFECT") == idempotency_key:
            os._exit(86)
        ended = now_iso()
        self.store.add_execution(mission.mission_id, attempt, capability_id, idempotency_key, {
            "status": result.status, "output": result.output, "evidence": result.evidence, "error": result.error, "duration_ms": result.duration_ms,
        }, started, ended)
        self.store.set_execution_intent_status(idempotency_key, "RESULT_RECORDED")
        self.store.add_event(mission.mission_id, "EXECUTION_RECORDED", {"attempt": attempt, "capability_id": capability_id, "idempotency_key": idempotency_key, "result": result.output, "status": result.status})
        return result

    def _verify(self, mission: Mission, attempt: int, produced_by: str, output: dict[str, Any]) -> ExecutionResult:
        verifier_id = self.registry.verifier_for(produced_by)
        if not verifier_id:
            return ExecutionResult("failed", {}, error="no independent verifier is registered")
        verifier = self.registry.capability(verifier_id)
        request = {"mission_id": mission.mission_id, "plan_version": mission.plan_version, "plugin_id": verifier["plugin_id"], "plugin_version": verifier["plugin_version"], "plugin_hash": verifier["plugin_hash"], "capability_id": verifier_id, "arguments": {"artifact_path": output.get("artifact_path"), "criteria": mission.acceptance_criteria}}
        decision = self.governance.authorize(mission, request, verifier)
        if decision.status != "AUTHORIZED":
            return ExecutionResult("blocked", {}, error=decision.reason)
        return self._execute(mission, attempt, verifier_id, request["arguments"])

    def run(self, mission_id: str, max_attempts: int = 3) -> Mission:
        mission = self.store.get_mission(mission_id)
        if mission.status in {"COMPLETED", "FAILED", "CANCELLED", "WAITING_APPROVAL", "WAITING_RECONCILIATION"}:
            return mission
        self._set_status(mission, "RUNNING")
        while mission.attempts < max_attempts:
            attempt = mission.attempts + 1
            feedback = mission.state.get("feedback", "")
            try:
                plan = self.provider.plan(mission.objective, mission.acceptance_criteria, self.registry.descriptions(), feedback)
            except ProviderError as exc:
                self._set_status(mission, "FAILED", termination_reason=f"provider error: {exc.code}")
                self.store.add_event(mission.mission_id, "PROVIDER_ERROR", {"operation": "plan", "code": exc.code, "status": exc.status, "retryable": exc.retryable})
                break
            mission.plan_version += 1
            mission.attempts = attempt
            mission.state.setdefault("plans", []).append({"version": mission.plan_version, "attempt": attempt, "plan": plan})
            self.store.save_mission(mission)
            self.store.add_event(mission.mission_id, "PLAN_FORMULATED", {"version": mission.plan_version, "attempt": attempt, "plan": plan, "model": self.provider.model_name})
            capability_id = plan.get("capability_id")
            if capability_id not in self.registry.handlers:
                self._set_status(mission, "FAILED", termination_reason="model selected an unknown capability")
                self.store.add_event(mission.mission_id, "ACTION_BLOCKED", {"reason": "unknown capability", "capability_id": capability_id})
                break
            capability = self.registry.capability(capability_id)
            request = {"mission_id": mission.mission_id, "plan_version": mission.plan_version, "plugin_id": capability["plugin_id"], "plugin_version": capability["plugin_version"], "plugin_hash": capability["plugin_hash"], "capability_id": capability_id, "arguments": self._apply_fault(plan.get("arguments", {}), mission, attempt)}
            auth = self.governance.authorize(mission, request, capability)
            if auth.status == "NEEDS_APPROVAL":
                self._set_status(mission, "WAITING_APPROVAL", pending_approval=auth.approval_id)
                self.store.add_event(mission.mission_id, "APPROVAL_REQUIRED", {"approval_id": auth.approval_id, "operation_fingerprint": auth.operation_fingerprint})
                break
            if auth.status != "AUTHORIZED":
                self._set_status(mission, "FAILED", termination_reason=auth.reason)
                self.store.add_event(mission.mission_id, "ACTION_BLOCKED", {"reason": auth.reason, "capability_id": capability_id})
                break
            result = self._execute(mission, attempt, capability_id, request["arguments"])
            if result.status == "unknown":
                self._set_status(mission, "WAITING_RECONCILIATION", termination_reason="external result is uncertain", uncertain_execution=attempt)
                break
            if result.status != "succeeded":
                mission.state["feedback"] = result.error or "execution failed"
                self.store.add_event(mission.mission_id, "EXECUTION_FAILED", {"attempt": attempt, "error": result.error})
                continue
            verification = self._verify(mission, attempt, capability_id, result.output)
            evidence = verification.evidence or verification.output.get("evidence", [])
            mission.state.setdefault("evidence", []).append({"attempt": attempt, "execution": result.output, "verification": verification.output, "checks": evidence})
            self.store.save_mission(mission)
            if verification.status == "unknown":
                self._set_status(mission, "WAITING_RECONCILIATION", termination_reason="verification result is uncertain", uncertain_execution=attempt)
                break
            evidence_valid = self._evidence_is_complete(mission, verification, evidence)
            if evidence_valid:
                try:
                    evaluation = self.provider.evaluate(mission.objective, mission.acceptance_criteria, evidence, feedback)
                except ProviderError as exc:
                    self._set_status(mission, "FAILED", termination_reason=f"provider error: {exc.code}")
                    self.store.add_event(mission.mission_id, "PROVIDER_ERROR", {"operation": "evaluate", "code": exc.code, "status": exc.status, "retryable": exc.retryable})
                    break
            else:
                evaluation = Evaluation("reject", "objective verification did not produce valid evidence for every required criterion", "repair the failed or incomplete evidence")
            mission.state.setdefault("decisions", []).append({"attempt": attempt, "decision": evaluation.decision, "reason": evaluation.reason, "correction": evaluation.correction})
            self.store.add_event(mission.mission_id, "REVIEW_DECISION", {"attempt": attempt, "decision": evaluation.decision, "reason": evaluation.reason, "correction": evaluation.correction, "evidence": evidence})
            if evaluation.decision == "approve" and evidence_valid:
                self._set_status(mission, "COMPLETED", termination_reason="independent evidence satisfied acceptance criteria")
                break
            mission.state["feedback"] = evaluation.correction or evaluation.reason
            self.store.save_mission(mission)
            if attempt >= max_attempts:
                self._set_status(mission, "FAILED", termination_reason="attempt limit reached after rejected delivery")
                break
        if mission.status == "RUNNING":
            self._set_status(mission, "FAILED", termination_reason="attempt limit reached")
        return mission

    def _evidence_is_complete(self, mission: Mission, verification: ExecutionResult, evidence: list[dict[str, Any]]) -> bool:
        if verification.status != "succeeded" or not evidence or not mission.acceptance_criteria:
            return False
        required = {item.get("id") for item in mission.acceptance_criteria}
        observed = {item.get("criterion_id") for item in evidence}
        return len(evidence) == len(required) and observed == required and all(item.get("passed") is True for item in evidence)

    def resume_approval(self, approval_id: str) -> Mission:
        record = self.store.approval(approval_id)
        if not record:
            raise KeyError(f"approval not found: {approval_id}")
        if record["status"] != "APPROVED":
            raise ValueError("approval must be approved and unused")
        mission = self.store.get_mission(record["mission_id"])
        if mission.status != "WAITING_APPROVAL":
            raise ValueError("mission is not waiting for this approval")
        request = record["request"]
        capability_id = request["capability_id"]
        authorization = self.governance.authorize(mission, request, self.registry.capability(capability_id), approval_id)
        if authorization.status != "AUTHORIZED":
            raise ValueError(authorization.reason)
        result = self._execute(mission, mission.attempts, capability_id, request["arguments"])
        self.store.consume_approval(approval_id)
        if result.status == "unknown":
            self._set_status(mission, "WAITING_RECONCILIATION", termination_reason="approved operation has uncertain result")
            return mission
        if result.status != "succeeded":
            self._set_status(mission, "FAILED", termination_reason=result.error or "approved operation failed")
            return mission
        verifier_id = self.registry.verifier_for(capability_id)
        if not verifier_id:
            self.store.add_event(mission.mission_id, "APPROVED_OPERATION_COMPLETED", {"approval_id": approval_id, "capability_id": capability_id, "arguments": request["arguments"], "result": result.output})
            self._set_status(mission, "COMPLETED", termination_reason="approved operation executed exactly as authorized")
            return mission
        verification = self._verify(mission, mission.attempts, capability_id, result.output)
        evidence = verification.evidence or verification.output.get("evidence", [])
        if not self._evidence_is_complete(mission, verification, evidence):
            self._set_status(mission, "FAILED", termination_reason="approved operation produced insufficient evidence")
            return mission
        try:
            evaluation = self.provider.evaluate(mission.objective, mission.acceptance_criteria, evidence, mission.state.get("feedback", ""))
        except ProviderError as exc:
            self._set_status(mission, "FAILED", termination_reason=f"provider error: {exc.code}")
            self.store.add_event(mission.mission_id, "PROVIDER_ERROR", {"operation": "evaluate", "code": exc.code, "status": exc.status, "retryable": exc.retryable})
            return mission
        if evaluation.decision == "approve":
            self._set_status(mission, "COMPLETED", termination_reason="approved operation executed and independently approved")
        else:
            self._set_status(mission, "FAILED", termination_reason="approved operation was cognitively rejected")
        return mission

    def reject_approval(self, approval_id: str, note: str = "rejected by owner") -> Mission:
        record = self.store.approval(approval_id)
        if not record:
            raise KeyError(f"approval not found: {approval_id}")
        mission = self.store.get_mission(record["mission_id"])
        self.governance.reject(approval_id, note)
        if mission.status == "WAITING_APPROVAL":
            self._set_status(mission, "CANCELLED", termination_reason=note)
            self.store.add_event(mission.mission_id, "APPROVAL_REJECTED", {"approval_id": approval_id, "note": note})
        return mission

    def recover(self, mission_id: str | None = None) -> list[str]:
        recovered = []
        for intent in self.store.unresolved_execution_intents(mission_id):
            self.store.set_execution_intent_status(intent["idempotency_key"], "RECONCILIATION_REQUIRED")
            mission = self.store.get_mission(intent["mission_id"])
            self.store.add_event(mission.mission_id, "RECOVERY_RECONCILIATION_REQUIRED", {"idempotency_key": intent["idempotency_key"], "capability_id": intent["capability_id"]})
            if mission.status not in {"COMPLETED", "FAILED", "CANCELLED"}:
                self._set_status(mission, "WAITING_RECONCILIATION", termination_reason="interrupted after execution intent; effect must be reconciled")
            recovered.append(mission.mission_id)
        return recovered

    def summary(self, mission_id: str) -> dict[str, Any]:
        mission = self.store.get_mission(mission_id)
        return {"mission": mission.to_record(), "events": self.store.events(mission_id)}

