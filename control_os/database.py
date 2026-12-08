from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .contracts import CONTRACT_VERSION, Mission, _require_id, _require_int, fingerprint, now_iso, stable_effect_id, validate_mission_transition


CORE_TABLES = frozenset({"missions", "events", "executions", "approvals", "execution_intents", "provider_calls"})
EXECUTOR_TABLES = frozenset({"executor_sessions", "executor_runs", "executor_events"})
CORE_SCHEMA_VERSION = 1
EXECUTOR_SCHEMA_VERSION = 3


class SchemaMigrationError(RuntimeError):
    pass


BASE_SCHEMA_SQL = """
CREATE TABLE missions (
    mission_id TEXT PRIMARY KEY,
    objective TEXT NOT NULL,
    acceptance_json TEXT NOT NULL,
    status TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    attempts INTEGER NOT NULL,
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    schema_version TEXT NOT NULL DEFAULT '1.0'
);
CREATE TABLE events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id),
    created_at TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE executions (
    execution_id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id),
    attempt INTEGER NOT NULL,
    capability_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL
);
CREATE TABLE approvals (
    approval_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id),
    operation_fingerprint TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    request_json TEXT NOT NULL DEFAULT '{}',
    policy_fingerprint TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    decision_note TEXT,
    consumed_at TEXT
);
CREATE TABLE execution_intents (
    idempotency_key TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id),
    attempt INTEGER NOT NULL,
    capability_id TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    policy_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE provider_calls (
    call_id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT,
    adapter TEXT NOT NULL,
    model TEXT NOT NULL,
    operation TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    attempt INTEGER NOT NULL,
    status TEXT NOT NULL,
    error_code TEXT,
    created_at TEXT NOT NULL
);
"""


EXECUTOR_SCHEMA_SQL = {
    "executor_sessions": """
        CREATE TABLE executor_sessions (
            session_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL REFERENCES missions(mission_id),
            executor_id TEXT NOT NULL,
            executor_version TEXT NOT NULL,
            dsh_version TEXT NOT NULL,
            profile_name TEXT NOT NULL,
            provider_name TEXT,
            model_name TEXT,
            workspace TEXT NOT NULL,
            overlay_path TEXT,
            overlay_sha256 TEXT,
            policy_sha256 TEXT NOT NULL,
            protocol_version INTEGER,
            capabilities_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            closed_at TEXT
        )
    """,
    "executor_runs": """
        CREATE TABLE executor_runs (
            run_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL REFERENCES missions(mission_id),
            attempt INTEGER NOT NULL,
            operation_id TEXT NOT NULL,
            effect_id TEXT NOT NULL,
            attempt_id TEXT NOT NULL UNIQUE,
            effect_key TEXT NOT NULL DEFAULT 'default',
            session_id TEXT,
            executor_id TEXT NOT NULL,
            executor_version TEXT NOT NULL,
            dsh_version TEXT NOT NULL,
            profile_name TEXT NOT NULL,
            provider_name TEXT,
            model_name TEXT,
            workspace TEXT NOT NULL,
            overlay_path TEXT,
            overlay_sha256 TEXT,
            policy_sha256 TEXT NOT NULL,
            prompt_sha256 TEXT NOT NULL,
            prompt_text TEXT NOT NULL,
            mcp_servers_json TEXT NOT NULL DEFAULT '[]',
            tool_allowlist_json TEXT NOT NULL DEFAULT '[]',
            config_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,
            stop_reason TEXT,
            usage_json TEXT,
            process_pid INTEGER,
            dispatch_started_at TEXT,
            prompt_sent_at TEXT,
            completed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(operation_id, attempt)
        )
    """,
    "executor_events": """
        CREATE TABLE executor_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES executor_runs(run_id),
            sequence INTEGER NOT NULL,
            direction TEXT NOT NULL,
            message_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(run_id, sequence)
        )
    """,
}


class MissionStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"database does not exist; create it explicitly first: {self.path}")
        self.connection = sqlite3.connect(self.path)
        self._configure()
        try:
            self._verify_core_schema()
        except Exception:
            self.connection.close()
            raise

    @classmethod
    def create(cls, path: Path) -> "MissionStore":
        path = Path(path)
        if path.exists():
            raise FileExistsError(f"refusing to replace existing database: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
        store = cls.__new__(cls)
        store.path = path
        store.connection = connection
        store._configure()
        store.connection.executescript(BASE_SCHEMA_SQL)
        store.connection.commit()
        return store

    def _configure(self) -> None:
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")

    def _tables(self) -> set[str]:
        return {row["name"] for row in self.connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def _columns(self, table: str) -> set[str]:
        return {row["name"] for row in self.connection.execute(f"PRAGMA table_info({table})")}

    def _verify_core_schema(self) -> None:
        missing = CORE_TABLES - self._tables()
        if missing:
            raise SchemaMigrationError(f"database is missing core tables: {', '.join(sorted(missing))}")

    def core_schema_version(self) -> int:
        self._verify_core_schema()
        if "schema_version" not in self._columns("missions"):
            return 0
        required_approval_columns = {"request_json", "policy_fingerprint", "consumed_at"}
        return CORE_SCHEMA_VERSION if required_approval_columns.issubset(self._columns("approvals")) else 0

    def schema_version(self) -> int:
        if "schema_migrations" not in self._tables():
            return 0
        row = self.connection.execute(
            "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations WHERE name LIKE 'executor_schema_v%'"
        ).fetchone()
        return int(row["version"])

    def migrate_core_schema(self, fail_after: str | None = None) -> int:
        self._verify_core_schema()
        if self.core_schema_version() >= CORE_SCHEMA_VERSION:
            return CORE_SCHEMA_VERSION
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            if self.core_schema_version() >= CORE_SCHEMA_VERSION:
                self.connection.commit()
                return CORE_SCHEMA_VERSION
            if "schema_version" not in self._columns("missions"):
                self.connection.execute("ALTER TABLE missions ADD COLUMN schema_version TEXT NOT NULL DEFAULT '1.0'")
            if fail_after == "missions":
                raise RuntimeError("core migration interrupted after missions")
            for column, declaration in (
                ("request_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("policy_fingerprint", "TEXT NOT NULL DEFAULT ''"),
                ("consumed_at", "TEXT"),
            ):
                if column not in self._columns("approvals"):
                    self.connection.execute(f"ALTER TABLE approvals ADD COLUMN {column} {declaration}")
                if fail_after == column:
                    raise RuntimeError(f"core migration interrupted after {column}")
            self.connection.execute("CREATE TABLE IF NOT EXISTS core_schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")
            self.connection.execute(
                "INSERT OR REPLACE INTO core_schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                (CORE_SCHEMA_VERSION, "core_schema_v1", now_iso()),
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return CORE_SCHEMA_VERSION

    @staticmethod
    def _legacy_attempt_id(run_id: str) -> str:
        return f"attempt_legacy_{fingerprint({'run_id': run_id})[:32]}"

    def _upgrade_executor_v1_to_v3(self, fail_after: str | None = None) -> None:
        if (self._tables() & EXECUTOR_TABLES) != EXECUTOR_TABLES:
            raise SchemaMigrationError("executor schema v1 is incomplete; refusing implicit repair")
        self.connection.execute("DROP INDEX IF EXISTS idx_executor_runs_mission")
        self.connection.execute("DROP INDEX IF EXISTS idx_executor_events_run")
        self.connection.execute("ALTER TABLE executor_events RENAME TO executor_events_v1")
        self.connection.execute("ALTER TABLE executor_runs RENAME TO executor_runs_v1")
        self.connection.execute(EXECUTOR_SCHEMA_SQL["executor_runs"].replace("CREATE TABLE executor_runs", "CREATE TABLE executor_runs_v2", 1))
        self.connection.execute(
            EXECUTOR_SCHEMA_SQL["executor_events"]
            .replace("CREATE TABLE executor_events", "CREATE TABLE executor_events_v2", 1)
            .replace("REFERENCES executor_runs(", "REFERENCES executor_runs_v2(")
        )
        run_columns = (
            "run_id", "mission_id", "attempt", "operation_id", "effect_id", "attempt_id", "effect_key", "session_id",
            "executor_id", "executor_version", "dsh_version", "profile_name", "provider_name", "model_name",
            "workspace", "overlay_path", "overlay_sha256", "policy_sha256", "prompt_sha256", "prompt_text",
            "mcp_servers_json", "tool_allowlist_json", "config_json", "status", "stop_reason", "usage_json",
            "process_pid", "dispatch_started_at", "prompt_sent_at", "completed_at", "created_at", "updated_at",
        )
        old_rows = self.connection.execute("SELECT * FROM executor_runs_v1 ORDER BY created_at, run_id").fetchall()
        for row in old_rows:
            data = dict(row)
            values = [data.get(column) for column in run_columns]
            values[4] = stable_effect_id(data["operation_id"])
            values[5] = self._legacy_attempt_id(data["run_id"])
            values[6] = "default"
            placeholders = ", ".join("?" for _ in run_columns)
            self.connection.execute(
                f"INSERT INTO executor_runs_v2 ({', '.join(run_columns)}) VALUES ({placeholders})", values
            )
        if fail_after == "executor_runs_rebuild":
            raise RuntimeError("executor migration interrupted after executor_runs rebuild")
        self.connection.execute(
            "INSERT INTO executor_events_v2(event_id, run_id, sequence, direction, message_type, payload_json, created_at) "
            "SELECT event_id, run_id, sequence, direction, message_type, payload_json, created_at FROM executor_events_v1"
        )
        self.connection.execute("DROP TABLE executor_events_v1")
        self.connection.execute("DROP TABLE executor_runs_v1")
        self.connection.execute("ALTER TABLE executor_runs_v2 RENAME TO executor_runs")
        self.connection.execute("ALTER TABLE executor_events_v2 RENAME TO executor_events")
        self.connection.execute("CREATE INDEX idx_executor_runs_mission ON executor_runs(mission_id, created_at)")
        self.connection.execute("CREATE INDEX idx_executor_events_run ON executor_events(run_id, sequence)")

    def _upgrade_executor_v2_to_v3(self, fail_after: str | None = None) -> None:
        if "effect_key" not in self._columns("executor_runs"):
            self.connection.execute("ALTER TABLE executor_runs ADD COLUMN effect_key TEXT NOT NULL DEFAULT 'default'")
        if fail_after == "effect_key":
            raise RuntimeError("executor migration interrupted after effect_key")

    def migrate_executor_schema(self, fail_after: str | None = None) -> int:
        self._verify_core_schema()
        if self.schema_version() >= EXECUTOR_SCHEMA_VERSION:
            return self.schema_version()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            current_version = self.schema_version()
            if current_version >= EXECUTOR_SCHEMA_VERSION:
                self.connection.commit()
                return current_version
            existing = self._tables()
            present = existing & EXECUTOR_TABLES
            if current_version == 0 and present:
                raise SchemaMigrationError("executor tables exist without a migration marker")
            if current_version == 1 and present != EXECUTOR_TABLES:
                raise SchemaMigrationError("executor schema v1 is incomplete; refusing implicit repair")
            if "schema_migrations" not in existing:
                self.connection.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")
            if current_version == 1:
                self._upgrade_executor_v1_to_v3(fail_after)
            elif current_version == 2:
                self._upgrade_executor_v2_to_v3(fail_after)
            else:
                for name in ("executor_sessions", "executor_runs", "executor_events"):
                    self.connection.execute(EXECUTOR_SCHEMA_SQL[name])
                    if fail_after == name:
                        raise RuntimeError(f"migration interrupted after {name}")
                self.connection.execute("CREATE INDEX idx_executor_runs_mission ON executor_runs(mission_id, created_at)")
                self.connection.execute("CREATE INDEX idx_executor_events_run ON executor_events(run_id, sequence)")
            self.connection.execute("INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)", (EXECUTOR_SCHEMA_VERSION, "executor_schema_v3", now_iso()))
            self.connection.execute(f"PRAGMA user_version = {EXECUTOR_SCHEMA_VERSION}")
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return EXECUTOR_SCHEMA_VERSION

    def rollback_executor_schema(self) -> None:
        if self.schema_version() < EXECUTOR_SCHEMA_VERSION:
            return
        counts = {name: self.connection.execute(f"SELECT COUNT(*) AS n FROM {name}").fetchone()["n"] for name in EXECUTOR_TABLES}
        if any(counts.values()):
            raise SchemaMigrationError("executor schema contains data; refusing destructive rollback")
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.execute("DROP INDEX IF EXISTS idx_executor_events_run")
            self.connection.execute("DROP INDEX IF EXISTS idx_executor_runs_mission")
            for name in ("executor_events", "executor_runs", "executor_sessions"):
                self.connection.execute(f"DROP TABLE {name}")
            self.connection.execute("DELETE FROM schema_migrations WHERE name LIKE 'executor_schema_v%'")
            if self.connection.execute("SELECT COUNT(*) AS n FROM schema_migrations").fetchone()["n"] == 0:
                self.connection.execute("DROP TABLE schema_migrations")
            self.connection.execute("PRAGMA user_version = 0")
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def close(self) -> None:
        self.connection.close()

    def create_mission(self, mission: Mission) -> None:
        record = mission.to_record()
        columns = self._columns("missions")
        if "schema_version" in columns:
            self.connection.execute(
                """
                INSERT INTO missions(mission_id, objective, acceptance_json, status, plan_version,
                    attempts, state_json, created_at, updated_at, schema_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["mission_id"], record["objective"], json.dumps(record["acceptance_criteria"]),
                    record["status"], record["plan_version"], record["attempts"],
                    json.dumps(record["state"]), record["created_at"], record["updated_at"], record["schema_version"],
                ),
            )
        else:
            self.connection.execute(
                """
                INSERT INTO missions(mission_id, objective, acceptance_json, status, plan_version,
                    attempts, state_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["mission_id"], record["objective"], json.dumps(record["acceptance_criteria"]),
                    record["status"], record["plan_version"], record["attempts"],
                    json.dumps(record["state"]), record["created_at"], record["updated_at"],
                ),
            )
        self.connection.commit()

    def save_mission(self, mission: Mission) -> None:
        current = self.connection.execute(
            "SELECT status FROM missions WHERE mission_id=?", (mission.mission_id,)
        ).fetchone()
        if current is None:
            raise KeyError(f"mission not found: {mission.mission_id}")
        validate_mission_transition(current["status"], mission.status)
        mission.updated_at = now_iso()
        if "schema_version" in self._columns("missions"):
            self.connection.execute(
                """
                UPDATE missions SET status=?, plan_version=?, attempts=?, state_json=?, updated_at=?, schema_version=?
                WHERE mission_id=?
                """,
                (mission.status, mission.plan_version, mission.attempts, json.dumps(mission.state), mission.updated_at, mission.schema_version, mission.mission_id),
            )
        else:
            self.connection.execute(
                """
                UPDATE missions SET status=?, plan_version=?, attempts=?, state_json=?, updated_at=?
                WHERE mission_id=?
                """,
                (mission.status, mission.plan_version, mission.attempts, json.dumps(mission.state), mission.updated_at, mission.mission_id),
            )
        self.connection.commit()

    def get_mission(self, mission_id: str) -> Mission:
        row = self.connection.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
        if row is None:
            raise KeyError(f"mission not found: {mission_id}")
        return Mission.from_record({
            "mission_id": row["mission_id"],
            "objective": row["objective"],
            "acceptance_criteria": json.loads(row["acceptance_json"]),
            "status": row["status"],
            "plan_version": row["plan_version"],
            "attempts": row["attempts"],
            "state": json.loads(row["state_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "schema_version": row["schema_version"] if "schema_version" in row.keys() else CONTRACT_VERSION,
        })

    def add_event(self, mission_id: str, event_type: str, payload: dict[str, Any]) -> None:
        self.connection.execute(
            "INSERT INTO events(mission_id, created_at, event_type, payload_json) VALUES (?, ?, ?, ?)",
            (mission_id, now_iso(), event_type, json.dumps(payload, ensure_ascii=False)),
        )
        self.connection.commit()

    def events(self, mission_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM events WHERE mission_id=? ORDER BY event_id", (mission_id,)
        ).fetchall()
        return [{"event_id": row["event_id"], "created_at": row["created_at"], "event_type": row["event_type"], "payload": json.loads(row["payload_json"])} for row in rows]

    def add_execution(self, mission_id: str, attempt: int, capability_id: str, idempotency_key: str, result: dict[str, Any], started_at: str, ended_at: str) -> None:
        self.connection.execute(
            """
            INSERT INTO executions(mission_id, attempt, capability_id, idempotency_key, status, result_json, started_at, ended_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (mission_id, attempt, capability_id, idempotency_key, result.get("status", "unknown"), json.dumps(result, ensure_ascii=False), started_at, ended_at),
        )
        self.connection.commit()

    def get_execution(self, idempotency_key: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM executions WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if row is None:
            return None
        return {"execution_id": row["execution_id"], "mission_id": row["mission_id"], "attempt": row["attempt"], "capability_id": row["capability_id"], "idempotency_key": row["idempotency_key"], "status": row["status"], "result": json.loads(row["result_json"]), "started_at": row["started_at"], "ended_at": row["ended_at"]}

    def add_approval(self, approval_id: str, mission_id: str, operation_fingerprint: str, plan_version: int, request: dict[str, Any], policy_fingerprint: str) -> None:
        self.connection.execute(
            "INSERT INTO approvals(approval_id, mission_id, operation_fingerprint, plan_version, request_json, policy_fingerprint, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)",
            (approval_id, mission_id, operation_fingerprint, plan_version, json.dumps(request, ensure_ascii=False), policy_fingerprint, now_iso()),
        )
        self.connection.commit()

    def approval(self, approval_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["request"] = json.loads(result.pop("request_json") or "{}")
        return result

    def approvals(self, status: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM approvals"
        params: tuple[Any, ...] = ()
        if status:
            query += " WHERE status=?"
            params = (status,)
        query += " ORDER BY created_at"
        return [self.approval(row["approval_id"]) for row in self.connection.execute(query, params).fetchall()]

    def decide_approval(self, approval_id: str, status: str, note: str) -> None:
        self.connection.execute(
            "UPDATE approvals SET status=?, decided_at=?, decision_note=? WHERE approval_id=?",
            (status, now_iso(), note, approval_id),
        )
        self.connection.commit()

    def consume_approval(self, approval_id: str) -> None:
        self.connection.execute("UPDATE approvals SET status='CONSUMED', consumed_at=? WHERE approval_id=? AND status='APPROVED'", (now_iso(), approval_id))
        self.connection.commit()

    def add_execution_intent(self, idempotency_key: str, mission_id: str, attempt: int, capability_id: str, arguments: dict[str, Any], policy_fingerprint: str) -> bool:
        try:
            self.connection.execute(
                "INSERT INTO execution_intents(idempotency_key, mission_id, attempt, capability_id, arguments_json, policy_fingerprint, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'RUNNING', ?, ?)",
                (idempotency_key, mission_id, attempt, capability_id, json.dumps(arguments, ensure_ascii=False), policy_fingerprint, now_iso(), now_iso()),
            )
            self.connection.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def get_execution_intent(self, idempotency_key: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM execution_intents WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["arguments"] = json.loads(result.pop("arguments_json"))
        return result

    def set_execution_intent_status(self, idempotency_key: str, status: str) -> None:
        self.connection.execute("UPDATE execution_intents SET status=?, updated_at=? WHERE idempotency_key=?", (status, now_iso(), idempotency_key))
        self.connection.commit()

    def unresolved_execution_intents(self, mission_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM execution_intents WHERE status='RUNNING'"
        params: tuple[Any, ...] = ()
        if mission_id:
            query += " AND mission_id=?"
            params = (mission_id,)
        rows = self.connection.execute(query, params).fetchall()
        results = []
        for row in rows:
            result = dict(row)
            result["arguments"] = json.loads(result.pop("arguments_json"))
            results.append(result)
        return results

    def create_executor_session(self, record: dict[str, Any]) -> None:
        self.connection.execute(
            """
            INSERT INTO executor_sessions(
                session_id, mission_id, executor_id, executor_version, dsh_version,
                profile_name, provider_name, model_name, workspace, overlay_path,
                overlay_sha256, policy_sha256, protocol_version, capabilities_json,
                status, created_at, updated_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["session_id"], record["mission_id"], record["executor_id"],
                record["executor_version"], record["dsh_version"], record["profile_name"],
                record.get("provider_name"), record.get("model_name"), record["workspace"],
                record.get("overlay_path"), record.get("overlay_sha256"), record["policy_sha256"],
                record.get("protocol_version"), json.dumps(record.get("capabilities", {}), ensure_ascii=False),
                record.get("status", "ACTIVE"), record.get("created_at", now_iso()),
                record.get("updated_at", now_iso()), record.get("closed_at"),
            ),
        )
        self.connection.commit()

    def update_executor_session(self, session_id: str, status: str, closed_at: str | None = None) -> None:
        self.connection.execute(
            "UPDATE executor_sessions SET status=?, updated_at=?, closed_at=? WHERE session_id=?",
            (status, now_iso(), closed_at, session_id),
        )
        self.connection.commit()

    def get_executor_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM executor_sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["capabilities"] = json.loads(result.pop("capabilities_json") or "{}")
        return result

    def _insert_executor_run(self, record: dict[str, Any]) -> None:
        operation_id = record["operation_id"]
        run_id = record["run_id"]
        _require_id(run_id, "run_id")
        _require_id(record["mission_id"], "mission_id")
        _require_id(operation_id, "operation_id")
        _require_int(record["attempt"], "attempt", 1)
        effect_key = record.get("effect_key", "default")
        expected_effect_id = stable_effect_id(operation_id, effect_key)
        effect_id = record.get("effect_id", expected_effect_id)
        _require_id(effect_id, "effect_id")
        if effect_id != expected_effect_id:
            raise ValueError("effect_id does not match operation_id/effect_key")
        attempt_id = record.get("attempt_id", self._legacy_attempt_id(run_id))
        _require_id(attempt_id, "attempt_id")
        placeholders = ", ".join("?" for _ in range(32))
        self.connection.execute(
            f"""
            INSERT INTO executor_runs(
                run_id, mission_id, attempt, operation_id, effect_id, attempt_id, effect_key, session_id, executor_id,
                executor_version, dsh_version, profile_name, provider_name, model_name,
                workspace, overlay_path, overlay_sha256, policy_sha256, prompt_sha256,
                prompt_text, mcp_servers_json, tool_allowlist_json, config_json, status,
                stop_reason, usage_json, process_pid, dispatch_started_at, prompt_sent_at,
                completed_at, created_at, updated_at
            ) VALUES ({placeholders})
            """,
            (
                run_id, record["mission_id"], record["attempt"], operation_id, effect_id, attempt_id, effect_key,
                record.get("session_id"), record["executor_id"], record["executor_version"],
                record["dsh_version"], record["profile_name"], record.get("provider_name"),
                record.get("model_name"), record["workspace"], record.get("overlay_path"),
                record.get("overlay_sha256"), record["policy_sha256"], record["prompt_sha256"],
                record["prompt_text"], json.dumps(record.get("mcp_servers", []), ensure_ascii=False),
                json.dumps(record.get("tool_allowlist", []), ensure_ascii=False),
                json.dumps(record.get("config", {}), ensure_ascii=False), record.get("status", "PREPARED"),
                record.get("stop_reason"), json.dumps(record["usage"], ensure_ascii=False) if record.get("usage") is not None else None,
                record.get("process_pid"), record.get("dispatch_started_at"), record.get("prompt_sent_at"),
                record.get("completed_at"), record.get("created_at", now_iso()), record.get("updated_at", now_iso()),
            ),
        )
    def create_executor_run(self, record: dict[str, Any]) -> None:
        self._insert_executor_run(record)
        self.connection.commit()

    def admit_executor_run(self, approval_id: str, mission_id: str, record: dict[str, Any], request: dict[str, Any] | None = None) -> None:
        """Atomically claim an approved dispatch and persist its run."""
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            approval = self.connection.execute(
                "SELECT mission_id, operation_fingerprint, plan_version, policy_fingerprint, request_json, status FROM approvals WHERE approval_id=?",
                (approval_id,),
            ).fetchone()
            mission = self.connection.execute(
                "SELECT mission_id, plan_version FROM missions WHERE mission_id=?",
                (mission_id,),
            ).fetchone()
            config = record.get("config", {})
            approved_request = json.loads(approval["request_json"] or "{}") if approval is not None else {}
            requested = approved_request if request is None else request
            bound_fields = {
                "mission_id": "mission_id", "plan_version": "plan_version", "executor_id": "executor_id",
                "executor_version": "executor_version", "dsh_version": "dsh_version", "profile_name": "profile_name",
                "provider_name": "provider_name", "model_name": "model_name", "workspace": "workspace",
                "overlay_path": "overlay_path", "overlay_sha256": "overlay_sha256", "policy_sha256": "policy_sha256",
                "prompt_sha256": "prompt_sha256", "prompt_text": "prompt_text", "mcp_servers": "mcp_servers",
                "tool_allowlist": "tool_allowlist", "effect_key": "effect_key",
            }
            if (
                approval is None
                or approval["status"] != "APPROVED"
                or approval["mission_id"] != mission_id
                or mission is None
                or approval["plan_version"] != mission["plan_version"]
                or record.get("plan_version") != mission["plan_version"]
                or requested != approved_request
                or config.get("operation_fingerprint") != approval["operation_fingerprint"]
                or config.get("policy_fingerprint") != approval["policy_fingerprint"]
                or any(record.get(record_key) != approved_request.get(request_key) for request_key, record_key in bound_fields.items())
                or record.get("effect_id") != stable_effect_id(record["operation_id"], record.get("effect_key", "default"))
            ):
                raise ValueError("approved dispatch is no longer admissible")
            self._insert_executor_run(record)
            cursor = self.connection.execute(
                "UPDATE approvals SET status='CONSUMED', consumed_at=? WHERE approval_id=? AND status='APPROVED'",
                (now_iso(), approval_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("approved dispatch was consumed concurrently")
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def update_executor_run(self, run_id: str, status: str | None = None, **fields: Any) -> None:
        allowed = {
            "session_id", "stop_reason", "usage", "process_pid", "dispatch_started_at",
            "prompt_sent_at", "completed_at", "provider_name", "model_name", "config",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported executor run fields: {', '.join(sorted(unknown))}")
        assignments: list[str] = []
        values: list[Any] = []
        if status is not None:
            assignments.append("status=?")
            values.append(status)
        for key, value in fields.items():
            column = "usage_json" if key == "usage" else key
            if key in {"usage", "config"} and value is not None:
                value = json.dumps(value, ensure_ascii=False)
            assignments.append(f"{column}=?")
            values.append(value)
        assignments.append("updated_at=?")
        values.append(now_iso())
        values.append(run_id)
        cursor = self.connection.execute(
            f"UPDATE executor_runs SET {', '.join(assignments)} WHERE run_id=?",
            values,
        )
        if cursor.rowcount != 1:
            raise KeyError(f"executor run not found: {run_id}")
        self.connection.commit()

    def update_executor_run_owned(self, run_id: str, owner_id: str, owner_nonce: str, status: str | None = None, allow_terminal: bool = False, **fields: Any) -> None:
        """Conditionally update a run held by the persisted owner claim."""
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute("SELECT status, config_json FROM executor_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(f"executor run not found: {run_id}")
            config = json.loads(row["config_json"] or "{}")
            if config.get("owner_id") != owner_id or config.get("owner_nonce") != owner_nonce:
                raise PermissionError("executor run ownership is stale or invalid")
            if not allow_terminal and row["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}:
                self.connection.rollback()
                return
            self._update_executor_run_fields(run_id, status, fields)
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def finish_executor_run_owned(
        self,
        run_id: str,
        owner_id: str,
        owner_nonce: str,
        status: str,
        mission_status: str | None = None,
        mission_termination_reason: str | None = None,
        **fields: Any,
    ) -> bool:
        """Atomically finish an owned run and its mission transition when required."""
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute(
                "SELECT mission_id, status, config_json FROM executor_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"executor run not found: {run_id}")
            config = json.loads(row["config_json"] or "{}")
            if config.get("owner_id") != owner_id or config.get("owner_nonce") != owner_nonce:
                raise PermissionError("executor run ownership is stale or invalid")
            if row["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"} and row["status"] != status:
                self.connection.rollback()
                return False
            if mission_status is not None:
                mission = self.connection.execute(
                    "SELECT status, state_json FROM missions WHERE mission_id=?",
                    (row["mission_id"],),
                ).fetchone()
                if mission is None:
                    raise KeyError(f"mission not found: {row['mission_id']}")
                if mission["status"] != mission_status:
                    validate_mission_transition(mission["status"], mission_status)
                    state = json.loads(mission["state_json"] or "{}")
                    if mission_termination_reason is not None:
                        state["termination_reason"] = mission_termination_reason
                    self.connection.execute(
                        "UPDATE missions SET status=?, state_json=?, updated_at=? WHERE mission_id=?",
                        (mission_status, json.dumps(state, ensure_ascii=False), now_iso(), row["mission_id"]),
                    )
            self._update_executor_run_fields(run_id, status, fields)
            self.connection.commit()
            return True
        except Exception:
            self.connection.rollback()
            raise

    def _update_executor_run_fields(self, run_id: str, status: str | None, fields: dict[str, Any]) -> None:
        allowed = {
            "session_id", "stop_reason", "usage", "process_pid", "dispatch_started_at",
            "prompt_sent_at", "completed_at", "provider_name", "model_name", "config",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported executor run fields: {', '.join(sorted(unknown))}")
        assignments: list[str] = []
        values: list[Any] = []
        if status is not None:
            assignments.append("status=?")
            values.append(status)
        for key, value in fields.items():
            column = "usage_json" if key == "usage" else "config_json" if key == "config" else key
            if key in {"usage", "config"} and value is not None:
                value = json.dumps(value, ensure_ascii=False)
            assignments.append(f"{column}=?")
            values.append(value)
        assignments.append("updated_at=?")
        values.append(now_iso())
        values.append(run_id)
        cursor = self.connection.execute(f"UPDATE executor_runs SET {', '.join(assignments)} WHERE run_id=?", values)
        if cursor.rowcount != 1:
            raise KeyError(f"executor run not found: {run_id}")

    def takeover_executor_run(self, run_id: str, expected_owner_id: str, expected_owner_nonce: str, new_config: dict[str, Any]) -> bool:
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute("SELECT status, config_json FROM executor_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(f"executor run not found: {run_id}")
            config = json.loads(row["config_json"] or "{}")
            if config.get("owner_id") != expected_owner_id or config.get("owner_nonce") != expected_owner_nonce:
                self.connection.rollback()
                return False
            if row["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}:
                self.connection.rollback()
                return False
            self._update_executor_run_fields(run_id, row["status"], {"config": new_config})
            self.connection.commit()
            return True
        except Exception:
            self.connection.rollback()
            raise

    def get_executor_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM executor_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["mcp_servers"] = json.loads(result.pop("mcp_servers_json") or "[]")
        result["tool_allowlist"] = json.loads(result.pop("tool_allowlist_json") or "[]")
        result["config"] = json.loads(result.pop("config_json") or "{}")
        result["usage"] = json.loads(result.pop("usage_json")) if result.get("usage_json") else None
        result.pop("usage_json", None)
        return result

    def executor_runs(self, mission_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT run_id FROM executor_runs WHERE mission_id=? ORDER BY created_at, run_id",
            (mission_id,),
        ).fetchall()
        return [self.get_executor_run(row["run_id"]) for row in rows]

    def add_executor_event(self, run_id: str, sequence: int, direction: str, message_type: str, payload: dict[str, Any]) -> int:
        cursor = self.connection.execute(
            """
            INSERT INTO executor_events(run_id, sequence, direction, message_type, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, sequence, direction, message_type, json.dumps(payload, ensure_ascii=False), now_iso()),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def add_executor_event_owned(self, run_id: str, owner_id: str, owner_nonce: str, sequence: int, direction: str, message_type: str, payload: dict[str, Any], allow_terminal: bool = False) -> int:
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute("SELECT status, config_json FROM executor_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(f"executor run not found: {run_id}")
            config = json.loads(row["config_json"] or "{}")
            if config.get("owner_id") != owner_id or config.get("owner_nonce") != owner_nonce:
                raise PermissionError("executor run ownership is stale or invalid")
            if not allow_terminal and row["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}:
                self.connection.rollback()
                return 0
            cursor = self.connection.execute(
                "INSERT INTO executor_events(run_id, sequence, direction, message_type, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, sequence, direction, message_type, json.dumps(payload, ensure_ascii=False), now_iso()),
            )
            self.connection.commit()
            return int(cursor.lastrowid)
        except Exception:
            self.connection.rollback()
            raise

    def executor_events(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM executor_events WHERE run_id=? ORDER BY sequence",
            (run_id,),
        ).fetchall()
        return [
            {
                "event_id": row["event_id"], "run_id": row["run_id"], "sequence": row["sequence"],
                "direction": row["direction"], "message_type": row["message_type"],
                "payload": json.loads(row["payload_json"]), "created_at": row["created_at"],
            }
            for row in rows
        ]

    def unresolved_executor_runs(self, mission_id: str | None = None) -> list[dict[str, Any]]:
        statuses = ("DISPATCHING", "PROMPT_SENT", "STREAMING", "CANCEL_REQUESTED", "RECONCILIATION_REQUIRED")
        placeholders = ",".join("?" for _ in statuses)
        query = f"SELECT run_id FROM executor_runs WHERE status IN ({placeholders})"
        params: tuple[Any, ...] = statuses
        if mission_id:
            query += " AND mission_id=?"
            params += (mission_id,)
        query += " ORDER BY created_at"
        rows = self.connection.execute(query, params).fetchall()
        return [self.get_executor_run(row["run_id"]) for row in rows]

    def add_provider_call(self, profile_id: str | None, adapter: str, model: str, operation: str, duration_ms: int, input_tokens: int | None, output_tokens: int | None, attempt: int, status: str, error_code: str | None) -> None:
        self.connection.execute(
            "INSERT INTO provider_calls(profile_id, adapter, model, operation, duration_ms, input_tokens, output_tokens, attempt, status, error_code, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (profile_id, adapter, model, operation, duration_ms, input_tokens, output_tokens, attempt, status, error_code, now_iso()),
        )
        self.connection.commit()

    def provider_calls(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute("SELECT * FROM provider_calls ORDER BY call_id").fetchall()]

