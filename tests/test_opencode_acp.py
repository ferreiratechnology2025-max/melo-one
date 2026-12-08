from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from control_os.mission_broker import MissionBroker
from control_os.opencode_acp import OpenCodeAcpConfig, OpenCodeAcpExecutor, message_text


FAKE_SERVER = r'''
import json, pathlib, sys

def send(value):
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        send({"jsonrpc":"2.0","id":request_id,"result":{"protocolVersion":1,"agentInfo":{"name":"OpenCode","version":"test"},"agentCapabilities":{}}})
    elif method == "session/new":
        send({"jsonrpc":"2.0","id":request_id,"result":{"sessionId":"fake-opencode-session","configOptions":[{"id":"model","currentValue":"opencode/test-model"}]}})
    elif method == "session/prompt":
        pathlib.Path("opencode-artifact.txt").write_text("artifact", encoding="utf-8")
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"fake-opencode-session","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"Resposta OpenCode"}}}})
        send({"jsonrpc":"2.0","id":request_id,"result":{"stopReason":"end_turn"}})
    elif method == "session/close":
        send({"jsonrpc":"2.0","id":request_id,"result":{}})
'''


class OpenCodeAcpTests(unittest.TestCase):
    def test_native_acp_lifecycle_and_message_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            server = root / "fake_opencode.py"
            server.write_text(FAKE_SERVER, encoding="utf-8")
            executor = OpenCodeAcpExecutor(OpenCodeAcpConfig(
                command_prefix=(sys.executable, str(server)),
                workspace=workspace,
                request_timeout_seconds=2,
                process_exit_timeout_seconds=2,
            ))
            try:
                executor.start()
                initialized = executor.initialize()
                self.assertEqual(initialized["agentInfo"]["name"], "OpenCode")
                created = executor.new_session()
                self.assertEqual(created["sessionId"], executor.session_id)
                self.assertEqual(executor.model, "opencode/test-model")
                result = executor.prompt("Crie o artefato de teste.")
                event = executor.next_event(timeout=1)
                self.assertEqual(result["stopReason"], "end_turn")
                self.assertEqual(message_text([event]), "Resposta OpenCode")
                executor.close_session()
            finally:
                self.assertEqual(executor.close_transport(), 0)

    def test_broker_persists_opencode_as_an_independent_executor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            opencode = root / "opencode-test"
            opencode.write_text("fixture", encoding="utf-8")
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex", opencode_path=str(opencode), claude_path="missing-claude", goose_path="missing-goose")
            try:
                self.assertIn("opencode", [item["id"] for item in broker.available_executors()])
                broker.set_default_executor("opencode")
                mission = broker.submit("pedido OpenCode")
                self.assertEqual(mission["executor"], "opencode")
                self.assertTrue(mission["event_log"].endswith("opencode.events.jsonl"))
                self.assertEqual(broker.default_executor(), "opencode")
            finally:
                broker.close()

    def test_opencode_project_policy_and_permission_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            broker = MissionBroker(
                root,
                root / "state.db",
                codex_path="missing-codex",
                opencode_path=str(root / "opencode-test"),
                opencode_model="opencode/test-free",
                claude_path="missing-claude",
                goose_path="missing-goose",
            )
            try:
                config = json.loads(broker._write_opencode_project_config(workspace).read_text(encoding="utf-8"))
                self.assertEqual(config["model"], "opencode/test-free")
                self.assertIn({"action": "tool.use", "resource": "external_directory:*", "effect": "deny"}, config["policies"])
                allowed = broker._opencode_permission_decision({
                    "id": 1,
                    "params": {
                        "title": "Write local file",
                        "description": "Allow the agent to edit the project file.",
                        "options": [{"optionId": "once", "kind": "allow_once"}],
                    },
                }, workspace)
                self.assertEqual(allowed["outcome"], "selected")
                denied = broker._opencode_permission_decision({
                    "id": 2,
                    "params": {
                        "title": "Run network command",
                        "description": "Invoke-WebRequest https://example.invalid",
                        "options": [{"optionId": "once", "kind": "allow_once"}],
                    },
                }, workspace)
                self.assertEqual(denied["outcome"], "cancelled")
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
