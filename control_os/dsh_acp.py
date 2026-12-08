from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping


DSH_022_RC5_TOOL_PLUGIN_IDS = (
    "tool-agent-team",
    "tool-bash",
    "tool-executor-native",
    "tool-executor-ptc",
    "tool-fs",
    "tool-fs-search",
    "tool-goal",
    "tool-jobs",
    "tool-plugin-manager",
    "tool-pwsh",
    "tool-result-pruner",
    "tool-skill",
    "tool-subagent",
    "tool-subagent-control",
    "tool-subagent-fork",
    "tool-todo",
    "tool-web",
    "tool-workflow",
    "tool-working-directory",
)


def build_dsh_tool_overlay(allowed_tool_ids: tuple[str, ...] = ()) -> str:
    """Build a DSH 0.2.2-rc.5 patch that disables every non-allowlisted tool plugin."""
    allowed = set(allowed_tool_ids)
    unknown = allowed - set(DSH_022_RC5_TOOL_PLUGIN_IDS)
    if unknown:
        raise ValueError(f"unknown DSH tool plugin IDs: {', '.join(sorted(unknown))}")
    disabled = sorted(set(DSH_022_RC5_TOOL_PLUGIN_IDS) - allowed)
    return "".join(f"- id: {plugin_id}\n  disabled: true\n" for plugin_id in disabled)


