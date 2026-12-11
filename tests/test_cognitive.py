from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from control_os.cognitive import CognitiveAssistant
from control_os.mission_broker import MissionBroker
from control_os.provider import ProviderError
from control_os.provider_manager import profile_template


class CognitiveProviderHandler(BaseHTTPRequestHandler):
    expected_key = "test-secret"
    last_auth = None

    def log_message(self, *_args):
        return

    def _authorized(self):
        CognitiveProviderHandler.last_auth = self.headers.get("Authorization")
        return CognitiveProviderHandler.last_auth == f"Bearer {CognitiveProviderHandler.expected_key}"

    def _send(self, status, payload):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._authorized():
            self._send(401, {"error": {"message": "unauthorized"}})
            return
        self._send(200, {"data": [{"id": "test-model", "owned_by": "test"}]})

    def do_POST(self):
        if not self._authorized():
            self._send(401, {"error": {"message": "unauthorized"}})
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        raw_message = str(payload["messages"][-1]["content"])
        try:
            prompt = str(json.loads(raw_message).get("message", raw_message)).lower()
        except json.JSONDecodeError:
            prompt = raw_message.lower()
        if "prefiro respostas diretas" in prompt:
            decision = {"action": "respond", "response": "Vou manter respostas diretas.", "objective": "", "mission_id": "", "memory_updates": [{"category": "communication", "fact": "Prefere respostas diretas", "certainty": "confirmed"}]}
        elif "delegue" in prompt:
            decision = {"action": "delegate", "response": "Vou delegar.", "objective": "produzir o artefato solicitado", "mission_id": ""}
        elif "status" in prompt:
            decision = {"action": "mission_status", "response": "", "objective": "", "mission_id": ""}
        else:
            decision = {"action": "respond", "response": "Bom dia. Posso conversar diretamente.", "objective": "", "mission_id": ""}
        self._send(200, {"choices": [{"message": {"content": json.dumps(decision)}}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}})


class SpyBroker(MissionBroker):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = False

    def start_async(self, mission_id, additional_dirs=None):
        self.started = True
        return self.show(mission_id)


class CognitiveTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), CognitiveProviderHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        os.environ["COGNITIVE_TEST_KEY"] = "test-secret"
        CognitiveProviderHandler.expected_key = "test-secret"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        os.environ.pop("COGNITIVE_TEST_KEY", None)

    def make_assistant(self, root: Path):
        broker = SpyBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
        assistant = CognitiveAssistant(root, broker)
        profile = profile_template("local-cognitive", "Local cognitive", "openai_chat", f"http://127.0.0.1:{self.server.server_port}/v1", "test-model", "COGNITIVE_TEST_KEY")
        assistant.providers.add_profile(profile)
        assistant.providers.select_active(profile["id"])
        return assistant, broker

    def test_conversation_does_not_start_codex_and_memory_survives(self):
        with TemporaryDirectory() as directory:
            assistant, broker = self.make_assistant(Path(directory))
            try:
                reply = assistant.handle("jarvis-test", "Bom dia, Jarvis")
                self.assertEqual(reply["mode"], "conversation")
                self.assertFalse(broker.started)
                messages = assistant.conversation("jarvis-test")
                self.assertEqual([item["role"] for item in messages], ["user", "assistant"])
                self.assertEqual(messages[-1]["content"], "Bom dia. Posso conversar diretamente.")
            finally:
                broker.close()

    def test_conversation_can_be_deleted_without_touching_missions_or_memories(self):
        with TemporaryDirectory() as directory:
            assistant, broker = self.make_assistant(Path(directory))
            try:
                assistant.handle("jarvis-test", "Bom dia, Jarvis")
                broker.upsert_cognitive_memory("preference", "Prefere respostas objetivas", "confirmed", "owner")
                result = assistant.delete_conversation("jarvis-test")
                self.assertEqual(result["deleted"], 2)
                self.assertEqual(assistant.conversation("jarvis-test"), [])
                self.assertEqual(len(broker.cognitive_memories()), 1)
                self.assertEqual(broker.list(), [])
            finally:
                broker.close()

    def test_personal_identity_and_memory_survive_restart_and_are_editable(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assistant, broker = self.make_assistant(root)
            assistant.update_identity({"owner_name": "Romel Ferreira", "memory_enabled": True})
            try:
                reply = assistant.handle("first-conversation", "Prefiro respostas diretas")
                self.assertEqual(reply["mode"], "conversation")
                config = assistant.public_config()
                self.assertEqual(config["identity"]["owner_name"], "Romel Ferreira")
                self.assertEqual(config["memories"][0]["fact"], "Prefere respostas diretas")
                memory_id = config["memories"][0]["memory_id"]
            finally:
                broker.close()

            restarted_broker = SpyBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            restarted = CognitiveAssistant(root, restarted_broker)
            try:
                self.assertEqual(restarted.public_config()["memories"][0]["memory_id"], memory_id)
                updated = restarted.edit_memory(memory_id, {"category": "communication", "fact": "Prefere respostas objetivas", "certainty": "confirmed"})
                self.assertEqual(updated["memories"][0]["fact"], "Prefere respostas objetivas")
                restarted.delete_memory(memory_id)
                self.assertEqual(restarted.public_config()["memories"], [])
            finally:
                restarted_broker.close()

    def test_initial_setup_persists_assistant_name_and_completion(self):
        with TemporaryDirectory() as directory:
            assistant, broker = self.make_assistant(Path(directory))
            try:
                self.assertFalse(assistant.public_config()["setup_complete"])
                config = assistant.update_identity({"owner_name": "Ana", "assistant_name": "Melo", "setup_complete": True})
                self.assertTrue(config["setup_complete"])
                self.assertEqual(config["identity"]["assistant_name"], "Melo")
                self.assertIn("Você é Melo", config["identity"]["prompt"])
            finally:
                broker.close()

    def test_catalog_summary_exposes_curated_local_capabilities(self):
        with TemporaryDirectory() as directory:
            assistant, broker = self.make_assistant(Path(directory))
            try:
                self.assertIn(r"D:\melo-skills", assistant.catalog_summary)
                self.assertIn(r"D:\OpenMontage", assistant.catalog_summary)
                self.assertIn("Chatterbox", assistant.catalog_summary)
            finally:
                broker.close()

    def test_delegate_uses_broker_and_profile_is_safe(self):
        with TemporaryDirectory() as directory:
            assistant, broker = self.make_assistant(Path(directory))
            try:
                reply = assistant.handle("jarvis-test", "delegue um artefato")
                self.assertEqual(reply["mode"], "delegated")
                self.assertTrue(broker.started)
                self.assertEqual(len(broker.list()), 1)
                self.assertEqual("light", broker.list()[0]["preflight"]["complexity"])
                mission = broker.list()[0]
                self.assertEqual("delegue um artefato", mission["original_request"])
                dispatch_prompt = broker._prompt(mission["objective"], original_request=mission["original_request"])
                self.assertIn("delegue um artefato", dispatch_prompt)
                self.assertIn("produzir o artefato solicitado", dispatch_prompt)
                summary = broker.provider_call_summary(reply["mission"]["mission_id"])
                self.assertEqual(summary["calls"], 1)
                self.assertEqual(summary["input_tokens"], 5)
                self.assertEqual(summary["output_tokens"], 3)
                public = assistant.public_config()
                encoded = json.dumps(public)
                self.assertNotIn("test-secret", encoded)
                self.assertEqual(public["profiles"][0]["credential_env_ref"], "COGNITIVE_TEST_KEY")
            finally:
                broker.close()

    def test_failure_diagnosis_reaches_agnes_with_the_mission_identity(self):
        class DiagnosticProvider:
            def __init__(self):
                self.calls = 0

            def interpret(self, *_args, **_kwargs):
                self.calls += 1
                return {
                    "cause_category": "quality",
                    "cause": "a verificação falhou",
                    "recoverable": True,
                    "next_action": "correct",
                    "alternative": "corrigir somente a etapa defeituosa",
                }

        with TemporaryDirectory() as directory:
            assistant, broker = self.make_assistant(Path(directory))
            provider = DiagnosticProvider()
            assistant.providers.build_provider = lambda **_kwargs: provider
            try:
                mission = broker.submit("diagnosticar um impedimento controlado", executor="codex")
                diagnosis = broker.diagnose_failure(mission["mission_id"], "execution")
                self.assertEqual("quality", diagnosis["cause_category"])
                self.assertEqual("correct", diagnosis["next_action"])
                self.assertEqual(1, provider.calls)
            finally:
                broker.close()

    def test_direct_cpk_key_is_generated_and_protected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            assistant = CognitiveAssistant(root, broker)
            key = "cpk-agnes-test-key"
            CognitiveProviderHandler.expected_key = key
            try:
                config = assistant.add_profile({
                    "name": "Agnes",
                    "adapter": "openai_chat",
                    "base_url": f"http://127.0.0.1:{self.server.server_port}/v1",
                    "model": "test-model",
                    "api_key": key,
                })
                self.assertEqual(config["profiles"][-1]["id"], "agnes")
                self.assertTrue(config["profiles"][-1]["credential_configured"])
                activation = assistant.save_test_activate_profile("agnes", {})
                self.assertEqual(activation["config"]["active_profile"], "agnes")
                self.assertTrue(activation["result"]["ok"])
                public = json.dumps(assistant.public_config())
                self.assertNotIn(key, public)
                self.assertNotIn(key, (root / "data" / "provider_profiles.json").read_text(encoding="utf-8"))
                self.assertNotIn(key, (root / "data" / "provider_secrets.json").read_text(encoding="utf-8"))
                self.assertEqual(CognitiveProviderHandler.last_auth, f"Bearer {key}")
            finally:
                broker.close()

    def test_save_test_activate_preserves_previous_profile_when_test_fails(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            assistant = CognitiveAssistant(root, broker)
            active = profile_template("local-active", "Perfil ativo", "simulated", "", "simulated")
            candidate = profile_template("candidate", "Perfil candidato", "openai_chat", f"http://127.0.0.1:{self.server.server_port}/v1", "test-model", "MISSING_CREDENTIAL")
            try:
                assistant.providers.add_profile(active)
                assistant.providers.add_profile(candidate)
                assistant.providers.select_active("local-active")
                with self.assertRaises(ProviderError):
                    assistant.save_test_activate_profile("candidate", {})
                self.assertEqual(assistant.public_config()["active_profile"], "local-active")
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
