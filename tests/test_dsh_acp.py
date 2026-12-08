from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from control_os.executors import AgentExecutor
from control_os.dsh_acp import (
    ACPProtocolError,
    ACPRequestTimeout,
    ACPTransport,
    DshAcpConfig,
    DshAcpExecutor,
    build_dsh_tool_overlay,
)


FAKE_SERVER = r'''
import json, os, sys, time, threading

if "--version" in sys.argv:
    print("0.2.2-rc.5")
    raise SystemExit(0)

send_lock = threading.Lock()
mode = os.environ.get("FAKE_ACP_MODE", "normal")
model = os.environ.get("FAKE_ACP_MODEL", "qwen3:8b")

def send(value):
    with send_lock:
        sys.stdout.write(json.dumps(value) + "\n")
        sys.stdout.flush()

def delayed_response(request_id, value, delay):
    time.sleep(delay)
    send({"jsonrpc":"2.0","id":request_id,"result":{"value":value}})

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    request_id = message.get("id")
    params = message.get("params", {})
    if method == "initialize":
        if mode == "permission":
            send({"jsonrpc":"2.0","id":700,"method":"session/request_permission","params":{"sessionId":"fake-session","options":[]}})
        send({"jsonrpc":"2.0","id":request_id,"result":{"protocolVersion":1,"agentInfo":{"name":"deepseek-harness-acp","version":"fake"},"agentCapabilities":{"sessionCapabilities":{"close":{},"list":{},"resume":{}}}}})
    elif method == "session/new":
        send({"jsonrpc":"2.0","id":request_id,"result":{"sessionId":"fake-session","configOptions":[{"id":"model","currentValue":json.dumps(["ollama-local",model])}]}})
    elif method == "session/list":
        send({"jsonrpc":"2.0","id":request_id,"result":{"sessions":[{"sessionId":"fake-session","cwd":os.getcwd()}]}})
    elif method == "session/resume":
        send({"jsonrpc":"2.0","id":request_id,"result":{"configOptions":[{"id":"model","currentValue":json.dumps(["ollama-local",model])}]}})
    elif method == "session/prompt":
        if mode == "timeout":
            continue
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"fake-session","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"Resposta simulada"}}}})
        send({"jsonrpc":"2.0","id":request_id,"result":{"stopReason":"end_turn"}})
    elif method == "session/cancel":
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"fake-session","update":{"sessionUpdate":"cancel_received"}}})
    elif method == "session/close":
        send({"jsonrpc":"2.0","id":request_id,"result":{}})
    elif method == "env-check":
        send({"jsonrpc":"2.0","id":request_id,"result":{"telemetry":os.environ.get("DSH_TELEMETRY_DISABLED"),"leaked":os.environ.get("FAKE_PARENT_SECRET")}})
    elif method == "slow-a":
        threading.Thread(target=delayed_response,args=(request_id,"a",0.20),daemon=True).start()
    elif method == "fast-b":
        threading.Thread(target=delayed_response,args=(request_id,"b",0.01),daemon=True).start()
    elif method is None and request_id == 700:
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"fake-session","update":{"sessionUpdate":"permission_response_seen"}}})
    else:
        send({"jsonrpc":"2.0","id":request_id,"result":{}})
'''


CANCEL_SERVER = r'''
import json, sys, threading, time

cancelled = threading.Event()
send_lock = threading.Lock()

def send(value):
    with send_lock:
        sys.stdout.write(json.dumps(value) + "\n")
        sys.stdout.flush()

def prompt_worker(request_id):
    send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"fake-session","update":{"sessionUpdate":"agent_thought_chunk","content":{"type":"text","text":"prompt_started"}}}})
    cancelled.wait(5)
    send({"jsonrpc":"2.0","id":request_id,"result":{"stopReason":"cancelled" if cancelled.is_set() else "end_turn"}})

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        send({"jsonrpc":"2.0","id":request_id,"result":{"protocolVersion":1,"agentInfo":{"name":"deepseek-harness-acp","version":"fake"},"agentCapabilities":{}}})
    elif method == "session/new":
        send({"jsonrpc":"2.0","id":request_id,"result":{"sessionId":"fake-session","configOptions":[{"id":"model","currentValue":json.dumps(["ollama-local","qwen3:8b"])}]}})
    elif method == "session/prompt":
        threading.Thread(target=prompt_worker,args=(request_id,),daemon=True).start()
    elif method == "session/cancel":
        cancelled.set()
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"fake-session","update":{"sessionUpdate":"cancel_received"}}})
    elif method == "session/close":
        send({"jsonrpc":"2.0","id":request_id,"result":{}})
'''


class DshAcpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.server = self.root / "fake_acp.py"
        self.server.write_text(FAKE_SERVER, encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def make_app_asar(self):
        path = self.root / "app.asar"
        path.write_bytes(b"fake pinned app.asar")
        return path, hashlib.sha256(path.read_bytes()).hexdigest().upper()

    def make_executor(self, **kwargs):
        env = kwargs.pop("env_overrides", {})
        server = kwargs.pop("server", self.server)
        config = DshAcpConfig(
            command_prefix=(sys.executable, str(server)),
            profile="control-os-test",
            workspace=self.workspace,
            expected_provider=kwargs.pop("expected_provider", "ollama-local"),
            expected_model=kwargs.pop("expected_model", "qwen3:8b"),
            expected_dsh_version=kwargs.pop("expected_dsh_version", None),
            allow_unpatched_profile=True,
            environment_allowlist=tuple(env.keys()),
            env_overrides=env,
            request_timeout_seconds=kwargs.pop("request_timeout_seconds", 1.0),
            process_exit_timeout_seconds=1.0,
            **kwargs,
        )
        return DshAcpExecutor(config)

    def test_cancel_inflight_prompt_returns_cancelled_stop_reason(self):
        cancel_server = self.root / "cancel_acp.py"
        cancel_server.write_text(CANCEL_SERVER, encoding="utf-8")
        executor = self.make_executor(server=cancel_server, request_timeout_seconds=3.0)
        result = {}
        errors = []
        try:
            executor.start()
            executor.initialize()
            executor.new_session()

            def run_prompt():
                try:
                    result.update(executor.prompt("Tarefa longa simulada.", timeout=3.0))
                except Exception as exc:
                    errors.append(exc)

            worker = threading.Thread(target=run_prompt)
            worker.start()
            started = executor.next_event(timeout=1.0)
            self.assertEqual(started["params"]["update"]["content"]["text"], "prompt_started")
            executor.cancel()
            worker.join(timeout=2.0)
            self.assertFalse(worker.is_alive())
            self.assertFalse(errors)
            self.assertEqual(result.get("stopReason"), "cancelled")
            cancelled_event = executor.next_event(timeout=1.0)
            self.assertEqual(cancelled_event["params"]["update"]["sessionUpdate"], "cancel_received")
            executor.close_session()
        finally:
            executor.close_transport()

    def test_session_list_and_resume_do_not_claim_transcript_replay(self):
        executor = self.make_executor()
        try:
            executor.start()
            executor.initialize()
            executor.new_session()
            executor.close_session()
            listed = executor.list_sessions()
            self.assertEqual(listed["sessions"][0]["sessionId"], "fake-session")
            resumed = executor.resume_session("fake-session")
            self.assertFalse(resumed["transcript_replayed"])
            executor.close_session()
        finally:
            executor.close_transport()

    def test_full_lifecycle_events_cancel_close_and_eof(self):
        executor = self.make_executor()
        try:
            self.assertIsInstance(executor, AgentExecutor)
            pid = executor.start()
            self.assertGreater(pid, 0)
            init = executor.initialize()
            self.assertEqual(init["protocolVersion"], 1)
            created = executor.new_session()
            self.assertEqual(created["sessionId"], "fake-session")
            self.assertEqual(executor.model_selection, ("ollama-local", "qwen3:8b"))
            result = executor.prompt("Faça uma resposta curta.")
            self.assertEqual(result["stopReason"], "end_turn")
            events = executor.drain_events()
            self.assertEqual(events[0]["params"]["update"]["sessionUpdate"], "agent_message_chunk")
            executor.cancel()
            cancel_event = executor.next_event(timeout=1)
            self.assertEqual(cancel_event["params"]["update"]["sessionUpdate"], "cancel_received")
            self.assertEqual(executor.close_session(), {})
            self.assertEqual(executor.close_transport(), 0)
        finally:
            executor.close_transport()

    def test_provider_or_model_mismatch_blocks_session_use(self):
        executor = self.make_executor(env_overrides={"FAKE_ACP_MODEL": "different-model"})
        try:
            executor.start()
            executor.initialize()
            with self.assertRaises(ACPProtocolError):
                executor.new_session()
            # No prompt is sent after a mismatched effective model.
            self.assertIsNone(executor.model_selection)
        finally:
            executor.close_transport()

    def test_server_initiated_permission_request_is_not_auto_approved(self):
        executor = self.make_executor(env_overrides={"FAKE_ACP_MODE": "permission"})
        try:
            executor.start()
            executor.initialize()
            request = executor.next_server_request(timeout=1)
            self.assertEqual(request["method"], "session/request_permission")
            executor.respond_to_server_request(request["id"], error={"code": -32001, "message": "Denied by Control OS policy"})
            event = executor.next_event(timeout=1)
            self.assertEqual(event["params"]["update"]["sessionUpdate"], "permission_response_seen")
        finally:
            executor.close_transport()

    def test_concurrent_requests_are_correlated_by_jsonrpc_id(self):
        executor = self.make_executor()
        try:
            executor.start()
            transport = executor.transport
            results = {}
            errors = []

            def invoke(method):
                try:
                    results[method] = transport.request(method, {}, timeout=1)
                except Exception as exc:
                    errors.append(exc)

            a = threading.Thread(target=invoke, args=("slow-a",))
            b = threading.Thread(target=invoke, args=("fast-b",))
            a.start(); b.start(); a.join(); b.join()
            self.assertFalse(errors)
            self.assertEqual(results["slow-a"]["value"], "a")
            self.assertEqual(results["fast-b"]["value"], "b")
        finally:
            executor.close_transport()

    def test_prompt_timeout_is_explicitly_ambiguous_and_not_retried(self):
        executor = self.make_executor(env_overrides={"FAKE_ACP_MODE": "timeout"}, request_timeout_seconds=0.15)
        try:
            executor.start()
            executor.initialize()
            executor.new_session()
            with self.assertRaises(ACPRequestTimeout) as caught:
                executor.prompt("Tarefa de teste.", timeout=0.15)
            self.assertTrue(caught.exception.request_sent)
            self.assertTrue(caught.exception.ambiguous)
        finally:
            executor.close_transport()

    def test_stdout_non_json_is_a_protocol_error(self):
        bad_server = self.root / "bad_acp.py"
        bad_server.write_text("import sys\nprint('not-json', flush=True)\nfor line in sys.stdin: pass\n", encoding="utf-8")
        config = DshAcpConfig(
            command_prefix=(sys.executable, str(bad_server)),
            profile="control-os-test",
            workspace=self.workspace,
            allow_unpatched_profile=True,
            request_timeout_seconds=1,
        )
        executor = DshAcpExecutor(config)
        try:
            executor.start()
            with self.assertRaises(ACPProtocolError):
                executor.transport.request("initialize", {}, timeout=1)
        finally:
            executor.close_transport()

    def test_environment_is_reduced_and_telemetry_opt_out_is_process_local(self):
        os.environ["FAKE_PARENT_SECRET"] = "must-not-leak"
        executor = self.make_executor()
        try:
            executor.start()
            result = executor.transport.request("env-check", {}, timeout=1)
            self.assertEqual(result["telemetry"], "1")
            self.assertIsNone(result["leaked"])
        finally:
            executor.close_transport()
            os.environ.pop("FAKE_PARENT_SECRET", None)

    def test_cli_version_preflight_requires_exact_approved_version(self):
        executor = self.make_executor(expected_dsh_version="0.2.2-rc.5")
        try:
            executor.start()
            executor.initialize()
            executor.new_session()
            executor.close_session()
        finally:
            executor.close_transport()

        wrong = self.make_executor(expected_dsh_version="0.2.2")
        with self.assertRaises(ACPProtocolError):
            wrong.start()

    def test_no_tool_overlay_disables_every_known_dsh_tool_plugin(self):
        overlay = self.root / "no-tools.patch.yml"
        overlay.write_text(build_dsh_tool_overlay(), encoding="utf-8")
        digest = hashlib.sha256(overlay.read_bytes()).hexdigest().upper()
        app_asar, app_hash = self.make_app_asar()
        config = DshAcpConfig(
            command_prefix=(sys.executable, str(self.server)),
            profile="control-os-local",
            workspace=self.workspace,
            overlay_path=overlay,
            expected_overlay_sha256=digest,
            expected_provider="ollama-local",
            expected_model="qwen3:8b",
            expected_dsh_version="0.2.2-rc.5",
            app_asar_path=app_asar,
            expected_app_asar_sha256=app_hash,
        )
        executor = DshAcpExecutor(config)
        self.assertEqual(executor.config.tool_allowlist, ())

    def test_allowlisted_tool_overlay_disables_every_other_known_tool(self):
        overlay = self.root / "one-tool.patch.yml"
        overlay.write_text(build_dsh_tool_overlay(("tool-fs",)), encoding="utf-8")
        digest = hashlib.sha256(overlay.read_bytes()).hexdigest().upper()
        app_asar, app_hash = self.make_app_asar()
        config = DshAcpConfig(
            command_prefix=(sys.executable, str(self.server)),
            profile="control-os-local",
            workspace=self.workspace,
            overlay_path=overlay,
            expected_overlay_sha256=digest,
            expected_provider="ollama-local",
            expected_model="qwen3:8b",
            expected_dsh_version="0.2.2-rc.5",
            app_asar_path=app_asar,
            expected_app_asar_sha256=app_hash,
            tool_allowlist=("tool-fs",),
        )
        DshAcpExecutor(config)
        with self.assertRaises(ValueError):
            build_dsh_tool_overlay(("tool-unknown",))

    def test_production_config_rejects_incomplete_or_mcp_enabled_profile(self):
        with self.assertRaises(ValueError):
            DshAcpExecutor(DshAcpConfig(
                command_prefix=(sys.executable, str(self.server)),
                profile="control-os-local",
                workspace=self.workspace,
            ))
        overlay = self.root / "no-tools.patch.yml"
        overlay.write_text(build_dsh_tool_overlay(), encoding="utf-8")
        digest = hashlib.sha256(overlay.read_bytes()).hexdigest().upper()
        app_asar, app_hash = self.make_app_asar()
        with self.assertRaises(ValueError):
            DshAcpExecutor(DshAcpConfig(
                command_prefix=(sys.executable, str(self.server)),
                profile="control-os-local",
                workspace=self.workspace,
                overlay_path=overlay,
                expected_overlay_sha256=digest,
                expected_provider="ollama-local",
                expected_model="qwen3:8b",
                expected_dsh_version="0.2.2-rc.5",
                app_asar_path=app_asar,
                expected_app_asar_sha256=app_hash,
                mcp_servers=({"name": "not-enabled"},),
            ))

    def test_environment_override_requires_explicit_allowlist(self):
        config = DshAcpConfig(
            command_prefix=(sys.executable, str(self.server)),
            profile="control-os-test",
            workspace=self.workspace,
            allow_unpatched_profile=True,
            environment_allowlist=(),
            env_overrides={"DEEPSEEK_API_KEY": "not-allowed"},
        )
        with self.assertRaises(ValueError):
            DshAcpExecutor(config)

    def test_overlay_hash_is_checked_before_process_start(self):
        overlay = self.root / "overlay.yml"
        overlay.write_text("- id: tool-skill\n  disabled: true\n", encoding="utf-8")
        config = DshAcpConfig(
            command_prefix=(sys.executable, str(self.server)),
            profile="control-os-test",
            workspace=self.workspace,
            allow_unpatched_profile=True,
            overlay_path=overlay,
            expected_overlay_sha256="0" * 64,
        )
        with self.assertRaises(ValueError):
            DshAcpExecutor(config)


if __name__ == "__main__":
    unittest.main()
