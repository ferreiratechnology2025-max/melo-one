from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping


class HermesError(RuntimeError):
    """Base error for the native Hermes programmatic adapter."""


class HermesProcessEnded(HermesError):
    pass


_END = object()
_SECRET_KEY = re.compile(r"(password|senha|token|secret|credential|api[_-]?key|authorization)", re.I)
_SECRET_VALUE = re.compile(r"\b(?:sk|pk|cpk)-[A-Za-z0-9._-]{8,}\b", re.I)
_BEARER_VALUE = re.compile(r"(Bearer\s+)[^\s]+", re.I)


_HERMES_BRIDGE = r'''
import json
import os
import sys
from pathlib import Path

source = os.environ.get("MELO_HERMES_SOURCE")
if source:
    sys.path.insert(0, source)

def emit(kind, payload=None):
    data = {"type": kind}
    if isinstance(payload, dict):
        data.update(payload)
    print(json.dumps(data, ensure_ascii=False, default=str), flush=True)

def start_tool(call_id, name, args):
    emit("tool_call", {"id": call_id, "name": name, "arguments": args})

def complete_tool(call_id, name, args, result):
    emit("tool_result", {"id": call_id, "name": name, "result": result})

try:
    from run_agent import AIAgent
    enabled = os.environ.get("MELO_HERMES_ENABLED_TOOLSETS", "")
    disabled = os.environ.get("MELO_HERMES_DISABLED_TOOLSETS", "")
    system_prompt = os.environ.get("MELO_HERMES_SYSTEM_PROMPT") or None
    agent = AIAgent(
        provider=os.environ.get("MELO_HERMES_PROVIDER") or None,
        model=os.environ.get("MELO_HERMES_MODEL", ""),
        api_key=os.environ.get("MELO_HERMES_API_KEY") or None,
        base_url=os.environ.get("MELO_HERMES_BASE_URL", ""),
        max_iterations=int(os.environ.get("MELO_HERMES_MAX_ITERATIONS", "12")),
        enabled_toolsets=[item for item in enabled.split(",") if item] or None,
        disabled_toolsets=[item for item in disabled.split(",") if item] or None,
        ephemeral_system_prompt=system_prompt,
        event_callback=lambda event_type, context: emit("event", {"event_type": event_type, "context": context}),
        tool_start_callback=start_tool,
        tool_complete_callback=complete_tool,
        cwd=os.getcwd(),
    )
    emit("session", {"session_id": agent.session_id, "provider": agent.provider, "model": agent.model})
    result = agent.run_conversation(sys.stdin.read())
    emit("result", {
        "completed": bool(result.get("completed")),
        "api_calls": result.get("api_calls"),
        "final_response": result.get("final_response", ""),
    })
except Exception as exc:
    emit("error", {"error": f"{type(exc).__name__}: {exc}"})
    raise
'''


@dataclass(frozen=True)
class HermesConfig:
    command_prefix: tuple[str, ...]
    workspace: Path
    source_path: Path
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = field(default=None, repr=False)
    system_prompt: str | None = field(default=None, repr=False)
    enabled_toolsets: tuple[str, ...] = ("file", "skills")
    disabled_toolsets: tuple[str, ...] = ()
    max_iterations: int = 12
    request_timeout_seconds: float = 1_800.0
    process_exit_timeout_seconds: float = 10.0

    def validate(self) -> None:
        if not self.command_prefix or not self.command_prefix[0].strip():
            raise ValueError("Hermes command_prefix must contain an executable")
        if not self.workspace.is_absolute():
            raise ValueError("Hermes workspace must be an absolute path")
        if not self.source_path.is_absolute() or not self.source_path.is_dir():
            raise ValueError("Hermes source_path must be an existing absolute directory")
        if self.request_timeout_seconds <= 0 or self.process_exit_timeout_seconds <= 0:
            raise ValueError("Hermes timeouts must be positive")
        if self.max_iterations < 1:
            raise ValueError("Hermes max_iterations must be positive")


