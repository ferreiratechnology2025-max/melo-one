from __future__ import annotations
import ctypes
import hashlib
import json
import os
import queue
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .contracts import fingerprint, new_id, now_iso, stable_effect_id
from .database import MissionStore
from .executors import AgentExecutor
from .governance import GovernanceKernel


TERMINAL_RUN_STATES = frozenset({"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"})


class ExecutorCoordinatorError(RuntimeError):
    """The coordinator refused an unsafe or invalid lifecycle transition."""


def process_identity(pid: int | None) -> str | None:
    """Return a creation identity so PID reuse cannot prove ownership."""
    if not pid:
        return None
    if os.name == "nt":
        class FileTime(ctypes.Structure):
            _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return None
        created = FileTime()
        exited = FileTime()
        kernel = FileTime()
        user = FileTime()
        try:
            if not ctypes.windll.kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None
            return str((int(created.high) << 32) | int(created.low))
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        fields = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8").split()
        return fields[21]
    except (FileNotFoundError, OSError, ValueError, IndexError):
        return None


def verify_process_identity(pid: int | None, expected: str | None) -> str:
    if not pid or not expected:
        return "unknown"
    actual = process_identity(pid)
    if actual == expected:
        if os.name == "nt":
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if handle:
                exit_code = ctypes.c_uint32()
                try:
                    if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and int(exit_code.value) != 259:
                        return "missing"
                finally:
                    ctypes.windll.kernel32.CloseHandle(handle)
        return "alive"
    if actual is not None:
        return "different"
    try:
        os.kill(int(pid), 0)
        return "unknown"
    except ProcessLookupError:
        return "missing"
    except PermissionError:
        return "unknown"
    except OSError as exc:
        return "missing" if getattr(exc, "winerror", None) == 87 else "unknown"


@dataclass(frozen=True)
class ExecutorAdapterSpec:
    executor_id: str
    version: str
    capabilities: tuple[str, ...] = ()
    operations: tuple[str, ...] = ("start", "initialize", "new_session", "resume_session", "prompt", "cancel", "close", "reconcile")
    limitations: tuple[str, ...] = ()
    recovery: str = "UNKNOWN unless deterministic fixture evidence proves a terminal state"
    cancellation: str = "cooperative; confirmation comes from the adapter stop reason"
    event_format: str = "adapter dictionaries are persisted with direction and sequence"
    evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.executor_id.strip() or not self.version.strip():
            raise ValueError("executor identity and version are required")
        if not self.operations:
            raise ValueError("adapter must declare operations")

    def to_dict(self) -> dict[str, Any]:
        return {
            "executor_id": self.executor_id,
            "version": self.version,
            "capabilities": list(self.capabilities),
            "operations": list(self.operations),
            "limitations": list(self.limitations),
            "recovery": self.recovery,
            "cancellation": self.cancellation,
            "event_format": self.event_format,
            "evidence": list(self.evidence),
        }


@dataclass
class _Runtime:
    run_id: str
    session_id: str | None
    executor: AgentExecutor | None
    owner_nonce: str
    session_external_id: str | None = None
    cancel_requested: bool = False
    cancel_requested_at: float | None = None
    started: bool = False
    sequence: int = 0
    prompt_thread: threading.Thread | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    cleanup_lock: threading.Lock = field(default_factory=threading.Lock)
    cleanup_active: dict[str, dict[str, Any]] = field(default_factory=dict)
    start_invoked: bool = False


