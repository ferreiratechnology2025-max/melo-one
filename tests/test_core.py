from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from control_os.database import MissionStore
from control_os.engine import CognitiveEngine
from control_os.contracts import ExecutionResult
from control_os.governance import GovernanceKernel
from control_os.plugins import PluginRegistry
from control_os.plugin_runtime import SubprocessPluginRuntime
from control_os.provider import SimulatedProvider


ROOT = Path(__file__).resolve().parents[1]


CRITERIA = [
    {"id": "title", "type": "field_equals", "field": "title", "value": "Control OS Cognitive Proof"},
    {"id": "body", "type": "text_contains", "field": "body", "value": "objetivo -> evidencia -> decisão"},
    {"id": "metadata", "type": "field_present", "field": "metadata"},
]


def make_engine(temp: Path, provider=None):
    shutil.copytree(ROOT / "plugins", temp / "plugins")
    store = MissionStore.create(temp / "data" / "test.db")
    registry = PluginRegistry(temp / "plugins", temp / "data" / "plugin_registry.json", SubprocessPluginRuntime(ROOT))
    registry.discover()
    registry.enable("artifact_plugin", "project_trusted")
    governance = GovernanceKernel(store, set(registry.handlers))
    return CognitiveEngine(temp, store, registry, governance, provider or SimulatedProvider()), store, registry