def _overlay_disabled_tool_ids(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    entries = re.finditer(
        r"(?m)^-\s+id:\s*([A-Za-z0-9_.-]+)\s*\r?\n((?:[ \t]+.*(?:\r?\n|$))*)",
        text,
    )
    disabled: set[str] = set()
    for entry in entries:
        plugin_id, body = entry.group(1), entry.group(2)
        if plugin_id.startswith("tool-") and re.search(r"(?m)^[ \t]+disabled:\s*true\s*$", body):
            disabled.add(plugin_id)
    return disabled


class ACPError(RuntimeError):
    """Base error for the ACP transport and executor."""


class ACPProtocolError(ACPError):
    """The peer violated the JSON-RPC/NDJSON transport contract."""


class ACPRemoteError(ACPError):
    def __init__(self, method: str, error: dict[str, Any]):
        self.method = method
        self.error = error
        super().__init__(f"ACP method {method!r} failed: {error.get('code')}: {error.get('message')}")


class ACPRequestTimeout(ACPError):
    def __init__(self, method: str, request_id: int, request_sent: bool):
        self.method = method
        self.request_id = request_id
        self.request_sent = request_sent
        self.ambiguous = request_sent
        super().__init__(f"ACP request {method!r} timed out (id={request_id}, sent={request_sent})")


@dataclass(frozen=True)
class DshAcpConfig:
    """Immutable launch policy. Secret values are intentionally excluded from repr."""

    command_prefix: tuple[str, ...]
    profile: str
    workspace: Path
    overlay_path: Path | None = None
    expected_overlay_sha256: str | None = None
    expected_provider: str | None = None
    expected_model: str | None = None
    expected_dsh_version: str | None = None
    app_asar_path: Path | None = None
    expected_app_asar_sha256: str | None = None
    mcp_servers: tuple[dict[str, Any], ...] = ()
    tool_allowlist: tuple[str, ...] = ()
    allow_unpatched_profile: bool = False
    environment_allowlist: tuple[str, ...] = ("OLLAMA_API_KEY", "DSH_PERMISSION_MODE")
    env_overrides: Mapping[str, str] = field(default_factory=dict, repr=False)
    telemetry_disabled: bool = True
    request_timeout_seconds: float = 30.0
    version_timeout_seconds: float = 10.0
    process_exit_timeout_seconds: float = 10.0
    max_message_bytes: int = 4_000_000

    def validate(self) -> None:
        if not self.command_prefix or not self.command_prefix[0].strip():
            raise ValueError("command_prefix must contain an executable")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", self.profile):
            raise ValueError("profile contains unsupported characters")
        if self.request_timeout_seconds <= 0 or self.version_timeout_seconds <= 0 or self.process_exit_timeout_seconds <= 0:
            raise ValueError("timeouts must be positive")
        if self.max_message_bytes <= 0:
            raise ValueError("max_message_bytes must be positive")
        if not self.workspace.is_absolute():
            raise ValueError("workspace must be an absolute path")
        if self.overlay_path is not None:
            if not self.overlay_path.is_file():
                raise FileNotFoundError(f"overlay not found: {self.overlay_path}")
            actual = hashlib.sha256(self.overlay_path.read_bytes()).hexdigest().upper()
            if self.expected_overlay_sha256 and actual != self.expected_overlay_sha256.upper():
                raise ValueError("overlay SHA-256 does not match the approved fingerprint")
        elif self.expected_overlay_sha256:
            raise ValueError("expected overlay hash supplied without an overlay")
        if not isinstance(self.mcp_servers, tuple):
            raise ValueError("mcp_servers must be an immutable tuple")
        if self.mcp_servers:
            raise ValueError("MCP servers are disabled in this integration stage")
        if not isinstance(self.tool_allowlist, tuple):
            raise ValueError("tool_allowlist must be an immutable tuple")
        if not all(isinstance(item, str) and item for item in self.tool_allowlist):
            raise ValueError("tool_allowlist must contain non-empty string IDs")
        if len(self.tool_allowlist) != len(set(self.tool_allowlist)):
            raise ValueError("tool_allowlist contains duplicate IDs")
        unknown_tools = set(self.tool_allowlist) - set(DSH_022_RC5_TOOL_PLUGIN_IDS)
        if unknown_tools:
            raise ValueError(f"unknown DSH tool plugin IDs: {', '.join(sorted(unknown_tools))}")
        if not self.allow_unpatched_profile:
            if not self.expected_dsh_version or not self.expected_provider or not self.expected_model:
                raise ValueError("production DSH config requires exact version, provider, and model")
            if self.app_asar_path is None or not self.expected_app_asar_sha256:
                raise ValueError("production DSH config requires the pinned app.asar path and SHA-256")
            if not self.app_asar_path.is_file():
                raise FileNotFoundError(f"DSH app.asar not found: {self.app_asar_path}")
            actual_app_hash = hashlib.sha256(self.app_asar_path.read_bytes()).hexdigest().upper()
            if actual_app_hash != self.expected_app_asar_sha256.upper():
                raise ValueError("DSH app.asar SHA-256 does not match the approved runtime")
            if self.overlay_path is None or not self.expected_overlay_sha256:
                raise ValueError("production DSH config requires a hashed per-mission overlay")
            expected_disabled = set(DSH_022_RC5_TOOL_PLUGIN_IDS) - set(self.tool_allowlist)
            actual_disabled = _overlay_disabled_tool_ids(self.overlay_path)
            if actual_disabled != expected_disabled:
                raise ValueError("overlay does not disable exactly the non-allowlisted DSH tool plugins")
        if not isinstance(self.env_overrides, Mapping):
            raise ValueError("env_overrides must be a mapping")
        if not isinstance(self.environment_allowlist, tuple):
            raise ValueError("environment_allowlist must be an immutable tuple")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) for key in self.environment_allowlist):
            raise ValueError("environment_allowlist contains an invalid variable name")
        if set(self.env_overrides) - set(self.environment_allowlist):
            raise ValueError("env_overrides contains a variable not present in environment_allowlist")

    @property
    def overlay_sha256(self) -> str | None:
        if self.overlay_path is None:
            return None
        return hashlib.sha256(self.overlay_path.read_bytes()).hexdigest().upper()


