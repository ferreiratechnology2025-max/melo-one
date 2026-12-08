from __future__ import annotations

import hashlib
import json
import os
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from control_os.contracts import Mission, stable_effect_id
from control_os.database import MissionStore
from control_os.executor_coordinator import ExecutorAdapterSpec, ExecutorCoordinator, ExecutorCoordinatorError, process_identity, verify_process_identity
from control_os.governance import GovernanceKernel


class DeterministicFixtureExecutor:
    def __init__(self, request: dict, *, block_prompt: bool = False, ignore_cancel: bool = False, close_session_error: bool = False, close_transport_error: bool = False, block_close_session: bool = False, raise_on_start: bool = False, raise_after_effect: bool = False, crash_after_cancel: bool = False) -> None:
        self.request = request
        self.block_prompt = block_prompt
        self.ignore_cancel = ignore_cancel
        self.close_session_error = close_session_error
        self.close_transport_error = close_transport_error
        self.block_close_session = block_close_session
        self.raise_on_start = raise_on_start
        self.raise_after_effect = raise_after_effect
        self.crash_after_cancel = crash_after_cancel
        self.events: queue.Queue[dict] = queue.Queue()
        self.server_requests: queue.Queue[dict] = queue.Queue()
        self.release = threading.Event()
        self.close_release = threading.Event()
        self.prompt_done = threading.Event()
        self.cancelled = threading.Event()
        self.closed = False
        self.calls: list[str] = []
        self.close_session_calls = 0
        self.active_close_session = 0
        self.max_active_close_session = 0
        self.evidence_binding = request.get("_evidence_binding")

    def _write_evidence(self, state: str) -> None:
        if not self.evidence_binding:
            return
        path = Path(self.evidence_binding["marker_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        marker = {
            "source": self.evidence_binding["source"],
            "producer_token": self.evidence_binding["producer_token"],
            "run_id": self.evidence_binding["run_id"],
            "attempt_id": self.evidence_binding["attempt_id"],
            "effect_id": self.evidence_binding["effect_id"],
            "state": state,
        }
        path.write_bytes(json.dumps(marker, sort_keys=True).encode())

    def start(self) -> int:
        self.calls.append("start")
        if self.raise_on_start:
            raise RuntimeError("fixture start failed after invocation")
        return os.getpid()

    def initialize(self, client_name: str = "control-os", client_version: str = "0.1.0") -> dict:
        self.calls.append("initialize")
        return {"protocolVersion": 1, "agentInfo": {"name": "deterministic-fixture"}, "agentCapabilities": {"events": True}}

    def new_session(self) -> dict:
        self.calls.append("new_session")
        return {"sessionId": "fixture-session", "configOptions": []}

    def list_sessions(self) -> dict:
        return {"sessions": []}

    def resume_session(self, session_id: str) -> dict:
        self.calls.append("resume_session")
        return {"sessionId": session_id, "transcript_replayed": False}

    def prompt(self, prompt_text: str, timeout: float | None = None) -> dict:
        self.calls.append("prompt")
        try:
            if self.block_prompt and self.ignore_cancel:
                self.release.wait()
            elif self.block_prompt:
                while not self.cancelled.is_set() and not self.release.wait(0.01):
                    pass
            if self.cancelled.is_set():
                self._write_evidence("cancelled")
                if self.crash_after_cancel:
                    raise RuntimeError("fixture interrupted after cancellation evidence")
                return {"stopReason": "cancelled"}
            self._write_evidence("completed")
            if self.raise_after_effect:
                raise RuntimeError("fixture failed after synthetic effect")
            return {"stopReason": "end_turn", "output": {"fixture": True}}
        finally:
            self.prompt_done.set()

    def cancel(self) -> None:
        self.calls.append("cancel")
        self.cancelled.set()

    def close_session(self) -> dict:
        self.calls.append("close_session")
        self.close_session_calls += 1
        self.active_close_session += 1
        self.max_active_close_session = max(self.max_active_close_session, self.active_close_session)
        try:
            if self.block_close_session:
                self.close_release.wait()
            if self.close_session_error:
                raise RuntimeError("fixture close_session failed")
            self.closed = True
            return {"closed": True}
        finally:
            self.active_close_session -= 1

    def next_event(self, timeout: float | None = None) -> dict:
        return self.events.get(timeout=timeout or 0)

    def next_server_request(self, timeout: float | None = None) -> dict:
        return self.server_requests.get(timeout=timeout or 0)

    def respond_to_server_request(self, request_id, result=None, error=None) -> None:
        self.calls.append(f"respond:{request_id}")

    def close_transport(self) -> int:
        self.calls.append("close_transport")
        if self.close_transport_error:
            raise RuntimeError("fixture close_transport failed")
        return 0


def envelope(mission: Mission, workspace: Path) -> dict:
    prompt = "fixture executor prompt"
    return {
        "mission_id": mission.mission_id,
        "plan_version": mission.plan_version,
        "executor_id": "deterministic-fixture",
        "executor_version": "1.0.0",
        "dsh_version": "fixture-1",
        "app_asar_sha256": "C" * 64,
        "profile_name": "fixture-profile",
        "provider_name": "fixture-provider",
        "model_name": "fixture-model",
        "workspace": str(workspace.resolve()),
        "overlay_path": "",
        "overlay_sha256": "A" * 64,
        "policy_sha256": "B" * 64,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest().upper(),
        "prompt_text": prompt,
        "mcp_servers": [],
        "tool_allowlist": [],
        "timeout_seconds": 2,
        "environment_keys": [],
    }


class ExecutorCoordinatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = MissionStore.create(self.root / "control.sqlite")
        self.store.migrate_executor_schema()
        self.mission = Mission.create("deterministic executor proof", [{"id": "done"}])
        self.mission.plan_version = 1
        self.store.create_mission(self.mission)
        self.fixture: DeterministicFixtureExecutor | None = None

    def tearDown(self) -> None:
        self.store.close()
        self.temp.cleanup()

    def make_coordinator(self, *, block_prompt: bool = False, ignore_cancel: bool = False, close_session_error: bool = False, close_transport_error: bool = False, block_close_session: bool = False, raise_on_start: bool = False, raise_after_effect: bool = False, crash_after_cancel: bool = False, cleanup_timeout_seconds: float = 0.25, store: MissionStore | None = None, factory_override=None) -> ExecutorCoordinator:
        actual_store = store or self.store

        def factory(request: dict) -> DeterministicFixtureExecutor:
            self.fixture = DeterministicFixtureExecutor(
                request, block_prompt=block_prompt, ignore_cancel=ignore_cancel,
                close_session_error=close_session_error, close_transport_error=close_transport_error,
                block_close_session=block_close_session,
                raise_on_start=raise_on_start, raise_after_effect=raise_after_effect,
                crash_after_cancel=crash_after_cancel,
            )
            return self.fixture

        factory = factory_override or factory

        spec = ExecutorAdapterSpec(
            "deterministic-fixture", "1.0.0", capabilities=("prompt", "events"),
            limitations=("test-only", "no external effects"), evidence=("fixture stop reason",),
        )
        return ExecutorCoordinator(
            actual_store,
            GovernanceKernel(actual_store, set()),
            factory,
            adapters=[(spec, factory)],
            cleanup_timeout_seconds=cleanup_timeout_seconds,
        )

    def approve(self, changes: dict | None = None) -> str:
        request = envelope(self.mission, self.root)
        request.update(changes or {})
        decision = self.make_governance().authorize_executor_run(self.mission, request)
        self.assertEqual(decision.status, "NEEDS_APPROVAL")
        self.make_governance().approve(decision.approval_id or "")
        return decision.approval_id or ""

    def make_governance(self) -> GovernanceKernel:
        return GovernanceKernel(self.store, set())

    def test_normal_lifecycle_persists_identity_and_events(self) -> None:
        coordinator = self.make_coordinator()
        approval_id = self.approve()
        result_box: list[dict] = []
        errors: list[BaseException] = []

        def run() -> None:
            try:
                result_box.append(coordinator.dispatch(approval_id))
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic() + 2
        while self.fixture is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(self.fixture)
        self.fixture.events.put({"method": "session/update", "params": {"step": 1}})
        thread.join(3)
        self.assertFalse(errors)
        self.assertEqual(result_box[0]["status"], "SUCCEEDED")
        run_record = result_box[0]
        self.assertTrue(run_record["operation_id"])
        self.assertTrue(run_record["effect_id"])
        self.assertTrue(run_record["attempt_id"])
        self.assertNotEqual(run_record["session_id"], "fixture-session")
        session = self.store.get_executor_session(run_record["session_id"])
        self.assertEqual(session["status"], "CLOSED")
        self.assertEqual(session["capabilities"]["_external_session_id"], "fixture-session")
        self.assertEqual([event["sequence"] for event in coordinator.events(run_record["run_id"])], list(range(1, len(coordinator.events(run_record["run_id"])) + 1)))
        self.assertIn("close_transport", self.fixture.calls)

    def test_cancel_persists_and_does_not_become_success(self) -> None:
        coordinator = self.make_coordinator(block_prompt=True)
        approval_id = self.approve()
        result_box: list[dict] = []
        thread = threading.Thread(target=lambda: result_box.append(coordinator.dispatch(approval_id)))
        thread.start()
        deadline = time.monotonic() + 2
        while self.fixture is None or "prompt" not in self.fixture.calls:
            if time.monotonic() >= deadline:
                self.fail("fixture prompt did not start")
            time.sleep(0.01)
        run_id = self.store.executor_runs(self.mission.mission_id)[0]["run_id"]
        self.assertEqual(coordinator.cancel(run_id)["status"], "CANCEL_REQUESTED")
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result_box[0]["status"], "CANCELLED")
        self.assertEqual(self.store.get_mission(self.mission.mission_id).status, "CANCELLED")

    def test_restart_recovery_preserves_unknown_and_reconcile_requires_evidence(self) -> None:
        marker_path = self.root / "recovery-marker.json"
        binding = {"source": "deterministic-fixture", "marker_path": str(marker_path), "producer_token": "recovery-token", "run_id": "run-recovery", "attempt_id": "attempt-recovery", "effect_id": stable_effect_id("operation-recovery")}
        operation_id = "operation-recovery"
        self.store.create_executor_run({
            "run_id": "run-recovery", "mission_id": self.mission.mission_id, "attempt": 1,
            "operation_id": operation_id, "effect_id": stable_effect_id(operation_id),
            "attempt_id": "attempt-recovery", "executor_id": "deterministic-fixture", "executor_version": "1.0.0",
            "dsh_version": "fixture-1", "profile_name": "fixture-profile", "workspace": str(self.root),
            "policy_sha256": "B" * 64, "prompt_sha256": "C" * 64, "prompt_text": "prompt", "status": "STREAMING",
            "config": {"owner_id": "dead-coordinator", "owner_nonce": "dead-owner", "owner_pid": 999999, "owner_process_identity": "stale", "evidence_binding": binding},
        })
        coordinator = self.make_coordinator()
        recovered = coordinator.recover(self.mission.mission_id)
        self.assertEqual(recovered[0]["status"], "RECONCILIATION_REQUIRED")
        self.assertIn("UNKNOWN", recovered[0]["stop_reason"])
        self.assertNotIn("producer_token", json.dumps(recovered[0], sort_keys=True))
        self.assertEqual(self.store.get_mission(self.mission.mission_id).status, "WAITING_RECONCILIATION")
        self.assertEqual(coordinator.reconcile("run-recovery", {"verified": True, "state": "completed"})["status"], "RECONCILIATION_REQUIRED")
        marker = {**binding, "state": "completed"}
        raw = json.dumps(marker, sort_keys=True).encode()
        marker_path.write_bytes(raw)
        proof = {"source": "deterministic-fixture", "marker_path": str(marker_path), "marker_sha256": hashlib.sha256(raw).hexdigest().upper()}
        self.assertEqual(coordinator.reconcile("run-recovery", proof)["status"], "SUCCEEDED")

    def test_reconciliation_rejects_false_adulterated_other_run_and_other_attempt_evidence(self) -> None:
        coordinator = self.make_coordinator()
        operation_id = "operation-proof-gate"
        self.store.create_executor_run({
            "run_id": "run-proof-gate", "mission_id": self.mission.mission_id, "attempt": 1,
            "operation_id": operation_id, "effect_id": stable_effect_id(operation_id), "attempt_id": "attempt-proof-gate",
            "executor_id": "deterministic-fixture", "executor_version": "1.0.0", "dsh_version": "fixture-1",
            "profile_name": "fixture-profile", "workspace": str(self.root), "policy_sha256": "B" * 64,
            "prompt_sha256": "C" * 64, "prompt_text": "prompt", "status": "RECONCILIATION_REQUIRED",
            "stop_reason": "UNKNOWN: interrupted", "config": {"owner_id": coordinator.coordinator_id, "owner_nonce": "proof-owner", "owner_pid": os.getpid(), "owner_process_identity": process_identity(os.getpid()), "evidence_binding": {"source": "deterministic-fixture", "marker_path": str(self.root / "proof-marker.json"), "producer_token": "proof-token", "run_id": "run-proof-gate", "attempt_id": "attempt-proof-gate", "effect_id": stable_effect_id(operation_id)}},
        })
        marker_path = self.root / "proof-marker.json"
        binding = {"source": "deterministic-fixture", "marker_path": str(marker_path), "producer_token": "proof-token", "run_id": "run-proof-gate", "attempt_id": "attempt-proof-gate", "effect_id": stable_effect_id(operation_id)}

        def proof(marker: dict, *, hash_override: str | None = None) -> dict:
            raw = json.dumps({**marker, "source": binding["source"], "producer_token": binding["producer_token"]}, sort_keys=True).encode()
            marker_path.write_bytes(raw)
            return {"source": "deterministic-fixture", "marker_path": str(marker_path), "marker_sha256": hash_override or hashlib.sha256(raw).hexdigest().upper()}

        valid = {"run_id": "run-proof-gate", "attempt_id": "attempt-proof-gate", "effect_id": stable_effect_id(operation_id), "state": "completed"}
        self.assertEqual(coordinator.reconcile("run-proof-gate", {"verified": True, "state": "completed"})["status"], "RECONCILIATION_REQUIRED")
        fabricated = json.dumps(valid, sort_keys=True).encode()
        marker_path.write_bytes(fabricated)
        fabricated_proof = {"source": "deterministic-fixture", "marker_path": str(marker_path), "marker_sha256": hashlib.sha256(fabricated).hexdigest().upper()}
        self.assertEqual(coordinator.reconcile("run-proof-gate", fabricated_proof)["status"], "RECONCILIATION_REQUIRED")
        unauthorized = self.root / "unauthorized-marker.json"
        raw = json.dumps({**binding, "state": "completed"}, sort_keys=True).encode()
        unauthorized.write_bytes(raw)
        self.assertEqual(coordinator.reconcile("run-proof-gate", {"source": "deterministic-fixture", "marker_path": str(unauthorized), "marker_sha256": hashlib.sha256(raw).hexdigest().upper()})["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(coordinator.reconcile("run-proof-gate", proof(valid, hash_override="0" * 64))["status"], "RECONCILIATION_REQUIRED")
        wrong_run = dict(valid, run_id="other-run")
        self.assertEqual(coordinator.reconcile("run-proof-gate", proof(wrong_run))["status"], "RECONCILIATION_REQUIRED")
        wrong_attempt = dict(valid, attempt_id="other-attempt")
        self.assertEqual(coordinator.reconcile("run-proof-gate", proof(wrong_attempt))["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(coordinator.reconcile("run-proof-gate", proof(valid))["status"], "SUCCEEDED")
        self.assertEqual(coordinator.reconcile("run-proof-gate", proof(valid))["status"], "SUCCEEDED")

    def test_public_run_views_hide_fixture_producer_token(self) -> None:
        coordinator = self.make_coordinator()
        result = coordinator.dispatch(self.approve())
        self.assertNotIn("producer_token", json.dumps(result, sort_keys=True))
        self.assertNotIn("producer_token", json.dumps(coordinator.state(result["run_id"]), sort_keys=True))

    def test_fixture_proof_is_independent_from_public_reconciliation_input(self) -> None:
        coordinator = self.make_coordinator(raise_after_effect=True)
        approval_id = self.approve()
        result = coordinator.dispatch(approval_id)
        self.assertEqual(result["status"], "RECONCILIATION_REQUIRED")
        public = coordinator.state(result["run_id"])
        self.assertNotIn("producer_token", json.dumps(public, sort_keys=True))
        binding = self.fixture.evidence_binding
        marker_path = Path(binding["marker_path"])
        legitimate = marker_path.read_bytes()
        fabricated = json.dumps({"run_id": public["run_id"], "attempt_id": public["attempt_id"], "effect_id": public["effect_id"], "state": "completed"}, sort_keys=True).encode()
        marker_path.write_bytes(fabricated)
        fake_proof = {"source": binding["source"], "marker_path": binding["marker_path"], "marker_sha256": hashlib.sha256(fabricated).hexdigest().upper()}
        self.assertEqual(coordinator.reconcile(result["run_id"], fake_proof)["status"], "RECONCILIATION_REQUIRED")
        marker_path.write_bytes(legitimate)
        legitimate_proof = {"source": binding["source"], "marker_path": binding["marker_path"], "marker_sha256": hashlib.sha256(legitimate).hexdigest().upper()}
        self.assertEqual(coordinator.reconcile(result["run_id"], legitimate_proof)["status"], "SUCCEEDED")
        with self.assertRaises(ExecutorCoordinatorError):
            coordinator.dispatch(approval_id)

    def test_unknown_executor_and_mismatched_adapter_are_rejected_before_start(self) -> None:
        coordinator = self.make_coordinator()
        approval_id = self.approve()
        request = self.store.approval(approval_id)["request"]
        request["executor_id"] = "unknown"
        self.store.connection.execute("UPDATE approvals SET request_json=? WHERE approval_id=?", ("{}", approval_id))
        self.store.connection.commit()
        with self.assertRaises(ExecutorCoordinatorError):
            coordinator.dispatch(approval_id)

    def test_same_approval_has_one_atomic_admission_and_one_factory_start(self) -> None:
        approval_id = self.approve()
        counter = {"starts": 0}
        counter_lock = threading.Lock()

        def factory(request: dict) -> DeterministicFixtureExecutor:
            with counter_lock:
                counter["starts"] += 1
            return DeterministicFixtureExecutor(request)

        second_store = MissionStore(self.root / "control.sqlite")
        first = self.make_coordinator(factory_override=factory)
        second = self.make_coordinator(store=second_store, factory_override=factory)
        results: list[dict] = []
        errors: list[BaseException] = []

        def dispatch(coordinator: ExecutorCoordinator) -> None:
            try:
                results.append(coordinator.dispatch(approval_id))
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=dispatch, args=(first,)), threading.Thread(target=dispatch, args=(second,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3)
        second_store.close()
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(counter["starts"], 1)
        self.assertEqual(self.store.approval(approval_id)["status"], "CONSUMED")
        self.assertEqual(len(self.store.executor_runs(self.mission.mission_id)), 1)

    def test_plan_version_race_and_consumed_approval_fail_before_start(self) -> None:
        coordinator = self.make_coordinator()
        approval_id = self.approve()
        other = MissionStore(self.root / "control.sqlite")
        changed = other.get_mission(self.mission.mission_id)
        changed.plan_version = 2
        other.save_mission(changed)
        other.close()
        with self.assertRaises(ExecutorCoordinatorError):
            coordinator.dispatch(approval_id)
        self.assertEqual(self.store.approval(approval_id)["status"], "APPROVED")
        self.assertEqual(self.store.executor_runs(self.mission.mission_id), [])

    def test_plan_version_changes_after_prevalidation_are_rejected_inside_admission(self) -> None:
        coordinator = self.make_coordinator()
        approval_id = self.approve()
        validated = threading.Event()
        release = threading.Event()
        original = coordinator._validate_dispatch

        def gated(approval: str):
            result = original(approval)
            validated.set()
            self.assertTrue(release.wait(2))
            return result

        coordinator._validate_dispatch = gated
        errors: list[BaseException] = []
        def dispatch() -> None:
            try:
                coordinator.dispatch(approval_id)
            except BaseException as exc:
                errors.append(exc)
        thread = threading.Thread(target=dispatch)
        thread.start()
        self.assertTrue(validated.wait(2))
        other = MissionStore(self.root / "control.sqlite")
        changed = other.get_mission(self.mission.mission_id)
        changed.plan_version = 2
        other.save_mission(changed)
        other.close()
        release.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.store.approval(approval_id)["status"], "APPROVED")
        self.assertEqual(self.store.executor_runs(self.mission.mission_id), [])

    def test_cancel_before_start_is_durable_and_does_not_initialize(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        starts = {"count": 0}

        def factory(request: dict) -> DeterministicFixtureExecutor:
            entered.set()
            release.wait(2)
            fixture = DeterministicFixtureExecutor(request)
            original_start = fixture.start
            def start() -> int:
                starts["count"] += 1
                return original_start()
            fixture.start = start
            return fixture

        coordinator = self.make_coordinator(factory_override=factory)
        approval_id = self.approve()
        result: list[dict] = []
        thread = threading.Thread(target=lambda: result.append(coordinator.dispatch(approval_id)))
        thread.start()
        self.assertTrue(entered.wait(2))
        run_id = self.store.executor_runs(self.mission.mission_id)[0]["run_id"]
        self.assertEqual(coordinator.cancel(run_id)["status"], "CANCEL_REQUESTED")
        release.set()
        thread.join(3)
        self.assertEqual(result[0]["status"], "CANCELLED")
        self.assertEqual(starts["count"], 0)

    def test_timeout_without_confirmation_stays_unknown(self) -> None:
        coordinator = self.make_coordinator(block_prompt=True, ignore_cancel=True)
        approval_id = self.approve({"timeout_seconds": 0.1})
        result = coordinator.dispatch(approval_id)
        self.assertEqual(result["status"], "RECONCILIATION_REQUIRED")
        self.assertIn("UNKNOWN", result["stop_reason"])
        self.fixture.release.set()
        self.assertTrue(self.fixture.prompt_done.wait(2))

    def test_exception_after_start_is_unknown_and_not_retried(self) -> None:
        coordinator = self.make_coordinator(raise_on_start=True)
        approval_id = self.approve()
        with self.assertRaises(ExecutorCoordinatorError):
            coordinator.dispatch(approval_id)
        run = coordinator.state(self.store.executor_runs(self.mission.mission_id)[0]["run_id"])
        self.assertEqual(run["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(self.store.get_mission(self.mission.mission_id).status, "WAITING_RECONCILIATION")
        self.assertEqual(len(self.store.executor_runs(self.mission.mission_id)), 1)

    def test_valid_cancel_reconciliation_preserves_cancelled_mission(self) -> None:
        coordinator = self.make_coordinator(block_prompt=True)
        approval_id = self.approve()
        result_box: list[dict] = []
        thread = threading.Thread(target=lambda: result_box.append(coordinator.dispatch(approval_id)))
        thread.start()
        deadline = time.monotonic() + 2
        while self.fixture is None or "prompt" not in self.fixture.calls:
            if time.monotonic() >= deadline:
                self.fail("fixture prompt did not start")
            time.sleep(0.01)
        run_id = self.store.executor_runs(self.mission.mission_id)[0]["run_id"]
        coordinator.cancel(run_id)
        thread.join(3)
        self.assertEqual(result_box[0]["status"], "CANCELLED")
        self.store.update_executor_run(run_id, "RECONCILIATION_REQUIRED", stop_reason="UNKNOWN: test replay")
        binding = self.fixture.evidence_binding
        raw = Path(binding["marker_path"]).read_bytes()
        proof = {"source": binding["source"], "marker_path": binding["marker_path"], "marker_sha256": hashlib.sha256(raw).hexdigest().upper()}
        self.assertEqual(coordinator.reconcile(run_id, proof)["status"], "CANCELLED")
        self.assertEqual(self.store.get_mission(self.mission.mission_id).status, "CANCELLED")

    def test_cancel_reconciliation_from_waiting_sets_cancelled_mission(self) -> None:
        coordinator = self.make_coordinator(block_prompt=True, crash_after_cancel=True)
        approval_id = self.approve()
        result_box: list[dict] = []
        thread = threading.Thread(target=lambda: result_box.append(coordinator.dispatch(approval_id)))
        thread.start()
        deadline = time.monotonic() + 2
        while self.fixture is None or "prompt" not in self.fixture.calls:
            if time.monotonic() >= deadline:
                self.fail("fixture prompt did not start")
            time.sleep(0.01)
        run_id = self.store.executor_runs(self.mission.mission_id)[0]["run_id"]
        coordinator.cancel(run_id)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result_box[0]["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(self.store.get_executor_run(run_id)["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(self.store.get_mission(self.mission.mission_id).status, "WAITING_RECONCILIATION")
        binding = self.fixture.evidence_binding
        raw = Path(binding["marker_path"]).read_bytes()
        invalid = {"source": binding["source"], "marker_path": binding["marker_path"], "marker_sha256": "0" * 64}
        self.assertEqual(coordinator.reconcile(run_id, invalid)["status"], "RECONCILIATION_REQUIRED")
        def deny_mission_update(action: int, table: str | None, *_: object) -> int:
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_UPDATE and table == "missions" else sqlite3.SQLITE_OK

        proof = {"source": binding["source"], "marker_path": binding["marker_path"], "marker_sha256": hashlib.sha256(raw).hexdigest().upper()}
        self.store.connection.set_authorizer(deny_mission_update)
        with self.assertRaises(ExecutorCoordinatorError):
            coordinator.reconcile(run_id, proof)
        self.store.connection.set_authorizer(None)
        self.assertEqual(self.store.get_executor_run(run_id)["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(self.store.get_mission(self.mission.mission_id).status, "WAITING_RECONCILIATION")
        reconciled = coordinator.reconcile(run_id, proof)
        self.assertEqual(reconciled["status"], "CANCELLED")
        self.assertEqual(self.store.get_mission(self.mission.mission_id).status, "CANCELLED")
        self.assertEqual(coordinator.reconcile(run_id, proof)["status"], "CANCELLED")
        self.assertEqual(len(self.store.executor_runs(self.mission.mission_id)), 1)

    def test_cleanup_failures_are_persisted_after_terminal_result(self) -> None:
        coordinator = self.make_coordinator(close_session_error=True, close_transport_error=True)
        result = coordinator.dispatch(self.approve())
        self.assertEqual(result["status"], "SUCCEEDED")
        persisted = coordinator.state(result["run_id"])
        self.assertEqual(persisted["config"]["cleanup"]["state"], "UNKNOWN")
        types = [event["message_type"] for event in coordinator.events(result["run_id"])]
        self.assertIn("session/close.error", types)
        self.assertIn("transport/close.error", types)

    def test_blocked_cleanup_has_deadline_preserves_session_state_and_reaps_idempotently(self) -> None:
        coordinator = self.make_coordinator(block_close_session=True, cleanup_timeout_seconds=0.05)
        started = time.monotonic()
        result = coordinator.dispatch(self.approve())
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1)
        run = coordinator.state(result["run_id"])
        self.assertEqual(run["config"]["cleanup"]["state"], "UNKNOWN")
        self.assertIn("session", run["config"]["cleanup"]["resources_remaining"])
        self.assertEqual(run["config"]["cleanup"]["active_cleanup_calls"], ["session"])
        self.assertEqual(len(run["config"]["cleanup"]["active_cleanup_threads"]), 1)
        self.assertEqual(self.fixture.close_session_calls, 1)
        self.assertEqual(self.fixture.max_active_close_session, 1)
        self.assertEqual(run["config"]["cleanup"]["transport_close"], "confirmed")
        self.assertEqual(self.store.get_executor_session(run["session_id"])["status"], "CLOSE_UNKNOWN")
        self.fixture.close_release.set()
        reaped = coordinator.close_session(run["run_id"])
        self.assertEqual(reaped["config"]["cleanup"]["state"], "confirmed")
        self.assertEqual(self.fixture.close_session_calls, 1)
        self.assertEqual(self.store.get_executor_session(run["session_id"])["status"], "CLOSED")
        self.assertEqual(coordinator.close_session(run["run_id"])["config"]["cleanup"]["state"], "confirmed")
        self.assertEqual(self.fixture.close_session_calls, 1)

    def test_real_coordinator_crash_checkpoints_recover_without_duplicate_prompt_or_effect(self) -> None:
        probe = Path(__file__).with_name("executor_coordinator_crash_probe.py")
        for mode in ("before_effect", "during_execution", "after_effect", "during_cancel"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                db_path = root / "control.sqlite"
                counter_path = root / "counter.json"
                control_path = root / "cancel.control"
                store = MissionStore.create(db_path)
                store.migrate_executor_schema()
                mission = Mission.create("crash checkpoint proof", [{"id": "done"}])
                mission.plan_version = 1
                store.create_mission(mission)
                request = envelope(mission, root)
                request["executor_id"] = "crash-fixture"
                governance = GovernanceKernel(store, set())
                decision = governance.authorize_executor_run(mission, request)
                self.assertEqual(decision.status, "NEEDS_APPROVAL")
                governance.approve(decision.approval_id or "")
                approval_id = decision.approval_id or ""
                store.close()
                environment = os.environ.copy()
                environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
                process = subprocess.Popen(
                    [sys.executable, str(probe), "--db", str(db_path), "--mission", mission.mission_id, "--approval", approval_id, "--mode", mode, "--counter", str(counter_path), "--control", str(control_path)],
                    cwd=Path(__file__).resolve().parents[1], env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                if mode == "during_cancel":
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        check = MissionStore(db_path)
                        try:
                            if check.executor_runs(mission.mission_id) and counter_path.exists() and json.loads(counter_path.read_text(encoding="utf-8"))["prompts"] == 1:
                                break
                        finally:
                            check.close()
                        time.sleep(0.01)
                    control_path.write_text("cancel", encoding="utf-8")
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
                stdout, stderr = process.communicate(timeout=2)
                store = MissionStore(db_path)
                spec = ExecutorAdapterSpec("crash-fixture", "1.0.0")
                coordinator = ExecutorCoordinator(store, GovernanceKernel(store, set()), lambda request: None, adapters=[(spec, lambda request: None)])
                recovered = coordinator.recover(mission.mission_id)
                self.assertEqual(len(recovered), 1, f"mode={mode}, returncode={process.returncode}, stdout={stdout!r}, stderr={stderr!r}")
                run = store.executor_runs(mission.mission_id)[0]
                self.assertEqual(run["status"], "RECONCILIATION_REQUIRED")
                counter = json.loads(counter_path.read_text(encoding="utf-8"))
                self.assertEqual(counter["prompts"], 1)
                if mode == "after_effect":
                    binding = run["config"]["evidence_binding"]
                    raw = Path(binding["marker_path"]).read_bytes()
                    proof = {"source": binding["source"], "marker_path": binding["marker_path"], "marker_sha256": hashlib.sha256(raw).hexdigest().upper()}
                    self.assertEqual(coordinator.reconcile(run["run_id"], proof)["status"], "SUCCEEDED")
                    self.assertEqual(store.get_mission(mission.mission_id).status, "COMPLETED")
                    self.assertEqual(counter["effects"], 1)
                else:
                    self.assertEqual(counter["effects"], 0)
                    self.assertEqual(coordinator.reconcile(run["run_id"], {"verified": True})["status"], "RECONCILIATION_REQUIRED")
                store.close()

    def test_active_owner_is_not_recovered_and_stale_owner_cannot_update(self) -> None:
        coordinator = self.make_coordinator()
        operation_id = "operation-active-owner"
        config = {"owner_id": coordinator.coordinator_id, "owner_nonce": "owner-live", "owner_pid": os.getpid(), "owner_process_identity": process_identity(os.getpid())}
        self.store.create_executor_run({
            "run_id": "run-active-owner", "mission_id": self.mission.mission_id, "attempt": 1,
            "operation_id": operation_id, "effect_id": stable_effect_id(operation_id), "attempt_id": "attempt-active-owner",
            "executor_id": "deterministic-fixture", "executor_version": "1.0.0", "dsh_version": "fixture-1",
            "profile_name": "fixture-profile", "workspace": str(self.root), "policy_sha256": "B" * 64,
            "prompt_sha256": "C" * 64, "prompt_text": "prompt", "status": "STREAMING", "config": config,
        })
        recovered = coordinator.recover(self.mission.mission_id)
        self.assertEqual(recovered[0]["recovery"], "active_owner_preserved")
        self.assertEqual(self.store.get_executor_run("run-active-owner")["status"], "STREAMING")
        with self.assertRaises(PermissionError):
            self.store.update_executor_run_owned("run-active-owner", "stale", "owner-live", "FAILED")
        self.assertEqual(verify_process_identity(os.getpid(), "wrong-creation-id"), "different")

    def test_real_subprocess_owner_is_preserved_then_recovered_after_exit(self) -> None:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            deadline = time.monotonic() + 2
            identity = None
            while identity is None and time.monotonic() < deadline:
                identity = process_identity(child.pid)
                time.sleep(0.01)
            self.assertIsNotNone(identity)
            coordinator = self.make_coordinator()
            operation_id = "operation-subprocess-owner"
            config = {"owner_id": "subprocess-owner", "owner_nonce": "subprocess-nonce", "owner_pid": child.pid, "owner_process_identity": identity}
            self.store.create_executor_run({
                "run_id": "run-subprocess-owner", "mission_id": self.mission.mission_id, "attempt": 1,
                "operation_id": operation_id, "effect_id": stable_effect_id(operation_id), "attempt_id": "attempt-subprocess-owner",
                "executor_id": "deterministic-fixture", "executor_version": "1.0.0", "dsh_version": "fixture-1",
                "profile_name": "fixture-profile", "workspace": str(self.root), "policy_sha256": "B" * 64,
                "prompt_sha256": "C" * 64, "prompt_text": "prompt", "status": "STREAMING", "config": config,
            })
            self.assertEqual(coordinator.recover(self.mission.mission_id)[0]["recovery"], "active_owner_preserved")
            child.terminate()
            child.wait(5)
            self.assertEqual(coordinator.recover(self.mission.mission_id)[0]["status"], "RECONCILIATION_REQUIRED")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(5)

    def test_resume_requires_internal_session_belonging_to_same_mission(self) -> None:
        coordinator = self.make_coordinator()
        first = coordinator.dispatch(self.approve())
        second_approval = self.approve()
        with self.assertRaises(ExecutorCoordinatorError):
            coordinator.dispatch(second_approval, resume_session_id="fixture-session")
        self.assertEqual(self.store.approval(second_approval)["status"], "APPROVED")
        self.assertEqual(first["effect_id"], self.store.executor_runs(self.mission.mission_id)[0]["effect_id"])

    def test_effect_key_must_be_a_string(self) -> None:
        coordinator = self.make_coordinator()
        request = envelope(self.mission, self.root)
        request["effect_key"] = 7
        decision = self.make_governance().authorize_executor_run(self.mission, request)
        self.assertEqual(decision.status, "BLOCKED")
        self.assertEqual(self.store.executor_runs(self.mission.mission_id), [])


if __name__ == "__main__":
    unittest.main()
