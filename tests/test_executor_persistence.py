from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from control_os.contracts import Mission
from control_os.database import MissionStore
from control_os.governance import GovernanceKernel


def make_envelope(mission: Mission) -> dict:
    return {
        "mission_id": mission.mission_id,
        "plan_version": mission.plan_version,
        "executor_id": "deepseek-harness-acp",
        "executor_version": "1.0.0",
        "dsh_version": "0.2.2-rc.5",
        "app_asar_sha256": "C" * 64,
        "profile_name": "control-os-local",
        "provider_name": "ollama-local",
        "model_name": "qwen3:8b",
        "workspace": str(Path(tempfile.gettempdir()).resolve() / "control-os-test-workspace"),
        "overlay_path": "D:/nucleo/runs/test/mission.patch.yml",
        "overlay_sha256": "A" * 64,
        "policy_sha256": "B" * 64,
        "prompt_text": "Execute somente uma tarefa simulada.",
        "mcp_servers": [],
        "tool_allowlist": [],
        "timeout_seconds": 60,
        "max_output_bytes": 1000000,
        "environment_keys": ["DSH_TELEMETRY_DISABLED", "OLLAMA_API_KEY"],
    }


class ExecutorPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = MissionStore.create(Path(self.temp.name) / "control-os-test.sqlite")
        self.store.migrate_executor_schema()
        self.mission = Mission.create("ACP executor persistence test", [{"id": "done"}])
        self.mission.plan_version = 1
        self.store.create_mission(self.mission)
        self.store.save_mission(self.mission)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_executor_session_run_and_ordered_events_persist(self):
        self.store.create_executor_run({
            "run_id": "run-test-1",
            "mission_id": self.mission.mission_id,
            "attempt": 1,
            "operation_id": "operation-test-1",
            "executor_id": "deepseek-harness-acp",
            "executor_version": "1.0.0",
            "dsh_version": "0.2.2-rc.5",
            "profile_name": "control-os-local",
            "provider_name": "ollama-local",
            "model_name": "qwen3:8b",
            "workspace": str(Path(self.temp.name).resolve()),
            "overlay_sha256": "A" * 64,
            "policy_sha256": "B" * 64,
            "prompt_sha256": "C" * 64,
            "prompt_text": "simulated prompt",
            "mcp_servers": [],
            "tool_allowlist": [],
            "config": {"telemetry_disabled": True},
        })
        self.store.update_executor_run("run-test-1", "SESSION_READY", session_id="session-test", process_pid=1234)
        self.store.create_executor_session({
            "session_id": "session-test",
            "mission_id": self.mission.mission_id,
            "executor_id": "deepseek-harness-acp",
            "executor_version": "1.0.0",
            "dsh_version": "0.2.2-rc.5",
            "profile_name": "control-os-local",
            "provider_name": "ollama-local",
            "model_name": "qwen3:8b",
            "workspace": str(Path(self.temp.name).resolve()),
            "overlay_sha256": "A" * 64,
            "policy_sha256": "B" * 64,
            "protocol_version": 1,
            "capabilities": {"sessionCapabilities": {"resume": {}}},
        })
        self.store.add_executor_event("run-test-1", 1, "out", "session/new", {"jsonrpc": "2.0", "id": 1})
        self.store.add_executor_event("run-test-1", 2, "in", "session/update", {"method": "session/update"})
        self.store.update_executor_run("run-test-1", "STREAMING")
        run = self.store.get_executor_run("run-test-1")
        session = self.store.get_executor_session("session-test")
        events = self.store.executor_events("run-test-1")
        self.assertEqual(run["session_id"], "session-test")
        self.assertEqual(run["config"]["telemetry_disabled"], True)
        self.assertEqual(session["capabilities"]["sessionCapabilities"]["resume"], {})
        self.assertEqual([item["sequence"] for item in events], [1, 2])
        self.assertEqual(self.store.unresolved_executor_runs(self.mission.mission_id)[0]["status"], "STREAMING")

    def test_duplicate_event_sequence_is_rejected(self):
        self.store.create_executor_run({
            "run_id": "run-test-2", "mission_id": self.mission.mission_id, "attempt": 1,
            "operation_id": "operation-test-2", "executor_id": "dsh", "executor_version": "1",
            "dsh_version": "0.2.2-rc.5", "profile_name": "control-os-local",
            "workspace": str(Path(self.temp.name).resolve()), "policy_sha256": "B" * 64,
            "prompt_sha256": "C" * 64, "prompt_text": "prompt",
        })
        self.store.add_executor_event("run-test-2", 1, "in", "event", {"n": 1})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.add_executor_event("run-test-2", 1, "in", "event", {"n": 2})

    def test_executor_approval_binds_prompt_profile_model_overlay_and_policy(self):
        governance = GovernanceKernel(self.store, set())
        envelope = make_envelope(self.mission)
        pending = governance.authorize_executor_run(self.mission, envelope)
        self.assertEqual(pending.status, "NEEDS_APPROVAL")
        self.assertTrue(pending.approval_id)
        governance.approve(pending.approval_id, "approved test envelope")
        authorized = governance.authorize_executor_run(self.mission, envelope, pending.approval_id)
        self.assertEqual(authorized.status, "AUTHORIZED")
        changed = dict(envelope, prompt_text="Different prompt")
        blocked = governance.authorize_executor_run(self.mission, changed, pending.approval_id)
        self.assertEqual(blocked.status, "BLOCKED")
        self.store.consume_approval(pending.approval_id)
        consumed = governance.authorize_executor_run(self.mission, envelope, pending.approval_id)
        self.assertEqual(consumed.status, "BLOCKED")

    def test_invalid_or_authority_changing_tool_allowlist_is_blocked(self):
        governance = GovernanceKernel(self.store, set())
        envelope = make_envelope(self.mission)
        envelope["overlay_sha256"] = "invalid"
        self.assertEqual(governance.authorize_executor_run(self.mission, envelope).status, "BLOCKED")
        envelope = make_envelope(self.mission)
        envelope["tool_allowlist"] = ["governance.grant"]
        self.assertEqual(governance.authorize_executor_run(self.mission, envelope).status, "BLOCKED")
        envelope = make_envelope(self.mission)
        envelope["tool_allowlist"] = ["tool-pwsh"]
        self.assertEqual(governance.authorize_executor_run(self.mission, envelope).status, "BLOCKED")
        envelope = make_envelope(self.mission)
        envelope["mcp_servers"] = [{"name": "external-mcp"}]
        self.assertEqual(governance.authorize_executor_run(self.mission, envelope).status, "BLOCKED")
        envelope = make_envelope(self.mission)
        envelope["environment_keys"] = "DEEPSEEK_API_KEY"
        self.assertEqual(governance.authorize_executor_run(self.mission, envelope).status, "BLOCKED")

    def test_executor_tool_requires_explicit_deterministic_allowlist(self):
        governance = GovernanceKernel(self.store, set(), {"tool-fs"})
        envelope = make_envelope(self.mission)
        envelope["tool_allowlist"] = ["tool-fs"]
        result = governance.authorize_executor_run(self.mission, envelope)
        self.assertEqual(result.status, "NEEDS_APPROVAL")

    def test_executor_dispatch_requires_human_approval_by_default(self):
        governance = GovernanceKernel(self.store, set())
        envelope = make_envelope(self.mission)
        result = governance.authorize_executor_run(self.mission, envelope)
        self.assertEqual(result.status, "NEEDS_APPROVAL")
        self.assertEqual(len(self.store.approvals("PENDING")), 1)
        with self.assertRaises(TypeError):
            governance.authorize_executor_run(self.mission, envelope, require_approval=False)


if __name__ == "__main__":
    unittest.main()
