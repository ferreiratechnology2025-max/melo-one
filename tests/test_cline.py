from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from control_os.cline import ClineConfig, ClineExecutor, ClineProcessEnded


FAKE_CLINE = r'''
import json, pathlib, sys

pathlib.Path("entrega-cline.md").write_text("entrega Cline", encoding="utf-8")
print(json.dumps({"type":"agent_event","event":{"type":"tool_call","name":"write_to_file","session_id":"cline-session"}}), flush=True)
print(json.dumps({"type":"agent_event","event":{"type":"tool_call","name":"skills__load"}}), flush=True)
print(json.dumps({"type":"run_result","status":"success","text":"Entrega Cline"}), flush=True)
'''


class ClineTests(unittest.TestCase):
    def test_native_cli_json_records_tools_and_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            script = root / "fake_cline.py"
            script.write_text(FAKE_CLINE, encoding="utf-8")
            executor = ClineExecutor(ClineConfig(
                command_prefix=(sys.executable, str(script)),
                workspace=workspace,
                provider="agnes",
                model="agnes-3.0-flash",
                request_timeout_seconds=5,
            ))
            events = []
            try:
                executor.start("entregue")
                while True:
                    try:
                        events.append(executor.next_event(1))
                    except ClineProcessEnded:
                        break
                self.assertEqual(executor.close(), 0)
                self.assertEqual(executor.session_id_from_event(events[0]), "cline-session")
                self.assertEqual(executor.assistant_text(events), "Entrega Cline")
                self.assertEqual([call["name"] for call in executor.tool_calls(events)], ["write_to_file", "skills__load"])
                self.assertEqual(executor.skill_calls(events), ["skills__load"])
                self.assertEqual(executor.completed_event(events)["type"], "run_result")
                self.assertTrue((workspace / "entrega-cline.md").exists())
            finally:
                executor.close()


if __name__ == "__main__":
    unittest.main()