class HermesExecutor:
    """Thin native adapter around Hermes' own AIAgent and tool runtime."""

    def __init__(self, config: HermesConfig):
        config.validate()
        self.config = config
        self.process: subprocess.Popen[str] | None = None
        self.session_id: str | None = None
        self.provider: str | None = config.provider
        self.model: str | None = config.model
        self._events: queue.Queue[object] = queue.Queue()
        self._stderr_lines: list[str] = []
        self._stderr_lock = threading.Lock()
        self._reader_threads: list[threading.Thread] = []
        self._cancelled = False

    @property
    def stderr_lines(self) -> list[str]:
        with self._stderr_lock:
            return list(self._stderr_lines)

    def command(self, prompt: str) -> list[str]:
        if not prompt.strip():
            raise ValueError("Hermes prompt must not be empty")
        return [*self.config.command_prefix, "-c", _HERMES_BRIDGE]

    def _child_environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update({
            "MELO_HERMES_SOURCE": str(self.config.source_path),
            "MELO_HERMES_PROVIDER": self.config.provider or "",
            "MELO_HERMES_MODEL": self.config.model or "",
            "MELO_HERMES_BASE_URL": self.config.base_url or "",
            "MELO_HERMES_MAX_ITERATIONS": str(self.config.max_iterations),
            "MELO_HERMES_ENABLED_TOOLSETS": ",".join(self.config.enabled_toolsets),
            "MELO_HERMES_DISABLED_TOOLSETS": ",".join(self.config.disabled_toolsets),
        })
        if self.config.api_key:
            env["MELO_HERMES_API_KEY"] = self.config.api_key
        else:
            env.pop("MELO_HERMES_API_KEY", None)
        if self.config.system_prompt:
            env["MELO_HERMES_SYSTEM_PROMPT"] = self.config.system_prompt
        else:
            env.pop("MELO_HERMES_SYSTEM_PROMPT", None)
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    def start(self, prompt: str) -> int:
        if self.process is not None:
            raise HermesError("Hermes process has already been started")
        self.config.validate()
        self.config.workspace.mkdir(parents=True, exist_ok=True)
        self.process = subprocess.Popen(
            self.command(prompt),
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
        stdout_thread = threading.Thread(target=self._read_stdout, name="hermes-stdout", daemon=True)
        stderr_thread = threading.Thread(target=self._read_stderr, name="hermes-stderr", daemon=True)
        self._reader_threads = [stdout_thread, stderr_thread]
        stdout_thread.start()
        stderr_thread.start()
        assert self.process.stdin is not None
        try:
            self.process.stdin.write(prompt)
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        return int(self.process.pid)

    def _read_stdout(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        for line in self.process.stdout:
            self._events.put(line.rstrip("\r\n"))
        self._events.put(_END)

    def _read_stderr(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        with self._stderr_lock:
            self._stderr_lines.extend(line.rstrip("\r\n") for line in self.process.stderr)

    def next_event(self, timeout: float | None = None) -> dict[str, Any]:
        try:
            item = self._events.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError from exc
        if item is _END:
            raise HermesProcessEnded("Hermes closed its event stream")
        return self.parse_event(str(item))

    def cancel(self) -> None:
        self._cancelled = True
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()

    def close(self) -> int:
        if self.process is None:
            return 0
        if self.process.poll() is None:
            try:
                code = int(self.process.wait(timeout=self.config.process_exit_timeout_seconds))
            except subprocess.TimeoutExpired:
                self.process.kill()
                code = int(self.process.wait())
        else:
            code = int(self.process.returncode)
        for thread in self._reader_threads:
            thread.join(timeout=1)
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()
        return code

    @classmethod
    def parse_event(cls, line: str) -> dict[str, Any]:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return {"type": "raw", "raw": cls.redact_text(line)}
        return cls.redact_payload(payload)

    @classmethod
    def redact_payload(cls, value: Any, key: str = "") -> Any:
        if _SECRET_KEY.search(key):
            return "[REDACTED]"
        if isinstance(value, dict):
            return {str(item_key): cls.redact_payload(item_value, str(item_key)) for item_key, item_value in value.items()}
        if isinstance(value, list):
            return [cls.redact_payload(item, key) for item in value]
        if isinstance(value, str):
            return cls.redact_text(value)
        return value

    @staticmethod
    def redact_text(value: str) -> str:
        value = _SECRET_VALUE.sub(lambda match: match.group(0).split("-", 1)[0] + "-[REDACTED]", value)
        return _BEARER_VALUE.sub(r"\1[REDACTED]", value)

    @staticmethod
    def _string(event: Mapping[str, Any], *keys: str) -> str | None:
        for key in keys:
            value = event.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    @classmethod
    def session_id_from_event(cls, event: Mapping[str, Any]) -> str | None:
        return cls._string(event, "session_id", "sessionId")

    @classmethod
    def model_from_event(cls, event: Mapping[str, Any]) -> str | None:
        return cls._string(event, "model", "model_name")

    @classmethod
    def provider_from_event(cls, event: Mapping[str, Any]) -> str | None:
        return cls._string(event, "provider", "provider_name")

    @classmethod
    def assistant_text(cls, events: list[Mapping[str, Any]]) -> str:
        for event in reversed(events):
            if str(event.get("type", "")).casefold() == "result":
                value = event.get("final_response")
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return ""

    @classmethod
    def tool_calls(cls, events: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return [
            {"tool_use_id": event.get("id"), "name": event.get("name")}
            for event in events
            if str(event.get("type", "")).casefold() == "tool_call"
        ]

    @classmethod
    def skill_calls(cls, events: list[Mapping[str, Any]]) -> list[str]:
        return [str(call["name"]) for call in cls.tool_calls(events) if "skill" in str(call.get("name", "")).casefold()]

    @classmethod
    def completed_event(cls, events: list[Mapping[str, Any]]) -> Mapping[str, Any]:
        for event in reversed(events):
            if str(event.get("type", "")).casefold() in {"result", "error"}:
                return event
        return {}
