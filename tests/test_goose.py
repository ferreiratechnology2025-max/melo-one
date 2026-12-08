from __future__ import annotations

import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from control_os.goose import GooseConfig, GooseExecutor, GooseProcessEnded
from control_os.mission_broker import MissionBroker


FAKE_GOOSE = r'''
import json, pathlib, sys

args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("1.61.test")
    raise SystemExit(0)
if args[:1] == ["info"]:
    print("Config yaml: C:/fake/goose/config.yaml")
    raise SystemExit(0)
pathlib.Path("rasther-iii-pesquisa.md").write_text("pesquisa", encoding="utf-8")
pathlib.Path("skills").mkdir(exist_ok=True)
pathlib.Path("skills/rasther-iii-diagnostico").mkdir(exist_ok=True)
pathlib.Path("skills/rasther-iii-diagnostico/SKILL.md").write_text("skill", encoding="utf-8")
print(json.dumps({"type":"session","session_id":"goose-session","provider":"custom_coarena_ai","model":"deepseek-test"}), flush=True)
print(json.dumps({"type":"tool_call","id":"search-1","name":"web-search"}), flush=True)
print(json.dumps({"type":"tool_call","id":"skill-1","name":"skills__load","skill":"web-research"}), flush=True)
print(json.dumps({"type":"message","message":{"role":"assistant","content":[{"type":"text","text":"Pesquisa concluída"}]}}), flush=True)
print(json.dumps({"type":"complete","success":True,"result":"Pesquisa concluída"}), flush=True)
'''


class GooseTests(unittest.TestCase):
    def test_native_cli_stream_resume_redaction_and_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            script = root / "fake_goose.py"
            script.write_text(FAKE_GOOSE, encoding="utf-8")
            executor = GooseExecutor(GooseConfig(
                command_prefix=(sys.executable, str(script)),
                workspace=workspace,
                provider="custom_coarena_ai",
                model="deepseek-test",
                session_name="mission_test",
                system_prompt="Use Skills nativas.",
                request_timeout_seconds=5,
            ))
            self.assertIn("--output-format", executor.command("pesquise"))
            self.assertIn("stream-json", executor.command("pesquise"))
            self.assertIn("--resume", executor.command("pesquise", "previous"))
            self.assertNotIn("--no-profile", executor.command("pesquise"))
            events = []
            try:
                executor.start("pesquise")
                while True:
                    try:
                        events.append(executor.next_event(1))
                    except GooseProcessEnded:
                        break
                self.assertEqual(executor.close(), 0)
                self.assertEqual(executor.session_id_from_event(events[0]), "goose-session")
                self.assertEqual(executor.model_from_event(events[0]), "deepseek-test")
                self.assertEqual(executor.provider_from_event(events[0]), "custom_coarena_ai")
                self.assertEqual(executor.assistant_text(events), "Pesquisa concluída")
                self.assertEqual([call["name"] for call in executor.tool_calls(events)], ["web-search", "skills__load"])
                self.assertEqual(executor.skill_calls(events), ["skills__load"])
                self.assertEqual(executor.completed_event(events)["type"], "complete")
                self.assertEqual(executor.redact_text("Bearer secret cpk-123456789"), "Bearer [REDACTED] cpk-[REDACTED]")
                self.assertTrue((workspace / "rasther-iii-pesquisa.md").exists())
            finally:
                executor.close()

    def test_broker_lists_goose_without_changing_codex_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(
                root,
                root / "state.db",
                codex_path="missing-codex",
                opencode_path="missing-opencode",
                claude_path="missing-claude",
                goose_path=sys.executable,
            )
            try:
                broker._goose_info_cache = {
                    "version": "1.61.test",
                    "provider": "custom_coarena_ai",
                    "model": "deepseek-test",
                    "configured": True,
                    "config_path": None,
                }
                executor_ids = [item["id"] for item in broker.available_executors()]
                self.assertIn("goose", executor_ids)
                self.assertIn("hermes", executor_ids)
                mission = broker.submit("pedido Goose", executor="goose")
                self.assertEqual(mission["executor"], "goose")
                self.assertTrue(mission["event_log"].endswith("goose.events.jsonl"))
                self.assertEqual(broker.default_executor(), "codex")
                self.assertIn("D:\\Romel-Arquivo", broker._goose_system_prompt())
                self.assertIn("pesquisa pública", broker._goose_system_prompt())
                with patch("control_os.mission_broker.subprocess.run") as run:
                    run.return_value.stdout = json.dumps([{"id": "20261207_3", "name": "pedido Goose"}])
                    self.assertEqual(broker._goose_session_id(root / "workspace", "pedido Goose"), "20261207_3")
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