class ExecutorCoordinator:
    """Provider-independent coordinator over the approved V3 store."""

    def __init__(
        self,
        store: MissionStore,
        governance: GovernanceKernel,
        executor_factory: Callable[[dict[str, Any]], AgentExecutor],
        *,
        adapters: list[tuple[ExecutorAdapterSpec, Callable[[dict[str, Any]], AgentExecutor]]] | None = None,
        event_timeout_seconds: float = 0.05,
        cancel_grace_seconds: float = 1.0,
        cleanup_timeout_seconds: float = 0.25,
    ) -> None:
        if store.schema_version() < 3:
            raise ExecutorCoordinatorError("executor schema V3 must be migrated explicitly before coordinator use")
        self._base_store = store
        self._owner_thread = threading.current_thread()
        self._thread_local = threading.local()
        self.governance = governance
        self.executor_factory = executor_factory
        self.event_timeout_seconds = event_timeout_seconds
        self.cancel_grace_seconds = cancel_grace_seconds
        self.cleanup_timeout_seconds = cleanup_timeout_seconds
        self.coordinator_id = new_id("coordinator")
        self.owner_pid = os.getpid()
        self.owner_process_identity = process_identity(self.owner_pid)
        self._adapters: dict[str, tuple[ExecutorAdapterSpec, Callable[[dict[str, Any]], AgentExecutor]]] = {}
        self._runtime: dict[str, _Runtime] = {}
        self._lock = threading.RLock()
        for spec, factory in adapters or []:
            self.register_executor(spec, factory)

    @property
    def store(self) -> MissionStore:
        if threading.current_thread() is self._owner_thread:
            return self._base_store
        local = getattr(self._thread_local, "store", None)
        if local is None:
            local = MissionStore(self._base_store.path)
            self._thread_local.store = local
        return local

    def _close_thread_store(self) -> None:
        if threading.current_thread() is self._owner_thread:
            return
        local = getattr(self._thread_local, "store", None)
        if local is not None:
            local.close()
            self._thread_local.store = None

    def register_executor(self, spec: ExecutorAdapterSpec, factory: Callable[[dict[str, Any]], AgentExecutor] | None = None) -> None:
        if spec.executor_id in self._adapters:
            raise ExecutorCoordinatorError(f"executor already registered: {spec.executor_id}")
        self._adapters[spec.executor_id] = (spec, factory or self.executor_factory)

    def adapters(self) -> list[dict[str, Any]]:
        return [spec.to_dict() for spec, _ in self._adapters.values()]

    def _adapter(self, executor_id: str) -> tuple[ExecutorAdapterSpec, Callable[[dict[str, Any]], AgentExecutor]]:
        try:
            return self._adapters[executor_id]
        except KeyError as exc:
            raise ExecutorCoordinatorError(f"executor is not registered: {executor_id}") from exc

    @staticmethod
    def _operation_identity(mission_id: str, operation_fingerprint: str) -> str:
        return "operation_" + fingerprint({"mission_id": mission_id, "operation_fingerprint": operation_fingerprint})[:32]

    @staticmethod
    def _prompt_hash(prompt_text: str) -> str:
        return hashlib.sha256(prompt_text.encode("utf-8")).hexdigest().upper()

    def _next_attempt(self, mission_id: str) -> int:
        runs = self.store.executor_runs(mission_id)
        return max((int(run["attempt"]) for run in runs), default=0) + 1

    def _owner_config(self, approval_id: str, operation_fingerprint: str, owner_nonce: str, policy_fingerprint: str, evidence_binding: dict[str, Any]) -> dict[str, Any]:
        return {
            "approval_id": approval_id,
            "operation_fingerprint": operation_fingerprint,
            "policy_fingerprint": policy_fingerprint,
            "owner_id": self.coordinator_id,
            "owner_nonce": owner_nonce,
            "owner_pid": self.owner_pid,
            "owner_process_identity": self.owner_process_identity,
            "executor_pid": None,
            "executor_process_identity": None,
            "cleanup": {"state": "not_started"},
            "evidence_binding": evidence_binding,
        }

    def _validate_dispatch(self, approval_id: str) -> tuple[dict[str, Any], Any, dict[str, Any], ExecutorAdapterSpec, Callable[[dict[str, Any]], AgentExecutor]]:
        approval = self.store.approval(approval_id)
        if not approval or approval["status"] != "APPROVED":
            raise ExecutorCoordinatorError("dispatch requires one approved, unused authorization")
        mission = self.store.get_mission(approval["mission_id"])
        request = approval["request"]
        governance = GovernanceKernel(self.store, self.governance.allowed_capabilities, self.governance.allowed_executor_tools)
        decision = governance.authorize_executor_run(mission, request, approval_id)
        if decision.status != "AUTHORIZED":
            raise ExecutorCoordinatorError(decision.reason)
        spec, factory = self._adapter(str(request["executor_id"]))
        if spec.version != request["executor_version"]:
            raise ExecutorCoordinatorError("registered adapter version does not match the approved request")
        effect_key = request.get("effect_key", "default")
        if not isinstance(effect_key, str) or not effect_key.strip():
            raise ExecutorCoordinatorError("effect_key must be a non-empty string")
        return approval, mission, request, spec, factory

    def _set_status(self, runtime: _Runtime, status: str, allow_terminal: bool = False, **fields: Any) -> bool:
        current = self.store.get_executor_run(runtime.run_id)
        if current is None:
            raise KeyError(runtime.run_id)
        if current["status"] in TERMINAL_RUN_STATES:
            return current["status"] == status
        if current["status"] == "CANCEL_REQUESTED" and status not in {"CANCELLED", "RECONCILIATION_REQUIRED"}:
            return False
        self.store.update_executor_run_owned(runtime.run_id, self.coordinator_id, runtime.owner_nonce, status, allow_terminal=allow_terminal, **fields)
        return True

    def _merge_config(self, runtime: _Runtime, **changes: Any) -> dict[str, Any]:
        run = self.store.get_executor_run(runtime.run_id)
        if not run:
            raise KeyError(runtime.run_id)
        config = dict(run["config"])
        config.update(changes)
        self.store.update_executor_run_owned(runtime.run_id, self.coordinator_id, runtime.owner_nonce, allow_terminal=True, config=config)
        return config

    def _event(self, runtime: _Runtime, direction: str, message_type: str, payload: dict[str, Any], *, allow_terminal: bool = False) -> None:
        with runtime.lock:
            self.store.get_executor_run(runtime.run_id)
            runtime.sequence += 1
            try:
                inserted = self.store.add_executor_event_owned(
                    runtime.run_id, self.coordinator_id, runtime.owner_nonce, runtime.sequence,
                    direction, message_type, payload, allow_terminal=allow_terminal,
                )
            except PermissionError as exc:
                raise ExecutorCoordinatorError(str(exc)) from exc
            if inserted == 0:
                runtime.sequence -= 1

    def _record_session(self, run: dict[str, Any], internal_id: str, external_id: str, initialized: dict[str, Any]) -> None:
        capabilities = dict(initialized.get("agentCapabilities", {}))
        capabilities["_external_session_id"] = external_id
        self.store.create_executor_session({
            "session_id": internal_id,
            "mission_id": run["mission_id"],
            "executor_id": run["executor_id"],
            "executor_version": run["executor_version"],
            "dsh_version": run["dsh_version"],
            "profile_name": run["profile_name"],
            "provider_name": run["provider_name"],
            "model_name": run["model_name"],
            "workspace": run["workspace"],
            "overlay_path": run["overlay_path"],
            "overlay_sha256": run["overlay_sha256"],
            "policy_sha256": run["policy_sha256"],
            "protocol_version": initialized.get("protocolVersion"),
            "capabilities": capabilities,
        })

    def _validate_resume(self, request: dict[str, Any], session_id: str | None) -> tuple[str | None, str | None]:
        if session_id is None:
            return None, None
        session = self.store.get_executor_session(session_id)
        if not session:
            raise ExecutorCoordinatorError("resume session is unknown")
        expected = {
            "mission_id": request["mission_id"],
            "executor_id": request["executor_id"],
            "executor_version": request["executor_version"],
            "profile_name": request["profile_name"],
            "provider_name": request.get("provider_name"),
            "model_name": request.get("model_name"),
            "workspace": str(Path(request["workspace"]).resolve()),
            "policy_sha256": request["policy_sha256"],
        }
        for key, value in expected.items():
            if session.get(key) != value:
                raise ExecutorCoordinatorError(f"resume session does not match {key}")
        external_id = session["capabilities"].get("_external_session_id")
        if not isinstance(external_id, str) or not external_id:
            raise ExecutorCoordinatorError("resume session has no external executor identity")
        return session_id, external_id

    def _cancel_requested(self, runtime: _Runtime) -> bool:
        run = self.store.get_executor_run(runtime.run_id)
        requested = bool(run and run["status"] == "CANCEL_REQUESTED")
        with runtime.lock:
            runtime.cancel_requested = runtime.cancel_requested or requested
        return runtime.cancel_requested

    def _ambiguous(self, runtime: _Runtime, reason: str) -> dict[str, Any]:
        return self._finish(runtime, "RECONCILIATION_REQUIRED", stop_reason=f"UNKNOWN: {reason}")

    @staticmethod
    def _public_run(run: dict[str, Any]) -> dict[str, Any]:
        result = dict(run)
        config = dict(result.get("config", {}))
        binding = config.get("evidence_binding")
        if isinstance(binding, dict):
            binding = dict(binding)
            binding.pop("producer_token", None)
            config["evidence_binding"] = binding
        result["config"] = config
        return result

    def dispatch(self, approval_id: str, *, resume_session_id: str | None = None) -> dict[str, Any]:
        try:
            approval, mission, request, spec, factory = self._validate_dispatch(approval_id)
            effect_key = request.get("effect_key", "default")
            resume_internal, resume_external = self._validate_resume(request, resume_session_id)
            attempt = self._next_attempt(mission.mission_id)
            operation_id = self._operation_identity(mission.mission_id, approval["operation_fingerprint"])
            effect_id = stable_effect_id(operation_id, effect_key)
            owner_nonce = new_id("owner")
            run_id = new_id("run")
            attempt_id = new_id("attempt")
            evidence_path = (self.store.path.parent / ".executor-evidence" / f"{run_id}.json").resolve()
            evidence_binding = {
                "source": spec.executor_id,
                "marker_path": str(evidence_path),
                "producer_token": secrets.token_hex(16),
                "run_id": run_id,
                "attempt_id": attempt_id,
                "effect_id": effect_id,
            }
            run_record = {
                "run_id": run_id,
                "mission_id": mission.mission_id,
                "attempt": attempt,
                "operation_id": operation_id,
                "effect_id": effect_id,
                "attempt_id": attempt_id,
                "effect_key": effect_key,
                "plan_version": mission.plan_version,
                "executor_id": request["executor_id"],
                "executor_version": request["executor_version"],
                "dsh_version": request["dsh_version"],
                "profile_name": request["profile_name"],
                "provider_name": request.get("provider_name"),
                "model_name": request.get("model_name"),
                "workspace": request["workspace"],
                "overlay_path": request.get("overlay_path"),
                "overlay_sha256": request.get("overlay_sha256"),
                "policy_sha256": request["policy_sha256"],
                "prompt_sha256": request["prompt_sha256"],
                "prompt_text": request["prompt_text"],
                "mcp_servers": request.get("mcp_servers", []),
                "tool_allowlist": request.get("tool_allowlist", []),
                "config": self._owner_config(approval_id, approval["operation_fingerprint"], owner_nonce, request["policy_fingerprint"], evidence_binding),
                "status": "DISPATCHING",
            }
            self.store.admit_executor_run(approval_id, mission.mission_id, run_record, request)
            runtime = _Runtime(run_id, resume_internal, None, owner_nonce, resume_external)
            with self._lock:
                self._runtime[run_id] = runtime
            executor_request = dict(request, _evidence_binding=evidence_binding)
            executor = factory(executor_request)
            runtime.executor = executor
            if self._cancel_requested(runtime):
                return self._finish(runtime, "CANCELLED", stop_reason="cancelled before executor start")
            runtime.start_invoked = True
            pid = executor.start()
            runtime.started = True
            self._set_status(runtime, "DISPATCHING", process_pid=pid, dispatch_started_at=now_iso())
            self._merge_config(runtime, executor_pid=pid, executor_process_identity=process_identity(pid))
            if self._cancel_requested(runtime):
                try:
                    executor.cancel()
                except BaseException:
                    pass
                return self._ambiguous(runtime, "cancel requested after executor start without stop evidence")
            initialized = executor.initialize()
            self._event(runtime, "in", "initialize", initialized)
            self._set_status(runtime, "INITIALIZED")
            if self._cancel_requested(runtime):
                return self._ambiguous(runtime, "cancel requested after initialize without stop evidence")
            if resume_external:
                session = executor.resume_session(resume_external)
            else:
                session = executor.new_session()
            external_id = session.get("sessionId")
            if not isinstance(external_id, str) or not external_id:
                raise ExecutorCoordinatorError("executor did not return a session identity")
            if runtime.session_id is None:
                runtime.session_id = new_id("session")
                self._record_session(self.store.get_executor_run(run_id), runtime.session_id, external_id, initialized)
            else:
                self.store.update_executor_session(runtime.session_id, "ACTIVE")
            runtime.session_external_id = external_id
            self._set_status(runtime, "SESSION_READY", session_id=runtime.session_id)
            self._event(runtime, "in", "session/resume" if resume_external else "session/new", {
                "sessionId": external_id,
                "internalSessionId": runtime.session_id,
                "result": session,
            })
            if self._cancel_requested(runtime):
                return self._ambiguous(runtime, "cancel requested before prompt without stop evidence")
            self._set_status(runtime, "PROMPT_SENT", prompt_sent_at=now_iso())
            result_box: list[dict[str, Any]] = []
            error_box: list[BaseException] = []

            def prompt_worker() -> None:
                try:
                    result_box.append(executor.prompt(request["prompt_text"], request.get("timeout_seconds")))
                except BaseException as exc:
                    error_box.append(exc)

            worker = threading.Thread(target=prompt_worker, name=f"control-os-prompt-{run_id}", daemon=True)
            runtime.prompt_thread = worker
            worker.start()
            self._set_status(runtime, "STREAMING")
            deadline = time.monotonic() + float(request.get("timeout_seconds") or 60)
            while worker.is_alive():
                self._drain_one(runtime, executor)
                if time.monotonic() >= deadline:
                    with runtime.lock:
                        runtime.cancel_requested = True
                    try:
                        executor.cancel()
                    except BaseException:
                        pass
                    worker.join(self.cancel_grace_seconds)
                    if worker.is_alive():
                        return self._ambiguous(runtime, "timeout; executor did not confirm cancellation")
                    break
            while self._drain_one(runtime, executor):
                pass
            if error_box:
                return self._ambiguous(runtime, f"executor error: {type(error_box[0]).__name__}: {error_box[0]}")
            result = result_box[0] if result_box else {}
            self._event(runtime, "in", "prompt.result", result)
            stop_reason = str(result.get("stopReason", "unknown"))
            cancelled = self._cancel_requested(runtime)
            if stop_reason == "cancelled" and cancelled:
                return self._finish(runtime, "CANCELLED", stop_reason=stop_reason)
            if cancelled:
                return self._ambiguous(runtime, "cancel requested without confirmed cancelled stop reason")
            if stop_reason in {"end_turn", "completed", "success"}:
                return self._finish(runtime, "SUCCEEDED", stop_reason=stop_reason, usage=result.get("usage"))
            if stop_reason in {"timeout", "timed_out"}:
                return self._ambiguous(runtime, f"executor reported {stop_reason}")
            return self._finish(runtime, "FAILED", stop_reason=stop_reason)
        except BaseException as exc:
            try:
                current = self.store.get_executor_run(run_id)
            except UnboundLocalError:
                current = None
            runtime = locals().get("runtime")
            if current and current["status"] not in TERMINAL_RUN_STATES:
                if runtime is not None and (runtime.start_invoked or runtime.started):
                    self._finish(runtime, "RECONCILIATION_REQUIRED", stop_reason=f"UNKNOWN: {type(exc).__name__}: {exc}")
                else:
                    self._finish(runtime, "FAILED", stop_reason=f"{type(exc).__name__}: {exc}")
            raise ExecutorCoordinatorError(str(exc)) from exc
        finally:
            runtime = locals().get("runtime")
            if runtime is not None:
                try:
                    cleanup = self._close_runtime(runtime)
                finally:
                    with self._lock:
                        if locals().get("cleanup", {}).get("state") == "confirmed":
                            self._runtime.pop(runtime.run_id, None)
            self._close_thread_store()

    def _drain_one(self, runtime: _Runtime, executor: AgentExecutor) -> bool:
        drained = False
        try:
            event = executor.next_event(self.event_timeout_seconds)
            self._event(runtime, "in", str(event.get("method", "event")), event)
            drained = True
        except (queue.Empty, TimeoutError):
            pass
        except BaseException as exc:
            self._event(runtime, "in", "event.error", {"error": f"{type(exc).__name__}: {exc}"})
        try:
            request = executor.next_server_request(0)
            self._event(runtime, "in", "server.request", request)
            request_id = request.get("id")
            executor.respond_to_server_request(request_id, result={"outcome": {"outcome": "cancelled"}})
            self._event(runtime, "out", "server.request.denied", {"id": request_id, "reason": "server requests disabled by Control OS"})
            drained = True
        except (queue.Empty, TimeoutError):
            pass
        except BaseException as exc:
            self._event(runtime, "out", "server.request.error", {"error": f"{type(exc).__name__}: {exc}"})
        return drained

    def _finish(self, runtime: _Runtime, status: str, **fields: Any) -> dict[str, Any]:
        if status in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}:
            fields.setdefault("completed_at", now_iso())
        run = self.store.get_executor_run(runtime.run_id)
        mission = self.store.get_mission(run["mission_id"])
        mission_status = None
        mission_termination_reason = None
        if status == "CANCELLED" and mission.status not in {"COMPLETED", "FAILED", "CANCELLED"}:
            mission_status = "CANCELLED"
            mission_termination_reason = "executor cancellation confirmed"
        elif status == "RECONCILIATION_REQUIRED" and mission.status not in {"COMPLETED", "FAILED", "CANCELLED", "WAITING_RECONCILIATION"}:
            mission_status = "WAITING_RECONCILIATION"
            mission_termination_reason = "executor outcome is UNKNOWN"
        elif status in {"SUCCEEDED", "FAILED"} and mission.status == "WAITING_RECONCILIATION":
            mission_status = "COMPLETED" if status == "SUCCEEDED" else "FAILED"
            mission_termination_reason = f"executor outcome reconciled as {status.lower()}"
        try:
            if mission_status is None:
                self._set_status(runtime, status, **fields)
            else:
                self.store.finish_executor_run_owned(
                    runtime.run_id,
                    self.coordinator_id,
                    runtime.owner_nonce,
                    status,
                    mission_status=mission_status,
                    mission_termination_reason=mission_termination_reason,
                    **fields,
                )
        except Exception as exc:
            try:
                self._merge_config(runtime, mission_persistence_error=f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
            raise ExecutorCoordinatorError(f"mission transition was not persisted: {exc}") from exc
        return self._public_run(self.store.get_executor_run(runtime.run_id))

    def _bounded_cleanup_call(self, runtime: _Runtime, operation: str, callback: Callable[[], Any]) -> dict[str, Any]:
        active = runtime.cleanup_active.get(operation)
        if active is not None:
            worker = active["thread"]
            if worker.is_alive():
                return {
                    "state": "timeout", "resource_remaining": True, "thread_active": True,
                    "thread_name": worker.name, "thread_ident": worker.ident, "overlap": False,
                }
            runtime.cleanup_active.pop(operation, None)
            result = dict(active["result"])
            result.update({"thread_active": False, "reaped": True, "overlap": False})
            return result
        result: dict[str, Any] = {}

        def invoke() -> None:
            try:
                result["value"] = callback()
                result["state"] = "confirmed"
            except BaseException as exc:
                result["state"] = "failed"
                result["error"] = f"{type(exc).__name__}: {exc}"

        started = time.monotonic()
        worker = threading.Thread(target=invoke, name=f"control-os-cleanup-{operation}", daemon=True)
        runtime.cleanup_active[operation] = {"thread": worker, "result": result}
        worker.start()
        worker.join(self.cleanup_timeout_seconds)
        result.setdefault("elapsed_ms", round((time.monotonic() - started) * 1000, 2))
        if worker.is_alive():
            result.update({"state": "timeout", "resource_remaining": True, "thread_active": True, "thread_name": worker.name, "thread_ident": worker.ident, "overlap": False})
        return result

    def _close_runtime(self, runtime: _Runtime) -> dict[str, Any]:
        with runtime.cleanup_lock:
            current = self.store.get_executor_run(runtime.run_id)
            previous = current["config"].get("cleanup", {}) if current else {}
            if previous.get("state") == "confirmed":
                return previous
            cleanup: dict[str, Any] = {
                "state": "in_progress", "attempt": int(previous.get("attempt", 0)) + 1,
                "deadline_seconds": self.cleanup_timeout_seconds,
                "prompt_thread_alive": bool(runtime.prompt_thread and runtime.prompt_thread.is_alive()),
                "resources_remaining": [],
            }
            if runtime.session_id and runtime.executor is not None:
                session_result = self._bounded_cleanup_call(runtime, "session", runtime.executor.close_session)
                cleanup["session_close"] = session_result["state"]
                if session_result["state"] == "confirmed":
                    self._event(runtime, "in", "session/close", session_result.get("value") or {}, allow_terminal=True)
                    try:
                        self.store.update_executor_session(runtime.session_id, "CLOSED", now_iso())
                    except BaseException as exc:
                        cleanup["session_record"] = f"failed:{type(exc).__name__}"
                else:
                    cleanup["resources_remaining"].append("session")
                    self._event(runtime, "in", "session/close.error", {"cleanup": True, **session_result}, allow_terminal=True)
                    try:
                        self.store.update_executor_session(runtime.session_id, "CLOSE_UNKNOWN" if session_result["state"] == "timeout" else "CLOSE_FAILED")
                    except BaseException as exc:
                        cleanup["session_record"] = f"failed:{type(exc).__name__}"
            if runtime.executor is not None:
                transport_result = self._bounded_cleanup_call(runtime, "transport", runtime.executor.close_transport)
                if transport_result["state"] == "confirmed" and transport_result.get("value") == 0:
                    cleanup["transport_close"] = "confirmed"
                    self._event(runtime, "in", "transport/close", {"exit_code": 0}, allow_terminal=True)
                else:
                    cleanup["transport_close"] = transport_result["state"] if transport_result["state"] != "confirmed" else f"exit:{transport_result.get('value')}"
                    cleanup["resources_remaining"].append("transport")
                    self._event(runtime, "in", "transport/close.error", {"cleanup": True, **transport_result}, allow_terminal=True)
            cleanup["prompt_thread_alive"] = bool(runtime.prompt_thread and runtime.prompt_thread.is_alive())
            if cleanup["prompt_thread_alive"]:
                cleanup["resources_remaining"].append("prompt_thread")
            cleanup["active_cleanup_calls"] = [operation for operation, active in runtime.cleanup_active.items() if active["thread"].is_alive()]
            cleanup["active_cleanup_threads"] = [
                {"operation": operation, "thread_name": active["thread"].name, "thread_ident": active["thread"].ident}
                for operation, active in runtime.cleanup_active.items() if active["thread"].is_alive()
            ]
            cleanup["state"] = "confirmed" if not cleanup["resources_remaining"] and not cleanup["active_cleanup_calls"] and cleanup.get("transport_close", "confirmed") == "confirmed" and cleanup.get("session_close", "confirmed") == "confirmed" else "UNKNOWN"
            self._merge_config(runtime, cleanup=cleanup)
            return cleanup

    def state(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_executor_run(run_id)
        if run is None:
            raise KeyError(run_id)
        return self._public_run(run)

    def events(self, run_id: str) -> list[dict[str, Any]]:
        return self.store.executor_events(run_id)

    def cancel(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            runtime = self._runtime.get(run_id)
        run = self.store.get_executor_run(run_id)
        if not run:
            raise KeyError(run_id)
        if run["status"] in TERMINAL_RUN_STATES:
            return self._public_run(run)
        owner_nonce = run["config"].get("owner_nonce")
        if run["config"].get("owner_id") != self.coordinator_id or not owner_nonce:
            raise ExecutorCoordinatorError("cancel rejected for a stale coordinator owner")
        cancel_store = MissionStore(self.store.path)
        try:
            cancel_store.update_executor_run_owned(run_id, self.coordinator_id, owner_nonce, "CANCEL_REQUESTED")
        finally:
            cancel_store.close()
        if runtime is not None:
            with runtime.lock:
                runtime.cancel_requested = True
                runtime.cancel_requested_at = time.monotonic()
            if runtime.executor is not None:
                try:
                    runtime.executor.cancel()
                except BaseException:
                    pass
        return self._public_run(self.store.get_executor_run(run_id))

    def close_session(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            runtime = self._runtime.get(run_id)
        if runtime is None:
            return self.state(run_id)
        cleanup = self._close_runtime(runtime)
        if cleanup.get("state") == "confirmed":
            with self._lock:
                self._runtime.pop(run_id, None)
        return self.state(run_id)

    def recover(self, mission_id: str | None = None) -> list[dict[str, Any]]:
        recovered = []
        for run in self.store.unresolved_executor_runs(mission_id):
            config = run["config"]
            owner_id = config.get("owner_id")
            owner_nonce = config.get("owner_nonce")
            owner_state = verify_process_identity(config.get("owner_pid"), config.get("owner_process_identity"))
            if owner_state == "alive":
                recovered.append({**self._public_run(run), "recovery": "active_owner_preserved"})
                continue
            if owner_state not in {"missing", "different"} or not owner_id or not owner_nonce:
                recovered.append({**self._public_run(run), "recovery": "UNKNOWN_owner_identity"})
                continue
            new_nonce = new_id("owner")
            new_config = dict(config, owner_id=self.coordinator_id, owner_nonce=new_nonce, owner_pid=self.owner_pid, owner_process_identity=self.owner_process_identity, takeover_from=owner_id)
            if not self.store.takeover_executor_run(run["run_id"], owner_id, owner_nonce, new_config):
                recovered.append({**self._public_run(run), "recovery": "ownership_race"})
                continue
            runtime = _Runtime(run["run_id"], run.get("session_id"), None, new_nonce)
            recovered.append(self._finish(runtime, "RECONCILIATION_REQUIRED", stop_reason="UNKNOWN: coordinator restarted without terminal evidence"))
        return recovered

    def _verify_fixture_evidence(self, run: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any] | None:
        binding = run["config"].get("evidence_binding", {})
        required = {"source", "marker_path", "producer_token", "run_id", "attempt_id", "effect_id"}
        if not required.issubset(binding) or not {"source", "marker_path", "marker_sha256"}.issubset(evidence) or evidence.get("source") != binding["source"]:
            return None
        path = Path(str(binding["marker_path"])).resolve()
        if str(Path(str(evidence.get("marker_path", ""))).resolve()) != str(path):
            return None
        try:
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest().upper() != str(evidence["marker_sha256"]).upper():
                return None
            marker = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        if (
            marker.get("source") != binding["source"]
            or marker.get("producer_token") != binding["producer_token"]
            or marker.get("run_id") != run["run_id"]
            or marker.get("attempt_id") != binding["attempt_id"]
            or marker.get("effect_id") != run["effect_id"]
        ):
            return None
        if marker.get("state") not in {"completed", "failed", "cancelled"}:
            return None
        if evidence.get("run_id") not in (None, run["run_id"]) or evidence.get("attempt_id") not in (None, run["attempt_id"]):
            return None
        return marker

    def reconcile(self, run_id: str, evidence: dict[str, Any]) -> dict[str, Any]:
        run = self.store.get_executor_run(run_id)
        if not run:
            raise KeyError(run_id)
        if run["status"] != "RECONCILIATION_REQUIRED":
            return self._public_run(run)
        marker = self._verify_fixture_evidence(run, evidence)
        if marker is None:
            return self._public_run(run)
        owner_nonce = run["config"].get("owner_nonce")
        if run["config"].get("owner_id") != self.coordinator_id or not owner_nonce:
            raise ExecutorCoordinatorError("reconcile rejected for a stale coordinator owner")
        runtime = _Runtime(run_id, run.get("session_id"), None, owner_nonce)
        target = {"completed": "SUCCEEDED", "failed": "FAILED", "cancelled": "CANCELLED"}[marker["state"]]
        return self._finish(runtime, target, stop_reason=f"reconciled:{marker['state']}")

