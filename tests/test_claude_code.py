from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from control_os.claude_code import ClaudeCodeConfig, ClaudeCodeExecutor, ClaudeCodeProcessEnded
from control_os.mission_broker import MissionBroker


FAKE_CLAUDE = r'''
import json, pathlib, sys

args = sys.argv[1:]
if args[:2] == ["--version"]:
    print("2.1.test")
    raise SystemExit(0)
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
    raise SystemExit(0)
session = "fake-claude-session"
print(json.dumps({"type": "system", "subtype": "init", "session_id": session, "model": "claude-test"}), flush=True)
print(json.dumps({"type": "assistant", "message": {"content": [
    {"type": "tool_use", "id": "skill-1", "name": "Skill", "input": {"skill": "desenvolvimento"}},
    {"type": "tool_use", "id": "write-1", "name": "Write", "input": {"file_path": "artifact.txt"}}
]}}), flush=True)
pathlib.Path("artifact.txt").write_text("artefato Claude", encoding="utf-8")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": session, "model": "claude-test", "result": "Resposta Claude"}), flush=True)
'''


class ClaudeCodeTests(unittest.TestCase):
    def test_native_cli_stream_and_redaction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            script = root / "fake_claude.py"
            script.write_text(FAKE_CLAUDE, encoding="utf-8")
            executor = ClaudeCodeExecutor(ClaudeCodeConfig(
                command_prefix=(sys.executable, str(script)),
                workspace=workspace,
                settings={"permissions": {"deny": ["mcp__*"]}},
                request_timeout_seconds=5,
            ))
            events = []
            try:
                self.assertIn("--resume", executor.command("continua", "previous-session"))
                executor.start("Crie um artefato")
                while True:
                    try:
                        events.append(executor.next_event(1))
                    except ClaudeCodeProcessEnded:
                        break
                self.assertEqual(executor.close(), 0)
                self.assertEqual(executor.session_id_from_event(events[0]), "fake-claude-session")
                self.assertEqual(executor.model_from_event(events[0]), "claude-test")
                self.assertEqual(executor.result_text(events[-1]), "Resposta Claude")
                self.assertEqual([call["name"] for call in executor.tool_calls(events)], ["Skill", "Write"])
                self.assertEqual(executor.skill_calls(events), ["Skill"])
                self.assertEqual(executor.redact_text("Bearer secret cpk-123456789"), "Bearer [REDACTED] cpk-[REDACTED]")
                self.assertTrue((workspace / "artifact.txt").exists())
            finally:
                executor.close()

    def test_broker_accepts_claude_code_without_changing_codex_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(
                root,
                root / "state.db",
                codex_path="missing-codex",
                opencode_path="missing-opencode",
                claude_path="missing-claude",
            )
            try:
                broker._claude_info_cache = {"version": "2.1.test", "authenticated": True, "auth_method": "claude.ai"}
                mission = broker.submit("pedido Claude", executor="claude_code")
                self.assertEqual(mission["executor"], "claude_code")
                self.assertTrue(mission["event_log"].endswith("claude_code.events.jsonl"))
                self.assertEqual(broker.default_executor(), "codex")
                settings = broker._claude_permission_settings()
                self.assertIn("mcp__*", settings["permissions"]["deny"])
                self.assertTrue(settings["permissions"]["denyInsteadOfPrompting"])
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
