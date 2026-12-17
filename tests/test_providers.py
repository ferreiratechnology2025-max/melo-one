from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from control_os.database import MissionStore
from control_os.provider import OpenAIChatProvider, ProviderError
from control_os.provider_manager import ProviderManager, profile_template


class LocalOpenAIHandler(BaseHTTPRequestHandler):
    mode = "ok"
    expected_key = "test-secret"
    last_auth = None
    calls = 0
    last_payload = None

    def log_message(self, *_args):
        return

    def _send(self, status: int, payload, content_type: str = "application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth_ok(self):
        LocalOpenAIHandler.last_auth = self.headers.get("Authorization")
        return LocalOpenAIHandler.last_auth == f"Bearer {LocalOpenAIHandler.expected_key}"

    def do_GET(self):
        if not self._auth_ok():
            self._send(401, {"error": {"message": "unauthorized"}})
        elif self.path.endswith("/models"):
            self._send(200, {"data": [{"id": "test-model", "owned_by": "local"}]})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        if not self._auth_ok():
            self._send(401, {"error": {"message": "unauthorized"}})
            return
        LocalOpenAIHandler.calls += 1
        length = int(self.headers.get("Content-Length", "0"))
        LocalOpenAIHandler.last_payload = json.loads(self.rfile.read(length))
        if LocalOpenAIHandler.mode == "rate":
            self._send(429, {"error": {"message": "rate limited"}})
        elif LocalOpenAIHandler.mode == "invalid":
            self._send(200, b"not-json", "text/plain")
        else:
            invalid_content = LocalOpenAIHandler.mode == "invalid_content" or (LocalOpenAIHandler.mode == "invalid_content_once" and LocalOpenAIHandler.calls == 1)
            content = "not a JSON object" if invalid_content else json.dumps({"capability_id": "artifact.create", "arguments": {}, "rationale": "local test"})
            self._send(200, {"choices": [{"finish_reason": "stop", "message": {"content": content}}], "usage": {"prompt_tokens": 12, "completion_tokens": 7, "cost": 0.12}})


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), LocalOpenAIHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        LocalOpenAIHandler.mode = "ok"
        LocalOpenAIHandler.expected_key = "test-secret"
        LocalOpenAIHandler.calls = 0
        LocalOpenAIHandler.last_payload = None
        os.environ["NUCLEO_TEST_PROVIDER_KEY"] = "test-secret"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        os.environ.pop("NUCLEO_TEST_PROVIDER_KEY", None)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def test_openai_compatible_adapter_and_usage(self):
        with TemporaryDirectory() as name:
            store = MissionStore.create(Path(name) / "db.sqlite")
            manager = ProviderManager(Path(name) / "providers.json", store)
            profile = profile_template("local-openai", "Local OpenAI-compatible", "openai_chat", self.base_url, "test-model", "NUCLEO_TEST_PROVIDER_KEY")
            manager.add_profile(profile)
            manager.select_active(profile["id"])
            self.assertEqual(manager.discover_models(profile["id"])[0]["id"], "test-model")
            provider = manager.build_provider()
            plan = provider.plan("make a plan", [], [])
            self.assertEqual(plan["capability_id"], "artifact.create")
            self.assertEqual(LocalOpenAIHandler.last_auth, "Bearer test-secret")
            usage = manager.usage()
            self.assertEqual(usage[-1]["input_tokens"], 12)
            self.assertEqual(usage[-1]["output_tokens"], 7)
            safe = json.dumps(manager.list_profiles())
            self.assertNotIn("test-secret", safe)
            store.close()

    def test_provider_call_recorder_preserves_reported_cost_without_secret(self):
        with TemporaryDirectory() as name:
            records = []
            manager = ProviderManager(Path(name) / "providers.json", call_recorder=records.append)
            profile = profile_template("local-openai", "Local OpenAI-compatible", "openai_chat", self.base_url, "test-model", "NUCLEO_TEST_PROVIDER_KEY")
            manager.add_profile(profile)
            manager.select_active(profile["id"])
            manager.build_provider(context={"mission_id": "mission_test", "correlation_id": "turn_test"}).plan("make a plan", [], [])
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["mission_id"], "mission_test")
            self.assertEqual(records[0]["billing_mode"], "api")
            self.assertEqual(records[0]["reported_cost"], 0.12)
            self.assertNotIn("test-secret", json.dumps(records))

    def test_authentication_invalid_json_and_rate_limit_are_structured(self):
        provider = OpenAIChatProvider("test-model", self.base_url, "NUCLEO_TEST_PROVIDER_KEY", timeout=2)
        os.environ["NUCLEO_TEST_PROVIDER_KEY"] = "wrong"
        with self.assertRaises(ProviderError) as auth_error:
            provider.test_connection()
        self.assertEqual(auth_error.exception.code, "authentication")
        self.assertNotIn("wrong", str(auth_error.exception))
        os.environ["NUCLEO_TEST_PROVIDER_KEY"] = "test-secret"
        LocalOpenAIHandler.mode = "invalid"
        with self.assertRaises(ProviderError) as invalid_error:
            provider.plan("x", [], [])
        self.assertEqual(invalid_error.exception.code, "invalid_json")
        LocalOpenAIHandler.mode = "rate"
        with self.assertRaises(ProviderError) as rate_error:
            provider.plan("x", [], [])
        self.assertEqual(rate_error.exception.code, "rate_limit")
        self.assertTrue(rate_error.exception.retryable)

    def test_invalid_json_content_retries_once_without_changing_contract(self):
        provider = OpenAIChatProvider("test-model", self.base_url, "NUCLEO_TEST_PROVIDER_KEY", timeout=2)
        LocalOpenAIHandler.mode = "invalid_content_once"

        result = provider.interpret("Return only JSON.", [{"role": "user", "content": "delegate this work"}])

        self.assertEqual(result["capability_id"], "artifact.create")
        self.assertEqual(LocalOpenAIHandler.calls, 2)
        self.assertEqual(
            set(LocalOpenAIHandler.last_payload),
            {"model", "temperature", "max_tokens", "messages"},
        )
        self.assertNotIn("response_format", LocalOpenAIHandler.last_payload)
        self.assertNotIn("tools", LocalOpenAIHandler.last_payload)
        self.assertNotIn("tool_choice", LocalOpenAIHandler.last_payload)

    def test_invalid_json_content_remains_rejected_after_bounded_retry(self):
        provider = OpenAIChatProvider("test-model", self.base_url, "NUCLEO_TEST_PROVIDER_KEY", timeout=2)
        LocalOpenAIHandler.mode = "invalid_content"
        LocalOpenAIHandler.calls = 0

        with self.assertRaises(ProviderError) as invalid_error:
            provider.interpret("Return only JSON.", [{"role": "user", "content": "delegate this work"}])

        self.assertEqual(invalid_error.exception.code, "invalid_json")
        self.assertEqual(LocalOpenAIHandler.calls, 2)

    def test_profile_validation_rejects_remote_http_and_context_overflow(self):
        with TemporaryDirectory() as name:
            manager = ProviderManager(Path(name) / "providers.json")
            bad = profile_template("remote", "Remote", "openai_chat", "http://remote.example/v1", "x", "KEY")
            with self.assertRaises(ValueError):
                manager.add_profile(bad)
        provider = OpenAIChatProvider("test-model", self.base_url, "NUCLEO_TEST_PROVIDER_KEY", context_limit=10, max_output_tokens=8)
        with self.assertRaises(ProviderError) as context_error:
            provider.plan("a request that is deliberately too long", [], [])
        self.assertEqual(context_error.exception.code, "context_limit")


if __name__ == "__main__":
    unittest.main()
