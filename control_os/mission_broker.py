from __future__ import annotations

import json
import base64
import binascii
import hashlib
import mimetypes
import os
import queue
import re
import shutil
import sqlite3
import stat
import subprocess
import threading
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .claude_code import ClaudeCodeConfig, ClaudeCodeError, ClaudeCodeExecutor, ClaudeCodeProcessEnded
from .cline import ClineConfig, ClineExecutor, ClineProcessEnded
from .goose import GooseConfig, GooseExecutor, GooseProcessEnded
from .hermes import HermesConfig, HermesExecutor, HermesProcessEnded
from .opencode_acp import OpenCodeAcpConfig, OpenCodeAcpExecutor, message_text

AUTOMATIC_EXECUTORS = ("codex", "opencode", "claude_code", "cline")
EXECUTOR_PATH_ATTRIBUTES = {
    "codex": "codex_path",
    "opencode": "opencode_path",
    "claude_code": "claude_path",
    "cline": "cline_path",
    "goose": "goose_path",
    "hermes": "hermes_python_path",
}
EXECUTOR_CONFIG_ATTRIBUTES = {
    "cline": ("cline_provider", "cline_model"),
    "goose": ("goose_provider", "goose_model"),
}
EXECUTOR_IDS = frozenset({"codex", "opencode", "claude_code", "cline", "goose", "hermes"})
EXECUTOR_TEST_MARKER = "MELO_EXECUTOR_PROBE_OK"
EXECUTOR_TEST_FILE = "melo_executor_probe.txt"
EXECUTOR_TEST_WARNING = "A prova executa uma chamada real e pode consumir tokens do provedor."
CODEX_MAX_RUNTIME_SECONDS = 7_200.0
CODEX_IDLE_WARNING_SECONDS = 600.0
CODEX_IDLE_TIMEOUT_SECONDS = 1_800.0
CODEX_PROCESS_EXIT_TIMEOUT_SECONDS = 10.0
CANONICAL_PRODUCTION_PATH = "Electron/React → Web API → CognitiveAssistant/Agnes → MissionBroker → native CLI executors"
EXPERIMENTAL_PATH = "MissionStore/ExecutorCoordinator/GovernanceKernel preservado; não é o caminho produtivo atual"
NATIVE_RESUME_EXECUTORS = frozenset({"opencode", "claude_code", "cline", "goose"})
CANCELLATION_NONE = "NONE"
CANCELLATION_REQUESTED = "REQUESTED"
CANCELLATION_CONFIRMED = "CONFIRMED"
CANCELLATION_UNKNOWN = "UNKNOWN"
RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
ACTIVITY_QUEUED = "QUEUED"
ACTIVITY_ACTIVE = "ACTIVE"
ACTIVITY_WAITING = "WAITING"
ACTIVITY_STALLED = "STALLED"
ACTIVITY_FINISHED = "FINISHED"
EXECUTOR_CAPABILITIES = {
    "codex": ("desenvolvimento geral", "edição e testes locais", "missões de implementação"),
    "opencode": ("desenvolvimento", "Skills, plugins e MCP nativos", "integrações técnicas"),
    "claude_code": ("desenvolvimento", "pesquisa técnica", "Skills, plugins e MCP nativos"),
    "cline": ("desenvolvimento", "pesquisa", "plugins, Skills e MCP nativos do Cline"),
    "hermes": ("tarefas experimentais",),
    "goose": ("pesquisa e investigação",),
}
LEARNED_KINDS = {"knowledge", "skill", "tool", "procedure", "connector", "capability"}
ARTIFACT_EXCLUDED_DIR_NAMES = frozenset({
    ".git", ".hg", ".svn", "node_modules", "bower_components", ".pnpm", "vendor",
    ".venv", "venv", "env", "site-packages", "dependencies", "__pycache__",
    ".cache", "cache", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
})
ARTIFACT_DELIVERY_METADATA_NAMES = frozenset({
    "publish_log.json",
    "final_review.json",
    "render_report.json",
    "checkpoint_publish.json",
    "checkpoint_compose.json",
    "delivery.json",
    "deliverables.json",
})
ARTIFACT_DELIVERY_PATH_KEYS = frozenset({
    "export_path",
    "output_path",
    "final_output_path",
    "deliverable_path",
    "final_artifact_path",
    "artifact_path",
})


