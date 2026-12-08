import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from control_os.mission_broker import MissionBroker
from control_os.web_api import JarvisHTTPServer, JarvisRequestHandler


class FakeCognitive:
    def handle(self, conversation_id: str, message: str, attachments=None):
        return {
            "response": f"resposta para {message}",
            "mode": "conversation",
            "mission": None,
            "selection": {"mode": None, "executor": None, "reason": None},
            "provider": {"id": "agnes", "model": "agnes-3.0-flash", "adapter": "openai_chat"},
        }


class McpTests(unittest.TestCase):
    def test_handshake_lists_tools_and_converses(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "data" / "missions.db", codex_path="missing-codex")
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root, FakeCognitive())
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}/mcp"

            def call(payload):
                request = Request(base, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(request, timeout=3) as response:
                    return response.status, json.loads(response.read())

            try:
                status, initialized = call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
                self.assertEqual(status, 200)
                self.assertEqual(initialized["result"]["serverInfo"]["name"], "melo-one")
                _, listed = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
                names = {tool["name"] for tool in listed["result"]["tools"]}
                self.assertIn("jarvis_chat", names)
                _, chatted = call({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "jarvis_chat", "arguments": {"message": "bom dia"}}})
                self.assertEqual(chatted["result"]["structuredContent"]["provider"]["model"], "agnes-3.0-flash")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()

    def test_mission_and_artifact_tools_are_workspace_bound(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "data" / "missions.db", codex_path="missing-codex")
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            mission = broker.submit("entregar documento")
            Path(mission["workspace"], "README.md").write_text("entrega local", encoding="utf-8")
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root, FakeCognitive())
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}/mcp"

            def call(payload):
                request = Request(base, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(request, timeout=3) as response:
                    return json.loads(response.read())

            try:
                tracked = call({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "jarvis_get_mission", "arguments": {"mission_id": mission["mission_id"]}}})
                self.assertEqual(tracked["result"]["structuredContent"]["mission_id"], mission["mission_id"])
                listed = call({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "jarvis_list_artifacts", "arguments": {"mission_id": mission["mission_id"]}}})
                self.assertEqual(listed["result"]["structuredContent"]["artifacts"][0]["path"], "README.md")
                read = call({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "jarvis_read_artifact", "arguments": {"mission_id": mission["mission_id"], "path": "README.md"}}})
                self.assertEqual(read["result"]["structuredContent"]["content"], "entrega local")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()

    def test_mission_events_are_bounded_for_large_logs(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "data" / "missions.db", codex_path="missing-codex")
            mission = broker.submit("entregar eventos")
            Path(mission["event_log"]).write_text(
                "".join(json.dumps({"type": "tool", "payload": "x" * 3_000}) + "\n" for _ in range(200)),
                encoding="utf-8",
            )
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            request = Request(
                f"http://127.0.0.1:{server.server_port}/mcp",
                data=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "jarvis_get_mission_events", "arguments": {"mission_id": mission["mission_id"]}},
                }).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urlopen(request, timeout=3) as response:
                    body = response.read()
                    envelope = json.loads(body)
                events = envelope["result"]["structuredContent"]["events"]
                self.assertLess(len(events), 200)
                self.assertEqual(events[-1]["sequence"], 200)
                self.assertLessEqual(len(json.dumps(events, ensure_ascii=False).encode("utf-8")), 100_000)
                self.assertLess(len(body), 300_000)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()


if __name__ == "__main__":
    unittest.main()
