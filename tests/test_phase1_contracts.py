from __future__ import annotations

import sqlite3
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from control_os.contracts import (
    Attempt,
    Effect,
    ExecutionEnvelope,
    ExecutionResult,
    Executor,
    Mission,
    Operation,
    Specialty,
    stable_effect_id,
    validate_effect_transition,
    validate_mission_transition,
)
from control_os.database import EXECUTOR_SCHEMA_VERSION, MissionStore, SchemaMigrationError


class Phase1ContractTests(unittest.TestCase):
    def test_independent_identities_and_stable_effect_across_attempts(self):
        operation = Operation.create("mission_contract", "artifact.create", {}, 1, "policy-hash")
        first = Attempt.create(operation, "executor_codex", 1)
        second = Attempt.create(operation, "executor_codex", 2)
        self.assertNotEqual(operation.operation_id, operation.mission_id)
        self.assertNotEqual(first.attempt_id, second.attempt_id)
        self.assertEqual(operation.effect_id, stable_effect_id(operation.operation_id))
        effect = Effect.from_operation(operation)
        self.assertEqual(effect.effect_id, operation.effect_id)
        self.assertEqual(effect.effect_key, operation.effect_key)
        custom = Operation.create("mission_contract", "artifact.create", {}, 1, "policy-hash", effect_key="publish")
        self.assertEqual(Effect.from_operation(custom).effect_key, "publish")
        with self.assertRaises(ValueError):
            Effect("effect_wrong", operation.operation_id, operation.mission_id)

    def test_concurrent_attempt_creation_keeps_one_logical_effect(self):
        operation = Operation.create("mission_concurrent", "artifact.create", {}, 1, "policy-hash")
        with ThreadPoolExecutor(max_workers=4) as pool:
            attempts = list(pool.map(lambda ordinal: Attempt.create(operation, "executor_codex", ordinal), range(1, 5)))
        self.assertEqual(len({attempt.attempt_id for attempt in attempts}), 4)
        self.assertEqual({operation.effect_id for _ in attempts}, {stable_effect_id(operation.operation_id)})

    def test_execution_envelope_binds_provenance_and_result_identity(self):
        operation = Operation.create("mission_contract", "artifact.create", {}, 1, "policy-hash")
        attempt = Attempt.create(operation, "executor_codex", 1)
        executor = Executor("executor_codex", "1.0", {"paperclip": "agent-7"})
        specialty = Specialty("specialty_artifact", "1.0", "artifact writer", ["artifact.create"], "executor_codex")
        envelope = ExecutionEnvelope(
            operation.mission_id, operation.operation_id, operation.effect_id, attempt.attempt_id,
            executor, specialty, "create the artifact",
        )
        self.assertEqual(envelope.to_dict()["executor"]["external_ids"]["paperclip"], "agent-7")
        result = ExecutionResult("unknown", {}, operation_id=operation.operation_id, effect_id=operation.effect_id, attempt_id=attempt.attempt_id)
        self.assertEqual(result.effect_id, operation.effect_id)
        custom = Operation.create("mission_contract", "artifact.create", {}, 1, "policy-hash", effect_key="publish")
        custom_attempt = Attempt.create(custom, "executor_codex", 1)
        custom_envelope = ExecutionEnvelope(
            custom.mission_id, custom.operation_id, custom.effect_id, custom_attempt.attempt_id,
            executor, specialty, "publish the artifact", effect_key="publish",
        )
        self.assertEqual(custom_envelope.effect_id, stable_effect_id(custom.operation_id, "publish"))
        with self.assertRaises(ValueError):
            ExecutionEnvelope(
                custom.mission_id, custom.operation_id, custom.effect_id, custom_attempt.attempt_id,
                executor, specialty, "wrong key", effect_key="default",
            )

    def test_mission_v1_round_trip_and_type_validation(self):
        mission = Mission.create("versioned mission", [])
        record = mission.to_record()
        self.assertEqual(record["schema_version"], "1.0")
        self.assertEqual(Mission.from_record(record).schema_version, "1.0")
        with self.assertRaises(ValueError):
            Mission("m", "objective", [], schema_version="2.0")
        with self.assertRaises(ValueError):
            Mission("mission_invalid", "objective", [], plan_version="1")
        for invalid in (
            {"status": []},
            {"schema_version": 1},
            {"acceptance_criteria": ["not-an-object"]},
            {"state": []},
            {"created_at": 1},
            {"updated_at": 1},
        ):
            with self.assertRaises(ValueError):
                parameters = {"mission_id": "mission_invalid", "objective": "objective", "acceptance_criteria": []}
                parameters.update(invalid)
                Mission(**parameters)
        with self.assertRaises(ValueError):
            Operation.create("mission_contract", "artifact.create", {}, 1, "policy-hash", effect_key=[])

    def test_invalid_contract_states_are_rejected(self):
        validate_mission_transition("PENDING", "RUNNING")
        with self.assertRaises(ValueError):
            validate_mission_transition("PENDING", "COMPLETED")
        validate_effect_transition("RESERVED", "STARTED")
        with self.assertRaises(ValueError):
            validate_effect_transition("COMPLETED", "UNKNOWN")
        for current, target in (([], "RUNNING"), ("PENDING", None), (True, "RUNNING"), ("RESERVED", {}), ("COMPLETED", [])):
            with self.assertRaises(ValueError):
                validate_mission_transition(current, target)
            with self.assertRaises(ValueError):
                validate_effect_transition(current, target)

    def test_effect_contract_rejects_incompatible_identity_and_state_types(self):
        operation = Operation.create("mission_effect_validation", "artifact.create", {}, 1, "policy-hash", effect_key="publish")
        with self.assertRaises(ValueError):
            Effect("effect_wrong", operation.operation_id, operation.mission_id, effect_key="publish")
        for invalid_status in ([], {}, None, True):
            with self.assertRaises(ValueError):
                Effect(operation.effect_id, operation.operation_id, operation.mission_id, status=invalid_status, effect_key=operation.effect_key)

    def test_persistence_rejects_invalid_run_fields_before_insert(self):
        with tempfile.TemporaryDirectory() as name:
            store = MissionStore.create(Path(name) / "control.db")
            store.migrate_executor_schema()
            mission = Mission.create("invalid run fields", [])
            store.create_mission(mission)
            base = {
                "run_id": "run-valid", "mission_id": mission.mission_id, "attempt": 1, "operation_id": "operation-valid",
                "attempt_id": "attempt-valid", "effect_id": stable_effect_id("operation-valid"), "effect_key": "default",
                "executor_id": "executor-valid", "executor_version": "1", "dsh_version": "1", "profile_name": "test",
                "workspace": name, "policy_sha256": "p", "prompt_sha256": "q", "prompt_text": "test",
            }
            invalid_values = (
                ("run_id", ""), ("attempt_id", None), ("operation_id", []), ("effect_id", []),
                ("effect_key", []), ("attempt", True), ("attempt", 0),
            )
            for field_name, value in invalid_values:
                record = dict(base, run_id="run-invalid", attempt_id="attempt-invalid", operation_id="operation-invalid", effect_id=stable_effect_id("operation-invalid"))
                record[field_name] = value
                with self.assertRaises(ValueError):
                    store.create_executor_run(record)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) AS n FROM executor_runs").fetchone()["n"], 0)
            store.close()

    def test_explicit_migration_empty_populated_unknown_and_rollback(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "control.db"
            store = MissionStore.create(path)
            self.assertEqual(store.schema_version(), 0)
            mission = Mission.create("migration", [])
            store.create_mission(mission)
            self.assertTrue(store.add_execution_intent("intent-1", mission.mission_id, 1, "artifact.create", {}, "policy"))
            store.set_execution_intent_status("intent-1", "UNKNOWN")
            self.assertEqual(store.migrate_executor_schema(), EXECUTOR_SCHEMA_VERSION)
            self.assertEqual(store.get_execution_intent("intent-1")["status"], "UNKNOWN")
            self.assertTrue({"executor_sessions", "executor_runs", "executor_events"}.issubset(store._tables()))
            self.assertEqual(store.connection.execute("SELECT name FROM schema_migrations WHERE version=3").fetchone()["name"], "executor_schema_v3")
            store.rollback_executor_schema()
            self.assertEqual(store.schema_version(), 0)
            self.assertTrue({"executor_sessions", "executor_runs", "executor_events"}.isdisjoint(store._tables()))
            store.close()
            reopened = MissionStore(path)
            self.assertEqual(reopened.get_execution_intent("intent-1")["status"], "UNKNOWN")
            reopened.close()

    def test_interrupted_migration_is_atomic_and_retryable(self):
        with tempfile.TemporaryDirectory() as name:
            store = MissionStore.create(Path(name) / "control.db")
            with self.assertRaises(RuntimeError):
                store.migrate_executor_schema(fail_after="executor_runs")
            self.assertEqual(store.schema_version(), 0)
            self.assertTrue({"executor_sessions", "executor_runs", "executor_events", "schema_migrations"}.isdisjoint(store._tables()))
            self.assertEqual(store.migrate_executor_schema(), EXECUTOR_SCHEMA_VERSION)
            store.close()

    def test_multiple_attempts_share_effect_but_not_attempt_or_run_identity(self):
        with tempfile.TemporaryDirectory() as name:
            store = MissionStore.create(Path(name) / "control.db")
            store.migrate_executor_schema()
            mission = Mission.create("integrity", [])
            store.create_mission(mission)
            effect_id = stable_effect_id("operation-1")
            base = {
                "mission_id": mission.mission_id, "executor_id": "executor-1", "executor_version": "1", "dsh_version": "1", "profile_name": "test",
                "workspace": name, "policy_sha256": "p", "prompt_sha256": "q", "prompt_text": "test", "effect_id": effect_id,
            }
            for ordinal in range(1, 4):
                store.create_executor_run(dict(base, run_id=f"run-{ordinal}", attempt_id=f"attempt-{ordinal}", attempt=ordinal, operation_id="operation-1"))
            runs = store.executor_runs(mission.mission_id)
            self.assertEqual(len(runs), 3)
            self.assertEqual({run["effect_id"] for run in runs}, {effect_id})
            self.assertEqual(len({run["attempt_id"] for run in runs}), 3)
            self.assertEqual(len({run["run_id"] for run in runs}), 3)
            custom_effect = Operation.create("mission_contract", "artifact.create", {}, 1, "policy-hash", effect_key="publish")
            store.create_executor_run(dict(base, run_id="run-custom", attempt_id="attempt-custom", attempt=1, operation_id=custom_effect.operation_id, effect_key="publish", effect_id=custom_effect.effect_id))
            self.assertEqual(store.get_executor_run("run-custom")["effect_key"], "publish")
            with self.assertRaises(ValueError):
                store.create_executor_run(dict(base, run_id="run-mismatch", attempt_id="attempt-mismatch", attempt=1, operation_id=custom_effect.operation_id, effect_key="publish", effect_id=effect_id))
            for invalid in (
                {"run_id": ""},
                {"attempt_id": None},
                {"operation_id": []},
                {"effect_id": []},
                {"effect_key": []},
                {"attempt": True},
                {"attempt": 0},
            ):
                with self.assertRaises(ValueError):
                    invalid_record = dict(base, run_id="run-invalid", attempt_id="attempt-invalid", attempt=2, operation_id="operation-invalid", effect_id=stable_effect_id("operation-invalid"))
                    invalid_record.update(invalid)
                    store.create_executor_run(invalid_record)
            with self.assertRaises(sqlite3.IntegrityError):
                store.create_executor_run(dict(base, run_id="run-duplicate-attempt", attempt_id="attempt-1", attempt=4, operation_id="operation-1"))
            with self.assertRaises(sqlite3.IntegrityError):
                store.create_executor_run(dict(base, run_id="run-duplicate-ordinal", attempt_id="attempt-4", attempt=1, operation_id="operation-1"))
            with self.assertRaises(sqlite3.IntegrityError):
                store.create_executor_run(dict(base, run_id="run-missing-mission", attempt_id="attempt-5", attempt=5, operation_id="operation-5", effect_id=stable_effect_id("operation-5"), mission_id="missing"))
            store.close()

    def test_referential_integrity_is_enforced(self):
        with tempfile.TemporaryDirectory() as name:
            store = MissionStore.create(Path(name) / "control.db")
            store.migrate_executor_schema()
            mission = Mission.create("integrity", [])
            store.create_mission(mission)
            record = {
                "run_id": "run-1", "mission_id": mission.mission_id, "attempt": 1, "operation_id": "operation-1", "attempt_id": "attempt-1",
                "executor_id": "executor-1", "executor_version": "1", "dsh_version": "1", "profile_name": "test",
                "workspace": name, "policy_sha256": "p", "prompt_sha256": "q", "prompt_text": "test",
            }
            store.create_executor_run(record)
            with self.assertRaises(sqlite3.IntegrityError):
                store.create_executor_run(dict(record, run_id="run-3", operation_id="operation-3", mission_id="missing"))
            store.close()

    def test_historical_core_migration_preserves_populated_data_and_rolls_back_on_interrupt(self):
        source = Path(__file__).resolve().parents[1] / "data" / "control_os.db"
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "historical.db"
            shutil.copy2(source, path)
            connection = sqlite3.connect(path)
            for column in ("request_json", "policy_fingerprint", "consumed_at"):
                connection.execute(f"ALTER TABLE approvals DROP COLUMN {column}")
            connection.commit()
            connection.close()
            store = MissionStore(path)
            mission_count = store.connection.execute("SELECT COUNT(*) AS n FROM missions").fetchone()["n"]
            self.assertEqual(store.core_schema_version(), 0)
            with self.assertRaises(RuntimeError):
                store.migrate_core_schema(fail_after="missions")
            self.assertEqual(store.core_schema_version(), 0)
            self.assertEqual(store.migrate_core_schema(), 1)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) AS n FROM missions").fetchone()["n"], mission_count)
            self.assertIn("schema_version", store._columns("missions"))
            self.assertTrue({"request_json", "policy_fingerprint", "consumed_at"}.issubset(store._columns("approvals")))
            store.close()

    def test_two_connections_serialize_executor_migration(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "concurrent.db"
            store = MissionStore.create(path)
            store.close()

            def migrate():
                connection = MissionStore(path)
                try:
                    return connection.migrate_executor_schema()
                finally:
                    connection.close()

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: migrate(), range(2)))
            self.assertEqual(results, [EXECUTOR_SCHEMA_VERSION, EXECUTOR_SCHEMA_VERSION])
            reopened = MissionStore(path)
            self.assertEqual(reopened.schema_version(), EXECUTOR_SCHEMA_VERSION)
            reopened.close()

    def test_executor_v1_to_v3_migration_preserves_run_and_events(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "executor-v1.db"
            store = MissionStore.create(path)
            store.migrate_executor_schema()
            mission = Mission.create("executor v1", [])
            store.create_mission(mission)
            store.create_executor_run({
                "run_id": "run-v1", "mission_id": mission.mission_id, "attempt": 1, "operation_id": "operation-v1",
                "executor_id": "executor-v1", "executor_version": "1", "dsh_version": "1", "profile_name": "test",
                "workspace": name, "policy_sha256": "p", "prompt_sha256": "q", "prompt_text": "test",
            })
            store.add_executor_event("run-v1", 1, "out", "event", {"ok": True})
            store.connection.execute("UPDATE schema_migrations SET version=1, name='executor_schema_v1' WHERE version=3")
            store.connection.commit()
            store.close()
            upgraded = MissionStore(path)
            self.assertEqual(upgraded.schema_version(), 1)
            self.assertEqual(upgraded.migrate_executor_schema(), EXECUTOR_SCHEMA_VERSION)
            self.assertEqual(upgraded.connection.execute("SELECT name FROM schema_migrations WHERE version=3").fetchone()["name"], "executor_schema_v3")
            run = upgraded.get_executor_run("run-v1")
            self.assertEqual(run["effect_id"], stable_effect_id("operation-v1"))
            self.assertTrue(run["attempt_id"].startswith("attempt_legacy_"))
            self.assertEqual(len(upgraded.executor_events("run-v1")), 1)
            upgraded.close()

    def test_missing_core_schema_is_not_repaired_on_open(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "empty.db"
            path.touch()
            with self.assertRaises(SchemaMigrationError):
                MissionStore(path)
            self.assertEqual(path.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