class MissionBroker:
    """Thin lifecycle adapter around the configured native mission executor."""

    def __init__(
        self,
        root: Path,
        db_path: Path | None = None,
        codex_path: str = "codex.exe",
        opencode_path: str | None = None,
        opencode_model: str | None = None,
        claude_path: str | None = None,
        claude_model: str | None = None,
        cline_path: str | None = None,
        cline_provider: str | None = None,
        cline_model: str | None = None,
        goose_path: str | None = None,
        goose_provider: str | None = None,
        goose_model: str | None = None,
        hermes_python_path: str | None = None,
        hermes_provider: str | None = None,
        hermes_model: str | None = None,
        hermes_base_url: str | None = None,
        hermes_api_key: str | None = None,
    ):
        self.root = Path(root).resolve()
        configured_knowledge_root = os.environ.get("MELO_KNOWLEDGE_ROOT")
        self.knowledge_root = Path(configured_knowledge_root).expanduser().resolve() if configured_knowledge_root else self.root / "data" / "learned_knowledge"
        self.db_path = Path(db_path or self.root / "data" / "e2e_missions.db")
        self.codex_path = codex_path
        self.opencode_path = opencode_path or shutil.which("opencode.cmd") or shutil.which("opencode") or "opencode"
        self.opencode_model = opencode_model
        self.claude_path = claude_path or shutil.which("claude.exe") or shutil.which("claude") or "claude"
        self.claude_model = claude_model
        self._claude_info_cache: dict[str, Any] | None = None
        self.cline_path = cline_path or shutil.which("cline.cmd") or shutil.which("cline") or "cline"
        self.cline_provider = cline_provider
        self.cline_model = cline_model
        self._cline_info_cache: dict[str, Any] | None = None
        self.goose_path = goose_path or shutil.which("goose.exe") or shutil.which("goose") or "goose"
        self.goose_provider = goose_provider
        self.goose_model = goose_model
        self._goose_info_cache: dict[str, Any] | None = None
        self.hermes_python_path = hermes_python_path or os.environ.get("MELO_HERMES_PYTHON")
        self.hermes_provider = hermes_provider
        self.hermes_model = hermes_model
        self.hermes_base_url = hermes_base_url
        self.hermes_api_key = hermes_api_key
        self._hermes_info_cache: dict[str, Any] | None = None
        self._command_version_cache: dict[str, str | None] = {}
        self._lock = threading.RLock()
        self._workers: dict[str, threading.Thread] = {}
        self._active_executions: dict[str, Any] = {}
        self._executor_test_workers: dict[str, threading.Thread] = {}
        self.quality_evaluator: Callable[[dict[str, Any], list[dict[str, Any]], str], dict[str, Any]] | None = None
        self.failure_diagnoser: Callable[[dict[str, Any], list[dict[str, Any]], str], dict[str, Any]] | None = None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.db_path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS missions (
                mission_id TEXT PRIMARY KEY,
                objective TEXT NOT NULL,
                original_request TEXT,
                workspace TEXT NOT NULL,
                executor TEXT NOT NULL,
                status TEXT NOT NULL,
                native_session_id TEXT,
                process_pid INTEGER,
                started_at TEXT,
                ended_at TEXT,
                return_code INTEGER,
                last_event TEXT,
                event_log TEXT NOT NULL,
                final_message TEXT,
                result_json TEXT,
                error TEXT,
                quality_status TEXT,
                quality_reason TEXT,
                quality_correction TEXT,
                quality_feedback TEXT,
                quality_cycles INTEGER NOT NULL DEFAULT 0,
                quality_json TEXT,
                preflight_json TEXT,
                diagnosis_json TEXT,
                recovery_json TEXT,
                cancellation_status TEXT NOT NULL DEFAULT 'NONE',
                cancel_requested_at TEXT,
                cancel_confirmed_at TEXT,
                last_proven_state TEXT,
                last_activity_at TEXT,
                activity_state TEXT,
                activity_reason TEXT,
                native_provider TEXT,
                native_model TEXT,
                native_version TEXT
            )
            """
        )
        mission_columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(missions)").fetchall()}
        for column, definition in (
            ("original_request", "TEXT"),
            ("selection_mode", "TEXT"),
            ("selection_reason", "TEXT"),
            ("quality_status", "TEXT"),
            ("quality_reason", "TEXT"),
            ("quality_correction", "TEXT"),
            ("quality_feedback", "TEXT"),
            ("quality_cycles", "INTEGER NOT NULL DEFAULT 0"),
            ("quality_json", "TEXT"),
            ("preflight_json", "TEXT"),
            ("diagnosis_json", "TEXT"),
            ("recovery_json", "TEXT"),
            ("cancellation_status", "TEXT NOT NULL DEFAULT 'NONE'"),
            ("cancel_requested_at", "TEXT"),
            ("cancel_confirmed_at", "TEXT"),
            ("last_proven_state", "TEXT"),
            ("last_activity_at", "TEXT"),
            ("activity_state", "TEXT"),
            ("activity_reason", "TEXT"),
            ("native_provider", "TEXT"),
            ("native_model", "TEXT"),
            ("native_version", "TEXT"),
        ):
            if column not in mission_columns:
                self.connection.execute(f"ALTER TABLE missions ADD COLUMN {column} {definition}")
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cognitive_messages (
                message_id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                mission_id TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_cognitive_messages_conversation ON cognitive_messages(conversation_id, message_id)"
        )
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS provider_calls (
                call_id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id TEXT,
                conversation_id TEXT,
                correlation_id TEXT,
                profile_id TEXT,
                adapter TEXT NOT NULL,
                model TEXT NOT NULL,
                operation TEXT NOT NULL,
                duration_ms INTEGER NOT NULL,
                input_tokens INTEGER,
                output_tokens INTEGER,
                reported_cost REAL,
                cost_source TEXT,
                billing_mode TEXT NOT NULL DEFAULT 'unknown',
                attempt INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL,
                error_code TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_provider_calls_mission ON provider_calls(mission_id, call_id)"
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_provider_calls_correlation ON provider_calls(correlation_id, call_id)"
        )
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS capability_requests (
                request_id TEXT PRIMARY KEY,
                mission_id TEXT NOT NULL,
                resource TEXT NOT NULL,
                reason TEXT NOT NULL,
                source TEXT NOT NULL,
                license TEXT NOT NULL,
                cost TEXT NOT NULL,
                permissions_json TEXT NOT NULL,
                effects_json TEXT NOT NULL,
                operation TEXT NOT NULL,
                planned_commands_json TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
                decision_note TEXT,
                created_at TEXT NOT NULL,
                decided_at TEXT
            )
            """
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_capability_requests_mission ON capability_requests(mission_id, created_at DESC)"
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_capability_requests_fingerprint ON capability_requests(mission_id, fingerprint)"
        )
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cognitive_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL
            )
            """
        )
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS executor_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL
            )
            """
        )
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cognitive_memories (
                memory_id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                fact TEXT NOT NULL,
                certainty TEXT NOT NULL CHECK (certainty IN ('confirmed', 'inference')),
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_cognitive_memories_updated ON cognitive_memories(updated_at DESC, memory_id DESC)"
        )
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS learned_knowledge (
                knowledge_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                kind TEXT NOT NULL,
                summary TEXT NOT NULL,
                source_mission_id TEXT NOT NULL,
                source_paths_json TEXT NOT NULL,
                library_path TEXT NOT NULL,
                approved_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_learned_knowledge_active ON learned_knowledge(active, created_at DESC)"
        )
        self.connection.commit()
        self._load_executor_paths()
        self._load_executor_configurations()
        self._initialize_operational_traceability()
        self._recover_interrupted_missions()

    def close(self) -> None:
        with self._lock:
            self.connection.close()

    def _initialize_operational_traceability(self) -> None:
        """Persist the canonical path in the existing state mechanism.

        This is deliberately kept in cognitive_settings: it is already part of
        the production SQLite and is not a new catalog, database or governance
        layer.
        """
        defaults = {
            "architecture.canonical_path": CANONICAL_PRODUCTION_PATH,
            "architecture.experimental_path": EXPERIMENTAL_PATH,
            "architecture.executor_classification": json.dumps({
                "codex": {"classification": "operational", "mode": "automatic"},
                "claude_code": {"classification": "operational", "mode": "automatic"},
                "opencode": {"classification": "operational", "mode": "automatic"},
                "goose": {"classification": "operational", "mode": "manual"},
                "hermes": {"classification": "experimental", "mode": "manual"},
                "cline": {"classification": "failed_latest_validation", "mode": "excluded_automatic"},
            }, ensure_ascii=False, sort_keys=True),
            "architecture.executor_limitations": "Cline falhou na última validação por timeout do hub nativo; custos não informados permanecem desconhecidos; Goose e Hermes não entram na seleção automática.",
            "mission.executors-001.status": "NOT_TRACKED",
            "mission.executors-001.note": "Identificador histórico não localizado; nenhuma missão retrospectiva foi criada.",
        }
        for key, value in defaults.items():
            if self.cognitive_setting(key) is None:
                self.set_cognitive_setting(key, value)

    def _recover_interrupted_missions(self) -> None:
        """Reconcile broker-owned active rows after a process restart.

        The broker never kills an orphan process it did not register in this
        process. Such a row is made explicit and requires an owner-selected
        recovery strategy.
        """
        with self._lock:
            rows = self.connection.execute(
                "SELECT * FROM missions WHERE status IN ('RUNNING', 'EVALUATING', 'CORRECTING', 'CANCEL_REQUESTED')"
            ).fetchall()
        for row in rows:
            mission = dict(row)
            previous = str(mission.get("last_proven_state") or mission.get("status") or "UNKNOWN")
            pid = mission.get("process_pid")
            pid_alive = self._pid_is_alive(pid)
            recovery = {}
            raw = mission.get("recovery_json")
            if raw:
                try:
                    recovery = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    recovery = {}
            recovery.update({
                "status": "required",
                "kind": "unknown",
                "reason": "O broker foi reiniciado antes de confirmar o estado nativo da missão.",
                "previous_state": previous,
                "last_proven_state": previous,
                "process_pid": pid,
                "process_alive": pid_alive,
                "native_resume_available": str(mission.get("executor")) in NATIVE_RESUME_EXECUTORS and bool(mission.get("native_session_id")),
                "automatic_retry": False,
            })
            fields: dict[str, Any] = {
                "status": RECOVERY_REQUIRED,
                "last_proven_state": previous,
                "recovery_json": json.dumps(recovery, ensure_ascii=False),
                "error": "Resultado da execução interrompida é desconhecido; escolha uma estratégia explícita de recuperação.",
                "ended_at": self._now(),
                "activity_state": ACTIVITY_STALLED,
                "activity_reason": "O broker foi reiniciado sem confirmação do estado nativo da missão.",
            }
            if str(mission.get("status")) == "CANCEL_REQUESTED":
                fields["cancellation_status"] = CANCELLATION_UNKNOWN
            self._update(str(mission["mission_id"]), **fields)
            self._append_operational_event(
                str(mission["mission_id"]),
                "mission.recovery_required",
                recovery,
            )

    @staticmethod
    def _pid_is_alive(pid: Any) -> bool:
        try:
            value = int(pid)
        except (TypeError, ValueError):
            return False
        if value <= 0:
            return False
        try:
            os.kill(value, 0)
        except (OSError, ValueError):
            return False
        return True

    @staticmethod
    def _terminate_owned_process(process: Any, *, force: bool = False) -> None:
        """Terminate only the process tree rooted at a broker-owned PID."""
        try:
            pid = int(process.pid)
        except (AttributeError, TypeError, ValueError):
            pid = 0
        if pid <= 0:
            terminator = getattr(process, "kill" if force else "terminate", None)
            if callable(terminator):
                terminator()
            return
        try:
            if process.poll() is not None:
                return
        except (AttributeError, OSError):
            pass
        if os.name == "nt":
            command = ["taskkill", "/PID", str(pid), "/T"]
            if force:
                command.append("/F")
            try:
                # /PID /T scopes the operation to this mission's owned tree;
                # no unrelated process is enumerated or selected.
                subprocess.run(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                    timeout=CODEX_PROCESS_EXIT_TIMEOUT_SECONDS,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            if process.poll() is None:
                terminator = getattr(process, "kill" if force else "terminate", None)
                if callable(terminator):
                    terminator()
        except (AttributeError, OSError, ProcessLookupError):
            pass

    @staticmethod
    def _annotate_event_line(line: str, received_at: str) -> str:
        raw = line.rstrip("\r\n")
        try:
            value: Any = json.loads(raw)
        except json.JSONDecodeError:
            value = {"type": "raw", "raw": raw}
        if not isinstance(value, dict):
            value = {"type": "json", "value": value}
        value.setdefault("melo_received_at", received_at)
        return json.dumps(value, ensure_ascii=False)

    @staticmethod
    def _native_identity(payload: Any) -> dict[str, str]:
        aliases = {
            "native_provider": {"provider", "provider_name", "providername", "provider_id"},
            "native_model": {"model", "model_name", "modelname"},
            "native_version": {"version", "cli_version", "cliversion", "executor_version", "executorversion"},
        }
        found: dict[str, str] = {}

        def visit(value: Any, depth: int = 0) -> None:
            if depth > 4 or len(found) == len(aliases):
                return
            if isinstance(value, dict):
                for key, item in value.items():
                    normalized = str(key).replace("-", "_").casefold()
                    for target, accepted in aliases.items():
                        if target not in found and normalized in accepted and isinstance(item, (str, int, float)):
                            text = str(item).strip()
                            if text:
                                found[target] = text[:160]
                    if isinstance(item, (dict, list)):
                        visit(item, depth + 1)
            elif isinstance(value, list):
                for item in value:
                    visit(item, depth + 1)

        visit(payload)
        return found

    @staticmethod
    def _codex_timeout_reason(elapsed_seconds: float, idle_seconds: float, *, max_runtime: float = CODEX_MAX_RUNTIME_SECONDS, idle_timeout: float = CODEX_IDLE_TIMEOUT_SECONDS) -> str | None:
        if idle_seconds >= idle_timeout:
            return "idle"
        if elapsed_seconds >= max_runtime:
            return "maximum"
        return None

    def _persist_event(self, mission_id: str, event_path: Path, payload: dict[str, Any]) -> dict[str, Any]:
        received_at = self._now()
        annotated = dict(payload)
        annotated.setdefault("melo_received_at", received_at)
        line = json.dumps(annotated, ensure_ascii=False)
        with event_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        self._record_event(mission_id, line, received_at=received_at)
        return annotated

    def _register_execution(self, mission_id: str, runtime: Any) -> None:
        with self._lock:
            self._active_executions[mission_id] = runtime

    def _unregister_execution(self, mission_id: str) -> None:
        with self._lock:
            self._active_executions.pop(mission_id, None)

    def _runtime_is_alive(self, runtime: Any) -> bool:
        process = getattr(runtime, "process", None)
        if process is not None:
            try:
                return process.poll() is None
            except (AttributeError, OSError):
                return False
        return not bool(getattr(runtime, "cancelled", False))

    def _cancellation_requested(self, mission_id: str) -> bool:
        mission = self.show(mission_id)
        return mission.get("status") in {"CANCEL_REQUESTED", "CANCELLED"} or mission.get("cancellation_status") in {
            CANCELLATION_REQUESTED,
            CANCELLATION_CONFIRMED,
            CANCELLATION_UNKNOWN,
        }

    def _append_operational_event(self, mission_id: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        mission = self.show(mission_id)
        path = Path(mission["event_log"])
        path.parent.mkdir(parents=True, exist_ok=True)
        event = {"type": event_type, "mission_id": mission_id, "at": self._now(), **(payload or {})}
        with self._lock:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            self._record_event(mission_id, json.dumps(event, ensure_ascii=False), received_at=event["at"], activity=False)

    def _cancel_pending_capability_requests(self, mission_id: str) -> None:
        now = self._now()
        with self._lock:
            self.connection.execute(
                "UPDATE capability_requests SET status='REJECTED', decision_note=?, decided_at=? WHERE mission_id=? AND status='PENDING'",
                ("Missão cancelada antes da autorização; nenhuma operação será aprovada.", now, mission_id),
            )
            self.connection.commit()

    def _cancel_result_json(self, mission_id: str) -> str | None:
        with self._lock:
            row = self.connection.execute("SELECT result_json FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
        if not row or not row["result_json"]:
            return None
        try:
            result = json.loads(row["result_json"])
        except (TypeError, json.JSONDecodeError):
            return None
        if isinstance(result, dict):
            result["status"] = "CANCELLED"
            result["cancellation_status"] = CANCELLATION_CONFIRMED
            return json.dumps(result, ensure_ascii=False)
        return None

    def _confirm_cancellation(self, mission_id: str, reason: str = "Cancelamento confirmado pelo executor nativo.") -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission.get("status") == "CANCELLED" and mission.get("cancellation_status") == CANCELLATION_CONFIRMED:
            return mission
        result_json = self._cancel_result_json(mission_id)
        fields: dict[str, Any] = {
            "status": "CANCELLED",
            "cancellation_status": CANCELLATION_CONFIRMED,
            "cancel_confirmed_at": mission.get("cancel_confirmed_at") or self._now(),
            "ended_at": mission.get("ended_at") or self._now(),
            "quality_status": None,
            "error": reason,
            "activity_state": ACTIVITY_FINISHED,
            "activity_reason": "Cancelamento confirmado; artefatos e eventos preservados.",
        }
        if result_json is not None:
            fields["result_json"] = result_json
        self._update(mission_id, **fields)
        self._cancel_pending_capability_requests(mission_id)
        self._append_operational_event(
            mission_id,
            "mission.cancel_confirmed",
            {"reason": reason, "preserved_artifacts": True, "preserved_event_log": True},
        )
        return self.show(mission_id)

    def _maybe_confirm_cancellation(self, mission_id: str) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission.get("status") != "CANCEL_REQUESTED":
            return mission
        with self._lock:
            worker = self._workers.get(mission_id)
            runtime = self._active_executions.get(mission_id)
        worker_alive = bool(worker and worker.is_alive() and worker is not threading.current_thread())
        runtime_alive = self._runtime_is_alive(runtime) if runtime is not None else False
        pid_alive = self._pid_is_alive(mission.get("process_pid"))
        if worker_alive or runtime_alive or pid_alive:
            return mission
        return self._confirm_cancellation(mission_id)

    def cancel_mission(self, mission_id: str) -> dict[str, Any]:
        """Request idempotent cancellation of only this mission's execution."""
        mission = self.show(mission_id)
        status = str(mission.get("status"))
        if status in {"COMPLETED", "FAILED", RECOVERY_REQUIRED}:
            return mission
        if status == "CANCELLED":
            return mission
        if status == "CANCEL_REQUESTED":
            return self._maybe_confirm_cancellation(mission_id)
        now = self._now()
        with self._lock:
            current = self.connection.execute(
                "SELECT status, cancellation_status, cancel_requested_at, process_pid FROM missions WHERE mission_id=?",
                (mission_id,),
            ).fetchone()
            if current is None:
                raise KeyError(f"mission not found: {mission_id}")
            if current["status"] == "CANCELLED":
                return self.show(mission_id)
            runtime = self._active_executions.get(mission_id)
            worker = self._workers.get(mission_id)
        if status in {"QUEUED", "WAITING_AUTHORIZATION"}:
            self._update(
                mission_id,
                status="CANCELLED",
                cancellation_status=CANCELLATION_CONFIRMED,
                cancel_requested_at=mission.get("cancel_requested_at") or now,
                cancel_confirmed_at=now,
                last_proven_state=status,
                ended_at=now,
                error="Missão cancelada antes do despacho; nenhum novo ciclo será iniciado.",
                activity_state=ACTIVITY_FINISHED,
                activity_reason="Cancelada antes do despacho.",
            )
            self._cancel_pending_capability_requests(mission_id)
            self._append_operational_event(
                mission_id,
                "mission.cancel_requested",
                {"previous_state": status, "dispatch_prevented": True, "idempotent": True},
            )
            self._append_operational_event(
                mission_id,
                "mission.cancel_confirmed",
                {"requested_state": status, "dispatch_prevented": True, "preserved_artifacts": True},
            )
            return self.show(mission_id)

        previous_state = str(mission.get("last_proven_state") or status)
        self._update(
            mission_id,
            status="CANCEL_REQUESTED",
            cancellation_status=CANCELLATION_REQUESTED,
            cancel_requested_at=mission.get("cancel_requested_at") or now,
            last_proven_state=previous_state,
            error="Cancelamento solicitado; aguardando confirmação do executor nativo.",
        )
        self._cancel_pending_capability_requests(mission_id)
        self._append_operational_event(
            mission_id,
            "mission.cancel_requested",
            {"previous_state": previous_state, "executor": mission.get("executor"), "idempotent": True},
        )
        if runtime is not None:
            try:
                cancel = getattr(runtime, "cancel", None)
                if callable(cancel):
                    cancel()
                else:
                    process = getattr(runtime, "process", None)
                    if process is not None and process.poll() is None:
                        process.terminate()
            except Exception as exc:
                if self._runtime_is_alive(runtime):
                    self._update(mission_id, error=f"Cancelamento nativo não confirmado: {type(exc).__name__}: {exc}")
        elif worker and worker.is_alive():
            # The worker may be between status persistence and adapter registration.
            pass
        elif self._pid_is_alive(mission.get("process_pid")):
            self._mark_recovery_required(mission_id, reason="PID persistido continua vivo após reinício; não foi encerrado por segurança.", cancellation_unknown=True)
            return self.show(mission_id)
        return self._maybe_confirm_cancellation(mission_id)

    def _mark_recovery_required(self, mission_id: str, *, reason: str, cancellation_unknown: bool = False) -> dict[str, Any]:
        mission = self.show(mission_id)
        recovery = mission.get("recovery") if isinstance(mission.get("recovery"), dict) else {}
        recovery = {
            **recovery,
            "status": "required",
            "kind": "unknown",
            "reason": reason,
            "previous_state": mission.get("last_proven_state") or mission.get("status"),
            "process_pid": mission.get("process_pid"),
            "process_alive": self._pid_is_alive(mission.get("process_pid")),
            "native_resume_available": mission.get("executor") in NATIVE_RESUME_EXECUTORS and bool(mission.get("native_session_id")),
            "automatic_retry": False,
        }
        self._update(
            mission_id,
            status=RECOVERY_REQUIRED,
            cancellation_status=CANCELLATION_UNKNOWN if cancellation_unknown else mission.get("cancellation_status") or CANCELLATION_NONE,
            recovery_json=json.dumps(recovery, ensure_ascii=False),
            ended_at=self._now(),
            error=reason,
            activity_state=ACTIVITY_STALLED,
            activity_reason=reason,
        )
        self._append_operational_event(mission_id, "mission.recovery_required", recovery)
        return self.show(mission_id)

    def recover_mission(self, mission_id: str, strategy: str, *, confirm_unknown: bool = False) -> dict[str, Any]:
        strategy = str(strategy or "").strip().lower()
        if strategy not in {"native_resume", "retry"}:
            raise ValueError("estratégia de recuperação inválida")
        mission = self.show(mission_id)
        if mission.get("status") != RECOVERY_REQUIRED:
            raise ValueError("a missão não está aguardando recuperação explícita")
        if self._pid_is_alive(mission.get("process_pid")):
            raise ValueError("o processo nativo anterior ainda está vivo; o broker não iniciará uma duplicata")
        recovery = mission.get("recovery") if isinstance(mission.get("recovery"), dict) else {}
        if not confirm_unknown:
            raise ValueError("o resultado anterior é desconhecido; confirme explicitamente a possibilidade de nova execução")
        if strategy == "native_resume":
            if mission.get("executor") not in NATIVE_RESUME_EXECUTORS or not mission.get("native_session_id"):
                raise ValueError("este executor não oferece uma sessão nativa retomável comprovada")
        decision = {
            "strategy": strategy,
            "confirmed_unknown": True,
            "at": self._now(),
            "previous_state": mission.get("last_proven_state") or recovery.get("previous_state"),
            "native_resume": strategy == "native_resume",
        }
        recovery = {**recovery, "status": "planned", "decision": decision, "automatic_retry": False}
        self._update(
            mission_id,
            status="QUEUED",
            cancellation_status=CANCELLATION_NONE,
            cancel_requested_at=None,
            cancel_confirmed_at=None,
            ended_at=None,
            error=None,
            quality_status=None,
            quality_reason=None,
            quality_correction=None,
            quality_json=None,
            recovery_json=json.dumps(recovery, ensure_ascii=False),
            activity_state=ACTIVITY_QUEUED,
            activity_reason="Recuperação explícita registrada; aguardando novo despacho.",
            last_activity_at=self._now(),
        )
        self._append_operational_event(mission_id, "mission.recovery_decided", decision)
        return self.start_async(mission_id)

    def _load_executor_paths(self) -> None:
        with self._lock:
            rows = self.connection.execute(
                "SELECT setting_key, setting_value FROM executor_settings WHERE setting_key LIKE 'executor:%:path'"
            ).fetchall()
        for row in rows:
            parts = str(row["setting_key"]).split(":")
            if len(parts) != 3 or parts[1] not in EXECUTOR_PATH_ATTRIBUTES:
                continue
            value = str(row["setting_value"]).strip()
            if value:
                setattr(self, EXECUTOR_PATH_ATTRIBUTES[parts[1]], value)

    def _load_executor_configurations(self) -> None:
        with self._lock:
            rows = self.connection.execute(
                "SELECT setting_key, setting_value FROM executor_settings WHERE setting_key LIKE 'executor:%'"
            ).fetchall()
        for row in rows:
            parts = str(row["setting_key"]).split(":")
            if len(parts) != 3 or parts[1] not in EXECUTOR_CONFIG_ATTRIBUTES or parts[2] not in {"provider", "model"}:
                continue
            value = str(row["setting_value"]).strip()
            if value:
                setattr(self, EXECUTOR_CONFIG_ATTRIBUTES[parts[1]][0 if parts[2] == "provider" else 1], value)

    def configure_quality_evaluator(
        self,
        evaluator: Callable[[dict[str, Any], list[dict[str, Any]], str], dict[str, Any]] | None,
    ) -> None:
        self.quality_evaluator = evaluator

    def configure_failure_diagnoser(
        self,
        diagnoser: Callable[[dict[str, Any], list[dict[str, Any]], str], dict[str, Any]] | None,
    ) -> None:
        self.failure_diagnoser = diagnoser

    def configure_hermes(self, *, provider: str, model: str, base_url: str, api_key: str | None = None) -> None:
        """Apply an already validated cognitive provider without persisting its secret."""
        self.hermes_provider = provider.strip() or None
        self.hermes_model = model.strip() or None
        self.hermes_base_url = base_url.strip() or None
        self.hermes_api_key = api_key
        self._hermes_info_cache = None

    def available_executors(self, *, probe: bool = True) -> list[dict[str, Any]]:
        # Fast callers must not block on native CLI probes; callers opt into probing explicitly.
        claude = self._claude_info() if probe else (self._claude_info_cache or {"version": None, "authenticated": False, "auth_method": None})
        cline = self._cline_info() if probe else (self._cline_info_cache or self._cached_cline_info())
        goose = self._goose_info() if probe else (self._goose_info_cache or self._cached_goose_info())
        hermes = self._hermes_info() if probe else (self._hermes_info_cache or self._cached_hermes_info())
        known = (
            {
                "id": "codex",
                "name": "Codex",
                "available": self._command_available(self.codex_path),
                "description": "Executor local de missões do Mission Broker",
                "model": None,
                "configured": self._command_available(self.codex_path),
                "configuration": "disponível" if self._command_available(self.codex_path) else "não instalado",
                "provider": "Codex CLI",
                "auth_method": "configuração nativa",
                "command": self.codex_path,
                "version": self._cached_command_version("codex", self.codex_path) if probe else self._command_version_cache.get("codex"),
                "enabled": self._executor_enabled("codex"),
                "automatic_allowed": self._executor_automatic_allowed("codex"),
            },
            {
                "id": "opencode",
                "name": "OpenCode",
                "available": self._command_available(self.opencode_path),
                "description": "Executor ACP com Skills, plugins e MCP nativos do OpenCode",
                "model": self.opencode_model or "modelo nativo",
                "configured": self._command_available(self.opencode_path),
                "configuration": "disponível" if self._command_available(self.opencode_path) else "não instalado",
                "provider": "configuração nativa",
                "auth_method": "configuração nativa",
                "command": self.opencode_path,
                "version": self._cached_command_version("opencode", self.opencode_path) if probe else self._command_version_cache.get("opencode"),
                "enabled": self._executor_enabled("opencode"),
                "automatic_allowed": self._executor_automatic_allowed("opencode"),
            },
            {
                "id": "claude_code",
                "name": "Claude Code",
                "available": self._command_available(self.claude_path) and bool(claude["authenticated"]),
                "description": "Executor CLI com inteligência, Skills, plugins e MCP nativos do Claude Code",
                "model": self.claude_model or os.environ.get("ANTHROPIC_MODEL") or "modelo padrão Claude Code",
                "version": claude.get("version"),
                "configured": bool(claude["authenticated"]),
                "configuration": "autenticado" if claude["authenticated"] else "autenticação ausente",
                "provider": "Claude Code",
                "auth_method": claude.get("auth_method"),
                "command": self.claude_path,
                "enabled": self._executor_enabled("claude_code"),
                "automatic_allowed": self._executor_automatic_allowed("claude_code"),
            },
            {
                "id": "cline",
                "name": "Cline",
                "available": self._command_available(self.cline_path) and bool(cline["configured"]) and bool(cline["operational"]),
                "description": "Executor CLI com ferramentas, plugins, Skills e MCP nativos do Cline",
                "model": self.cline_model or cline.get("model") or "agnes-3.0-flash",
                "version": cline.get("version"),
                "configured": bool(cline["configured"]),
                "configuration": self._cline_configuration_label(cline),
                "provider": self.cline_provider or cline.get("provider"),
                "auth_method": cline.get("auth_method"),
                "command": self.cline_path,
                "operational": bool(cline["operational"]),
                "enabled": self._executor_enabled("cline"),
                "automatic_allowed": self._executor_automatic_allowed("cline"),
            },
            {
                "id": "goose",
                "name": "Goose",
                "available": self._command_available(self.goose_path) and bool(goose["configured"]) and self._goose_operational(),
                "description": "Executor CLI com extensões, ferramentas e Skills nativos do Goose",
                "model": self.goose_model or goose.get("model"),
                "version": goose.get("version"),
                "configured": bool(goose["configured"]),
                "configuration": self._goose_configuration_label(goose),
                "provider": self.goose_provider or goose.get("provider"),
                "auth_method": "configuração nativa",
                "command": self.goose_path,
                "operational": self._goose_operational(),
                "enabled": self._executor_enabled("goose"),
                "automatic_allowed": self._executor_automatic_allowed("goose"),
            },
            {
                "id": "hermes",
                "name": "Hermes",
                "available": self._hermes_available(hermes),
                "description": "Executor nativo com ferramentas, Skills, memória e plugins do Hermes",
                "model": hermes.get("model"),
                "version": hermes.get("version"),
                "configured": hermes.get("configured", False),
                "configuration": self._hermes_configuration_label(hermes),
                "provider": hermes.get("provider"),
                "auth_method": "configuração nativa",
                "command": hermes.get("python_path"),
                "operational": bool(hermes.get("operational")),
                "enabled": self._executor_enabled("hermes"),
                "automatic_allowed": self._executor_automatic_allowed("hermes"),
            },
        )
        detected = {
            "codex": self._command_available(self.codex_path),
            "opencode": self._command_available(self.opencode_path),
            "claude_code": self._command_available(self.claude_path),
            "cline": self._command_available(self.cline_path),
            "goose": self._command_available(self.goose_path),
            "hermes": bool(hermes.get("python_path") and hermes.get("source_path")),
        }
        authenticated = {
            "codex": None,
            "opencode": None,
            "claude_code": bool(claude.get("authenticated")),
            "cline": bool(cline.get("configured")),
            "goose": bool(goose.get("configured")),
            "hermes": None,
        }
        for item in known:
            item["detected"] = detected[item["id"]]
            item["authenticated"] = authenticated[item["id"]]
            validation, validation_status = self._executor_validation_for_card(item)
            item["last_validation"] = validation
            item["validation_status"] = validation_status
            if validation is not None:
                item["operational"] = validation_status == "passed"
            elif item["id"] not in {"cline", "goose", "hermes"}:
                item["operational"] = False
            else:
                item["operational"] = bool(item.get("operational", False))
        return list(known)

    def default_executor(self) -> str:
        with self._lock:
            row = self.connection.execute(
                "SELECT setting_value FROM executor_settings WHERE setting_key='default_executor'"
            ).fetchone()
        return str(row["setting_value"]) if row else "codex"

    def executor_selection_context(self, limit: int = 100) -> dict[str, Any]:
        cards = self.available_executors(probe=False)
        history = self.list(limit)
        context_cards: list[dict[str, Any]] = []
        for card in cards:
            executor_id = str(card["id"])
            previous = [item for item in history if item.get("executor") == executor_id]
            completed = sum(1 for item in previous if item.get("status") == "COMPLETED")
            failed = sum(1 for item in previous if item.get("status") == "FAILED")
            quality_approved = sum(1 for item in previous if item.get("quality_status") == "APPROVED")
            quality_rejected = sum(1 for item in previous if item.get("quality_status") == "REJECTED")
            telemetry = [
                item.get("result", {}).get("telemetry", {})
                for item in previous
                if isinstance(item.get("result"), dict) and isinstance(item.get("result", {}).get("telemetry"), dict)
            ]
            durations = [float(item.get("total_duration_seconds") or item.get("duration_seconds")) for item in telemetry if item.get("total_duration_seconds") is not None or item.get("duration_seconds") is not None]
            reported_costs = [float(item["total_reported_cost"] if item.get("total_reported_cost") is not None else item["reported_cost"]) for item in telemetry if item.get("total_reported_cost") is not None or item.get("reported_cost") is not None]
            cost_statuses = {str(item.get("cost_status") or "unknown") for item in telemetry}
            resource_names = sorted({
                str(resource)
                for item in telemetry
                for resource in item.get("resources_used", [])
                if str(resource).strip()
            })[:40]
            automatic_eligible, eligibility_reason = self._automatic_eligibility(
                card,
                quality_approved=quality_approved,
            )
            context_cards.append({
                "id": executor_id,
                "name": card["name"],
                "available": bool(card["available"]),
                "configured": bool(card["configured"]),
                "operational": bool(card.get("operational", False)),
                "enabled": bool(card.get("enabled", True)),
                "model": card.get("model"),
                "version": card.get("version"),
                "configuration": card.get("configuration"),
                "automatic_allowed": bool(card.get("automatic_allowed", False)),
                "automatic_eligible": automatic_eligible,
                "automatic_eligibility_reason": eligibility_reason,
                "capabilities": list(EXECUTOR_CAPABILITIES.get(executor_id, ())),
                "demonstrated_history": {
                    "completed": completed,
                    "failed": failed,
                    "known_missions": len(previous),
                },
                "quality_approved": quality_approved,
                "quality_rejected": quality_rejected,
                "performance": {
                    "missions_with_telemetry": len(telemetry),
                    "average_duration_seconds": round(sum(durations) / len(durations), 2) if durations else None,
                    "total_reported_cost": round(sum(reported_costs), 8) if reported_costs else None,
                    "cost_status": "reported" if telemetry and cost_statuses == {"reported"} else "partial" if reported_costs else "unknown",
                    "input_tokens": sum(int(item["total_input_tokens"] if item.get("total_input_tokens") is not None else item["input_tokens"]) for item in telemetry if item.get("total_input_tokens") is not None or item.get("input_tokens") is not None) or None,
                    "output_tokens": sum(int(item["total_output_tokens"] if item.get("total_output_tokens") is not None else item["output_tokens"]) for item in telemetry if item.get("total_output_tokens") is not None or item.get("output_tokens") is not None) or None,
                    "corrections": sum(int(item.get("corrections") or 0) for item in telemetry),
                    "human_interventions": sum(1 for item in telemetry if item.get("human_intervention_required")),
                    "resources_used": resource_names,
                },
                "cost": "não mensurado; não iniciar serviço pago adicional",
            })
        return {
            "automatic_executor_policy": {
                "allowed": [
                    str(item["id"])
                    for item in context_cards
                    if item.get("automatic_eligible")
                ],
                "experimental_excluded": ["hermes"],
                "unavailable_excluded": ["goose"],
                "default_when_uncertain": self.default_executor(),
                "cost_rule": "custo desconhecido não é custo zero; não preferir preço menor quando a qualidade ou a adequação forem inferiores",
            },
            "executors": context_cards,
        }

    def resolve_automatic_executor(self, requested: str | None, rationale: str | None = None) -> dict[str, str | None]:
        requested_id = str(requested or "").strip().lower()
        reason = str(rationale or "").strip()
        cards = {item["id"]: item for item in self.executor_selection_context()["executors"]}
        candidate = cards.get(requested_id, {})
        if candidate.get("automatic_eligible"):
            return {
                "executor": requested_id,
                "selection_mode": "automatic",
                "selection_reason": reason or f"Agnes selecionou {requested_id} entre os executores automáticos disponíveis.",
            }
        default = self.default_executor()
        if requested_id and requested_id not in AUTOMATIC_EXECUTORS:
            reason = f"A sugestão {requested_id} não pode ser selecionada automaticamente; aplicado o padrão {default}."
        elif requested_id:
            eligibility_reason = candidate.get("automatic_eligibility_reason") or "não atende às condições de seleção automática"
            reason = f"O executor sugerido {requested_id} não está elegível: {eligibility_reason}; aplicado o padrão {default}."
        return {
            "executor": None,
            "selection_mode": "default",
            "selection_reason": reason or f"Agnes não indicou uma seleção aplicável; aplicado o padrão {default}.",
        }

    @staticmethod
    def _automatic_eligibility(card: dict[str, Any], *, quality_approved: int) -> tuple[bool, str]:
        if not card.get("available"):
            return False, "executor indisponível, não configurado ou não validado"
        if not card.get("enabled", True):
            return False, "executor desabilitado"
        if not card.get("automatic_allowed", False):
            return False, "seleção automática desabilitada nas configurações"
        if card.get("id") == "cline" and quality_approved < 1:
            return False, "Cline exige ao menos uma missão concluída e aprovada como evidência operacional"
        return True, "disponível, habilitado e autorizado"

    def update_executor_settings(
        self,
        executor: str,
        *,
        path: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        enabled: bool | None = None,
        automatic_allowed: bool | None = None,
    ) -> dict[str, Any]:
        if executor not in EXECUTOR_IDS:
            raise ValueError(f"executor desconhecido: {executor}")
        if (provider is not None or model is not None) and executor not in EXECUTOR_CONFIG_ATTRIBUTES:
            raise ValueError("este executor mantém provedor e modelo na configuração nativa")
        for label, value in (("provedor", provider), ("modelo", model)):
            if value is not None and not value.strip():
                raise ValueError(f"informe o {label} do executor")
            if value is not None and len(value.strip()) > 200:
                raise ValueError(f"o {label} do executor é grande demais")
        if path is not None:
            path = path.strip()
            if not path or not self._command_available(path):
                raise ValueError("o caminho do executor não existe e não está disponível no PATH")
            with self._lock:
                self.connection.execute(
                    "INSERT INTO executor_settings(setting_key, setting_value) VALUES (?, ?) "
                    "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                    (f"executor:{executor}:path", path),
                )
                self.connection.commit()
            setattr(self, EXECUTOR_PATH_ATTRIBUTES[executor], path)
            self._command_version_cache.pop(executor, None)
            if executor == "claude_code":
                self._claude_info_cache = None
            elif executor == "cline":
                self._cline_info_cache = None
            elif executor == "goose":
                self._goose_info_cache = None
            elif executor == "hermes":
                self._hermes_info_cache = None
        for name, value in (("provider", provider), ("model", model)):
            if value is None:
                continue
            with self._lock:
                self.connection.execute(
                    "INSERT INTO executor_settings(setting_key, setting_value) VALUES (?, ?) "
                    "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                    (f"executor:{executor}:{name}", value.strip()),
                )
                self.connection.commit()
            setattr(self, EXECUTOR_CONFIG_ATTRIBUTES[executor][0 if name == "provider" else 1], value.strip())
            if executor == "cline":
                self._cline_info_cache = None
            else:
                self._goose_info_cache = None
        values = {
            "enabled": enabled,
            "automatic_allowed": automatic_allowed,
        }
        with self._lock:
            for name, value in values.items():
                if value is None:
                    continue
                self.connection.execute(
                    "INSERT INTO executor_settings(setting_key, setting_value) VALUES (?, ?) "
                    "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                    (f"executor:{executor}:{name}", "true" if value else "false"),
                )
            self.connection.commit()
        if path is not None or provider is not None or model is not None:
            self._set_executor_operational(executor, False)
        return {"executors": self.available_executors(), "default": self.default_executor()}

    def _prepare_executor_test(self, executor: str) -> dict[str, Any]:
        if executor not in EXECUTOR_IDS:
            raise ValueError(f"executor desconhecido: {executor}")
        card = next(item for item in self.available_executors() if item["id"] == executor)
        configuration = self._executor_configuration_snapshot(card)
        record: dict[str, Any] = {
            "id": executor,
            "test_id": f"executor_validation_{uuid.uuid4().hex[:16]}",
            "status": "running",
            "phase": "preflight",
            "started_at": self._now(),
            "completed_at": None,
            "progress": [],
            "checks": {
                "detection": "pending",
                "configuration": "pending",
                "authentication": "pending",
                "execution": "pending",
                "verification": "pending",
            },
            "configuration": configuration,
            "configuration_fingerprint": configuration["fingerprint"],
            "warning": EXECUTOR_TEST_WARNING,
            "ok": False,
            "error": None,
            "guidance": None,
        }

        def fail(phase: str, error: str, guidance: str) -> dict[str, Any]:
            record["status"] = "failed"
            record["phase"] = phase
            record["completed_at"] = self._now()
            record["checks"][phase] = "failed"
            record["error"] = error
            record["guidance"] = guidance
            self._save_executor_validation(record)
            self._set_executor_operational(executor, False)
            return record

        if not card.get("detected"):
            return fail(
                "detection",
                "O executável/runtime não foi detectado.",
                "Instale o executor pelo mecanismo oficial ou salve um caminho válido no cartão e repita o teste.",
            )
        record["checks"]["detection"] = "passed"
        record["progress"].append("detection")
        if not card.get("configured"):
            return fail(
                "configuration",
                "O executor foi detectado, mas sua configuração não está completa.",
                "Configure o provedor/modelo e os parâmetros exigidos pelo executor no mecanismo oficial.",
            )
        record["checks"]["configuration"] = "passed"
        record["progress"].append("configuration")
        if card.get("authenticated") is False:
            return fail(
                "authentication",
                "O executor foi configurado, mas não está autenticado.",
                "Faça login ou atualize a credencial pelo mecanismo oficial do executor; o MELO ONE não copia credenciais.",
            )
        record["checks"]["authentication"] = "not_observed" if card.get("authenticated") is None else "passed"
        record["progress"].append("authentication")
        self._set_executor_operational(executor, False)
        self._save_executor_validation(record)
        return record

    def _discard_executor_test_mission(self, mission_id: str) -> None:
        with self._lock:
            self.connection.execute("DELETE FROM capability_requests WHERE mission_id=?", (mission_id,))
            self.connection.execute("DELETE FROM cognitive_messages WHERE mission_id=?", (mission_id,))
            self.connection.execute("DELETE FROM missions WHERE mission_id=?", (mission_id,))
            self.connection.commit()

    @staticmethod
    def _safe_validation_error(value: Any) -> str:
        text = str(value or "").strip()
        text = re.sub(r"(?i)(authorization\s*:\s*bearer\s+|(?:api[_ -]?key|token|secret|password|senha)\s*[:=]\s*)\S+", r"\1[REDACTED]", text)
        text = re.sub(r"\b(?:sk|cpk)[-_][A-Za-z0-9_-]{8,}\b", "[REDACTED]", text, flags=re.IGNORECASE)
        return text[:2_000]

    def _execute_executor_test(self, executor: str, record: dict[str, Any]) -> dict[str, Any]:
        started_monotonic = time.monotonic()
        record["phase"] = "executing"
        record["checks"]["execution"] = "running"
        self._save_executor_validation(record)
        temporary_root = Path(tempfile.mkdtemp(prefix="melo-executor-test-"))
        mission_id: str | None = None
        try:
            mission = self.submit(
                (
                    f"Execute uma prova funcional curta e controlada. No workspace atual, crie exatamente o arquivo "
                    f"{EXECUTOR_TEST_FILE} contendo exatamente {EXECUTOR_TEST_MARKER}. Leia o arquivo para confirmar "
                    "que ele existe e responda incluindo exatamente esse marcador. Não use internet, não leia "
                    "credenciais, não modifique arquivos fora do workspace e não crie outros artefatos."
                ),
                workspace=temporary_root / "workspace",
                executor=executor,
                selection_mode="validation",
                selection_reason="Prova funcional solicitada pelo proprietário.",
                preflight={
                    "complexity": "light",
                    "purpose": "confirmar execução real do adaptador",
                    "acceptance_criteria": [
                        {"id": "probe_file", "criterion": f"{EXECUTOR_TEST_FILE} contém {EXECUTOR_TEST_MARKER}"},
                        {"id": "probe_response", "criterion": "a resposta final repete o marcador"},
                    ],
                    "resources": [],
                    "knowledge": [],
                    "risks": ["a chamada real pode consumir tokens do provedor"],
                },
            )
            mission_id = mission["mission_id"]
            run_result = self.run(mission_id)
            workspace = Path(mission["workspace"]).resolve()
            probe_path = workspace / EXECUTOR_TEST_FILE
            artifact_verified = False
            try:
                artifact_verified = probe_path.read_text(encoding="utf-8").strip() == EXECUTOR_TEST_MARKER
            except (OSError, UnicodeError):
                artifact_verified = False
            response_verified = False
            final_path_value = run_result.get("final_message")
            if final_path_value:
                final_path = Path(str(final_path_value)).resolve()
                try:
                    final_path.relative_to(temporary_root.resolve())
                    response_verified = EXECUTOR_TEST_MARKER in final_path.read_text(encoding="utf-8")
                except (OSError, UnicodeError, ValueError):
                    response_verified = False
            result_payload = run_result.get("result") if isinstance(run_result.get("result"), dict) else {}
            telemetry = result_payload.get("telemetry") if isinstance(result_payload.get("telemetry"), dict) else {}
            execution_ok = run_result.get("status") == "COMPLETED"
            passed = bool(execution_ok and artifact_verified and response_verified)
            record["checks"]["execution"] = "passed" if execution_ok else "failed"
            record["checks"]["verification"] = "passed" if artifact_verified and response_verified else "failed"
            record["progress"].extend(["execution", "verification"])
            if passed:
                error = None
                guidance = None
            elif not execution_ok:
                error = self._safe_validation_error(run_result.get("error") or "O executor não concluiu a execução funcional.")
                guidance = "Confirme a autenticação, o provedor/modelo e os logs nativos do executor; depois repita o teste."
                if "session.create timed out" in error.casefold():
                    guidance = "O hub nativo do Cline expirou ao criar a sessão. Execute `cline doctor fix`, confirme o login no Cline e repita o teste."
            else:
                error = "A execução terminou, mas a resposta ou o arquivo de verificação não foi confirmado."
                guidance = "Verifique se o executor consegue escrever e ler no workspace autorizado e repita o teste."
            record.update({
                "status": "passed" if passed else "failed",
                "phase": "completed" if passed else "failed",
                "completed_at": self._now(),
                "ok": passed,
                "error": error,
                "guidance": guidance,
                "observed_provider": result_payload.get("provider"),
                "observed_model": result_payload.get("model"),
                "evidence": {
                    "execution_status": run_result.get("status"),
                    "return_code": run_result.get("return_code"),
                    "artifact_verified": artifact_verified,
                    "response_verified": response_verified,
                    "event_count": result_payload.get("event_count"),
                    "duration_seconds": telemetry.get("duration_seconds") or round(time.monotonic() - started_monotonic, 2),
                    "input_tokens": telemetry.get("input_tokens"),
                    "output_tokens": telemetry.get("output_tokens"),
                    "cost_status": telemetry.get("cost_status", "unknown"),
                },
            })
            self._set_executor_operational(executor, passed)
            self._save_executor_validation(record)
            return record
        except Exception as exc:
            record["checks"]["execution"] = "failed"
            record["phase"] = "failed"
            record["status"] = "failed"
            record["completed_at"] = self._now()
            record["error"] = self._safe_validation_error(f"{type(exc).__name__}: {exc}")
            record["guidance"] = "Revise a configuração e a autenticação do executor; se o problema persistir, consulte a mensagem nativa exibida pelo adaptador."
            record["evidence"] = {"execution_status": "exception", "duration_seconds": round(time.monotonic() - started_monotonic, 2)}
            self._set_executor_operational(executor, False)
            self._save_executor_validation(record)
            return record
        finally:
            if mission_id:
                try:
                    self._discard_executor_test_mission(mission_id)
                except Exception:
                    pass
            shutil.rmtree(temporary_root, ignore_errors=True)

    def test_executor(self, executor: str) -> dict[str, Any]:
        """Run a short real probe through the same broker adapters as a mission."""
        with self._lock:
            worker = self._executor_test_workers.get(executor)
            if worker and worker.is_alive():
                return self._load_executor_validation(executor) or {"id": executor, "status": "running", "ok": False}
        record = self._prepare_executor_test(executor)
        return record if record["status"] != "running" else self._execute_executor_test(executor, record)

    def start_executor_test(self, executor: str) -> dict[str, Any]:
        with self._lock:
            worker = self._executor_test_workers.get(executor)
            if worker and worker.is_alive():
                return self._load_executor_validation(executor) or {"id": executor, "status": "running", "ok": False}
            record = self._prepare_executor_test(executor)
            if record["status"] != "running":
                return record
            worker = threading.Thread(
                target=self._finish_executor_test,
                args=(executor, record),
                name=f"melo-executor-test-{executor}",
                daemon=True,
            )
            self._executor_test_workers[executor] = worker
            worker.start()
            return record

    def _finish_executor_test(self, executor: str, record: dict[str, Any]) -> None:
        try:
            self._execute_executor_test(executor, record)
        finally:
            with self._lock:
                self._executor_test_workers.pop(executor, None)

    def set_default_executor(self, executor: str) -> str:
        self._validate_executor(executor, require_available=True)
        with self._lock:
            self.connection.execute(
                "INSERT INTO executor_settings(setting_key, setting_value) VALUES ('default_executor', ?) "
                "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                (executor,),
            )
            self.connection.commit()
        return executor

    def submit(
        self,
        objective: str,
        workspace: Path | None = None,
        executor: str | None = None,
        selection_mode: str | None = None,
        selection_reason: str | None = None,
        preflight: dict[str, Any] | None = None,
        original_request: str | None = None,
    ) -> dict[str, Any]:
        if not objective.strip():
            raise ValueError("mission objective cannot be empty")
        original_request = str(original_request if original_request is not None else objective)
        if not original_request.strip():
            original_request = objective
        executor = executor or self.default_executor()
        self._validate_executor(executor)
        mission_id = f"mission_{uuid.uuid4().hex[:16]}"
        mission_workspace = Path(workspace) if workspace else self.root / "runs" / mission_id / "workspace"
        mission_workspace = mission_workspace.resolve()
        mission_workspace.mkdir(parents=True, exist_ok=True)
        event_name = f"{executor}.{mission_id}.events.jsonl" if executor == "hermes" else f"{executor}.events.jsonl"
        event_log = mission_workspace.parent / event_name
        selection_mode = str(selection_mode or "manual").strip()[:40]
        selection_reason = str(selection_reason or "").strip()[:2_000]
        preflight_json = json.dumps(preflight, ensure_ascii=False) if isinstance(preflight, dict) else None
        queued_at = self._now()
        with self._lock:
            self.connection.execute(
                "INSERT INTO missions(mission_id, objective, original_request, workspace, executor, status, event_log, selection_mode, selection_reason, preflight_json, last_activity_at, activity_state, activity_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (mission_id, objective, original_request, str(mission_workspace), executor, "QUEUED", str(event_log), selection_mode, selection_reason, preflight_json, queued_at, ACTIVITY_QUEUED, "Missão recebida; aguardando despacho."),
            )
            self.connection.commit()
        return self.show(mission_id)

    @staticmethod
    def _command_available(command: str | None) -> bool:
        if not command:
            return False
        if Path(command).is_file():
            return True
        return shutil.which(command) is not None

    @staticmethod
    def _is_reparse_point(path: Path) -> bool:
        """Reject symlinks and Windows junctions without following them."""
        try:
            if path.is_symlink():
                return True
            attributes = int(getattr(path.lstat(), "st_file_attributes", 0))
        except OSError:
            return True
        return bool(attributes & int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)))

    @classmethod
    def _artifact_paths(cls, workspace: Path):
        """Yield only pertinent regular files inside the mission workspace."""
        root = Path(workspace).resolve()
        pending = [root]
        while pending:
            current = pending.pop()
            try:
                entries = sorted(current.iterdir(), key=lambda item: item.name.casefold(), reverse=True)
            except OSError:
                continue
            for path in entries:
                if cls._is_reparse_point(path):
                    continue
                try:
                    resolved = path.resolve()
                    resolved.relative_to(root)
                except (OSError, ValueError):
                    continue
                if path.is_dir():
                    if path.name.casefold() in ARTIFACT_EXCLUDED_DIR_NAMES:
                        continue
                    pending.append(path)
                elif path.is_file():
                    yield path

    @classmethod
    def _artifact_snapshot(cls, workspace: Path) -> dict[str, tuple[int, int]]:
        snapshot: dict[str, tuple[int, int]] = {}
        for path in cls._artifact_paths(workspace):
            try:
                stat = path.stat()
            except OSError:
                continue
            snapshot[str(path.relative_to(workspace))] = (int(stat.st_size), int(stat.st_mtime_ns))
        return snapshot

    @staticmethod
    def _command_version(command: str | None) -> str | None:
        if not MissionBroker._command_available(command):
            return None
        try:
            result = subprocess.run(
                [str(command), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=8, env=os.environ.copy(), check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        output = (result.stdout or result.stderr).strip()
        return output.splitlines()[0] if output else None

    def _cached_command_version(self, executor: str, command: str | None) -> str | None:
        if executor not in self._command_version_cache:
            self._command_version_cache[executor] = self._command_version(command)
        return self._command_version_cache[executor]

    @staticmethod
    def _cline_package_version(command: str | None) -> str | None:
        if not command:
            return None
        executable = Path(command)
        candidates = (
            executable.parent / "node_modules" / "cline" / "package.json",
            Path.home() / "AppData" / "Roaming" / "npm" / "node_modules" / "cline" / "package.json",
        )
        for candidate in candidates:
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
                version = payload.get("version")
                if isinstance(version, str) and version:
                    return version
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
        return None

    def _executor_setting_bool(self, key: str, default: bool) -> bool:
        with self._lock:
            row = self.connection.execute(
                "SELECT setting_value FROM executor_settings WHERE setting_key=?", (key,)
            ).fetchone()
        return default if row is None else str(row["setting_value"]).casefold() == "true"

    def _executor_enabled(self, executor: str) -> bool:
        return self._executor_setting_bool(f"executor:{executor}:enabled", True)

    def _executor_automatic_allowed(self, executor: str) -> bool:
        return self._executor_setting_bool(f"executor:{executor}:automatic_allowed", executor in AUTOMATIC_EXECUTORS)

    def _load_executor_validation(self, executor: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.connection.execute(
                "SELECT setting_value FROM executor_settings WHERE setting_key=?",
                (f"executor:{executor}:last_validation",),
            ).fetchone()
        if row is None:
            return None
        try:
            value = json.loads(str(row["setting_value"]))
        except (TypeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def _save_executor_validation(self, record: dict[str, Any]) -> None:
        executor = str(record["id"])
        with self._lock:
            self.connection.execute(
                "INSERT INTO executor_settings(setting_key, setting_value) VALUES (?, ?) "
                "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                (f"executor:{executor}:last_validation", json.dumps(record, ensure_ascii=False)),
            )
            self.connection.commit()

    @staticmethod
    def _executor_configuration_snapshot(card: dict[str, Any]) -> dict[str, Any]:
        snapshot = {
            "id": card.get("id"),
            "command": card.get("command"),
            "version": card.get("version"),
            "provider": card.get("provider"),
            "model": card.get("model"),
            "detected": bool(card.get("detected")),
            "configured": bool(card.get("configured")),
            "authenticated": card.get("authenticated"),
        }
        snapshot["fingerprint"] = hashlib.sha256(
            json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return snapshot

    def _executor_validation_for_card(self, card: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        validation = self._load_executor_validation(str(card["id"]))
        if validation is None:
            return None, "legacy" if card.get("operational") else "not_tested"
        status = str(validation.get("status") or "failed")
        if validation.get("configuration_fingerprint") != self._executor_configuration_snapshot(card)["fingerprint"]:
            return validation, "stale"
        return validation, status if status in {"running", "passed", "failed"} else "failed"

    def _set_executor_operational(self, executor: str, value: bool) -> None:
        if executor == "cline":
            self._set_cline_operational(value)
        elif executor == "goose":
            self._set_goose_operational(value)
        elif executor == "hermes":
            self._set_hermes_validated(value)

    def _claude_info(self) -> dict[str, Any]:
        if self._claude_info_cache is not None:
            return self._claude_info_cache
        info: dict[str, Any] = {"version": None, "authenticated": False, "auth_method": None}
        if not self._command_available(self.claude_path):
            self._claude_info_cache = info
            return info
        try:
            version = subprocess.run(
                [self.claude_path, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                env=os.environ.copy(), check=False,
            )
            info["version"] = (version.stdout or version.stderr).strip().splitlines()[0] if (version.stdout or version.stderr).strip() else None
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            auth = subprocess.run(
                [self.claude_path, "auth", "status"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
                env=os.environ.copy(), check=False,
            )
            payload = json.loads(auth.stdout) if auth.stdout.strip() else {}
            if isinstance(payload, dict):
                info["authenticated"] = bool(payload.get("loggedIn")) and auth.returncode == 0
                info["auth_method"] = str(payload.get("authMethod")) if payload.get("authMethod") else None
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass
        self._claude_info_cache = info
        return info

    def _claude_authenticated(self) -> bool:
        return bool(self._claude_info()["authenticated"])

    def _claude_version(self) -> str | None:
        return self._claude_info()["version"]

    def _cline_info(self) -> dict[str, Any]:
        if self._cline_info_cache is not None:
            return self._cline_info_cache
        info: dict[str, Any] = {
            "version": self._cline_package_version(self.cline_path),
            "provider": self.cline_provider,
            "model": self.cline_model,
            "configured": False,
            "auth_method": None,
            "operational": self._cline_operational(),
            "config_path": None,
        }
        config_path = Path.home() / ".cline" / "data" / "settings" / "providers.json"
        info["config_path"] = str(config_path)
        try:
            payload = json.loads(config_path.read_text(encoding="utf-8"))
            providers = payload.get("providers") if isinstance(payload, dict) else None
            if isinstance(providers, dict):
                provider_id = self.cline_provider or payload.get("lastUsedProvider")
                provider = providers.get(provider_id) if isinstance(provider_id, str) else None
                settings = provider.get("settings") if isinstance(provider, dict) else None
                if isinstance(settings, dict):
                    info["provider"] = provider_id
                    info["model"] = self.cline_model or settings.get("model")
                    auth = settings.get("auth")
                    has_auth = isinstance(auth, dict) and any(bool(auth.get(key)) for key in ("accessToken", "refreshToken", "token"))
                    has_key = isinstance(settings.get("apiKey"), str) and bool(settings.get("apiKey"))
                    info["configured"] = has_auth or has_key or str(provider.get("tokenSource", "")).strip() not in {"", "none"}
                    info["auth_method"] = "oauth" if has_auth else ("api_key" if has_key else provider.get("tokenSource"))
        except (OSError, UnicodeError, json.JSONDecodeError, AttributeError):
            pass
        info["operational"] = self._cline_operational()
        self._cline_info_cache = info
        return info

    def _cached_cline_info(self) -> dict[str, Any]:
        return {
            "version": self._cline_package_version(self.cline_path),
            "provider": self.cline_provider,
            "model": self.cline_model,
            "configured": False,
            "auth_method": None,
            "operational": self._cline_operational(),
            "config_path": None,
        }

    def _cline_operational(self) -> bool:
        with self._lock:
            row = self.connection.execute(
                "SELECT setting_value FROM executor_settings WHERE setting_key='cline_operational'"
            ).fetchone()
        return bool(row and str(row["setting_value"]).casefold() == "true")

    def _set_cline_operational(self, value: bool) -> None:
        with self._lock:
            self.connection.execute(
                "INSERT INTO executor_settings(setting_key, setting_value) VALUES ('cline_operational', ?) "
                "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                ("true" if value else "false",),
            )
            self.connection.commit()
        self._cline_info_cache = None

    def _cline_configuration_label(self, info: dict[str, Any] | None = None) -> str:
        info = info or self._cline_info()
        if not self._command_available(self.cline_path):
            return "não instalado"
        if not info.get("configured"):
            return "instalado · provedor não configurado"
        if not info.get("operational"):
            return "configurado · execução não validada"
        return f"configurado · {info.get('provider') or 'provedor nativo'}"

    def _goose_info(self) -> dict[str, Any]:
        if self._goose_info_cache is not None:
            return self._goose_info_cache
        info: dict[str, Any] = {"version": None, "provider": None, "model": None, "configured": False, "config_path": None}
        if not self._command_available(self.goose_path):
            self._goose_info_cache = info
            return info
        try:
            version = subprocess.run(
                [self.goose_path, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                env=os.environ.copy(), check=False,
            )
            output = (version.stdout or version.stderr).strip()
            info["version"] = output.splitlines()[0] if output else None
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            details = subprocess.run(
                [self.goose_path, "info"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
                env=os.environ.copy(), check=False,
            )
            config_match = re.search(r"(?mi)^Config yaml:\s*(.+?)\s*$", details.stdout or "")
            info["config_path"] = config_match.group(1).strip() if config_match else None
        except (OSError, subprocess.SubprocessError):
            pass
        config_path = Path(info["config_path"]) if info.get("config_path") else Path(os.environ.get("APPDATA", "")) / "Block" / "goose" / "config" / "config.yaml"
        try:
            config_text = config_path.read_text(encoding="utf-8")
            provider_match = re.search(r"(?mi)^active_provider:\s*([^\s#]+)", config_text)
            provider = provider_match.group(1).strip() if provider_match else None
            info["provider"] = provider
            if provider:
                provider_block = re.search(
                    rf"(?ms)^  {re.escape(provider)}:\s*\n(.*?)(?=^  \S|\Z)",
                    config_text,
                )
                if provider_block:
                    model_match = re.search(r"(?mi)^\s{4}model:\s*([^\s#]+)", provider_block.group(1))
                    configured_match = re.search(r"(?mi)^\s{4}configured:\s*(true|false)", provider_block.group(1))
                    info["model"] = model_match.group(1).strip() if model_match else None
                    info["configured"] = bool(configured_match and configured_match.group(1).casefold() == "true")
        except (OSError, UnicodeError):
            pass
        self._goose_info_cache = info
        return info

    def _cached_goose_info(self) -> dict[str, Any]:
        return {
            "version": None,
            "provider": self.goose_provider,
            "model": self.goose_model,
            "configured": False,
            "config_path": None,
        }

    def _goose_configured(self) -> bool:
        return bool(self._goose_info().get("configured"))

    def _goose_operational(self) -> bool:
        with self._lock:
            row = self.connection.execute(
                "SELECT setting_value FROM executor_settings WHERE setting_key='goose_operational'"
            ).fetchone()
        return bool(row and str(row["setting_value"]).casefold() == "true")

    def _set_goose_operational(self, value: bool) -> None:
        with self._lock:
            self.connection.execute(
                "INSERT INTO executor_settings(setting_key, setting_value) VALUES ('goose_operational', ?) "
                "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                ("true" if value else "false",),
            )
            self.connection.commit()

    def _goose_configuration_label(self, info: dict[str, Any] | None = None) -> str:
        info = info or self._goose_info()
        if info.get("configured"):
            if not self._goose_operational():
                return "configurado · execução não validada"
            return f"configurado · {info.get('provider') or 'provedor nativo'}"
        if info.get("provider"):
            return "provedor sem configuração válida"
        return "provedor não configurado"

    @staticmethod
    def _find_hermes_python() -> str | None:
        candidates = sorted(
            (Path.home() / ".hermes" / "installs").glob("*/environments/*/venv/Scripts/python.exe"),
            key=lambda item: item.stat().st_mtime_ns if item.exists() else 0,
            reverse=True,
        )
        return str(candidates[0]) if candidates else None

    def _hermes_source_path(self, python_path: str) -> Path | None:
        executable = Path(python_path)
        if len(executable.parents) < 3:
            return None
        source = executable.parents[2] / "workspace"
        return source if source.is_dir() else None

    def _hermes_info(self) -> dict[str, Any]:
        if self._hermes_info_cache is not None:
            return self._hermes_info_cache
        python_path = self.hermes_python_path or self._find_hermes_python()
        info: dict[str, Any] = {
            "version": None,
            "provider": self.hermes_provider or os.environ.get("MELO_HERMES_PROVIDER"),
            "model": self.hermes_model or os.environ.get("MELO_HERMES_MODEL"),
            "base_url": self.hermes_base_url or os.environ.get("MELO_HERMES_BASE_URL"),
            "python_path": python_path,
            "source_path": str(self._hermes_source_path(python_path)) if python_path and self._hermes_source_path(python_path) else None,
            "configured": False,
            "operational": False,
        }
        if not python_path or not Path(python_path).is_file():
            self._hermes_info_cache = info
            return info
        info["version"] = os.environ.get("MELO_HERMES_VERSION") or "runtime Hermes instalado"
        config_path = Path.home() / ".hermes" / "config.yaml"
        try:
            config_text = config_path.read_text(encoding="utf-8")
            info["configured"] = bool(re.search(r"(?mi)^\s*(?:model|provider|default):", config_text))
        except (OSError, UnicodeError):
            pass
        info["configured"] = bool(info["configured"] or (info.get("provider") and info.get("model") and info.get("base_url")))
        info["operational"] = self._hermes_validated()
        self._hermes_info_cache = info
        return info

    def _cached_hermes_info(self) -> dict[str, Any]:
        python_path = self.hermes_python_path
        return {
            "version": os.environ.get("MELO_HERMES_VERSION") if python_path else None,
            "provider": self.hermes_provider or os.environ.get("MELO_HERMES_PROVIDER"),
            "model": self.hermes_model or os.environ.get("MELO_HERMES_MODEL"),
            "base_url": self.hermes_base_url or os.environ.get("MELO_HERMES_BASE_URL"),
            "python_path": python_path,
            "source_path": str(self._hermes_source_path(python_path)) if python_path and self._hermes_source_path(python_path) else None,
            "configured": False,
            "operational": self._hermes_validated(),
        }

    def _hermes_validated(self) -> bool:
        with self._lock:
            row = self.connection.execute(
                "SELECT setting_value FROM executor_settings WHERE setting_key='hermes_operational'"
            ).fetchone()
        return bool(row and str(row["setting_value"]).casefold() == "true")

    def _set_hermes_validated(self, value: bool) -> None:
        with self._lock:
            self.connection.execute(
                "INSERT INTO executor_settings(setting_key, setting_value) VALUES ('hermes_operational', ?) "
                "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                ("true" if value else "false",),
            )
            self.connection.commit()
        self._hermes_info_cache = None

    def _hermes_available(self, info: dict[str, Any] | None = None) -> bool:
        info = info or self._hermes_info()
        return bool(info.get("python_path") and info.get("source_path") and info.get("operational"))

    def _hermes_configuration_label(self, info: dict[str, Any] | None = None) -> str:
        info = info or self._hermes_info()
        if not info.get("python_path"):
            return "não instalado"
        if not info.get("configured") and not (info.get("provider") and info.get("model") and info.get("base_url")):
            return "instalado · provedor/modelo não configurados"
        if not info.get("operational"):
            return "configurado · execução não validada"
        return "operacional"

    def _validate_executor(self, executor: str, *, require_available: bool = False) -> None:
        if executor not in {"codex", "opencode", "claude_code", "cline", "goose", "hermes"}:
            raise ValueError(f"executor desconhecido: {executor}")
        if require_available:
            card = next(item for item in self.available_executors() if item["id"] == executor)
            if not card.get("available") or not card.get("enabled", True):
                raise ValueError(f"executor {executor} não está disponível nesta instalação")
        if executor == "opencode" and not self._command_available(self.opencode_path):
            raise ValueError("OpenCode não está disponível nesta instalação")
        if executor == "claude_code" and not self._claude_authenticated():
            raise ValueError("Claude Code não está autenticado nesta instalação")
        if executor == "cline" and (not self._command_available(self.cline_path) or not self._cline_info().get("configured")):
            raise ValueError("Cline não está configurado nesta instalação")
        if executor == "goose" and (not self._command_available(self.goose_path) or not self._goose_configured()):
            raise ValueError("Goose não está configurado nesta instalação")
        if executor == "hermes" and not self._hermes_info().get("python_path"):
            raise ValueError("Hermes não está instalado nesta instalação")
        if executor == "hermes" and require_available and not self._hermes_available():
            raise ValueError("Hermes está instalado, porém sua execução autônoma ainda não foi validada")

    def show(self, mission_id: str) -> dict[str, Any]:
        with self._lock:
            row = self.connection.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
        if row is None:
            raise KeyError(f"mission not found: {mission_id}")
        result = self._enrich_telemetry(self._serialize_row(row))
        result["capability_requests"] = self.capability_requests(mission_id)
        return result

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self.connection.execute(
                "SELECT * FROM missions ORDER BY rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {
                **(enriched := self._enrich_telemetry(self._serialize_row(row))),
                "capability_requests": self.capability_requests(str(enriched["mission_id"])),
            }
            for row in rows
        ]

    def append_conversation_message(self, conversation_id: str, role: str, content: str, mission_id: str | None = None) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", conversation_id):
            raise ValueError("conversation id is invalid")
        if role not in {"user", "assistant"}:
            raise ValueError("conversation role is invalid")
        content = content.strip()
        if not content or len(content) > 100_000:
            raise ValueError("conversation content is empty or too large")
        record = {"conversation_id": conversation_id, "role": role, "content": content, "mission_id": mission_id, "created_at": self._now()}
        with self._lock:
            cursor = self.connection.execute(
                "INSERT INTO cognitive_messages(conversation_id, role, content, mission_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (record["conversation_id"], record["role"], record["content"], record["mission_id"], record["created_at"]),
            )
            self.connection.commit()
            record["message_id"] = cursor.lastrowid
        return record

    def conversation_messages(self, conversation_id: str, limit: int = 40) -> list[dict[str, Any]]:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", conversation_id):
            raise ValueError("conversation id is invalid")
        limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self.connection.execute(
                "SELECT message_id, conversation_id, role, content, mission_id, created_at FROM cognitive_messages WHERE conversation_id=? ORDER BY message_id DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def conversation_for_mission(self, mission_id: str) -> str | None:
        self.show(mission_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT conversation_id FROM cognitive_messages WHERE mission_id=? ORDER BY message_id DESC LIMIT 1",
                (mission_id,),
            ).fetchone()
        return str(row["conversation_id"]) if row else None

    def delete_conversation(self, conversation_id: str) -> int:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", conversation_id):
            raise ValueError("conversation id is invalid")
        with self._lock:
            cursor = self.connection.execute(
                "DELETE FROM cognitive_messages WHERE conversation_id=?", (conversation_id,)
            )
            self.connection.commit()
        return int(cursor.rowcount)

    def record_provider_call(self, record: dict[str, Any]) -> int:
        def text_value(key: str, limit: int = 160) -> str | None:
            value = record.get(key)
            if value is None:
                return None
            return str(value).strip()[:limit] or None

        reported_cost = record.get("reported_cost")
        if not isinstance(reported_cost, (int, float)) or isinstance(reported_cost, bool) or reported_cost < 0:
            reported_cost = None
        values = (
            text_value("mission_id", 80), text_value("conversation_id", 100), text_value("correlation_id", 120),
            text_value("profile_id"), text_value("adapter") or "unknown", text_value("model") or "unknown",
            text_value("operation") or "unknown", max(0, int(record.get("duration_ms") or 0)),
            int(record["input_tokens"]) if isinstance(record.get("input_tokens"), int) and record["input_tokens"] >= 0 else None,
            int(record["output_tokens"]) if isinstance(record.get("output_tokens"), int) and record["output_tokens"] >= 0 else None,
            float(reported_cost) if reported_cost is not None else None,
            text_value("cost_source"), text_value("billing_mode") or "unknown",
            max(1, int(record.get("attempt") or 1)), text_value("status") or "unknown", text_value("error_code"), self._now(),
        )
        with self._lock:
            cursor = self.connection.execute(
                "INSERT INTO provider_calls(mission_id, conversation_id, correlation_id, profile_id, adapter, model, operation, duration_ms, input_tokens, output_tokens, reported_cost, cost_source, billing_mode, attempt, status, error_code, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            self.connection.commit()
        return int(cursor.lastrowid)

    def attach_provider_calls(self, correlation_id: str, mission_id: str) -> int:
        if not correlation_id or not mission_id:
            return 0
        with self._lock:
            cursor = self.connection.execute(
                "UPDATE provider_calls SET mission_id=? WHERE correlation_id=? AND mission_id IS NULL",
                (mission_id, correlation_id),
            )
            self.connection.commit()
        return int(cursor.rowcount)

    def provider_call_summary(self, mission_id: str) -> dict[str, Any]:
        with self._lock:
            rows = [dict(row) for row in self.connection.execute(
                "SELECT * FROM provider_calls WHERE mission_id=? ORDER BY call_id", (mission_id,)
            ).fetchall()]
        input_values = [row["input_tokens"] for row in rows if isinstance(row.get("input_tokens"), int)]
        output_values = [row["output_tokens"] for row in rows if isinstance(row.get("output_tokens"), int)]
        costs = [float(row["reported_cost"]) for row in rows if isinstance(row.get("reported_cost"), (int, float))]
        cost_status = "reported" if rows and len(costs) == len(rows) else "partial" if costs else "unknown"
        return {
            "calls": len(rows),
            "duration_ms": sum(int(row.get("duration_ms") or 0) for row in rows),
            "input_tokens": sum(input_values) if input_values else None,
            "output_tokens": sum(output_values) if output_values else None,
            "reported_cost": round(sum(costs), 8) if costs else None,
            "cost_status": cost_status,
            "cost_source": "provider_response" if costs else None,
            "billing_modes": sorted({str(row.get("billing_mode") or "unknown") for row in rows}),
            "unknown_cost_calls": max(0, len(rows) - len(costs)),
            "operations": sorted({str(row.get("operation") or "unknown") for row in rows}),
        }

    @staticmethod
    def _request_text(value: Any, field: str, limit: int, required: bool = True) -> str:
        text = str(value or "").strip()
        if required and not text:
            raise ValueError(f"{field} é obrigatório")
        if len(text) > limit:
            raise ValueError(f"{field} excede o limite permitido")
        return text

    @staticmethod
    def _request_list(value: Any, field: str, limit: int = 10, item_limit: int = 300) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError(f"{field} deve ser uma lista")
        result: list[str] = []
        for item in value:
            text = str(item).strip()
            if not text or text in result:
                continue
            if len(text) > item_limit:
                raise ValueError(f"item de {field} excede o limite permitido")
            if len(result) >= limit:
                raise ValueError(f"{field} excede o limite permitido")
            result.append(text)
        return result

    @classmethod
    def _normalize_capability_request(cls, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("a solicitação de aquisição é inválida")
        resource = cls._request_text(value.get("resource"), "recurso", 120)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+\-]{0,119}", resource):
            raise ValueError("o nome do recurso contém caracteres inválidos")
        reason = cls._request_text(value.get("reason"), "motivo", 2_000)
        source = cls._request_text(value.get("source"), "origem", 500)
        if not re.fullmatch(r"https://[^\s]{1,480}", source, re.IGNORECASE):
            raise ValueError("a origem deve ser uma URL HTTPS oficial")
        license_name = cls._request_text(value.get("license", "não informado"), "licença", 160)
        cost = cls._request_text(value.get("cost", "desconhecido"), "custo", 160)
        permissions = cls._request_list(value.get("permissions"), "permissões", item_limit=200)
        effects = cls._request_list(value.get("effects"), "efeitos", item_limit=300)
        operation = cls._request_text(value.get("operation"), "operação", 2_000)
        commands = cls._request_list(value.get("planned_commands"), "comandos previstos", limit=8, item_limit=500)
        sensitive = re.compile(r"(?i)(api[_ -]?key|authorization|password|senha|secret|credential|credencial|bearer|(?:cpk|sk)[-_][A-Za-z0-9_-]{8,})")
        if any(sensitive.search(item) for item in [reason, source, license_name, cost, operation, *commands]):
            raise PermissionError("a solicitação contém credenciais ou segredos")
        blocked = re.compile(
            r"(?i)(D:\\Romel(?:-Arquivo)?|provider_secrets|(?:^|\s)(?:rm|del|rmdir|format|reg)(?:\.exe)?\s|Set-ExecutionPolicy|--force\s+delete)"
        )
        if any(blocked.search(item) for item in [reason, source, operation, *commands]):
            raise PermissionError("a operação contém acesso protegido ou comando destrutivo")
        fingerprint_payload = {
            "resource": resource,
            "reason": reason,
            "source": source,
            "license": license_name,
            "cost": cost,
            "permissions": permissions,
            "effects": effects,
            "operation": operation,
            "planned_commands": commands,
        }
        fingerprint = hashlib.sha256(
            json.dumps(fingerprint_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {**fingerprint_payload, "fingerprint": fingerprint}

    @staticmethod
    def _serialize_capability_request(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        record = dict(row)
        for key in ("permissions", "effects", "planned_commands"):
            raw = record.pop(f"{key}_json", "[]")
            try:
                record[key] = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                record[key] = []
        return record

    def capability_requests(self, mission_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        query = "SELECT * FROM capability_requests"
        values: list[Any] = []
        if mission_id:
            query += " WHERE mission_id=?"
            values.append(mission_id)
        query += " ORDER BY created_at DESC LIMIT ?"
        values.append(limit)
        with self._lock:
            rows = self.connection.execute(query, values).fetchall()
        return [self._serialize_capability_request(row) for row in rows]

    def capability_request(self, request_id: str) -> dict[str, Any]:
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM capability_requests WHERE request_id=?", (request_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"capability request not found: {request_id}")
        return self._serialize_capability_request(row)

    def create_capability_request(self, mission_id: str, value: dict[str, Any]) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] in {"COMPLETED", "CANCELLED", "CANCEL_REQUESTED", RECOVERY_REQUIRED} or mission.get("cancellation_status") in {
            CANCELLATION_REQUESTED,
            CANCELLATION_CONFIRMED,
            CANCELLATION_UNKNOWN,
        }:
            raise ValueError("a missão não pode abrir autorização após cancelamento ou recuperação pendente")
        request = self._normalize_capability_request(value)
        with self._lock:
            existing = self.connection.execute(
                "SELECT * FROM capability_requests WHERE mission_id=? AND fingerprint=? "
                "AND status IN ('PENDING', 'APPROVED') ORDER BY created_at DESC LIMIT 1",
                (mission_id, request["fingerprint"]),
            ).fetchone()
            if existing is not None:
                return self._serialize_capability_request(existing)
            request_id = f"capreq_{uuid.uuid4().hex[:16]}"
            self.connection.execute(
                "INSERT INTO capability_requests(request_id, mission_id, resource, reason, source, license, cost, permissions_json, effects_json, operation, planned_commands_json, fingerprint, status, decision_note, created_at, decided_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', NULL, ?, NULL)",
                (
                    request_id,
                    mission_id,
                    request["resource"],
                    request["reason"],
                    request["source"],
                    request["license"],
                    request["cost"],
                    json.dumps(request["permissions"], ensure_ascii=False),
                    json.dumps(request["effects"], ensure_ascii=False),
                    request["operation"],
                    json.dumps(request["planned_commands"], ensure_ascii=False),
                    request["fingerprint"],
                    self._now(),
                ),
            )
            self.connection.commit()
        return self.capability_request(request_id)

    @staticmethod
    def _authorization_feedback(request: dict[str, Any]) -> str:
        lines = [
            "Autorização explícita do proprietário recebida para esta operação específica.",
            f"Recurso autorizado: {request['resource']}",
            f"Origem autorizada: {request['source']}",
            f"Operação autorizada: {request['operation']}",
            f"Licença declarada: {request['license']}",
            f"Custo declarado: {request['cost']}",
            f"Permissões autorizadas: {', '.join(request['permissions']) or 'nenhuma adicional declarada'}",
            f"Efeitos informados: {', '.join(request['effects']) or 'nenhum efeito adicional declarado'}",
        ]
        if request["planned_commands"]:
            lines.append("Comandos previstos apenas para esta operação:")
            lines.extend(f"- {command}" for command in request["planned_commands"])
        lines.extend(
            [
                "Use somente a origem e o escopo autorizados, preserve os recursos existentes, não acesse credenciais ou diretórios protegidos e verifique a instalação antes de retomar a missão.",
                "Se a operação precisar mudar materialmente, pare e solicite nova autorização; não interprete silêncio como aprovação.",
            ]
        )
        return "\n".join(lines)

    def decide_capability_request(self, request_id: str, decision: str, note: str = "") -> dict[str, Any]:
        request = self.capability_request(request_id)
        if request["status"] != "PENDING":
            raise ValueError("esta solicitação já foi decidida")
        decision = decision.strip().upper()
        if decision not in {"APPROVED", "REJECTED"}:
            raise ValueError("decisão de autorização inválida")
        note = str(note or "").strip()[:1_000]
        mission = self.show(request["mission_id"])
        if mission["status"] in {"CANCELLED", "CANCEL_REQUESTED", RECOVERY_REQUIRED} or mission.get("cancellation_status") in {
            CANCELLATION_REQUESTED,
            CANCELLATION_CONFIRMED,
            CANCELLATION_UNKNOWN,
        }:
            if decision == "APPROVED":
                raise ValueError("a missão foi cancelada ou exige recuperação; a autorização não pode ser aprovada")
            self._cancel_pending_capability_requests(request["mission_id"])
            raise ValueError("a solicitação foi encerrada pelo cancelamento da missão")
        if decision == "APPROVED" and mission["status"] not in {"WAITING_AUTHORIZATION", "FAILED"}:
            raise ValueError("a missão não está aguardando autorização")
        now = self._now()
        with self._lock:
            self.connection.execute(
                "UPDATE capability_requests SET status=?, decision_note=?, decided_at=? WHERE request_id=? AND status='PENDING'",
                (decision, note or ("Autorizada pelo proprietário" if decision == "APPROVED" else "Recusada pelo proprietário"), now, request_id),
            )
            self.connection.commit()
        request = self.capability_request(request_id)
        recovery = mission.get("recovery") if isinstance(mission.get("recovery"), dict) else {}
        recovery["authorization_request_id"] = request_id
        recovery["authorization_status"] = decision.lower()
        if decision == "REJECTED":
            recovery["status"] = "rejected"
            self._update(
                request["mission_id"],
                status="FAILED",
                quality_status="UNAVAILABLE",
                quality_reason=f"Aquisição de {request['resource']} recusada pelo proprietário.",
                error=f"Autorização recusada: {request['resource']}",
                recovery_json=json.dumps(recovery, ensure_ascii=False),
                ended_at=self._now(),
            )
            return {"request": request, "mission": self.show(request["mission_id"])}
        recovery["status"] = "approved"
        self._update(
            request["mission_id"],
            status="QUEUED",
            quality_status=None,
            quality_reason=None,
            quality_correction=None,
            quality_feedback=self._authorization_feedback(request)[:4_000],
            error=None,
            ended_at=None,
            recovery_json=json.dumps(recovery, ensure_ascii=False),
        )
        resumed = self.start_async(request["mission_id"])
        return {"request": self.capability_request(request_id), "mission": resumed}

    def cognitive_setting(self, key: str, default: str | None = None) -> str | None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", key):
            raise ValueError("cognitive setting key is invalid")
        with self._lock:
            row = self.connection.execute(
                "SELECT setting_value FROM cognitive_settings WHERE setting_key=?", (key,)
            ).fetchone()
        return str(row["setting_value"]) if row else default

    def set_cognitive_setting(self, key: str, value: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", key):
            raise ValueError("cognitive setting key is invalid")
        if len(value) > 100_000:
            raise ValueError("cognitive setting is too large")
        with self._lock:
            self.connection.execute(
                "INSERT INTO cognitive_settings(setting_key, setting_value) VALUES (?, ?) "
                "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
                (key, value),
            )
            self.connection.commit()

    def operational_traceability(self, *, probe: bool = True) -> dict[str, Any]:
        """Return the current canonical path and executor policy evidence."""
        persisted = {
            key: self.cognitive_setting(key)
            for key in (
                "architecture.canonical_path",
                "architecture.experimental_path",
                "architecture.executor_classification",
                "architecture.executor_limitations",
                "mission.executors-001.status",
                "mission.executors-001.note",
            )
        }
        cards = {str(item["id"]): item for item in self.available_executors(probe=probe)}
        try:
            policy = json.loads(persisted.get("architecture.executor_classification") or "{}")
        except (TypeError, json.JSONDecodeError):
            policy = {}
        if not isinstance(policy, dict):
            policy = {}
        for executor, item in policy.items():
            card = cards.get(executor, {})
            item["validation_status"] = card.get("validation_status", "not_tested")
            item["last_validation"] = card.get("last_validation")
            item["available_now"] = bool(card.get("available"))
        return {
            "canonical_path": persisted.get("architecture.canonical_path") or CANONICAL_PRODUCTION_PATH,
            "preserved_experimental_path": persisted.get("architecture.experimental_path") or EXPERIMENTAL_PATH,
            "real_limitations": persisted.get("architecture.executor_limitations") or "Limitações não registradas.",
            "executor_classification": policy,
            "historical_executors_001": {
                "status": persisted.get("mission.executors-001.status") or "NOT_TRACKED",
                "note": persisted.get("mission.executors-001.note") or "Identificador histórico não localizado; nenhuma missão retrospectiva foi criada.",
            },
        }

    def cognitive_memories(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        with self._lock:
            rows = self.connection.execute(
                "SELECT memory_id, category, fact, certainty, source, created_at, updated_at "
                "FROM cognitive_memories ORDER BY updated_at DESC, memory_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def upsert_cognitive_memory(self, category: str, fact: str, certainty: str, source: str) -> dict[str, Any]:
        values = self._validate_cognitive_memory(category, fact, certainty, source)
        now = self._now()
        with self._lock:
            row = self.connection.execute(
                "SELECT memory_id FROM cognitive_memories WHERE category=? AND fact=? "
                "ORDER BY memory_id DESC LIMIT 1", (values["category"], values["fact"])
            ).fetchone()
            if row:
                self.connection.execute(
                    "UPDATE cognitive_memories SET certainty=?, source=?, updated_at=? WHERE memory_id=?",
                    (values["certainty"], values["source"], now, row["memory_id"]),
                )
                memory_id = int(row["memory_id"])
            else:
                cursor = self.connection.execute(
                    "INSERT INTO cognitive_memories(category, fact, certainty, source, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (values["category"], values["fact"], values["certainty"], values["source"], now, now),
                )
                memory_id = int(cursor.lastrowid)
            self.connection.commit()
            saved = self.connection.execute(
                "SELECT memory_id, category, fact, certainty, source, created_at, updated_at "
                "FROM cognitive_memories WHERE memory_id=?", (memory_id,)
            ).fetchone()
        assert saved is not None
        return dict(saved)

    def edit_cognitive_memory(self, memory_id: int, category: str, fact: str, certainty: str) -> dict[str, Any]:
        values = self._validate_cognitive_memory(category, fact, certainty, "owner")
        now = self._now()
        with self._lock:
            cursor = self.connection.execute(
                "UPDATE cognitive_memories SET category=?, fact=?, certainty=?, source=?, updated_at=? "
                "WHERE memory_id=?",
                (values["category"], values["fact"], values["certainty"], "owner", now, memory_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"cognitive memory not found: {memory_id}")
            self.connection.commit()
            row = self.connection.execute(
                "SELECT memory_id, category, fact, certainty, source, created_at, updated_at "
                "FROM cognitive_memories WHERE memory_id=?", (memory_id,)
            ).fetchone()
        assert row is not None
        return dict(row)

    def delete_cognitive_memory(self, memory_id: int) -> None:
        with self._lock:
            cursor = self.connection.execute("DELETE FROM cognitive_memories WHERE memory_id=?", (memory_id,))
            if cursor.rowcount != 1:
                raise KeyError(f"cognitive memory not found: {memory_id}")
            self.connection.commit()

    @staticmethod
    def _serialize_knowledge_row(row: sqlite3.Row) -> dict[str, Any]:
        record = dict(row)
        record["source_paths"] = json.loads(record.pop("source_paths_json"))
        record["active"] = bool(record["active"])
        return record

    def learned_knowledge(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self.connection.execute(
                "SELECT * FROM learned_knowledge WHERE active=1 ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._serialize_knowledge_row(row) for row in rows]

    def edit_learned_knowledge(self, knowledge_id: str, values: dict[str, Any]) -> dict[str, Any]:
        if not re.fullmatch(r"knowledge_[a-f0-9]{16}", str(knowledge_id)):
            raise ValueError("identificador de conhecimento inválido")
        title = str(values.get("title", "")).strip()[:200]
        kind = str(values.get("kind", "")).strip().lower()
        summary = str(values.get("summary", "")).strip()[:2_000]
        if not title or kind not in LEARNED_KINDS or not summary:
            raise ValueError("título, tipo ou resumo de conhecimento inválido")
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM learned_knowledge WHERE knowledge_id=? AND active=1", (knowledge_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"active learned knowledge not found: {knowledge_id}")
            self.connection.execute(
                "UPDATE learned_knowledge SET title=?, kind=?, summary=? WHERE knowledge_id=? AND active=1",
                (title, kind, summary, knowledge_id),
            )
            self.connection.commit()
            updated = self.connection.execute(
                "SELECT * FROM learned_knowledge WHERE knowledge_id=?", (knowledge_id,)
            ).fetchone()
        return self._serialize_knowledge_row(updated)

    def deactivate_learned_knowledge(self, knowledge_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"knowledge_[a-f0-9]{16}", str(knowledge_id)):
            raise ValueError("identificador de conhecimento inválido")
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM learned_knowledge WHERE knowledge_id=? AND active=1", (knowledge_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"active learned knowledge not found: {knowledge_id}")
            self.connection.execute(
                "UPDATE learned_knowledge SET active=0 WHERE knowledge_id=?", (knowledge_id,)
            )
            self.connection.commit()
            updated = self.connection.execute(
                "SELECT * FROM learned_knowledge WHERE knowledge_id=?", (knowledge_id,)
            ).fetchone()
        return self._serialize_knowledge_row(updated)

    def incorporate_knowledge(
        self,
        mission_id: str,
        title: str,
        kind: str,
        source_paths: list[str],
        summary: str = "",
        supersedes: list[str] | None = None,
    ) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission.get("status") in {"CANCELLED", "CANCEL_REQUESTED", RECOVERY_REQUIRED} or mission.get("cancellation_status") in {
            CANCELLATION_REQUESTED,
            CANCELLATION_CONFIRMED,
            CANCELLATION_UNKNOWN,
        }:
            raise ValueError("missões canceladas ou em recuperação não podem gerar aprendizado")
        if mission.get("quality_status") != "APPROVED":
            raise ValueError("somente entregas aprovadas podem ser incorporadas")
        title = title.strip()[:200]
        kind = kind.strip().lower()
        summary = summary.strip()[:2_000]
        if not title or kind not in LEARNED_KINDS:
            raise ValueError("título ou tipo de conhecimento inválido")
        if not isinstance(source_paths, list) or not source_paths or len(source_paths) > 20:
            raise ValueError("informe de um a vinte artefatos aprovados")
        supersedes = [str(value).strip() for value in (supersedes or []) if str(value).strip()]
        if len(supersedes) > 20 or any(not re.fullmatch(r"knowledge_[a-f0-9]{16}", value) for value in supersedes):
            raise ValueError("referência de conhecimento anterior inválida")
        workspace = self.authorized_workspace(mission_id)
        available = {item["path"] for item in self.artifacts(mission_id)}
        normalized_paths: list[str] = []
        source_files: list[tuple[str, Path]] = []
        for value in source_paths:
            relative = str(value).replace("\\", "/").strip()
            path = Path(relative)
            if not relative or path.is_absolute() or ".." in path.parts:
                raise ValueError("caminho de conhecimento inválido")
            relative = path.as_posix()
            if relative not in available or relative in normalized_paths:
                raise ValueError(f"artefato não aprovado para incorporação: {relative}")
            source = (workspace / Path(relative)).resolve()
            try:
                source.relative_to(workspace)
            except ValueError as exc:
                raise PermissionError("artefato fora do workspace autorizado") from exc
            if source.name.casefold() in {".env", ".env.local", "provider_secrets.json"}:
                raise PermissionError("arquivo sensível não pode ser incorporado")
            normalized_paths.append(relative)
            source_files.append((relative, source))
        source_paths_json = json.dumps(normalized_paths, ensure_ascii=False)
        with self._lock:
            if supersedes:
                placeholders = ",".join("?" for _ in supersedes)
                rows = self.connection.execute(
                    f"SELECT knowledge_id FROM learned_knowledge WHERE active=1 AND knowledge_id IN ({placeholders})",
                    supersedes,
                ).fetchall()
                if {str(row["knowledge_id"]) for row in rows} != set(supersedes):
                    raise ValueError("conhecimento anterior não está ativo ou não existe")
            existing = self.connection.execute(
                "SELECT * FROM learned_knowledge WHERE source_mission_id=? AND title=? AND source_paths_json=? AND active=1",
                (mission_id, title, source_paths_json),
            ).fetchone()
        if existing is not None:
            return self._serialize_knowledge_row(existing)
        self._validate_knowledge_root()
        knowledge_id = f"knowledge_{uuid.uuid4().hex[:16]}"
        library_path = (self.knowledge_root / knowledge_id).resolve()
        try:
            library_path.mkdir(parents=True, exist_ok=False)
            for relative, source in source_files:
                target = (library_path / Path(relative)).resolve()
                target.relative_to(library_path)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        except Exception:
            shutil.rmtree(library_path, ignore_errors=True)
            raise
        now = self._now()
        record = {
            "knowledge_id": knowledge_id,
            "title": title,
            "kind": kind,
            "summary": summary or f"Conhecimento aprovado na missão {mission_id}.",
            "source_mission_id": mission_id,
            "source_paths": normalized_paths,
            "library_path": str(library_path),
            "approved_at": str(mission.get("ended_at") or now),
            "created_at": now,
            "active": True,
        }
        with self._lock:
            try:
                if supersedes:
                    placeholders = ",".join("?" for _ in supersedes)
                    self.connection.execute(
                        f"UPDATE learned_knowledge SET active=0 WHERE active=1 AND knowledge_id IN ({placeholders})",
                        supersedes,
                    )
                self.connection.execute(
                    "INSERT INTO learned_knowledge(knowledge_id, title, kind, summary, source_mission_id, source_paths_json, library_path, approved_at, created_at, active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                    (record["knowledge_id"], record["title"], record["kind"], record["summary"], record["source_mission_id"], source_paths_json, record["library_path"], record["approved_at"], record["created_at"]),
                )
                self.connection.commit()
            except Exception:
                self.connection.rollback()
                shutil.rmtree(library_path, ignore_errors=True)
                raise
        record["superseded"] = supersedes
        return record

    def learned_knowledge_context(self, limit: int = 8, max_chars: int = 30_000) -> list[dict[str, Any]]:
        context: list[dict[str, Any]] = []
        used = 0
        for record in self.learned_knowledge(limit):
            files: list[dict[str, str]] = []
            for relative in record["source_paths"]:
                path = (Path(record["library_path"]) / Path(relative)).resolve()
                try:
                    path.relative_to(Path(record["library_path"]).resolve())
                    text = path.read_text(encoding="utf-8", errors="replace")[:12_000]
                except (OSError, UnicodeError, ValueError):
                    continue
                text = re.sub(r"(?i)(authorization\s*:\s*bearer\s+|(?:api[_ -]?key|token|secret|password|senha)\s*[:=]\s*)\S+", r"\1[REDACTED]", text)
                text = re.sub(r"\b(?:sk|cpk)[-_][A-Za-z0-9_-]{8,}\b", "[REDACTED]", text, flags=re.IGNORECASE)
                if used + len(text) > max_chars:
                    break
                files.append({"path": relative, "content": text})
                used += len(text)
            if files:
                context.append({
                    "title": record["title"],
                    "kind": record["kind"],
                    "source_mission_id": record["source_mission_id"],
                    "summary": record["summary"],
                    "files": files,
                })
        return context

    def relevant_knowledge_directories(self, objective: str) -> list[Path]:
        tokens = set(re.findall(r"[a-z0-9À-ÿ]{4,}", objective.casefold()))
        directories: list[Path] = []
        for record in self.learned_knowledge(20):
            haystack = f"{record['title']} {record['summary']} {' '.join(record['source_paths'])}".casefold()
            if tokens.intersection(re.findall(r"[a-z0-9À-ÿ]{4,}", haystack)):
                directories.append(Path(record["library_path"]).resolve())
        return directories

    def _validate_knowledge_root(self) -> None:
        root = self.knowledge_root.resolve()
        for protected in (Path("D:/Romel").resolve(), Path("D:/Romel-Arquivo").resolve()):
            try:
                root.relative_to(protected)
            except ValueError:
                continue
            raise PermissionError("a biblioteca de conhecimento está em um diretório protegido")

    @staticmethod
    def _validate_cognitive_memory(category: str, fact: str, certainty: str, source: str) -> dict[str, str]:
        category = category.strip()[:80]
        fact = fact.strip()
        certainty = certainty.strip().lower()
        source = source.strip()[:80]
        if not category or not fact or len(fact) > 2_000 or certainty not in {"confirmed", "inference"} or not source:
            raise ValueError("cognitive memory is invalid")
        return {"category": category, "fact": fact, "certainty": certainty, "source": source}

    def event_records(self, mission_id: str) -> list[dict[str, Any]]:
        mission = self.show(mission_id)
        path = Path(mission["event_log"])
        if not path.exists():
            return []
        records: list[dict[str, Any]] = []
        for sequence, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if not line.strip():
                continue
            try:
                payload: Any = json.loads(line)
                event_type = str(payload.get("type", "json")) if isinstance(payload, dict) else "json"
            except json.JSONDecodeError:
                payload = {"raw": line}
                event_type = "raw"
            received_at = payload.get("melo_received_at") or payload.get("at") if isinstance(payload, dict) else None
            records.append({"sequence": sequence, "type": event_type, "at": received_at, "payload": payload})
        return records

    @staticmethod
    def _safe_delivery_metadata(value: Any) -> dict[str, Any]:
        """Keep only small, non-sensitive scalar media facts from declarations."""
        if not isinstance(value, dict):
            return {}
        allowed = {
            "format", "format_name", "codec", "video_codec", "audio_codec",
            "resolution", "width", "height", "fps", "duration_seconds",
            "sample_rate", "channels", "bit_rate", "platform_target",
        }
        metadata: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).casefold() not in allowed:
                continue
            if isinstance(item, (str, int, float, bool)) and not isinstance(item, bytes):
                metadata[str(key)] = item
        return metadata

    @classmethod
    def _delivery_declarations(cls, workspace: Path) -> dict[str, dict[str, Any]]:
        """Read explicit final-output declarations without guessing from extensions."""
        root = Path(workspace).resolve()
        declarations: dict[str, dict[str, Any]] = {}

        def register(value: Any, source: str, context: Any, base_dir: Path) -> None:
            if not isinstance(value, str) or not value.strip():
                return
            normalized = value.strip().replace("\\", "/")
            candidate = Path(normalized)
            try:
                resolved = candidate.resolve() if candidate.is_absolute() else (base_dir / candidate).resolve()
                resolved.relative_to(root)
            except (OSError, ValueError):
                return
            if not resolved.is_file():
                return
            relative = resolved.relative_to(root).as_posix()
            entry = declarations.setdefault(relative, {"delivery_evidence": set(), "metadata": {}})
            entry["delivery_evidence"].add(source)
            entry["metadata"].update(cls._safe_delivery_metadata(context))

        def visit(node: Any, source_name: str, source_label: str, base_dir: Path, context: str = "") -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    key_name = str(key).casefold()
                    if isinstance(value, str) and key_name in ARTIFACT_DELIVERY_PATH_KEYS:
                        register(value, f"{source_label}:{key_name}", node, base_dir)
                    elif isinstance(value, str) and key_name == "path" and context == "outputs":
                        register(value, f"{source_label}:outputs.path", node, base_dir)
                    if isinstance(value, (dict, list)):
                        visit(value, source_name, source_label, base_dir, key_name)
            elif isinstance(node, list):
                for item in node:
                    visit(item, source_name, source_label, base_dir, context)

        for metadata_path in cls._artifact_paths(root):
            if metadata_path.name.casefold() not in ARTIFACT_DELIVERY_METADATA_NAMES:
                continue
            try:
                payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            source_name = metadata_path.name.casefold()
            source_label = metadata_path.relative_to(root).as_posix()
            base_dir = metadata_path.parent.parent if metadata_path.parent.name.casefold() == "artifacts" else metadata_path.parent
            visit(payload, source_name, source_label, base_dir)

        for entry in declarations.values():
            entry["delivery_evidence"] = sorted(entry["delivery_evidence"])
        return declarations

    @staticmethod
    def _artifact_previewable(mime: str) -> bool:
        return mime.startswith(("video/", "audio/", "image/", "text/")) or mime == "application/pdf"

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def artifacts(self, mission_id: str) -> list[dict[str, Any]]:
        workspace = self.authorized_workspace(mission_id)
        declarations = self._delivery_declarations(workspace)
        artifacts = []
        for path in sorted(self._artifact_paths(workspace), key=lambda item: item.relative_to(workspace).as_posix()):
            relative = path.relative_to(workspace).as_posix()
            mime, _ = mimetypes.guess_type(path.name)
            declaration = declarations.get(relative, {})
            try:
                size = path.stat().st_size
                if size <= 0:
                    continue
                sha256 = self._sha256_file(path)
            except OSError:
                continue
            artifacts.append({
                "path": relative,
                "location": str(path),
                "size": size,
                "sha256": sha256,
                "mime": mime or "application/octet-stream",
                "role": "primary" if declaration else "supporting",
                "is_primary": bool(declaration),
                "previewable": self._artifact_previewable(mime or "application/octet-stream"),
                "download_name": path.name,
                "delivery_evidence": declaration.get("delivery_evidence", []),
                "metadata": declaration.get("metadata", {}),
            })
        return artifacts

    def authorized_workspace(self, mission_id: str) -> Path:
        mission = self.show(mission_id)
        workspace = Path(mission["workspace"]).resolve()
        allowed_root = (self.root / "runs").resolve()
        try:
            workspace.relative_to(allowed_root)
        except ValueError as exc:
            raise PermissionError("mission workspace is outside the authorized runs directory") from exc
        return workspace

    @staticmethod
    def _is_protected_path(path: Path) -> bool:
        for protected in (Path("D:/Romel").resolve(), Path("D:/Romel-Arquivo").resolve()):
            try:
                path.relative_to(protected)
            except ValueError:
                continue
            return True
        return False

    def authorized_project_directories(self, additional_dirs: list[Path] | None = None) -> list[Path]:
        """Return the current project plus explicitly configured mission resources."""
        values: list[Path] = [self.root]
        configured = os.environ.get("MELO_AUTHORIZED_PROJECTS", "")
        values.extend(Path(item.strip()) for item in configured.split(os.pathsep) if item.strip())
        values.extend(Path(item) for item in (additional_dirs or []))
        result: list[Path] = []
        for value in values:
            path = value.expanduser().resolve()
            if self._is_protected_path(path):
                raise PermissionError(f"diretório protegido não pode ser autorizado: {path}")
            if path not in result:
                result.append(path)
        return result

    def save_attachments(self, mission_id: str, attachments: list[dict[str, Any]]) -> list[str]:
        if not attachments:
            return []
        workspace = self.authorized_workspace(mission_id)
        target_dir = workspace / "attachments"
        target_dir.mkdir(parents=True, exist_ok=True)
        total = 0
        saved: list[str] = []
        used_names: set[str] = set()
        pending: list[tuple[str, bytes]] = []
        for item in attachments:
            if not isinstance(item, dict):
                raise ValueError("attachment must be an object")
            name = str(item.get("name", "")).strip()
            if not name or name in {".", ".."} or "/" in name or "\\" in name:
                raise ValueError("attachment name must be a simple file name")
            if name in used_names:
                raise ValueError(f"duplicate attachment name: {name}")
            encoded = str(item.get("data", ""))
            if encoded.startswith("data:"):
                try:
                    encoded = encoded.split(",", 1)[1]
                except IndexError as exc:
                    raise ValueError("attachment data URL is invalid") from exc
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError(f"attachment data is not valid base64: {name}") from exc
            if len(raw) > 10 * 1024 * 1024 or total + len(raw) > 20 * 1024 * 1024:
                raise ValueError("attachments exceed the 20 MB mission limit")
            target = target_dir / name
            if target.exists():
                raise ValueError(f"attachment already exists: {name}")
            total += len(raw)
            used_names.add(name)
            pending.append((name, raw))
        for name, raw in pending:
            target = target_dir / name
            target.write_bytes(raw)
            saved.append(target.relative_to(workspace).as_posix())
        return saved

    @staticmethod
    def _serialize_row(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        if result.get("result_json"):
            result["result"] = json.loads(result.pop("result_json"))
            telemetry = result["result"].get("telemetry") if isinstance(result["result"], dict) else None
            if isinstance(telemetry, dict):
                telemetry["quality_status"] = result.get("quality_status")
                telemetry["corrections"] = int(result.get("quality_cycles") or 0)
                telemetry["attempts"] = max(1, telemetry.get("attempts", 1), telemetry["corrections"] + 1)
        else:
            result.pop("result_json", None)
        for storage_key, public_key in (("preflight_json", "preflight"), ("diagnosis_json", "diagnosis"), ("recovery_json", "recovery")):
            raw = result.pop(storage_key, None)
            if raw:
                try:
                    result[public_key] = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    result[public_key] = {"status": "invalid"}
        return result

    def _enrich_telemetry(self, result: dict[str, Any]) -> dict[str, Any]:
        mission_result = result.get("result")
        if not isinstance(mission_result, dict) or not isinstance(mission_result.get("telemetry"), dict):
            return result
        telemetry = mission_result["telemetry"]
        cognitive = self.provider_call_summary(str(result.get("mission_id")))
        telemetry["cognitive"] = cognitive
        components = [telemetry] + ([cognitive] if cognitive["calls"] else [])
        native_duration = float(telemetry.get("duration_seconds") or 0)
        telemetry["total_duration_seconds"] = round(native_duration + cognitive["duration_ms"] / 1000, 2)
        for key in ("input_tokens", "output_tokens"):
            values = [value for item in components if isinstance(value := item.get(key), int)]
            telemetry[f"total_{key}"] = sum(values) if values else None
            telemetry[f"{key}_status"] = "known" if values and len(values) == len(components) else "partial" if values else "unknown"
        native_cost = telemetry.get("reported_cost") if telemetry.get("cost_status") == "reported" else None
        cognitive_cost = cognitive.get("reported_cost") if cognitive.get("cost_status") == "reported" else None
        costs = [value for value in (native_cost, cognitive_cost if cognitive["calls"] else None) if isinstance(value, (int, float))]
        telemetry["total_reported_cost"] = round(sum(costs), 8) if costs else None
        cost_statuses = {str(item.get("cost_status") or "unknown") for item in components}
        telemetry["cost_status"] = "reported" if cost_statuses == {"reported"} else "partial" if "reported" in cost_statuses else "unknown"
        telemetry["billing_modes"] = sorted({str(value) for value in (telemetry.get("billing_mode"), *(cognitive.get("billing_modes", []) if cognitive["calls"] else [])) if value})
        return result

    @staticmethod
    def _event_payloads(event_path: Path) -> list[dict[str, Any]]:
        payloads: list[dict[str, Any]] = []
        try:
            for line in event_path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    payloads.append(value)
        except OSError:
            pass
        return payloads

    @staticmethod
    def _codex_assistant_text(events: list[dict[str, Any]]) -> str:
        """Extract a final assistant message when Codex emitted it in JSON."""
        messages: list[str] = []
        for event in events:
            if str(event.get("type", "")).casefold() != "item.completed":
                continue
            item = event.get("item")
            if not isinstance(item, dict) or str(item.get("type", "")).casefold() != "agent_message":
                continue
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                messages.append(text.strip())
        return messages[-1] if messages else ""

    @staticmethod
    def _codex_completion_observed(events: list[dict[str, Any]]) -> bool:
        return any(str(event.get("type", "")).casefold() == "turn.completed" for event in events)

    def _codex_reconciled_completion_fields(self, mission: dict[str, Any], artifacts: list[dict[str, Any]]) -> dict[str, Any]:
        """Restore execution facts from a completed native run without dispatching it again."""
        if str(mission.get("executor", "")).casefold() != "codex" or not artifacts:
            return {}
        event_path = Path(str(mission.get("event_log") or ""))
        events = self._event_payloads(event_path)
        if not self._codex_completion_observed(events):
            return {}
        command_completed = any(
            str(event.get("type", "")).casefold() == "item.completed"
            and isinstance(event.get("item"), dict)
            and str(event["item"].get("type", "")).casefold() == "command_execution"
            and event["item"].get("exit_code") == 0
            for event in events
        )
        if not command_completed:
            return {}
        workspace = Path(str(mission.get("workspace") or ""))
        final_path = Path(str(mission.get("final_message") or workspace.parent / "codex_final_message.md"))
        try:
            final_text = final_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            final_text = ""
        if not final_text:
            return {}
        artifact_paths = [str(item.get("path")) for item in artifacts if isinstance(item, dict) and item.get("path")]
        result = {
            "status": "COMPLETED",
            "executor": "codex",
            "workspace": str(workspace),
            "artifacts": artifact_paths,
            "final_message": str(final_path),
            "events": str(event_path),
            "return_code": 0,
            "completion_observed": True,
            "reconciled_from_native_evidence": True,
        }
        return {
            "return_code": 0,
            "final_message": str(final_path),
            "result_json": json.dumps(result, ensure_ascii=False),
            "last_proven_state": "COMPLETED",
            "activity_state": ACTIVITY_FINISHED,
            "activity_reason": "Conclusão nativa confirmada por turn.completed, comando concluído e entrega preservada.",
        }

    @staticmethod
    def _codex_process_exited(process: Any) -> bool:
        try:
            return process.poll() is not None
        except (AttributeError, OSError):
            return False

    @staticmethod
    def _codex_native_error(events: list[dict[str, Any]]) -> str | None:
        for event in reversed(events):
            if str(event.get("type", "")).casefold() == "error":
                message = event.get("message")
                if isinstance(message, str) and message.strip():
                    return message.strip()[:2_000]
            item = event.get("item")
            if isinstance(item, dict) and str(item.get("type", "")).casefold() == "error":
                message = item.get("message")
                if isinstance(message, str) and message.strip():
                    return message.strip()[:2_000]
        return None

    @classmethod
    def _usage_candidate(cls, value: Any) -> dict[str, Any] | None:
        if isinstance(value, dict):
            keys = {
                "input_tokens", "inputTokens", "prompt_tokens", "promptTokens", "prompt_eval_count", "totalInputTokens",
                "output_tokens", "outputTokens", "completion_tokens", "completionTokens", "eval_count", "totalOutputTokens",
                "cost", "total_cost", "totalCost", "cost_usd", "total_cost_usd",
            }
            if any(key in value for key in keys):
                return value
            for key in ("usage", "usageMetadata", "usage_metadata", "modelUsage"):
                candidate = cls._usage_candidate(value.get(key))
                if candidate:
                    return candidate
            for item in reversed(list(value.values())):
                candidate = cls._usage_candidate(item)
                if candidate:
                    return candidate
        elif isinstance(value, list):
            for item in reversed(value):
                candidate = cls._usage_candidate(item)
                if candidate:
                    return candidate
        return None

    @staticmethod
    def _number(mapping: dict[str, Any], keys: tuple[str, ...]) -> int | float | None:
        for key in keys:
            value = mapping.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                return value
        return None

    @classmethod
    def _native_usage(cls, events: list[dict[str, Any]]) -> dict[str, Any]:
        candidate = cls._usage_candidate(events)
        if not candidate:
            return {"input_tokens": None, "output_tokens": None, "reported_cost": None, "cost_status": "unknown", "cost_source": None}
        input_tokens = cls._number(candidate, ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens", "prompt_eval_count", "totalInputTokens"))
        output_tokens = cls._number(candidate, ("output_tokens", "outputTokens", "completion_tokens", "completionTokens", "eval_count", "totalOutputTokens"))
        reported_cost = cls._number(candidate, ("cost", "total_cost", "totalCost", "cost_usd", "total_cost_usd"))
        return {
            "input_tokens": int(input_tokens) if input_tokens is not None else None,
            "output_tokens": int(output_tokens) if output_tokens is not None else None,
            "reported_cost": float(reported_cost) if reported_cost is not None else None,
            "cost_status": "reported" if reported_cost is not None else "unknown",
            "cost_source": "native_event" if reported_cost is not None else None,
        }

    @staticmethod
    def _billing_mode(provider: str | None = None, adapter: str | None = None) -> str:
        if adapter == "ollama" or str(provider or "").casefold() in {"ollama", "ollama-local", "local"}:
            return "local"
        if adapter == "openai_chat":
            return "api"
        if adapter == "simulated":
            return "test"
        return "unknown"

    @classmethod
    def _mission_telemetry(
        cls,
        *,
        executor: str,
        provider: str | None,
        model: str | None,
        version: str | None,
        duration_seconds: float,
        events: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]] | None = None,
        skill_calls: list[dict[str, Any]] | None = None,
        human_intervention_required: bool = False,
    ) -> dict[str, Any]:
        usage = cls._native_usage(events)
        tool_calls = tool_calls or []
        skill_calls = skill_calls or []
        resources = sorted({
            str(item.get("name") or item.get("tool") or item.get("tool_name"))
            for item in [*tool_calls, *skill_calls]
            if isinstance(item, dict) and (item.get("name") or item.get("tool") or item.get("tool_name"))
        })
        return {
            "executor": executor,
            "provider": provider,
            "model": model,
            "version": version,
            "duration_seconds": round(max(0.0, float(duration_seconds)), 2),
            "input_tokens": usage["input_tokens"],
            "output_tokens": usage["output_tokens"],
            "reported_cost": usage["reported_cost"],
            "estimated_cost": None,
            "cost_status": usage["cost_status"],
            "cost_source": usage["cost_source"],
            "billing_mode": cls._billing_mode(provider),
            "tools": tool_calls,
            "skills": skill_calls,
            "resources_used": resources,
            "event_count": len(events),
            "human_intervention_required": bool(human_intervention_required),
            "attempts": 1,
            "corrections": 0,
            "quality_status": None,
            "cost_estimate_status": "unavailable_without_tariff",
            "telemetry_confidence": "native_reported_or_unknown",
        }

    def start_async(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] not in {"QUEUED", "FAILED", "CORRECTING"} or mission.get("cancellation_status") in {
            CANCELLATION_REQUESTED,
            CANCELLATION_CONFIRMED,
            CANCELLATION_UNKNOWN,
        }:
            return mission
        additional_dirs = self.authorized_project_directories(additional_dirs)
        with self._lock:
            worker = self._workers.get(mission_id)
            if worker and worker.is_alive():
                return self.show(mission_id)
            worker = threading.Thread(
                target=self._run_async,
                args=(mission_id, additional_dirs),
                name=f"jarvis-{mission_id}",
                daemon=True,
            )
            self._workers[mission_id] = worker
            worker.start()
        return self.show(mission_id)

    def _run_async(self, mission_id: str, additional_dirs: list[Path] | None) -> None:
        try:
            self._run_with_quality(mission_id, additional_dirs)
        except Exception as exc:
            self._update(
                mission_id,
                status="FAILED",
                ended_at=self._now(),
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            with self._lock:
                self._workers.pop(mission_id, None)
            self._unregister_execution(mission_id)
            self._maybe_confirm_cancellation(mission_id)

    @staticmethod
    def _normalize_diagnosis(value: Any, phase: str) -> dict[str, Any]:
        categories = {"executor", "model", "knowledge", "tool", "access", "dependency", "permission", "technical_limit", "communication", "quality", "unknown"}
        actions = {"correct", "retry_alternative", "switch_executor", "use_resource", "request_authorization", "stop"}
        value = value if isinstance(value, dict) else {}
        category = str(value.get("cause_category", "unknown")).strip().lower()
        action = str(value.get("next_action", "stop")).strip().lower()
        if category not in categories:
            category = "unknown"
        if action not in actions:
            action = "stop"
        executor = str(value.get("executor", "")).strip().lower()
        if executor not in AUTOMATIC_EXECUTORS:
            executor = ""
        resources = []
        for item in value.get("resource_paths", []):
            path = str(item).strip()
            if path and path not in resources and len(resources) < 10:
                resources.append(path[:500])
        return {
            "phase": phase,
            "cause_category": category,
            "cause": str(value.get("cause", "A causa não foi determinada com segurança.")).strip()[:2_000],
            "recoverable": bool(value.get("recoverable", False)),
            "next_action": action,
            "alternative": str(value.get("alternative", "")).strip()[:2_000],
            "executor": executor,
            "resource_paths": resources,
            "resource_request": value.get("resource_request") if isinstance(value.get("resource_request"), dict) else {},
            "limitation": str(value.get("limitation", "")).strip()[:2_000],
        }

    def diagnose_failure(self, mission_id: str, phase: str) -> dict[str, Any]:
        mission = self.show(mission_id)
        artifacts = self.artifacts(mission_id)
        if self.failure_diagnoser is None:
            diagnosis = self._normalize_diagnosis({
                "cause_category": "technical_limit",
                "cause": "Não há diagnóstico cognitivo configurado para esta instalação.",
                "limitation": "A recuperação autônoma não pode ser decidida com segurança.",
            }, phase)
        else:
            try:
                diagnosis = self._normalize_diagnosis(self.failure_diagnoser(mission, artifacts, phase), phase)
            except Exception as exc:
                diagnosis = self._normalize_diagnosis({
                    "cause_category": "communication",
                    "cause": f"O diagnóstico cognitivo falhou: {type(exc).__name__}: {exc}",
                    "limitation": "Não foi possível distinguir a causa da deficiência com segurança.",
                }, phase)
        self._update(mission_id, diagnosis_json=json.dumps(diagnosis, ensure_ascii=False))
        return diagnosis

    def _apply_recovery(
        self,
        mission_id: str,
        diagnosis: dict[str, Any],
        additional_dirs: list[Path] | None,
        feedback: str,
    ) -> tuple[bool, list[Path]]:
        mission = self.show(mission_id)
        recovery = mission.get("recovery") if isinstance(mission.get("recovery"), dict) else {}
        history = list(recovery.get("history", [])) if isinstance(recovery, dict) else []
        signature = {
            "action": diagnosis.get("next_action"),
            "category": diagnosis.get("cause_category"),
            "executor": diagnosis.get("executor"),
            "alternative": diagnosis.get("alternative"),
            "resource_paths": diagnosis.get("resource_paths", []),
            "resource_request": diagnosis.get("resource_request", {}),
        }
        fingerprint = hashlib.sha256(json.dumps(signature, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        if fingerprint in history:
            diagnosis = dict(diagnosis)
            diagnosis["limitation"] = "A mesma estratégia de recuperação já foi tentada sem produzir uma solução nova."
            recovery = {"history": history, "last": diagnosis, "status": "repeated_strategy"}
            quality_fields = {
                "quality_status": "UNAVAILABLE",
                "quality_reason": diagnosis["limitation"],
            } if diagnosis.get("phase") == "execution" else {}
            self._update(
                mission_id,
                recovery_json=json.dumps(recovery, ensure_ascii=False),
                error=f"Limitação operacional: {diagnosis['limitation']}",
                ended_at=self._now(),
                **quality_fields,
            )
            return False, list(additional_dirs or [])
        history.append(fingerprint)
        recovery = {"history": history[-3:], "last": diagnosis, "fingerprint": fingerprint, "status": "planned"}
        action = str(diagnosis.get("next_action", "stop"))
        if action == "request_authorization":
            try:
                request = self.create_capability_request(mission_id, diagnosis.get("resource_request", {}))
            except (PermissionError, ValueError) as exc:
                limitation = f"A solicitação de aquisição não pôde ser validada: {exc}"
                diagnosis = {**diagnosis, "limitation": limitation[:2_000]}
                recovery["last"] = diagnosis
                recovery["status"] = "blocked"
                self._update(
                    mission_id,
                    status="FAILED",
                    quality_status="UNAVAILABLE",
                    quality_reason=diagnosis["limitation"],
                    error=f"Limitação operacional: {limitation[:2_000]}",
                    recovery_json=json.dumps(recovery, ensure_ascii=False),
                    ended_at=self._now(),
                )
                return False, list(additional_dirs or [])
            recovery["authorization_request_id"] = request["request_id"]
            recovery["authorization_status"] = request["status"].lower()
            recovery["status"] = "awaiting_authorization"
            self._update(
                mission_id,
                status="WAITING_AUTHORIZATION",
                quality_status="PENDING_AUTHORIZATION",
                quality_reason=f"Aguardando autorização para adquirir {request['resource']}.",
                error=None,
                recovery_json=json.dumps(recovery, ensure_ascii=False),
                ended_at=None,
            )
            return False, list(additional_dirs or [])
        if not diagnosis.get("recoverable") or action in {"stop", "request_authorization"}:
            limitation = str(diagnosis.get("limitation") or diagnosis.get("cause") or "A recuperação não é segura ou não foi autorizada.").strip()
            diagnosis = dict(diagnosis)
            diagnosis["limitation"] = limitation[:2_000]
            recovery["last"] = diagnosis
            recovery["status"] = "blocked"
            quality_fields = {
                "quality_status": "UNAVAILABLE",
                "quality_reason": diagnosis["limitation"],
            } if diagnosis.get("phase") == "execution" else {}
            self._update(
                mission_id,
                recovery_json=json.dumps(recovery, ensure_ascii=False),
                error=f"Limitação operacional: {limitation[:2_000]}",
                ended_at=self._now(),
                **quality_fields,
            )
            return False, list(additional_dirs or [])

        directories = list(additional_dirs or [])
        try:
            if action == "switch_executor":
                candidate = str(diagnosis.get("executor", ""))
                if not candidate or candidate == mission.get("executor"):
                    raise ValueError("a alternativa não indica outro executor automático")
                selection = self.resolve_automatic_executor(candidate, str(diagnosis.get("cause", "")))
                if selection.get("executor") != candidate:
                    raise ValueError("a alternativa não atende às condições de seleção automática")
                self._validate_executor(candidate, require_available=True)
                self._update(
                    mission_id,
                    executor=candidate,
                    selection_mode="recovery",
                    selection_reason=f"Troca orientada por diagnóstico: {diagnosis.get('cause', '')[:1_500]}",
                )
            elif action == "use_resource":
                resource_paths = diagnosis.get("resource_paths", [])
                if not resource_paths:
                    raise ValueError("nenhum recurso existente foi indicado")
                for raw_path in resource_paths:
                    path = Path(str(raw_path)).expanduser().resolve()
                    if self._is_protected_path(path) or not path.exists():
                        raise ValueError(f"recurso não autorizado ou inexistente: {path}")
                    self.authorized_project_directories(directories + [path])
                    if path not in directories:
                        directories.append(path)
        except (OSError, ValueError, PermissionError) as exc:
            diagnosis = dict(diagnosis)
            diagnosis["limitation"] = f"A alternativa indicada não pôde ser usada: {exc}"
            recovery["last"] = diagnosis
            recovery["status"] = "blocked"
            quality_fields = {
                "quality_status": "UNAVAILABLE",
                "quality_reason": diagnosis["limitation"],
            } if diagnosis.get("phase") == "execution" else {}
            self._update(
                mission_id,
                recovery_json=json.dumps(recovery, ensure_ascii=False),
                error=f"Limitação operacional: {diagnosis['limitation'][:2_000]}",
                ended_at=self._now(),
                **quality_fields,
            )
            return False, directories

        alternative = str(diagnosis.get("alternative") or "").strip()
        operational_feedback = "\n".join(item for item in (feedback.strip(), f"Diagnóstico: {diagnosis.get('cause', '')}", f"Alternativa autorizada: {alternative}" if alternative else "") if item)
        recovery["status"] = "ready"
        self._update(
            mission_id,
            status="CORRECTING",
            recovery_json=json.dumps(recovery, ensure_ascii=False),
            quality_feedback=operational_feedback[:4_000],
            ended_at=None,
            error=f"Recuperação orientada: {alternative or diagnosis.get('cause', '')}"[:4_000],
        )
        return True, directories

    def _run_with_quality(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        additional_dirs = list(additional_dirs or [])
        for cycle in range(3):
            if self._cancellation_requested(mission_id):
                return self._maybe_confirm_cancellation(mission_id)
            result = self.run(mission_id, additional_dirs)
            if result.get("status") in {"CANCELLED", "CANCEL_REQUESTED", RECOVERY_REQUIRED} or self._cancellation_requested(mission_id):
                return self._maybe_confirm_cancellation(mission_id)
            if result["status"] != "COMPLETED":
                if self.failure_diagnoser is None:
                    return result
                if self._cancellation_requested(mission_id):
                    return self._maybe_confirm_cancellation(mission_id)
                diagnosis = self.diagnose_failure(mission_id, "execution")
                if cycle == 2:
                    limitation = str(diagnosis.get("limitation") or diagnosis.get("cause") or "a execução não pôde ser concluída")[:2_000]
                    self._update(
                        mission_id,
                        status="FAILED",
                        quality_status="UNAVAILABLE",
                        quality_reason=f"A execução não pôde ser avaliada: {limitation}",
                        error=f"Limitação operacional: {limitation}",
                        ended_at=self._now(),
                    )
                    return self.show(mission_id)
                recovered, additional_dirs = self._apply_recovery(
                    mission_id,
                    diagnosis,
                    additional_dirs,
                    str(result.get("error") or "A execução não foi concluída."),
                )
                if not recovered:
                    return self.show(mission_id)
                self._update(mission_id, quality_cycles=cycle + 1)
                continue
            if not self.quality_evaluator:
                return result
            if self._cancellation_requested(mission_id):
                return self._maybe_confirm_cancellation(mission_id)
            reviewed = self.evaluate_quality(mission_id)
            if reviewed.get("status") in {"CANCELLED", "CANCEL_REQUESTED", RECOVERY_REQUIRED} or self._cancellation_requested(mission_id):
                return self._maybe_confirm_cancellation(mission_id)
            if reviewed.get("quality_status") != "REJECTED" or cycle == 2:
                return reviewed
            correction = str(reviewed.get("quality_correction") or reviewed.get("quality_reason") or "corrija as deficiências identificadas").strip()
            if self.failure_diagnoser is None:
                self._update(
                    mission_id,
                    status="CORRECTING",
                    quality_cycles=cycle + 1,
                    quality_feedback=correction[:4_000],
                    ended_at=None,
                    error=f"Correção solicitada: {correction}",
                )
                continue
            diagnosis = self.diagnose_failure(mission_id, "quality")
            recovered, additional_dirs = self._apply_recovery(
                mission_id,
                diagnosis,
                additional_dirs,
                correction,
            )
            if not recovered:
                return self.show(mission_id)
            self._update(mission_id, quality_cycles=cycle + 1)
        return self.show(mission_id)

    @staticmethod
    def _safe_learning(value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if not bool(value.get("should_learn", False)):
            return {"should_learn": False}
        title = str(value.get("title", "")).strip()[:200]
        kind = str(value.get("kind", "knowledge")).strip().lower()
        summary = str(value.get("summary", "")).strip()[:2_000]
        source_paths = []
        for item in value.get("source_paths", []):
            path = str(item).replace("\\", "/").strip()
            if path and path not in source_paths and len(source_paths) < 20:
                source_paths.append(path)
        supersedes = []
        for item in value.get("supersedes", []):
            knowledge_id = str(item).strip()
            if re.fullmatch(r"knowledge_[a-f0-9]{16}", knowledge_id) and knowledge_id not in supersedes and len(supersedes) < 20:
                supersedes.append(knowledge_id)
        if not title or kind not in LEARNED_KINDS or not summary or not source_paths:
            return {"should_learn": False, "reason": "aprendizado sem dados suficientes ou tipo não permitido"}
        return {
            "should_learn": True,
            "title": title,
            "kind": kind,
            "summary": summary,
            "source_paths": source_paths,
            "supersedes": supersedes,
        }

    def evaluate_quality(self, mission_id: str, feedback: str = "") -> dict[str, Any]:
        mission = self.show(mission_id)
        if self._cancellation_requested(mission_id):
            return self._maybe_confirm_cancellation(mission_id)
        if not self.quality_evaluator:
            return mission
        artifacts = self.artifacts(mission_id)
        attempt_id = f"quality_{uuid.uuid4().hex[:16]}"
        status_before = str(mission.get("status") or "UNKNOWN")
        self._update(
            mission_id,
            status="EVALUATING",
            quality_status="EVALUATING",
            quality_reason=None,
            quality_correction=None,
            error=None,
        )
        self._append_operational_event(
            mission_id,
            "mission.quality_evaluation_started",
            {
                "attempt_id": attempt_id,
                "status_before": status_before,
                "artifact_count": len(artifacts),
                "re_evaluation": status_before in {"FAILED", "COMPLETED"},
            },
        )
        try:
            review = self.quality_evaluator(mission, artifacts, feedback or str(mission.get("quality_feedback") or ""))
        except Exception as exc:
            if self._cancellation_requested(mission_id):
                return self._maybe_confirm_cancellation(mission_id)
            message = f"{type(exc).__name__}: {exc}"
            self._append_operational_event(
                mission_id,
                "mission.quality_evaluation_finished",
                {"attempt_id": attempt_id, "result": "unavailable", "error": message[:500]},
            )
            self._update(
                mission_id,
                status="FAILED",
                quality_status="UNAVAILABLE",
                quality_reason="A avaliação não pôde ser concluída por falha de comunicação ou configuração.",
                quality_json=json.dumps({"status": "unavailable", "error": message[:500]}, ensure_ascii=False),
                error=f"Avaliação indisponível: {message[:500]}",
                ended_at=self._now(),
            )
            return self.show(mission_id)
        if self._cancellation_requested(mission_id):
            return self._maybe_confirm_cancellation(mission_id)
        decision = str(review.get("decision", "reject")).strip().lower()
        safe_review = {
            key: review.get(key)
            for key in ("decision", "reason", "correction", "provider", "model", "artifact_count")
            if review.get(key) is not None
        }
        learning = self._safe_learning(review.get("learning"))
        if learning is not None:
            safe_review["learning"] = learning
        reason = str(review.get("reason") or "A entrega não atende a todos os critérios verificáveis.").strip()[:4_000]
        correction = str(review.get("correction") or "").strip()[:4_000] or None
        reconciled_execution = self._codex_reconciled_completion_fields(mission, artifacts)
        self._append_operational_event(
            mission_id,
            "mission.quality_evaluation_finished",
            {"attempt_id": attempt_id, "result": decision, "artifact_count": len(artifacts)},
        )
        if decision == "approve":
            self._update(
                mission_id,
                status="COMPLETED",
                quality_status="APPROVED",
                quality_reason=reason,
                quality_correction=correction,
                quality_json=json.dumps(safe_review, ensure_ascii=False),
                error=None,
                ended_at=self._now(),
                **reconciled_execution,
            )
            if learning and learning.get("should_learn"):
                try:
                    learned = self.incorporate_knowledge(
                        mission_id,
                        learning["title"],
                        learning["kind"],
                        learning["source_paths"],
                        learning["summary"],
                        learning["supersedes"],
                    )
                    safe_review["learning"] = {
                        **learning,
                        "knowledge_id": learned["knowledge_id"],
                        "library_path": learned["library_path"],
                        "superseded": learned.get("superseded", []),
                    }
                except (OSError, PermissionError, ValueError) as exc:
                    safe_review["learning"] = {
                        "should_learn": False,
                        "reason": f"aprendizado não incorporado: {type(exc).__name__}: {exc}"[:500],
                    }
                self._update(mission_id, quality_json=json.dumps(safe_review, ensure_ascii=False))
        elif decision == "reject":
            self._update(
                mission_id,
                status="FAILED",
                quality_status="REJECTED",
                quality_reason=reason,
                quality_correction=correction,
                quality_json=json.dumps(safe_review, ensure_ascii=False),
                error=f"Entrega não aprovada: {reason}",
                ended_at=self._now(),
                **reconciled_execution,
            )
        else:
            self._update(
                mission_id,
                status="FAILED",
                quality_status="UNAVAILABLE",
                quality_reason="A avaliação retornou uma decisão inválida.",
                quality_json=json.dumps(safe_review, ensure_ascii=False),
                error="Avaliação indisponível: decisão inválida do provedor",
                ended_at=self._now(),
            )
        return self.show(mission_id)

    def run(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] not in {"QUEUED", "FAILED", "CORRECTING"} or self._cancellation_requested(mission_id):
            return mission
        try:
            if mission["executor"] == "opencode":
                return self._run_opencode(mission_id, additional_dirs)
            if mission["executor"] == "claude_code":
                return self._run_claude_code(mission_id, additional_dirs)
            if mission["executor"] == "cline":
                return self._run_cline(mission_id, additional_dirs)
            if mission["executor"] == "goose":
                return self._run_goose(mission_id, additional_dirs)
            if mission["executor"] == "hermes":
                return self._run_hermes(mission_id, additional_dirs)
            return self._run_codex(mission_id, additional_dirs)
        finally:
            self._unregister_execution(mission_id)
            self._maybe_confirm_cancellation(mission_id)

    def _run_codex(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] not in {"QUEUED", "FAILED", "CORRECTING"}:
            return mission
        workspace = Path(mission["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        run_dir = workspace.parent
        started_monotonic = time.monotonic()
        prompt_path = run_dir / "mission_prompt.txt"
        final_path = run_dir / "codex_final_message.md"
        allowed_dirs = [Path(item).resolve() for item in (additional_dirs or [])]
        missing = [str(item) for item in allowed_dirs if not item.exists()]
        if missing:
            raise FileNotFoundError(f"additional mission directories do not exist: {', '.join(missing)}")
        attachment_dir = workspace / "attachments"
        attachments = [
            path.relative_to(workspace).as_posix()
            for path in sorted(attachment_dir.rglob("*"))
            if path.is_file()
        ] if attachment_dir.exists() else []
        prompt = self._prompt(
            mission["objective"], allowed_dirs, attachments, "codex", mission.get("quality_feedback") or "",
            mission.get("preflight"), mission.get("original_request"),
        )
        prompt_path.write_text(prompt, encoding="utf-8")
        started_at = self._now()
        self._update(
            mission_id,
            status="RUNNING",
            started_at=started_at,
            last_activity_at=started_at,
            activity_state=ACTIVITY_ACTIVE,
            activity_reason="Executor Codex iniciado; aguardando eventos nativos.",
            quality_status="CORRECTING" if mission.get("quality_cycles") else None,
            error=None,
        )
        if self._cancellation_requested(mission_id):
            return self._maybe_confirm_cancellation(mission_id)

        command = [
            self.codex_path,
            "exec",
            "-C",
            str(workspace),
            "--approve-for-me",
            "--json",
            "--output-last-message",
            str(final_path),
            "--skip-git-repo-check",
            "-",
        ]
        for directory in allowed_dirs:
            command[-1:-1] = ["--add-dir", str(directory)]
        stderr_path = run_dir / "codex.stderr.log"
        event_path = Path(mission["event_log"])
        process = subprocess.Popen(
            command,
            cwd=self.root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=os.environ.copy(),
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        self._register_execution(mission_id, process)
        self._update(mission_id, process_pid=process.pid)

        def drain_stderr() -> None:
            assert process.stderr is not None
            with stderr_path.open("w", encoding="utf-8") as handle:
                for line in process.stderr:
                    handle.write(line)

        stderr_thread = threading.Thread(target=drain_stderr, name=f"jarvis-{mission_id}-stderr", daemon=True)
        stderr_thread.start()
        assert process.stdin is not None and process.stdout is not None
        try:
            process.stdin.write(prompt)
            process.stdin.close()
        except BrokenPipeError:
            pass

        event_path.parent.mkdir(parents=True, exist_ok=True)
        stdout_queue: queue.Queue[object] = queue.Queue()
        stdout_end = object()

        def drain_stdout() -> None:
            try:
                assert process.stdout is not None
                for line in process.stdout:
                    stdout_queue.put(line)
            except (OSError, ValueError):
                pass
            finally:
                stdout_queue.put(stdout_end)

        stdout_thread = threading.Thread(target=drain_stdout, name=f"jarvis-{mission_id}-stdout", daemon=True)
        stdout_thread.start()
        timed_out = False
        cancelled = False
        timeout_reason: str | None = None
        last_activity_monotonic = time.monotonic()
        activity_state = ACTIVITY_ACTIVE
        with event_path.open("a", encoding="utf-8") as events:
            max_deadline = time.monotonic() + CODEX_MAX_RUNTIME_SECONDS
            while True:
                if self._cancellation_requested(mission_id):
                    cancelled = True
                    self._terminate_owned_process(process)
                    break
                now_monotonic = time.monotonic()
                idle_elapsed = now_monotonic - last_activity_monotonic
                timeout_reason = self._codex_timeout_reason(now_monotonic - started_monotonic, idle_elapsed)
                if timeout_reason == "idle":
                    timed_out = True
                    activity_state = ACTIVITY_STALLED
                    self._update(
                        mission_id,
                        activity_state=activity_state,
                        activity_reason=f"Nenhum evento nativo recebido por {int(CODEX_IDLE_TIMEOUT_SECONDS)} segundos; execução encerrada como travada.",
                    )
                    self._terminate_owned_process(process)
                    break
                if timeout_reason == "maximum":
                    timed_out = True
                    activity_state = ACTIVITY_STALLED
                    self._update(
                        mission_id,
                        activity_state=activity_state,
                        activity_reason=f"Limite máximo de {int(CODEX_MAX_RUNTIME_SECONDS)} segundos atingido.",
                    )
                    self._terminate_owned_process(process)
                    break
                if idle_elapsed >= CODEX_IDLE_WARNING_SECONDS and activity_state == ACTIVITY_ACTIVE:
                    activity_state = ACTIVITY_WAITING
                    self._update(
                        mission_id,
                        activity_state=activity_state,
                        activity_reason="Nenhum evento nativo recente; a execução continua dentro do limite de inatividade.",
                    )
                try:
                    item = stdout_queue.get(timeout=min(1.0, max_deadline - now_monotonic, CODEX_IDLE_TIMEOUT_SECONDS - idle_elapsed))
                except queue.Empty:
                    if self._codex_process_exited(process):
                        break
                    continue
                if item is stdout_end:
                    if self._codex_process_exited(process):
                        break
                    continue
                line = str(item)
                received_at = self._now()
                annotated_line = self._annotate_event_line(line, received_at)
                with self._lock:
                    events.write(annotated_line + "\n")
                    events.flush()
                    self._record_event(mission_id, annotated_line, received_at=received_at)
                last_activity_monotonic = time.monotonic()
                activity_state = ACTIVITY_ACTIVE
        if process.poll() is None:
            try:
                return_code = process.wait(timeout=CODEX_PROCESS_EXIT_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                self._terminate_owned_process(process, force=True)
                try:
                    return_code = process.wait(timeout=CODEX_PROCESS_EXIT_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    return_code = process.poll()
                    if return_code is None:
                        return_code = -9
        else:
            return_code = int(process.returncode)
        stdout_thread.join(timeout=1)
        stderr_thread.join(timeout=5)
        artifacts = sorted(str(path.relative_to(workspace)) for path in self._artifact_paths(workspace))
        final_message = final_path.read_text(encoding="utf-8") if final_path.exists() else ""
        event_payloads = self._event_payloads(event_path)
        completion_observed = self._codex_completion_observed(event_payloads)
        if not final_message.strip() and completion_observed:
            final_message = self._codex_assistant_text(event_payloads)
            if final_message.strip():
                final_path.write_text(final_message.strip() + "\n", encoding="utf-8")
        if cancelled or self._cancellation_requested(mission_id):
            status = "CANCELLED"
            error = "Codex cancelado antes da confirmação de conclusão."
            final_activity_state = ACTIVITY_FINISHED
            final_activity_reason = "Cancelamento confirmado; artefatos e eventos preservados."
        else:
            status = "COMPLETED" if return_code == 0 and artifacts and final_message.strip() and completion_observed else "FAILED"
            if status == "COMPLETED":
                error = None
                final_activity_state = ACTIVITY_FINISHED
                final_activity_reason = "Executor concluiu com evento nativo e entrega verificável."
            elif timed_out:
                if timeout_reason == "idle":
                    error = f"Codex ficou sem emitir eventos por {int(CODEX_IDLE_TIMEOUT_SECONDS)} segundos; execução encerrada como travada."
                else:
                    error = f"Codex excedeu o limite máximo de {int(CODEX_MAX_RUNTIME_SECONDS)} segundos."
                final_activity_state = ACTIVITY_STALLED
                final_activity_reason = error
            elif not completion_observed:
                error = "Codex encerrou sem o evento nativo turn.completed; o artefato isolado não foi aceito como conclusão."
                final_activity_state = ACTIVITY_FINISHED
                final_activity_reason = "Executor encerrou sem conclusão nativa verificável."
            elif not final_message.strip():
                error = "Codex emitiu conclusão, mas não entregou uma resposta final verificável."
                final_activity_state = ACTIVITY_FINISHED
                final_activity_reason = "Executor encerrou sem mensagem final verificável."
            else:
                error = f"codex exited with code {return_code}"
                final_activity_state = ACTIVITY_FINISHED
                final_activity_reason = "Executor encerrou com falha nativa."
            native_error = self._codex_native_error(event_payloads)
            if native_error:
                error = f"{error}. Causa nativa: {native_error}"
                final_activity_reason = error
        native_version = self._cached_command_version("codex", self.codex_path)
        observed = self.show(mission_id)
        native_provider = observed.get("native_provider")
        native_model = observed.get("native_model")
        last_activity_at = observed.get("last_activity_at")
        result = {
            "mission_id": mission_id,
            "status": status,
            "executor": "codex",
            "workspace": str(workspace),
            "artifacts": artifacts,
            "final_message": str(final_path) if final_message.strip() else None,
            "events": str(event_path),
            "stderr": str(stderr_path),
            "return_code": return_code,
            "additional_dirs": [str(item) for item in allowed_dirs],
            "completion_observed": completion_observed,
            "timed_out": timed_out,
            "timeout_reason": timeout_reason,
            "last_activity_at": last_activity_at,
            "duration_seconds": round(time.monotonic() - started_monotonic, 2),
            "telemetry": self._mission_telemetry(
                executor="codex", provider=native_provider, model=native_model, version=native_version,
                duration_seconds=time.monotonic() - started_monotonic, events=event_payloads,
            ),
        }
        persisted_status = status
        if status == "CANCELLED" and self.show(mission_id).get("status") == "CANCEL_REQUESTED":
            persisted_status = "CANCEL_REQUESTED"
        self._update(
            mission_id,
            status=persisted_status,
            ended_at=self._now(),
            return_code=return_code,
            final_message=str(final_path) if final_message.strip() else None,
            result_json=json.dumps(result, ensure_ascii=False),
            error=error,
            activity_state=final_activity_state,
            activity_reason=final_activity_reason,
            native_provider=native_provider,
            native_model=native_model,
            native_version=native_version,
        )
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        return self.show(mission_id)

    def _run_opencode(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] not in {"QUEUED", "FAILED", "CORRECTING"}:
            return mission
        workspace = Path(mission["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        run_dir = workspace.parent
        prompt_path = run_dir / "opencode_prompt.txt"
        final_path = run_dir / "opencode_final_message.md"
        stderr_path = run_dir / "opencode.stderr.log"
        opencode_config_path = self._write_opencode_project_config(workspace)
        started_monotonic = time.monotonic()
        allowed_dirs = [Path(item).resolve() for item in (additional_dirs or [])]
        missing = [str(item) for item in allowed_dirs if not item.exists()]
        if missing:
            raise FileNotFoundError(f"additional mission directories do not exist: {', '.join(missing)}")
        attachment_dir = workspace / "attachments"
        attachments = [
            path.relative_to(workspace).as_posix()
            for path in sorted(attachment_dir.rglob("*"))
            if path.is_file()
        ] if attachment_dir.exists() else []
        prompt = self._prompt(
            mission["objective"], allowed_dirs, attachments, "opencode", mission.get("quality_feedback") or "",
            mission.get("preflight"), mission.get("original_request"),
        )
        prompt_path.write_text(prompt, encoding="utf-8")
        started_at = self._now()
        self._update(mission_id, status="RUNNING", started_at=started_at, last_activity_at=started_at, activity_state=ACTIVITY_ACTIVE, activity_reason="Executor OpenCode iniciado; aguardando eventos nativos.", quality_status="CORRECTING" if mission.get("quality_cycles") else None, error=None)
        if self._cancellation_requested(mission_id):
            return self._maybe_confirm_cancellation(mission_id)

        executor = OpenCodeAcpExecutor(OpenCodeAcpConfig(
            command_prefix=(self.opencode_path,),
            workspace=workspace,
            additional_directories=tuple(allowed_dirs),
        ))
        self._register_execution(mission_id, executor)
        event_path = Path(mission["event_log"])
        collected: list[dict[str, Any]] = []
        prompt_result: dict[str, Any] = {}
        prompt_error: BaseException | None = None
        permission_decisions: list[dict[str, Any]] = []

        def write_event(payload: dict[str, Any]) -> None:
            payload = self._persist_event(mission_id, event_path, payload)
            collected.append(payload)

        def collect_event(timeout: float | None = 0.0) -> bool:
            try:
                write_event(executor.next_event(timeout))
                return True
            except TimeoutError:
                return False

        def collect_server_request() -> bool:
            try:
                request = executor.next_server_request(0)
            except TimeoutError:
                return False
            request_id = request.get("id")
            decision = self._opencode_permission_decision(request, workspace)
            permission_decisions.append(decision)
            write_event({"type": "permission_request", **decision})
            if request_id is not None:
                if decision["outcome"] == "selected":
                    executor.respond_to_server_request(
                        request_id,
                        result={"outcome": {"outcome": "selected", "optionId": decision["option_id"]}},
                    )
                else:
                    executor.respond_to_server_request(request_id, result={"outcome": {"outcome": "cancelled"}})
            return True

        try:
            executor.start()
            self._update(mission_id, process_pid=executor.process.pid if executor.process else None)
            event_path.parent.mkdir(parents=True, exist_ok=True)
            event_path.write_text("", encoding="utf-8")
            initialized = executor.initialize()
            write_event({"type": "initialize", "result": initialized})
            recovery_decision = mission.get("recovery", {}).get("decision", {}) if isinstance(mission.get("recovery"), dict) else {}
            resume_requested = recovery_decision.get("strategy") != "retry"
            if mission.get("native_session_id") and resume_requested:
                session = executor.resume_session(str(mission["native_session_id"]))
                write_event({"type": "session/resume", "result": session})
            else:
                session = executor.new_session()
                write_event({"type": "session/new", "result": session})
            self._update(mission_id, native_session_id=executor.session_id)
            while collect_event():
                pass

            def prompt_worker() -> None:
                nonlocal prompt_result, prompt_error
                try:
                    prompt_result = executor.prompt(prompt, timeout=180)
                except BaseException as exc:
                    prompt_error = exc

            worker = threading.Thread(target=prompt_worker, name=f"jarvis-{mission_id}-opencode-prompt", daemon=True)
            worker.start()
            while worker.is_alive():
                collect_event(0.1)
                while collect_server_request():
                    pass
            worker.join(timeout=1)
            while collect_event():
                pass
            while collect_server_request():
                pass
            write_event({"type": "prompt.result", "result": prompt_result})
            if prompt_error:
                raise prompt_error
            if executor.session_id:
                write_event({"type": "session/close", "result": executor.close_session()})
            final_message = message_text(collected)
            if final_message:
                final_path.write_text(final_message + "\n", encoding="utf-8")
            artifacts = sorted(str(path.relative_to(workspace)) for path in self._artifact_paths(workspace))
            stderr_lines = executor.transport.stderr_lines if executor.transport else []
            return_code = executor.close_transport()
            stderr_path.write_text("\n".join(stderr_lines) + "\n", encoding="utf-8")
            completed = prompt_result.get("stopReason") in {"end_turn", "completed", "success"}
            status = "COMPLETED" if return_code == 0 and completed and artifacts and final_message else "FAILED"
            error = None if status == "COMPLETED" else "OpenCode terminou sem entregar artefatos e resposta final" if completed else f"OpenCode encerrou a solicitação com {prompt_result.get('stopReason', 'erro')}"
            result = {
                "mission_id": mission_id,
                "status": status,
                "executor": "opencode",
                "workspace": str(workspace),
                "artifacts": artifacts,
                "final_message": str(final_path) if final_message else None,
                "events": str(event_path),
                "stderr": str(stderr_path),
                "return_code": return_code,
                "model": executor.model,
                "additional_dirs": [str(item) for item in allowed_dirs],
                "opencode_config": str(opencode_config_path),
                "permission_decisions": permission_decisions,
                "human_intervention_required": False,
                "duration_seconds": round(time.monotonic() - started_monotonic, 2),
                "tool_calls": self._opencode_tool_calls(collected),
                "telemetry": self._mission_telemetry(
                    executor="opencode", provider=None, model=executor.model, version=self._cached_command_version("opencode", self.opencode_path),
                    duration_seconds=time.monotonic() - started_monotonic, events=collected,
                    tool_calls=self._opencode_tool_calls(collected),
                ),
            }
            self._update(
                mission_id,
                status=status,
                ended_at=self._now(),
                return_code=return_code,
                final_message=str(final_path) if final_message else None,
                result_json=json.dumps(result, ensure_ascii=False),
                error=error,
            )
            return self.show(mission_id)
        finally:
            if executor.session_id:
                try:
                    executor.close_session()
                except Exception:
                    pass
            if executor.process is not None:
                try:
                    if executor.transport is not None:
                        stderr_path.write_text("\n".join(executor.transport.stderr_lines) + "\n", encoding="utf-8")
                    executor.close_transport()
                except Exception:
                    pass

    def _run_claude_code(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] not in {"QUEUED", "FAILED", "CORRECTING"}:
            return mission
        self._validate_executor("claude_code")
        workspace = Path(mission["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        run_dir = workspace.parent
        prompt_path = run_dir / "claude_code_prompt.txt"
        final_path = run_dir / "claude_code_final_message.md"
        stderr_path = run_dir / "claude_code.stderr.log"
        event_path = Path(mission["event_log"])
        started_monotonic = time.monotonic()
        allowed_dirs = [Path(item).resolve() for item in (additional_dirs or [])]
        catalog_dir = Path("D:/especialidades").resolve()
        if catalog_dir.exists() and catalog_dir not in allowed_dirs:
            allowed_dirs.append(catalog_dir)
        missing = [str(item) for item in allowed_dirs if not item.exists()]
        if missing:
            raise FileNotFoundError(f"additional mission directories do not exist: {', '.join(missing)}")
        attachment_dir = workspace / "attachments"
        attachments = [
            path.relative_to(workspace).as_posix()
            for path in sorted(attachment_dir.rglob("*"))
            if path.is_file()
        ] if attachment_dir.exists() else []
        prompt = self._prompt(
            mission["objective"], allowed_dirs, attachments, "claude_code", mission.get("quality_feedback") or "",
            mission.get("preflight"), mission.get("original_request"),
        )
        prompt += (
            "\nAntes de agir, consulte D:\\especialidades\\CATALOG.md, leia integralmente a Skill pertinente "
            "e utilize somente recursos profissionais adequados. Não modifique a biblioteca de especialidades."
        )
        prompt_path.write_text(prompt, encoding="utf-8")
        started_at = self._now()
        self._update(mission_id, status="RUNNING", started_at=started_at, last_activity_at=started_at, activity_state=ACTIVITY_ACTIVE, activity_reason="Executor Claude Code iniciado; aguardando eventos nativos.", quality_status="CORRECTING" if mission.get("quality_cycles") else None, error=None)
        if self._cancellation_requested(mission_id):
            return self._maybe_confirm_cancellation(mission_id)

        settings = self._claude_permission_settings()
        executor = ClaudeCodeExecutor(ClaudeCodeConfig(
            command_prefix=(self.claude_path,),
            workspace=workspace,
            model=self.claude_model,
            additional_directories=tuple(allowed_dirs),
            settings=settings,
        ))
        self._register_execution(mission_id, executor)
        collected: list[dict[str, Any]] = []
        event_path.parent.mkdir(parents=True, exist_ok=True)
        event_path.touch(exist_ok=True)

        def write_event(payload: dict[str, Any]) -> None:
            payload = self._persist_event(mission_id, event_path, payload)
            collected.append(payload)

        try:
            recovery_decision = mission.get("recovery", {}).get("decision", {}) if isinstance(mission.get("recovery"), dict) else {}
            resume_id = mission.get("native_session_id") if recovery_decision.get("strategy") != "retry" else None
            self._update(mission_id, process_pid=executor.start(prompt, resume_id))
            deadline = time.monotonic() + executor.config.request_timeout_seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Claude Code excedeu o tempo máximo da missão")
                try:
                    payload = executor.next_event(min(1.0, remaining))
                except TimeoutError:
                    continue
                except ClaudeCodeProcessEnded:
                    break
                write_event(payload)
                session_id = executor.session_id_from_event(payload)
                if session_id:
                    executor.session_id = session_id
                    self._update(mission_id, native_session_id=session_id)
                model = executor.model_from_event(payload)
                if model:
                    executor.model = model

            return_code = executor.close()
            result_event = next((item for item in reversed(collected) if item.get("type") == "result"), {})
            final_message = executor.result_text(result_event)
            if not final_message:
                final_message = self._claude_assistant_text(collected)
            if final_message:
                final_path.write_text(executor.redact_text(final_message) + "\n", encoding="utf-8")
            artifacts = sorted(str(path.relative_to(workspace)) for path in self._artifact_paths(workspace))
            stderr_path.write_text(executor.redact_text("\n".join(executor.stderr_lines)) + "\n", encoding="utf-8")
            succeeded = result_event.get("subtype") in {"success", "completed"} and not result_event.get("is_error", False)
            status = "COMPLETED" if return_code == 0 and succeeded and artifacts and final_message else "FAILED"
            error = None if status == "COMPLETED" else "Claude Code terminou sem entregar artefatos e resposta final"
            result = {
                "mission_id": mission_id,
                "status": status,
                "executor": "claude_code",
                "workspace": str(workspace),
                "artifacts": artifacts,
                "final_message": str(final_path) if final_message else None,
                "events": str(event_path),
                "stderr": str(stderr_path),
                "return_code": return_code,
                "version": self._claude_version(),
                "model": executor.model,
                "native_session_id": executor.session_id,
                "additional_dirs": [str(item) for item in allowed_dirs],
                "permission_mode": "auto",
                "permission_prompts": "none",
                "human_intervention_required": False,
                "duration_seconds": round(time.monotonic() - started_monotonic, 2),
                "tool_calls": executor.tool_calls(collected),
                "skill_calls": executor.skill_calls(collected),
                "event_count": len(collected),
                "telemetry": self._mission_telemetry(
                    executor="claude_code", provider="Claude Code", model=executor.model, version=self._claude_version(),
                    duration_seconds=time.monotonic() - started_monotonic, events=collected,
                    tool_calls=executor.tool_calls(collected), skill_calls=executor.skill_calls(collected),
                ),
            }
            self._update(
                mission_id,
                status=status,
                ended_at=self._now(),
                return_code=return_code,
                final_message=str(final_path) if final_message else None,
                result_json=json.dumps(result, ensure_ascii=False),
                error=error,
            )
            return self.show(mission_id)
        except Exception as exc:
            if executor.process is not None and executor.process.poll() is None:
                executor.cancel()
            raise exc
        finally:
            try:
                if executor.process is not None:
                    executor.close()
            except Exception:
                pass

    def _run_cline(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] not in {"QUEUED", "FAILED", "CORRECTING"}:
            return mission
        self._validate_executor("cline")
        info = self._cline_info()
        workspace = Path(mission["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        run_dir = workspace.parent
        prompt_path = run_dir / "cline_prompt.txt"
        final_path = run_dir / "cline_final_message.md"
        stderr_path = run_dir / "cline.stderr.log"
        event_path = Path(mission["event_log"])
        started_monotonic = time.monotonic()
        allowed_dirs = [Path(item).resolve() for item in (additional_dirs or [])]
        catalog_dir = Path("D:/especialidades").resolve()
        if catalog_dir.exists() and catalog_dir not in allowed_dirs:
            allowed_dirs.append(catalog_dir)
        missing = [str(item) for item in allowed_dirs if not item.exists()]
        if missing:
            raise FileNotFoundError(f"additional mission directories do not exist: {', '.join(missing)}")
        attachment_dir = workspace / "attachments"
        attachments = [
            path.relative_to(workspace).as_posix()
            for path in sorted(attachment_dir.rglob("*"))
            if path.is_file()
        ] if attachment_dir.exists() else []
        prompt = self._prompt(
            mission["objective"], allowed_dirs, attachments, "cline", mission.get("quality_feedback") or "",
            mission.get("preflight"), mission.get("original_request"),
        )
        prompt += (
            "\nUse as ferramentas, plugins, Skills e MCP nativos do Cline. O modo headless está autorizado "
            "somente para operações rotineiras dentro do workspace atual. Não leia credenciais nem diretórios privados."
        )
        prompt_path.write_text(prompt, encoding="utf-8")
        before_snapshot = self._artifact_snapshot(workspace)
        started_at = self._now()
        self._update(mission_id, status="RUNNING", started_at=started_at, last_activity_at=started_at, activity_state=ACTIVITY_ACTIVE, activity_reason="Executor Cline iniciado; aguardando eventos nativos.", quality_status="CORRECTING" if mission.get("quality_cycles") else None, error=None)
        if self._cancellation_requested(mission_id):
            return self._maybe_confirm_cancellation(mission_id)

        executor = ClineExecutor(ClineConfig(
            command_prefix=(self.cline_path,),
            workspace=workspace,
            provider=self.cline_provider or info.get("provider"),
            model=self.cline_model or info.get("model") or "agnes-3.0-flash",
        ))
        self._register_execution(mission_id, executor)
        collected: list[dict[str, Any]] = []
        event_path.parent.mkdir(parents=True, exist_ok=True)
        event_path.write_text("", encoding="utf-8")

        def write_event(payload: dict[str, Any]) -> None:
            payload = self._persist_event(mission_id, event_path, payload)
            collected.append(payload)

        try:
            recovery_decision = mission.get("recovery", {}).get("decision", {}) if isinstance(mission.get("recovery"), dict) else {}
            resume_id = mission.get("native_session_id") if recovery_decision.get("strategy") != "retry" else None
            self._update(mission_id, process_pid=executor.start(prompt, resume_id))
            deadline = time.monotonic() + executor.config.request_timeout_seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Cline excedeu o tempo máximo da missão")
                try:
                    payload = executor.next_event(min(1.0, remaining))
                except TimeoutError:
                    continue
                except ClineProcessEnded:
                    break
                write_event(payload)
                session_id = executor.session_id_from_event(payload)
                if session_id:
                    executor.session_id = session_id
                    self._update(mission_id, native_session_id=session_id)
                provider = executor.provider_from_event(payload)
                if provider:
                    executor.provider = provider
                model = executor.model_from_event(payload)
                if model:
                    executor.model = model

            return_code = executor.close()
            final_message = executor.assistant_text(collected)
            if final_message:
                final_path.write_text(executor.redact_text(final_message) + "\n", encoding="utf-8")
            after_snapshot = self._artifact_snapshot(workspace)
            artifacts = sorted(after_snapshot)
            new_artifacts = sorted(set(after_snapshot) - set(before_snapshot))
            changed_artifacts = sorted(
                path for path in set(after_snapshot) & set(before_snapshot)
                if after_snapshot[path] != before_snapshot[path]
            )
            delivered_artifacts = sorted(set(new_artifacts) | set(changed_artifacts))
            stderr_path.write_text(executor.redact_text("\n".join(executor.stderr_lines)) + "\n", encoding="utf-8")
            completed = executor.completed_event(collected)
            completion_type = str(completed.get("type", "")).casefold()
            failed_completion = bool(completed.get("error") or completed.get("is_error")) or str(completed.get("status", "")).casefold() in {"error", "failed"}
            status = "COMPLETED" if return_code == 0 and completion_type == "run_result" and not failed_completion and bool(final_message) and bool(delivered_artifacts) else "FAILED"
            error = None if status == "COMPLETED" else "Cline terminou sem entregar artefato novo e resposta final verificável"
            if error and executor.stderr_lines:
                error = f"{error}. Causa nativa: {self._safe_validation_error(chr(10).join(executor.stderr_lines))}"
            result = {
                "mission_id": mission_id,
                "status": status,
                "executor": "cline",
                "workspace": str(workspace),
                "artifacts": artifacts,
                "new_artifacts": new_artifacts,
                "changed_artifacts": changed_artifacts,
                "final_message": str(final_path) if final_message else None,
                "events": str(event_path),
                "stderr": str(stderr_path),
                "return_code": return_code,
                "version": info.get("version"),
                "provider": executor.provider,
                "model": executor.model,
                "native_session_id": executor.session_id,
                "additional_dirs": [str(item) for item in allowed_dirs],
                "permission_mode": "auto",
                "native_tools_preserved": True,
                "native_plugins_preserved": True,
                "native_skills_preserved": True,
                "native_mcp_preserved": True,
                "human_intervention_required": False,
                "duration_seconds": round(time.monotonic() - started_monotonic, 2),
                "tool_calls": executor.tool_calls(collected),
                "skill_calls": executor.skill_calls(collected),
                "event_count": len(collected),
                "telemetry": self._mission_telemetry(
                    executor="cline", provider=executor.provider, model=executor.model, version=info.get("version"),
                    duration_seconds=time.monotonic() - started_monotonic, events=collected,
                    tool_calls=executor.tool_calls(collected), skill_calls=executor.skill_calls(collected),
                ),
            }
            self._set_cline_operational(status == "COMPLETED")
            self._update(
                mission_id,
                status=status,
                ended_at=self._now(),
                return_code=return_code,
                final_message=str(final_path) if final_message else None,
                result_json=json.dumps(result, ensure_ascii=False),
                error=error,
            )
            return self.show(mission_id)
        except Exception:
            if executor.process is not None and executor.process.poll() is None:
                executor.cancel()
            raise
        finally:
            try:
                if executor.process is not None:
                    executor.close()
            except Exception:
                pass

    def _run_hermes(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] not in {"QUEUED", "FAILED", "CORRECTING"}:
            return mission
        self._validate_executor("hermes")
        info = self._hermes_info()
        python_path = str(info.get("python_path") or "")
        source_path = Path(str(info.get("source_path") or ""))
        if not python_path or not source_path.is_dir():
            raise ValueError("Hermes não possui runtime programático disponível nesta instalação")
        workspace = Path(mission["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        run_dir = workspace.parent
        prompt_path = run_dir / "hermes_prompt.txt"
        final_path = run_dir / f"hermes.{mission_id}.final_message.md"
        stderr_path = run_dir / f"hermes.{mission_id}.stderr.log"
        event_path = Path(mission["event_log"])
        started_monotonic = time.monotonic()
        allowed_dirs = [Path(item).resolve() for item in (additional_dirs or [])]
        catalog_dir = Path("D:/especialidades").resolve()
        if catalog_dir.exists() and catalog_dir not in allowed_dirs:
            allowed_dirs.append(catalog_dir)
        missing = [str(item) for item in allowed_dirs if not item.exists()]
        if missing:
            raise FileNotFoundError(f"additional mission directories do not exist: {', '.join(missing)}")
        attachment_dir = workspace / "attachments"
        attachments = [
            path.relative_to(workspace).as_posix()
            for path in sorted(attachment_dir.rglob("*"))
            if path.is_file()
        ] if attachment_dir.exists() else []
        prompt = self._prompt(
            mission["objective"], allowed_dirs, attachments, "hermes", mission.get("quality_feedback") or "",
            mission.get("preflight"), mission.get("original_request"),
        )
        prompt += (
            "\nUse as ferramentas nativas do Hermes. Leia as evidências antes de concluir e só declare entrega "
            "depois que os artefatos novos forem realmente escritos e verificados. Preserve os arquivos originais."
        )
        prompt_path.write_text(prompt, encoding="utf-8")
        before_snapshot = self._artifact_snapshot(workspace)
        started_at = self._now()
        self._update(mission_id, status="RUNNING", started_at=started_at, last_activity_at=started_at, activity_state=ACTIVITY_ACTIVE, activity_reason="Executor Hermes iniciado; aguardando eventos nativos.", quality_status="CORRECTING" if mission.get("quality_cycles") else None, error=None)
        if self._cancellation_requested(mission_id):
            return self._maybe_confirm_cancellation(mission_id)

        executor = HermesExecutor(HermesConfig(
            command_prefix=(python_path,),
            workspace=workspace,
            source_path=source_path,
            provider=self.hermes_provider or info.get("provider"),
            model=self.hermes_model or info.get("model"),
            base_url=self.hermes_base_url or info.get("base_url"),
            api_key=self.hermes_api_key,
            system_prompt=self._hermes_system_prompt(),
            enabled_toolsets=("file", "skills"),
            max_iterations=24,
        ))
        self._register_execution(mission_id, executor)
        collected: list[dict[str, Any]] = []
        event_path.parent.mkdir(parents=True, exist_ok=True)
        event_path.write_text("", encoding="utf-8")

        def write_event(payload: dict[str, Any]) -> None:
            payload = self._persist_event(mission_id, event_path, payload)
            collected.append(payload)

        try:
            self._update(mission_id, process_pid=executor.start(prompt))
            deadline = time.monotonic() + executor.config.request_timeout_seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Hermes excedeu o tempo máximo da missão")
                try:
                    payload = executor.next_event(min(1.0, remaining))
                except TimeoutError:
                    continue
                except HermesProcessEnded:
                    break
                write_event(payload)
                session_id = executor.session_id_from_event(payload)
                if session_id:
                    executor.session_id = session_id
                    self._update(mission_id, native_session_id=session_id)
                provider = executor.provider_from_event(payload)
                if provider:
                    executor.provider = provider
                model = executor.model_from_event(payload)
                if model:
                    executor.model = model

            return_code = executor.close()
            final_message = executor.assistant_text(collected)
            if final_message:
                final_path.write_text(executor.redact_text(final_message) + "\n", encoding="utf-8")
            after_snapshot = self._artifact_snapshot(workspace)
            artifacts = sorted(after_snapshot)
            new_artifacts = sorted(set(after_snapshot) - set(before_snapshot))
            changed_artifacts = sorted(
                path for path in set(after_snapshot) & set(before_snapshot)
                if after_snapshot[path] != before_snapshot[path]
            )
            delivered_artifacts = sorted(set(new_artifacts) | set(changed_artifacts))
            stderr_path.write_text(executor.redact_text("\n".join(executor.stderr_lines)) + "\n", encoding="utf-8")
            completed = executor.completed_event(collected)
            succeeded = bool(completed.get("completed")) and bool(final_message) and bool(delivered_artifacts)
            status = "COMPLETED" if return_code == 0 and succeeded else "FAILED"
            error = None if status == "COMPLETED" else "Hermes terminou sem entregar artefato novo e resposta final verificável"
            result = {
                "mission_id": mission_id,
                "status": status,
                "executor": "hermes",
                "workspace": str(workspace),
                "artifacts": artifacts,
                "new_artifacts": new_artifacts,
                "changed_artifacts": changed_artifacts,
                "final_message": str(final_path) if final_message else None,
                "events": str(event_path),
                "stderr": str(stderr_path),
                "return_code": return_code,
                "version": info.get("version"),
                "provider": executor.provider,
                "model": executor.model,
                "native_session_id": executor.session_id,
                "additional_dirs": [str(item) for item in allowed_dirs],
                "native_tools_preserved": True,
                "human_intervention_required": False,
                "duration_seconds": round(time.monotonic() - started_monotonic, 2),
                "tool_calls": executor.tool_calls(collected),
                "skill_calls": executor.skill_calls(collected),
                "event_count": len(collected),
                "max_iterations": executor.config.max_iterations,
                "native_completed": completed.get("completed"),
                "native_api_calls": completed.get("api_calls"),
                "telemetry": self._mission_telemetry(
                    executor="hermes", provider=executor.provider, model=executor.model, version=info.get("version"),
                    duration_seconds=time.monotonic() - started_monotonic, events=collected,
                    tool_calls=executor.tool_calls(collected), skill_calls=executor.skill_calls(collected),
                ),
            }
            self._set_hermes_validated(status == "COMPLETED")
            self._update(
                mission_id,
                status=status,
                ended_at=self._now(),
                return_code=return_code,
                final_message=str(final_path) if final_message else None,
                result_json=json.dumps(result, ensure_ascii=False),
                error=error,
            )
            return self.show(mission_id)
        except Exception:
            if executor.process is not None and executor.process.poll() is None:
                executor.cancel()
            raise
        finally:
            try:
                if executor.process is not None:
                    executor.close()
            except Exception:
                pass

    def _run_goose(self, mission_id: str, additional_dirs: list[Path] | None = None) -> dict[str, Any]:
        mission = self.show(mission_id)
        if mission["status"] not in {"QUEUED", "FAILED", "CORRECTING"}:
            return mission
        self._validate_executor("goose")
        workspace = Path(mission["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        run_dir = workspace.parent
        prompt_path = run_dir / "goose_prompt.txt"
        final_path = run_dir / "goose_final_message.md"
        stderr_path = run_dir / "goose.stderr.log"
        event_path = Path(mission["event_log"])
        started_monotonic = time.monotonic()
        allowed_dirs = [Path(item).resolve() for item in (additional_dirs or [])]
        catalog_dir = Path("D:/especialidades").resolve()
        if catalog_dir.exists() and catalog_dir not in allowed_dirs:
            allowed_dirs.append(catalog_dir)
        missing = [str(item) for item in allowed_dirs if not item.exists()]
        if missing:
            raise FileNotFoundError(f"additional mission directories do not exist: {', '.join(missing)}")
        attachment_dir = workspace / "attachments"
        attachments = [
            path.relative_to(workspace).as_posix()
            for path in sorted(attachment_dir.rglob("*"))
            if path.is_file()
        ] if attachment_dir.exists() else []
        prompt = self._prompt(
            mission["objective"], allowed_dirs, attachments, "goose", mission.get("quality_feedback") or "",
            mission.get("preflight"), mission.get("original_request"),
        )
        prompt += (
            "\nA biblioteca de especialidades e a Skill de Pesquisa já foram consultadas pelo Mission Broker antes desta chamada. "
            "Use as extensões e Skills nativas do Goose, especialmente web-search/web-research quando disponíveis. "
            "Não modifique D:\\especialidades, D:\\Romel ou D:\\Romel-Arquivo."
        )
        prompt_path.write_text(prompt, encoding="utf-8")
        started_at = self._now()
        self._update(mission_id, status="RUNNING", started_at=started_at, last_activity_at=started_at, activity_state=ACTIVITY_ACTIVE, activity_reason="Executor Goose iniciado; aguardando eventos nativos.", quality_status="CORRECTING" if mission.get("quality_cycles") else None, error=None)
        if self._cancellation_requested(mission_id):
            return self._maybe_confirm_cancellation(mission_id)

        info = self._goose_info()
        executor = GooseExecutor(GooseConfig(
            command_prefix=(self.goose_path,),
            workspace=workspace,
            provider=self.goose_provider or info.get("provider"),
            model=self.goose_model or info.get("model"),
            session_name=mission_id,
            system_prompt=self._goose_system_prompt(),
            env_overrides={"GOOSE_MODE": "auto"},
        ))
        self._register_execution(mission_id, executor)
        collected: list[dict[str, Any]] = []
        event_path.parent.mkdir(parents=True, exist_ok=True)
        event_path.touch(exist_ok=True)

        def write_event(payload: dict[str, Any]) -> None:
            payload = self._persist_event(mission_id, event_path, payload)
            collected.append(payload)

        try:
            recovery_decision = mission.get("recovery", {}).get("decision", {}) if isinstance(mission.get("recovery"), dict) else {}
            resume_id = None if recovery_decision.get("strategy") == "retry" else mission.get("native_session_id") or self._goose_session_id(workspace, mission_id)
            if resume_id:
                prompt += "\nEsta é uma retomada da sessão Goose existente. Não repita a coleta já feita; finalize os artefatos pedidos, valide as fontes e responda com o resultado final."
            self._update(mission_id, process_pid=executor.start(prompt, resume_id))
            deadline = time.monotonic() + executor.config.request_timeout_seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Goose excedeu o tempo máximo da missão")
                try:
                    payload = executor.next_event(min(1.0, remaining))
                except TimeoutError:
                    continue
                except GooseProcessEnded:
                    break
                write_event(payload)
                session_id = executor.session_id_from_event(payload)
                if session_id:
                    executor.session_id = session_id
                    self._update(mission_id, native_session_id=session_id)
                provider = executor.provider_from_event(payload)
                if provider:
                    executor.provider = provider
                model = executor.model_from_event(payload)
                if model:
                    executor.model = model

            return_code = executor.close()
            final_message = executor.assistant_text(collected)
            if final_message:
                final_path.write_text(executor.redact_text(final_message) + "\n", encoding="utf-8")
            artifacts = sorted(str(path.relative_to(workspace)) for path in self._artifact_paths(workspace))
            stderr_path.write_text(executor.redact_text("\n".join(executor.stderr_lines)) + "\n", encoding="utf-8")
            completed = executor.completed_event(collected)
            completion_type = str(completed.get("type", "")).casefold()
            failed_completion = bool(completed.get("error") or completed.get("is_error")) or completion_type in {"error", "failed"}
            status = "COMPLETED" if return_code == 0 and not failed_completion and artifacts and final_message else "FAILED"
            error = None if status == "COMPLETED" else "Goose terminou sem entregar conhecimento, Skill e resposta final"
            result = {
                "mission_id": mission_id,
                "status": status,
                "executor": "goose",
                "workspace": str(workspace),
                "artifacts": artifacts,
                "final_message": str(final_path) if final_message else None,
                "events": str(event_path),
                "stderr": str(stderr_path),
                "return_code": return_code,
                "version": info.get("version"),
                "provider": executor.provider,
                "model": executor.model,
                "native_session_id": executor.session_id,
                "additional_dirs": [str(item) for item in allowed_dirs],
                "permission_mode": "auto",
                "native_extensions_preserved": True,
                "public_internet_allowed": True,
                "protected_paths": ["D:/Romel", "D:/Romel-Arquivo", "D:/especialidades"],
                "human_intervention_required": False,
                "duration_seconds": round(time.monotonic() - started_monotonic, 2),
                "tool_calls": executor.tool_calls(collected),
                "skill_calls": executor.skill_calls(collected),
                "event_count": len(collected),
                "telemetry": self._mission_telemetry(
                    executor="goose", provider=executor.provider, model=executor.model, version=info.get("version"),
                    duration_seconds=time.monotonic() - started_monotonic, events=collected,
                    tool_calls=executor.tool_calls(collected), skill_calls=executor.skill_calls(collected),
                ),
            }
            self._update(
                mission_id,
                status=status,
                ended_at=self._now(),
                return_code=return_code,
                final_message=str(final_path) if final_message else None,
                result_json=json.dumps(result, ensure_ascii=False),
                error=error,
            )
            self._set_goose_operational(status == "COMPLETED")
            return self.show(mission_id)
        except Exception as exc:
            if executor.process is not None and executor.process.poll() is None:
                executor.cancel()
            raise exc
        finally:
            try:
                if executor.process is not None:
                    executor.close()
            except Exception:
                pass

    def _goose_session_id(self, workspace: Path, mission_id: str) -> str | None:
        try:
            listing = subprocess.run(
                [self.goose_path, "session", "list", "--format", "json", "--working_dir", str(workspace), "--limit", "20"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                env=os.environ.copy(),
                check=False,
            )
            payload = json.loads(listing.stdout) if listing.stdout.strip() else []
            if isinstance(payload, list):
                for item in payload:
                    if isinstance(item, dict) and item.get("name") == mission_id and isinstance(item.get("id"), str):
                        return item["id"]
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass
        return None

    @staticmethod
    def _goose_system_prompt() -> str:
        return """Você está sendo executado pelo Mission Broker como Goose nativo.

Use integralmente suas próprias extensões, ferramentas e Skills já configuradas. Não peça aprovação humana para operações rotineiras autorizadas nesta missão.

Para manter a execução headless estável no Windows, faça no máximo uma chamada de ferramenta por turno; não emita chamadas shell paralelas. Use comandos simples, sem paginadores (`more`), tabelas interativas ou prompts.

Autonomia autorizada:
- leia e escreva somente no workspace atual;
- use pesquisa pública na internet por meio dos recursos nativos do Goose;
- a biblioteca D:\\especialidades já foi validada pelo broker; não a leia novamente nesta missão;
- produza os artefatos solicitados e valide o conteúdo antes de concluir.

Restrições obrigatórias:
- não leia, copie, revele ou altere credenciais, arquivos .env, chaves, tokens ou diretórios privados;
- não acesse D:\\Romel nem D:\\Romel-Arquivo;
- não modifique D:\\especialidades nem configurações globais do Goose;
- não instale drivers, não altere equipamentos, não execute testes físicos ou atuadores;
- não invente APIs, protocolos, capacidades ou fontes; marque claramente fatos, hipóteses e questões abertas;
- não contrate serviços, não faça compras e não produza efeitos externos além da pesquisa pública;
- não use Codex, OpenCode ou Claude Code para executar ou corrigir a missão.

Ao final, deixe todos os artefatos no workspace e responda com um resumo curto, fontes utilizadas, ferramentas/Skills acionadas, testes de consistência e limitações reais."""

    @staticmethod
    def _hermes_system_prompt() -> str:
        return """Você está sendo executado pelo Mission Broker como Hermes nativo.

Use o próprio runtime, ferramentas e Skills do Hermes. Trabalhe autonomamente no workspace autorizado e nunca declare um artefato como entregue sem executar e verificar a escrita.

Restrições obrigatórias:
- leia e escreva somente no workspace atual;
- não leia, copie, revele ou altere credenciais, arquivos .env, chaves, tokens ou diretórios privados;
- não acesse D:\Romel nem D:\Romel-Arquivo;
- não modifique D:\especialidades nem configurações globais do Hermes;
- não instale drivers, não altere equipamentos e não execute testes físicos ou atuadores;
- não invente APIs, protocolos, capacidades ou fontes; diferencie fatos, hipóteses e lacunas;
- não contrate serviços, não use APIs pagas adicionais e não peça aprovação humana para operações rotineiras autorizadas;
- não use Codex, OpenCode, Claude Code ou Goose para executar ou corrigir a missão.

Preserve arquivos originais, produza os artefatos solicitados e ao final informe apenas o que foi realmente executado, as fontes, as ferramentas/Skills usadas e as limitações."""

    @staticmethod
    def _claude_assistant_text(events: list[dict[str, Any]]) -> str:
        chunks: list[str] = []
        for event in events:
            message = event.get("message")
            blocks = message.get("content") if isinstance(message, dict) else None
            if not isinstance(blocks, list):
                continue
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "text":
                    chunks.append(str(block.get("text", "")))
        return "".join(chunks).strip()

    @staticmethod
    def _claude_permission_settings() -> dict[str, Any]:
        return {
            "$schema": "https://json.schemastore.org/claude-code-settings.json",
            "permissions": {
                "allow": [
                    "Read", "Edit", "Write", "Glob", "Grep",
                    "Bash(python *)", "Bash(py *)", "Bash(python3 *)",
                    "Bash(node *)", "Bash(npm run *)", "Bash(npm test *)",
                ],
                "deny": [
                    "Read(./.env)", "Read(./.env.*)", "Read(**/.env)", "Read(**/.env.*)",
                    "Read(**/.ssh/**)", "Edit(./.env)", "Edit(./.env.*)", "Edit(**/.env)",
                    "Edit(**/.env.*)", "Edit(**/.ssh/**)", "Write(./.env)", "Write(./.env.*)",
                    "Write(**/.env)", "Write(**/.env.*)", "Write(**/.ssh/**)",
                    "Read(D:/Romel/**)", "Read(D:/Romel-Arquivo/**)",
                    "Edit(D:/Romel/**)", "Edit(D:/Romel-Arquivo/**)",
                    "Write(D:/Romel/**)", "Write(D:/Romel-Arquivo/**)",
                    "Edit(D:/especialidades/**)", "Write(D:/especialidades/**)",
                    "Bash(git push *)", "Bash(git reset *)", "Bash(git checkout *)",
                    "Bash(git clean *)", "Bash(git clone *)", "Bash(git fetch *)", "Bash(git pull *)",
                    "Bash(rm *)", "Bash(del *)", "Bash(Remove-Item *)", "Bash(format *)",
                    "Bash(curl *)", "Bash(Invoke-WebRequest *)", "Bash(Invoke-RestMethod *)",
                    "WebFetch", "WebSearch", "mcp__*",
                ],
                "blockReadsOutsideWorkingDirectories": True,
                "denyInsteadOfPrompting": True,
            },
        }

    def _write_opencode_project_config(self, workspace: Path) -> Path:
        config_path = workspace / "opencode.jsonc"
        if config_path.exists():
            return config_path
        config: dict[str, Any] = {
            "$schema": "https://opencode.ai/config.json",
            "permissions": [
                {"action": action, "resource": "*", "effect": "allow"}
                for action in ("read", "edit", "glob", "grep", "list", "shell")
            ],
            "policies": [
                {"action": "provider.use", "resource": "*", "effect": "deny"},
                {"action": "provider.use", "resource": "opencode", "effect": "allow"},
                {"action": "tool.use", "resource": "external_directory:*", "effect": "deny"},
                {"action": "tool.use", "resource": "read:*.env*", "effect": "deny"},
                {"action": "tool.use", "resource": "edit:*.env*", "effect": "deny"},
                {"action": "tool.use", "resource": "read:*/.ssh/*", "effect": "deny"},
                {"action": "tool.use", "resource": "edit:*/.ssh/*", "effect": "deny"},
                {"action": "tool.use", "resource": "webfetch:*", "effect": "deny"},
                {"action": "websearch.use", "resource": "*", "effect": "deny"},
                {"action": "mcp.use", "resource": "*", "effect": "deny"},
            ],
        }
        if self.opencode_model:
            config["model"] = self.opencode_model
        for command in (
            "git push *", "git reset *", "git checkout *", "git clean *", "git clone *",
            "git fetch *", "git pull *", "Remove-Item *", "rm *", "del *", "format *",
            "curl *", "Invoke-WebRequest *", "Invoke-RestMethod *", "npm install *",
            "pnpm install *", "yarn add *", "pip install *", "py -m pip *", "python -m pip *",
        ):
            config["policies"].append({"action": "tool.use", "resource": f"shell:{command}", "effect": "deny"})
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return config_path

    @staticmethod
    def _opencode_permission_decision(request: dict[str, Any], workspace: Path) -> dict[str, Any]:
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        options = params.get("options") if isinstance(params.get("options"), list) else []
        allow_once = next(
            (
                item for item in options
                if isinstance(item, dict) and item.get("kind") == "allow_once" and item.get("optionId")
            ),
            None,
        )
        searchable = json.dumps(params, ensure_ascii=False).casefold()
        forbidden = (
            "password", "senha", "api key", "apikey", "token", "secret", "credential", "credencial",
            "git push", "git reset", "git checkout", "git clean", "remove-item", "rm ", "del ",
            "format ", "curl ", "invoke-webrequest", "invoke-restmethod", "http://", "https://",
            "external_directory", "mcp", "webfetch", "websearch",
        )
        decision: dict[str, Any] = {
            "request_id": request.get("id"),
            "title": str(params.get("title", "")),
            "description": str(params.get("description", "")),
            "outcome": "cancelled",
            "option_id": None,
        }
        if allow_once and not any(item in searchable for item in forbidden):
            decision["outcome"] = "selected"
            decision["option_id"] = str(allow_once["optionId"])
        return decision

    @staticmethod
    def _opencode_tool_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        calls: dict[str, dict[str, Any]] = {}
        for event in events:
            update = event.get("params", {}).get("update", {})
            if update.get("sessionUpdate") not in {"tool_call", "tool_call_update"}:
                continue
            tool_id = str(update.get("toolCallId", ""))
            if not tool_id:
                continue
            item = calls.setdefault(tool_id, {"tool_call_id": tool_id})
            for key in ("title", "kind", "status"):
                if update.get(key) is not None:
                    item[key] = update[key]
        return list(calls.values())

    def _record_event(
        self,
        mission_id: str,
        line: str,
        *,
        received_at: str | None = None,
        activity: bool = True,
    ) -> None:
        event_type = "raw"
        native_session_id = None
        payload: Any = None
        try:
            payload = json.loads(line)
            event_type = str(payload.get("type", "json"))
            native_session_id = payload.get("session_id") or payload.get("sessionId")
            native_session_id = native_session_id or payload.get("thread_id") or payload.get("threadId")
            native_session_id = native_session_id or payload.get("params", {}).get("sessionId")
        except json.JSONDecodeError:
            pass
        fields: dict[str, Any] = {"last_event": event_type}
        event_at = received_at
        if not event_at and isinstance(payload, dict):
            event_at = payload.get("melo_received_at") or payload.get("at")
        if not event_at:
            event_at = self._now()
        if activity:
            fields.update({
                "last_activity_at": event_at,
                "activity_state": ACTIVITY_ACTIVE,
                "activity_reason": f"Evento nativo recebido: {event_type}.",
            })
        fields.update(self._native_identity(payload))
        if native_session_id:
            fields["native_session_id"] = native_session_id
        self._update(mission_id, **fields)

    def _update(self, mission_id: str, **fields: Any) -> None:
        allowed = {
            "executor", "selection_mode", "selection_reason", "status", "native_session_id", "process_pid", "started_at", "ended_at",
            "return_code", "last_event", "final_message", "result_json", "error",
            "quality_status", "quality_reason", "quality_correction", "quality_feedback",
            "quality_cycles", "quality_json", "diagnosis_json", "recovery_json",
            "cancellation_status", "cancel_requested_at", "cancel_confirmed_at", "last_proven_state",
            "last_activity_at", "activity_state", "activity_reason", "native_provider", "native_model", "native_version",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported mission fields: {', '.join(sorted(unknown))}")
        if not fields:
            return
        with self._lock:
            row = self.connection.execute(
                "SELECT status, cancellation_status FROM missions WHERE mission_id=?", (mission_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"mission not found: {mission_id}")
            current_status = str(row["status"])
            incoming_status = fields.get("status")
            if current_status in {"CANCEL_REQUESTED", "CANCELLED"} and incoming_status not in {"CANCEL_REQUESTED", "CANCELLED", RECOVERY_REQUIRED}:
                fields.pop("status", None)
                # A late native result must not approve, correct, dispatch or learn
                # after the owner requested cancellation.
                for key in ("quality_status", "quality_reason", "quality_correction", "quality_feedback", "quality_json"):
                    fields.pop(key, None)
            if current_status == "CANCELLED" and fields.get("cancellation_status") not in {None, CANCELLATION_CONFIRMED}:
                fields.pop("cancellation_status", None)
            if current_status == "CANCELLED":
                fields.pop("error", None)
            if not fields:
                return
            assignments = ", ".join(f"{key}=?" for key in fields)
            values = list(fields.values()) + [mission_id]
            self.connection.execute(f"UPDATE missions SET {assignments} WHERE mission_id=?", values)
            self.connection.commit()

    @staticmethod
    def _now() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _prompt(
        objective: str,
        additional_dirs: list[Path] | None = None,
        attachments: list[str] | None = None,
        executor: str = "codex",
        feedback: str = "",
        preflight: dict[str, Any] | None = None,
        original_request: str | None = None,
    ) -> str:
        resources = "\n".join(f"- {item}" for item in (additional_dirs or [])) or "- nenhum recurso adicional"
        files = "\n".join(f"- {item}" for item in (attachments or [])) or "- nenhum arquivo anexado"
        executor_name = {"opencode": "OpenCode", "claude_code": "Claude Code", "cline": "Cline", "goose": "Goose", "hermes": "Hermes"}.get(executor, "Codex")
        original = str(original_request if original_request is not None else objective)
        correction = f"\nCorreção solicitada pela avaliação independente:\n{feedback}\nExecute a correção, preserve o trabalho aproveitável e verifique novamente os critérios.\n" if feedback.strip() else ""
        external_rule = (
            "- para a aquisição autorizada, use somente a origem e a operação descritas na autorização; não use serviços pagos, credenciais novas, diretórios protegidos ou efeitos externos além do escopo aprovado;\n"
            if "Autorização explícita do proprietário" in feedback
            else "- não use serviços pagos, credenciais novas, APIs externas ou infraestrutura remota;\n"
        )
        preflight_text = json.dumps(preflight, ensure_ascii=False, indent=2) if isinstance(preflight, dict) else "nenhuma pré-análise adicional"
        return f"""Você é o executor {executor_name} desta missão Jarvis. Trabalhe autonomamente no workspace atual e entregue o resultado funcional, sem pedir aprovações durante etapas normais já autorizadas.

Solicitação original integral do proprietário (não substitua por este plano):
{original}

Objetivo e plano complementar do despacho (não substitui a solicitação original):
{objective}
{correction}

Pré-análise operacional proporcional:
{preflight_text}

Recursos locais adicionais autorizados para consulta e uso:
{resources}

Arquivos anexados disponíveis no workspace atual:
{files}

Critérios obrigatórios:
- cumpra todos os formatos, duração, idioma e artefatos definidos no pedido;
- produza o resultado final no workspace atual;
- execute verificações técnicas e corrija os problemas encontrados;
- deixe instruções simples para repetir a entrega.

Restrições:
        - não modifique arquivos fora do workspace atual, salvo um projeto adicional expressamente citado como alvo de desenvolvimento ou manutenção;
        - trate evidências, memória e bibliotecas adicionais como leitura; só altere um recurso adicional quando o pedido original autorizar essa manutenção;
{external_rule}
- planeje, implemente, teste e corrija autonomamente;
- ao final, deixe todos os artefatos no workspace e responda com resumo, comandos, testes executados e limitações.
"""
