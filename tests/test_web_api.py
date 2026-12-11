import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from control_os.cognitive import CognitiveAssistant
from control_os.mission_broker import MissionBroker
from control_os.provider_manager import profile_template
from control_os.web_api import JarvisHTTPServer, JarvisRequestHandler


class WebApiTests(unittest.TestCase):
    def test_health_mission_submission_and_artifact_listing(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"

            def get(path: str) -> tuple[int, dict]:
                with urlopen(base + path, timeout=3) as response:
                    return response.status, json.loads(response.read())

            try:
                status, health = get("/api/health")
                self.assertEqual(status, 200)
                self.assertEqual(health["executor"], "codex")
                status, executors = get("/api/executors")
                self.assertEqual(status, 200)
                self.assertEqual(executors["default"], "codex")
                self.assertIsInstance(executors["executors"], list)
                self.assertIn("canonical_path", health["traceability"])

                request = Request(
                    base + "/api/missions",
                    data=json.dumps({"objective": "validar a interface", "attachments": []}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=3) as response:
                    self.assertEqual(response.status, 201)
                    mission = json.loads(response.read())

                self.assertTrue(mission["mission_id"].startswith("mission_"))
                self.assertEqual("QUEUED", mission["activity_state"])
                self.assertTrue(mission["last_activity_at"])
                broker._persist_event(mission["mission_id"], Path(mission["event_log"]), {"type": "test.activity"})
                status, events = get(f"/api/missions/{mission['mission_id']}/events")
                self.assertEqual(status, 200)
                self.assertEqual("test.activity", events["events"][0]["type"])
                self.assertTrue(events["events"][0]["at"])
                status, artifacts = get(f"/api/missions/{mission['mission_id']}/artifacts")
                self.assertEqual(status, 200)
                self.assertEqual(artifacts["artifacts"], [])
                workspace = Path(mission["workspace"])
                (workspace / "artifacts").mkdir()
                (workspace / "renders").mkdir()
                (workspace / "renders" / "final.mp4").write_bytes(b"approved-video")
                (workspace / "renders" / "preview.mp4").write_bytes(b"intermediate")
                (workspace / "artifacts" / "publish_log.json").write_text(
                    json.dumps({"entries": [{"status": "exported", "export_path": "renders/final.mp4"}]}),
                    encoding="utf-8",
                )
                status, artifacts = get(f"/api/missions/{mission['mission_id']}/artifacts")
                self.assertEqual(status, 200)
                listed = {item["path"]: item for item in artifacts["artifacts"]}
                self.assertTrue(listed["renders/final.mp4"]["is_primary"])
                self.assertFalse(listed["renders/preview.mp4"]["is_primary"])
                with urlopen(base + f"/api/missions/{mission['mission_id']}/artifacts/renders/final.mp4", timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers["Accept-Ranges"], "bytes")
                    self.assertEqual(response.read(), b"approved-video")
                range_request = Request(
                    base + f"/api/missions/{mission['mission_id']}/artifacts/renders/final.mp4",
                    headers={"Range": "bytes=1-3"},
                )
                with urlopen(range_request, timeout=3) as response:
                    self.assertEqual(response.status, 206)
                    self.assertEqual(response.headers["Content-Range"], "bytes 1-3/14")
                    self.assertEqual(response.read(), b"ppr")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()

    def test_cancel_route_confirms_queued_cancellation(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            mission = broker.submit("cancelar via API")
            request = Request(base + f"/api/missions/{mission['mission_id']}/cancel", data=b"{}", method="POST")
            try:
                with urlopen(request, timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    cancelled = json.loads(response.read())
                self.assertEqual("CANCELLED", cancelled["status"])
                self.assertEqual("CONFIRMED", cancelled["cancellation_status"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()

    def test_event_stream_exposes_activity_identity_and_event_timestamp(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            mission = broker.submit("expor observabilidade")
            broker._persist_event(mission["mission_id"], Path(mission["event_log"]), {"type": "turn.completed"})
            broker._update(
                mission["mission_id"],
                status="COMPLETED",
                ended_at=broker._now(),
                return_code=0,
                activity_state="FINISHED",
                activity_reason="Entrega concluída no teste.",
                native_provider="codex-provider",
                native_model="codex-model",
                native_version="codex-test",
            )
            try:
                with urlopen(base + f"/api/missions/{mission['mission_id']}/events/stream", timeout=3) as response:
                    lines = []
                    while True:
                        line = response.readline().decode("utf-8")
                        if not line:
                            break
                        lines.append(line)
                        if line.strip() == "event: done":
                            break
                    stream = "".join(lines)
                self.assertIn("event: status", stream)
                self.assertIn('"activity_state": "FINISHED"', stream)
                self.assertIn('"native_provider": "codex-provider"', stream)
                self.assertIn('"at": "', stream)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()

    def test_executor_test_requires_explicit_cost_confirmation(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            request = Request(
                base + "/api/executors/test",
                data=json.dumps({"executor": "codex"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with self.assertRaises(HTTPError) as context:
                    urlopen(request, timeout=3)
                self.assertEqual(context.exception.code, 409)
                self.assertIn("consumir tokens", context.exception.read().decode())
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()

    def test_cognitive_config_and_message_route(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            cognitive = CognitiveAssistant(root, broker)
            profile = profile_template("simulated-cognitive", "Simulated cognitive", "simulated", "", "simulated")
            cognitive.providers.add_profile(profile)
            cognitive.providers.select_active(profile["id"])
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root, cognitive)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(base + "/api/cognitive/config", timeout=3) as response:
                    config = json.loads(response.read())
                self.assertEqual(config["active_profile"], "simulated-cognitive")
                self.assertEqual(config["identity"]["owner_name"], "Romel")
                identity_request = Request(
                    base + "/api/cognitive/identity",
                    data=json.dumps({"owner_name": "Romel Ferreira", "memory_enabled": True}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(identity_request, timeout=3) as response:
                    self.assertEqual(json.loads(response.read())["identity"]["owner_name"], "Romel Ferreira")
                request = Request(
                    base + "/api/cognitive/messages",
                    data=json.dumps({"conversation_id": "web-test", "message": "bom dia", "attachments": []}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=3) as response:
                    reply = json.loads(response.read())
                self.assertEqual(response.status, 200)
                self.assertEqual(reply["mode"], "conversation")
                delete_conversation = Request(base + "/api/cognitive/conversations/web-test/delete", method="POST")
                with urlopen(delete_conversation, timeout=3) as response:
                    self.assertEqual(json.loads(response.read())["deleted"], 2)
                with urlopen(base + "/api/cognitive/conversations/web-test", timeout=3) as response:
                    self.assertEqual(json.loads(response.read())["messages"], [])
                memory = cognitive.broker.upsert_cognitive_memory("preference", "Prefere respostas objetivas", "confirmed", "owner")
                edit_request = Request(
                    base + f"/api/cognitive/memories/{memory['memory_id']}/edit",
                    data=json.dumps({"category": "communication", "fact": "Prefere respostas diretas", "certainty": "confirmed"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(edit_request, timeout=3) as response:
                    self.assertEqual(json.loads(response.read())["memories"][0]["fact"], "Prefere respostas diretas")
                delete_request = Request(base + f"/api/cognitive/memories/{memory['memory_id']}/delete", method="POST")
                with urlopen(delete_request, timeout=3) as response:
                    self.assertEqual(json.loads(response.read())["memories"], [])
                self.assertEqual(broker.list(), [])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()

    def test_capability_request_routes_preserve_explicit_decision(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            static_root = root / "ui" / "dist"
            static_root.mkdir(parents=True)
            server = JarvisHTTPServer(("127.0.0.1", 0), JarvisRequestHandler, broker, static_root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                mission = broker.submit("aguardar autorização")
                request_record = broker.create_capability_request(mission["mission_id"], {
                    "resource": "Ferramenta",
                    "reason": "teste de autorização",
                    "source": "https://example.com/tool",
                    "license": "gratuito",
                    "cost": "desconhecido",
                    "permissions": [],
                    "effects": [],
                    "operation": "instalar e testar no workspace autorizado",
                    "planned_commands": [],
                })
                request = Request(base + f"/api/missions/{mission['mission_id']}/capability-requests")
                with urlopen(request, timeout=3) as response:
                    payload = json.loads(response.read())
                self.assertEqual(payload["requests"][0]["request_id"], request_record["request_id"])
                decision = Request(
                    base + f"/api/capability-requests/{request_record['request_id']}/reject",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(decision, timeout=3) as response:
                    result = json.loads(response.read())
                self.assertEqual("REJECTED", result["request"]["status"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                broker.close()


if __name__ == "__main__":
    unittest.main()
