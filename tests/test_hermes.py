from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from control_os.hermes import HermesConfig, HermesExecutor, HermesProcessEnded
from control_os.mission_broker import MissionBroker


FAKE_HERMES = r'''
import json, pathlib, sys

sys.stdin.read()
pathlib.Path("entrega.md").write_text("entrega Hermes", encoding="utf-8")
print(json.dumps({"type":"session","session_id":"hermes-session","provider":"custom","model":"local-test"}), flush=True)
print(json.dumps({"type":"tool_call","id":"write-1","name":"write_file"}), flush=True)
print(json.dumps({"type":"result","completed":True,"final_response":"Entrega concluída"}), flush=True)
'''


class HermesTests(unittest.TestCase):
    def test_native_programmatic_bridge_records_tools_and_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            script = root / "fake_hermes.py"
            script.write_text(FAKE_HERMES, encoding="utf-8")
            executor = HermesExecutor(HermesConfig(
                command_prefix=(sys.executable, str(script)),
                workspace=workspace,
                source_path=root,
                provider="custom",
                model="local-test",
                request_timeout_seconds=5,
            ))
            events = []
            try:
                executor.start("entregue")
                while True:
                    try:
                        events.append(executor.next_event(1))
                    except HermesProcessEnded:
                        break
                self.assertEqual(executor.close(), 0)
                self.assertEqual(executor.session_id_from_event(events[0]), "hermes-session")
                self.assertEqual(executor.model_from_event(events[0]), "local-test")
                self.assertEqual(executor.assistant_text(events), "Entrega concluída")
                self.assertEqual(executor.tool_calls(events)[0]["name"], "write_file")
                self.assertEqual(executor.redact_text("Bearer secret cpk-123456789"), "Bearer [REDACTED] cpk-[REDACTED]")
                self.assertTrue((workspace / "entrega.md").exists())
            finally:
                executor.close()

    def test_hermes_is_visible_but_not_selectable_before_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(
                root,
                root / "state.db",
                codex_path="missing-codex",
                opencode_path="missing-opencode",
                claude_path="missing-claude",
                goose_path="missing-goose",
            )
            try:
                broker._hermes_info_cache = {
                    "version": "Hermes Agent test",
                    "provider": "custom",
                    "model": "local-test",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "python_path": sys.executable,
                    "source_path": str(root),
                    "configured": True,
                    "operational": False,
                }
                hermes = next(item for item in broker.available_executors() if item["id"] == "hermes")
                self.assertFalse(hermes["available"])
                self.assertEqual(hermes["configuration"], "configurado · execução não validada")
                shared_workspace = root / "shared-workspace"
                first = broker.submit("primeira prova", workspace=shared_workspace, executor="hermes")
                second = broker.submit("segunda prova", workspace=shared_workspace, executor="hermes")
                self.assertNotEqual(first["event_log"], second["event_log"])
                self.assertEqual(broker.default_executor(), "codex")
                with self.assertRaises(ValueError):
                    broker.set_default_executor("hermes")
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