class ACPTransport:
    """Threaded JSON-RPC/NDJSON transport; reader threads never touch SQLite."""

    _EOF = object()

    def __init__(self, process: subprocess.Popen[str], max_message_bytes: int = 4_000_000):
        self.process = process
        self.max_message_bytes = max_message_bytes
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, queue.Queue[Any]] = {}
        self._next_id = 0
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._server_requests: queue.Queue[dict[str, Any]] = queue.Queue()
        self._orphan_responses: queue.Queue[dict[str, Any]] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=2000)
        self._stderr_lock = threading.Lock()
        self._fatal: ACPProtocolError | None = None
        self._closed = threading.Event()
        self._stdout_thread = threading.Thread(target=self._read_stdout, name="dsh-acp-stdout", daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, name="dsh-acp-stderr", daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    @property
    def pid(self) -> int | None:
        return self.process.pid

    @property
    def returncode(self) -> int | None:
        return self.process.poll()

    @property
    def stderr_lines(self) -> list[str]:
        with self._stderr_lock:
            return list(self._stderr)

    def _fail(self, error: ACPProtocolError) -> None:
        self._fatal = error
        self._closed.set()
        with self._pending_lock:
            pending = list(self._pending.values())
        for response_queue in pending:
            try:
                response_queue.put_nowait(error)
            except queue.Full:
                pass

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                encoded = line.encode("utf-8", errors="replace")
                if len(encoded) > self.max_message_bytes:
                    raise ACPProtocolError("ACP message exceeded configured byte limit")
                try:
                    message = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ACPProtocolError("stdout contained non-JSON data; ACP stdout must be protocol-only") from exc
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise ACPProtocolError("invalid JSON-RPC 2.0 message")
                if "method" in message:
                    if "id" in message:
                        self._server_requests.put(message)
                    else:
                        self._events.put(message)
                    continue
                if "id" in message:
                    with self._pending_lock:
                        response_queue = self._pending.get(message["id"])
                    if response_queue is None:
                        self._orphan_responses.put(message)
                    else:
                        response_queue.put(message)
                    continue
                raise ACPProtocolError("JSON-RPC message has neither method nor id")
        except Exception as exc:
            if isinstance(exc, ACPProtocolError):
                self._fail(exc)
            else:
                self._fail(ACPProtocolError(f"ACP stdout reader failed: {type(exc).__name__}"))
        finally:
            self._closed.set()
            with self._pending_lock:
                pending = list(self._pending.values())
            for response_queue in pending:
                try:
                    response_queue.put_nowait(self._EOF)
                except queue.Full:
                    pass

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        try:
            for line in self.process.stderr:
                with self._stderr_lock:
                    self._stderr.append(line.rstrip("\r\n"))
        except Exception:
            # stderr is diagnostic only and must never contaminate the ACP channel.
            return

    def _send(self, message: dict[str, Any]) -> None:
        if self.process.poll() is not None:
            raise ACPProtocolError(f"ACP process is not running (exit={self.process.returncode})")
        assert self.process.stdin is not None
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        if len(data.encode("utf-8")) > self.max_message_bytes:
            raise ACPProtocolError("outgoing ACP message exceeded configured byte limit")
        with self._write_lock:
            try:
                self.process.stdin.write(data)
                self.process.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise ACPProtocolError("failed to write to ACP stdin") from exc

    def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> dict[str, Any]:
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        with self._pending_lock:
            self._next_id += 1
            request_id = self._next_id
            response_queue: queue.Queue[Any] = queue.Queue(maxsize=1)
            self._pending[request_id] = response_queue
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        sent = False
        try:
            self._send(message)
            sent = True
            try:
                response = response_queue.get(timeout=timeout)
            except queue.Empty as exc:
                raise ACPRequestTimeout(method, request_id, request_sent=sent) from exc
            if response is self._EOF:
                if self._fatal:
                    raise self._fatal
                raise ACPProtocolError(f"ACP stdout closed while waiting for {method!r}")
            if isinstance(response, Exception):
                raise response
            if response.get("id") != request_id:
                raise ACPProtocolError("JSON-RPC response ID mismatch")
            if "error" in response:
                raise ACPRemoteError(method, response["error"])
            if "result" not in response:
                raise ACPProtocolError("JSON-RPC response has no result")
            result = response["result"]
            if not isinstance(result, dict):
                raise ACPProtocolError("ACP result must be an object")
            return result
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def next_event(self, timeout: float | None = None) -> dict[str, Any]:
        try:
            return self._events.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("no ACP event arrived before timeout") from exc

    def drain_events(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            try:
                items.append(self._events.get_nowait())
            except queue.Empty:
                return items

    def next_server_request(self, timeout: float | None = None) -> dict[str, Any]:
        try:
            return self._server_requests.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("no ACP server request arrived before timeout") from exc

    def respond(self, request_id: int | str, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None) -> None:
        if (result is None) == (error is None):
            raise ValueError("provide exactly one of result or error")
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result
        self._send(message)

    def orphan_responses(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            try:
                items.append(self._orphan_responses.get_nowait())
            except queue.Empty:
                return items

    def close_transport(self, timeout: float = 10.0) -> int:
        if self.process.stdin and not self.process.stdin.closed:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            code = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._terminate_tree()
            code = self.process.wait(timeout=5)
        self._stdout_thread.join(timeout=2)
        self._stderr_thread.join(timeout=2)
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass
        return int(code)

    def _terminate_tree(self) -> None:
        if os.name == "nt":
            try:
                result = subprocess.run(
                    ["taskkill.exe", "/PID", str(self.process.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                if result.returncode == 0:
                    return
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            self.process.kill()
        except OSError:
            pass


class DshAcpExecutor:
    """Stateful DSH ACP adapter. It transports work; policy remains in Control OS."""

    def __init__(self, config: DshAcpConfig):
        config.validate()
        self.config = config
        self.process: subprocess.Popen[str] | None = None
        self.transport: ACPTransport | None = None
        self.agent_info: dict[str, Any] | None = None
        self.agent_capabilities: dict[str, Any] = {}
        self.session_id: str | None = None
        self.model_selection: tuple[str, str] | None = None

    def _child_environment(self) -> dict[str, str]:
        keys = (
            "SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "USERPROFILE",
            "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "COMSPEC", "HOME",
        )
        env = {key: os.environ[key] for key in keys if key in os.environ}
        for key, value in self.config.env_overrides.items():
            env[key] = str(value)
        if self.config.telemetry_disabled:
            env["DSH_TELEMETRY_DISABLED"] = "1"
        return env

    def _verify_cli_version(self) -> None:
        expected = self.config.expected_dsh_version
        if not expected:
            return
        completed = subprocess.run(
            [*self.config.command_prefix, "--version"],
            cwd=str(self.config.workspace),
            env=self._child_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.config.version_timeout_seconds,
            check=False,
            shell=False,
        )
        reported = (completed.stdout + "\n" + completed.stderr).strip()
        version_pattern = rf"(?<![A-Za-z0-9.+-]){re.escape(expected)}(?![A-Za-z0-9.+-])"
        if completed.returncode != 0 or not re.search(version_pattern, reported):
            raise ACPProtocolError("DSH CLI version does not match the approved version")

    def start(self) -> int:
        if self.process is not None:
            raise ACPError("executor process has already been started")
        self.config.validate()
        self.config.workspace.mkdir(parents=True, exist_ok=True)
        self._verify_cli_version()
        command = [*self.config.command_prefix, "--profile", self.config.profile]
        if self.config.overlay_path is not None:
            command.extend(["--patch", str(self.config.overlay_path)])
        self.process = subprocess.Popen(
            command,
            cwd=str(self.config.workspace),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._child_environment(),
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        self.transport = ACPTransport(self.process, self.config.max_message_bytes)
        return int(self.process.pid)

    def initialize(self, client_name: str = "control-os", client_version: str = "0.1.0") -> dict[str, Any]:
        transport = self._require_transport()
        result = transport.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": client_name, "version": client_version},
            },
            timeout=self.config.request_timeout_seconds,
        )
        if result.get("protocolVersion") != 1:
            raise ACPProtocolError("DSH negotiated an unsupported ACP protocol version")
        self.agent_info = result.get("agentInfo") or {}
        self.agent_capabilities = result.get("agentCapabilities") or {}
        if self.agent_info.get("name") != "deepseek-harness-acp":
            raise ACPProtocolError("unexpected ACP agent identity")
        return result

    def new_session(self) -> dict[str, Any]:
        transport = self._require_transport()
        result = transport.request(
            "session/new",
            {"cwd": str(self.config.workspace), "mcpServers": list(self.config.mcp_servers)},
            timeout=self.config.request_timeout_seconds,
        )
        session_id = result.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise ACPProtocolError("session/new did not return a sessionId")
        self.session_id = session_id
        selection = self._read_model_selection(result.get("configOptions", []))
        try:
            self._verify_model_selection(selection)
        except ACPProtocolError:
            # A newly created but mismatched session must not be left running.
            try:
                transport.request(
                    "session/close",
                    {"sessionId": session_id},
                    timeout=self.config.request_timeout_seconds,
                )
            finally:
                self.session_id = None
            raise
        self.model_selection = selection
        return result

    def list_sessions(self) -> dict[str, Any]:
        transport = self._require_transport()
        return transport.request(
            "session/list",
            {"cwd": str(self.config.workspace)},
            timeout=self.config.request_timeout_seconds,
        )

    def resume_session(self, session_id: str) -> dict[str, Any]:
        if not session_id:
            raise ValueError("session_id is required")
        transport = self._require_transport()
        result = transport.request(
            "session/resume",
            {"sessionId": session_id, "cwd": str(self.config.workspace), "mcpServers": list(self.config.mcp_servers)},
            timeout=self.config.request_timeout_seconds,
        )
        self.session_id = session_id
        selection = self._read_model_selection(result.get("configOptions", []))
        self.model_selection = selection
        self._verify_model_selection(selection)
        # DSH resume restores session identity/configuration; it does not replay the transcript.
        result = dict(result)
        result["transcript_replayed"] = False
        return result

    @staticmethod
    def _read_model_selection(options: list[dict[str, Any]]) -> tuple[str, str] | None:
        option = next((item for item in options if item.get("id") == "model"), None)
        if option is None:
            return None
        value = option.get("currentValue")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                return None
        if isinstance(value, list) and len(value) == 2:
            return str(value[0]), str(value[1])
        return None

    def _verify_model_selection(self, selection: tuple[str, str] | None) -> None:
        if self.config.expected_provider and (selection is None or selection[0] != self.config.expected_provider):
            raise ACPProtocolError("effective ACP provider does not match the approved provider")
        if self.config.expected_model and (selection is None or selection[1] != self.config.expected_model):
            raise ACPProtocolError("effective ACP model does not match the approved model")

    def prompt(self, prompt_text: str, timeout: float | None = None) -> dict[str, Any]:
        if not self.session_id:
            raise ACPError("create or resume an ACP session before sending a prompt")
        if not prompt_text.strip():
            raise ValueError("prompt must not be empty")
        transport = self._require_transport()
        effective_timeout = self.config.request_timeout_seconds if timeout is None else timeout
        return transport.request(
            "session/prompt",
            {"sessionId": self.session_id, "prompt": [{"type": "text", "text": prompt_text}]},
            timeout=effective_timeout,
        )

    def cancel(self) -> None:
        if not self.session_id:
            raise ACPError("there is no active ACP session")
        self._require_transport().notify("session/cancel", {"sessionId": self.session_id})

    def close_session(self) -> dict[str, Any]:
        if not self.session_id:
            raise ACPError("there is no active ACP session")
        result = self._require_transport().request(
            "session/close",
            {"sessionId": self.session_id},
            timeout=self.config.request_timeout_seconds,
        )
        self.session_id = None
        return result

    def next_event(self, timeout: float | None = None) -> dict[str, Any]:
        return self._require_transport().next_event(timeout)

    def drain_events(self) -> list[dict[str, Any]]:
        return self._require_transport().drain_events()

    def next_server_request(self, timeout: float | None = None) -> dict[str, Any]:
        return self._require_transport().next_server_request(timeout)

    def respond_to_server_request(self, request_id: int | str, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None) -> None:
        self._require_transport().respond(request_id, result=result, error=error)

    def close_transport(self) -> int:
        if self.transport is None:
            return self.process.returncode if self.process is not None and self.process.returncode is not None else 0
        code = self.transport.close_transport(self.config.process_exit_timeout_seconds)
        self.transport = None
        self.process = None
        return code

    def _require_transport(self) -> ACPTransport:
        if self.transport is None:
            raise ACPError("ACP process is not started")
        return self.transport