class CoreTests(unittest.TestCase):
    def test_simulated_fault_is_rejected_and_corrected(self):
        with tempfile.TemporaryDirectory() as name:
            engine, store, _ = make_engine(Path(name))
            mission = engine.create_mission("produce the proof", CRITERIA, {"attempt": 1, "set": {"body": "inadequate"}})
            result = engine.run(mission.mission_id)
            self.assertEqual(result.status, "COMPLETED")
            self.assertEqual([item["decision"] for item in result.state["decisions"]], ["reject", "approve"])
            self.assertEqual(len(result.state["plans"]), 2)
            store.close()

    def test_simulated_good_delivery_is_approved_without_correction(self):
        with tempfile.TemporaryDirectory() as name:
            engine, store, _ = make_engine(Path(name))
            mission = engine.create_mission("produce the proof", CRITERIA)
            result = engine.run(mission.mission_id)
            self.assertEqual(result.status, "COMPLETED")
            self.assertEqual([item["decision"] for item in result.state["decisions"]], ["approve"])
            store.close()

    def test_governance_blocks_unknown_and_self_elevation(self):
        with tempfile.TemporaryDirectory() as name:
            engine, store, registry = make_engine(Path(name))
            mission = engine.create_mission("blocked actions", CRITERIA)
            mission.plan_version = 1
            capability = registry.capability("artifact.create")
            unknown = engine.governance.authorize(mission, {"mission_id": mission.mission_id, "plan_version": 1, "capability_id": "shell.exec", "arguments": {"command": "dir"}}, capability)
            self.assertEqual(unknown.status, "BLOCKED")
            elevation = engine.governance.authorize(mission, {"mission_id": mission.mission_id, "plan_version": 1, "capability_id": "policy.grant", "arguments": {}}, {"permissions": [], "declared_permissions": []})
            self.assertEqual(elevation.status, "BLOCKED")
            store.close()

    def test_approval_is_bound_to_exact_operation(self):
        with tempfile.TemporaryDirectory() as name:
            engine, store, registry = make_engine(Path(name))
            mission = engine.create_mission("publish only with approval", CRITERIA)
            mission.plan_version = 1
            request = {"mission_id": mission.mission_id, "plan_version": 1, "capability_id": "artifact.publish", "arguments": {"artifact_path": str(Path(name) / "runs" / mission.mission_id / "x.json")}}
            capability = registry.capability("artifact.publish")
            try:
                pending = engine.governance.authorize(mission, request, capability)
                self.assertEqual(pending.status, "NEEDS_APPROVAL")
                engine.governance.approve(pending.approval_id)
                self.assertEqual(engine.governance.authorize(mission, request, capability, pending.approval_id).status, "AUTHORIZED")
                changed = dict(request, arguments={"artifact_path": "changed.json"})
                self.assertEqual(engine.governance.authorize(mission, changed, capability, pending.approval_id).status, "BLOCKED")
            finally:
                store.close()

    def test_persistence_and_idempotency(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            engine, store, registry = make_engine(root)
            mission = engine.create_mission("persist", CRITERIA)
            mission.plan_version = 1
            store.save_mission(mission)
            args = {"artifact_name": "one.json", "title": "x", "body": "y", "metadata": {}}
            first = engine._execute(mission, 1, "artifact.create", args)
            second = engine._execute(mission, 1, "artifact.create", args)
            self.assertEqual(first.output, second.output)
            rows = store.connection.execute("SELECT COUNT(*) AS n FROM executions").fetchone()["n"]
            self.assertEqual(rows, 1)
            store.close()
            reopened = MissionStore(root / "data" / "test.db")
            self.assertEqual(reopened.get_mission(mission.mission_id).objective, "persist")
            reopened.close()

    def test_new_plugin_is_discovered_without_core_change(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            _, store, registry = make_engine(root)
            new_dir = root / "plugins" / "new_plugin"
            new_dir.mkdir()
            (new_dir / "manifest.json").write_text(json.dumps({
                "schema_version": "1.0", "plugin_id": "new_plugin", "version": "1.0.0", "purpose": "test", "permissions": [], "entrypoint": "plugin.py:run",
                "capabilities": [{"id": "new.echo", "purpose": "echo", "input_schema": {"type": "object"}, "output_schema": {"type": "object"}, "permissions": [], "possible_effects": [], "evidence_produced": [], "error_conditions": []}],
            }), encoding="utf-8")
            (new_dir / "plugin.py").write_text("def run(request, context): return {'status': 'succeeded', 'output': {'ok': True}}\n", encoding="utf-8")
            registry.discover()
            self.assertIn("new.echo", registry.capabilities)
            store.close()

    def test_attempt_limit_ends_repeated_rejections(self):
        class AlwaysReject(SimulatedProvider):
            def evaluate(self, objective, acceptance, evidence, feedback=""):
                from control_os.contracts import Evaluation
                return Evaluation("reject", "forced test rejection", "repeat for test")

        with tempfile.TemporaryDirectory() as name:
            engine, store, _ = make_engine(Path(name), AlwaysReject())
            mission = engine.create_mission("bounded", CRITERIA)
            result = engine.run(mission.mission_id, max_attempts=2)
            self.assertEqual(result.status, "FAILED")
            self.assertEqual(result.attempts, 2)
            store.close()

    def test_uncertain_effect_waits_for_reconciliation(self):
        class UncertainProvider(SimulatedProvider):
            model_name = "simulated-uncertain"

            def plan(self, objective, acceptance, capabilities, feedback=""):
                return {"capability_id": "uncertain.effect", "arguments": {}, "rationale": "test uncertain effect"}

        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            engine, store, registry = make_engine(root, UncertainProvider())
            plugin_dir = root / "plugins" / "uncertain_plugin"
            plugin_dir.mkdir()
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "schema_version": "1.0", "plugin_id": "uncertain_plugin", "version": "1.0.0", "purpose": "test", "permissions": [], "entrypoint": "plugin.py:run",
                "capabilities": [{"id": "uncertain.effect", "purpose": "unknown effect", "input_schema": {"type": "object"}, "output_schema": {"type": "object"}, "permissions": [], "possible_effects": ["external"], "evidence_produced": [], "error_conditions": []}],
            }), encoding="utf-8")
            (plugin_dir / "plugin.py").write_text("def run(request, context): return {'status': 'unknown', 'output': {}}\n", encoding="utf-8")
            registry.discover()
            registry.enable("uncertain_plugin", "project_trusted")
            engine.governance.allowed_capabilities = set(registry.handlers)
            try:
                mission = engine.create_mission("uncertain", CRITERIA)
                result = engine.run(mission.mission_id, max_attempts=3)
                self.assertEqual(result.status, "WAITING_RECONCILIATION")
                self.assertEqual(result.attempts, 1)
            finally:
                store.close()

    def test_empty_or_incomplete_evidence_cannot_be_approved(self):
        with tempfile.TemporaryDirectory() as name:
            engine, store, _ = make_engine(Path(name))
            mission = engine.create_mission("empty evidence", CRITERIA)
            with patch.object(engine, "_verify", return_value=ExecutionResult("succeeded", {}, [])):
                result = engine.run(mission.mission_id, max_attempts=1)
            self.assertEqual(result.status, "FAILED")
            self.assertEqual(result.state["decisions"][0]["decision"], "reject")
            store.close()

    def test_failed_verification_cannot_be_approved(self):
        with tempfile.TemporaryDirectory() as name:
            engine, store, _ = make_engine(Path(name))
            mission = engine.create_mission("failed verification", CRITERIA)
            with patch.object(engine, "_verify", return_value=ExecutionResult("failed", {}, error="verifier failed")):
                result = engine.run(mission.mission_id, max_attempts=1)
            self.assertEqual(result.status, "FAILED")
            self.assertEqual(result.state["decisions"][0]["decision"], "reject")
            store.close()

    def test_approved_operation_executes_exactly_once_without_new_plan(self):
        with tempfile.TemporaryDirectory() as name:
            class PublishProvider(SimulatedProvider):
                def plan(self, objective, acceptance, capabilities, feedback=""):
                    return {"capability_id": "artifact.publish", "arguments": {"artifact_path": str(Path(name) / "runs" / mission.mission_id / "approved.json")}, "rationale": "publish after approval"}

            engine, store, _ = make_engine(Path(name), SimulatedProvider())
            mission = engine.create_mission("approved publication", CRITERIA)
            engine.provider = PublishProvider()
            result = engine.run(mission.mission_id)
            self.assertEqual(result.status, "WAITING_APPROVAL")
            pending = store.approvals("PENDING")
            self.assertEqual(len(pending), 1)
            engine.governance.approve(pending[0]["approval_id"])
            resumed = engine.resume_approval(pending[0]["approval_id"])
            self.assertEqual(resumed.status, "COMPLETED")
            self.assertEqual(len(resumed.state["plans"]), 1)
            self.assertEqual(store.approval(pending[0]["approval_id"])["status"], "CONSUMED")
            with self.assertRaises(ValueError):
                engine.resume_approval(pending[0]["approval_id"])
            store.close()

    def test_rejected_pending_operation_is_cancelled(self):
        with tempfile.TemporaryDirectory() as name:
            class PublishProvider(SimulatedProvider):
                def plan(self, objective, acceptance, capabilities, feedback=""):
                    return {"capability_id": "artifact.publish", "arguments": {"artifact_path": str(Path(name) / "runs" / mission.mission_id / "rejected.json")}, "rationale": "publish after approval"}

            engine, store, _ = make_engine(Path(name), SimulatedProvider())
            mission = engine.create_mission("rejected publication", CRITERIA)
            engine.provider = PublishProvider()
            engine.run(mission.mission_id)
            approval_id = store.approvals("PENDING")[0]["approval_id"]
            cancelled = engine.reject_approval(approval_id, "owner rejected")
            self.assertEqual(cancelled.status, "CANCELLED")
            self.assertEqual(store.approval(approval_id)["status"], "REJECTED")
            store.close()

    def test_abrupt_process_after_effect_is_reconciled_without_retry(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            engine, store, _ = make_engine(root)
            mission = engine.create_mission("crash recovery", CRITERIA)
            mission.plan_version = 1
            store.save_mission(mission)
            store.close()
            child = "\n".join([
                "import os, sys",
                "from pathlib import Path",
                "root = Path(sys.argv[1])",
                f"sys.path.insert(0, r'{ROOT}')",
                "from control_os.database import MissionStore",
                "from control_os.engine import CognitiveEngine",
                "from control_os.governance import GovernanceKernel",
                "from control_os.plugins import PluginRegistry",
                "from control_os.plugin_runtime import SubprocessPluginRuntime",
                "from control_os.provider import SimulatedProvider",
                "store = MissionStore(root / 'data' / 'test.db')",
                f"registry = PluginRegistry(root / 'plugins', root / 'data' / 'plugin_registry.json', SubprocessPluginRuntime(r'{ROOT}')); registry.discover(); registry.enable('artifact_plugin', 'project_trusted')",
                "engine = CognitiveEngine(root, store, registry, GovernanceKernel(store, set(registry.handlers)), SimulatedProvider())",
                "mission = store.get_mission(sys.argv[2])",
                "os.environ['CONTROL_OS_TEST_CRASH_AFTER_EFFECT'] = f'{mission.mission_id}:1:artifact.create:1'",
                "engine._execute(mission, 1, 'artifact.create', {'artifact_name': 'crash.json', 'title': 'x', 'body': 'y', 'metadata': {}})",
            ])
            child_path = root / "crash_driver.py"
            child_path.write_text(child, encoding="utf-8")
            completed = subprocess.run([sys.executable, str(child_path), str(root), mission.mission_id], capture_output=True, text=True)
            self.assertEqual(completed.returncode, 86, completed.stderr or completed.stdout)
            reopened = MissionStore(root / "data" / "test.db")
            registry = PluginRegistry(root / "plugins")
            registry.discover()
            registry.enable("artifact_plugin", "project_trusted")
            recovered_engine = CognitiveEngine(root, reopened, registry, GovernanceKernel(reopened, set(registry.handlers)), SimulatedProvider())
            self.assertEqual(recovered_engine.recover(mission.mission_id), [mission.mission_id])
            self.assertEqual(reopened.get_mission(mission.mission_id).status, "WAITING_RECONCILIATION")
            self.assertEqual(reopened.connection.execute("SELECT COUNT(*) AS n FROM executions").fetchone()["n"], 0)
            reopened.close()


if __name__ == "__main__":
    unittest.main()
