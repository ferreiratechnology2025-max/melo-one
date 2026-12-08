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


class ClineError(RuntimeError):
    """Base error for the native Cline CLI adapter."""


class ClineProcessEnded(ClineError):
    pass


_END = object()
_SECRET_KEY = re.compile(r"(password|senha|token|secret|credential|api[_-]?key|authorization)", re.I)
_SECRET_VALUE = re.compile(r"\b(?:sk|pk|cpk)-[A-Za-z0-9._-]{8,}\b", re.I)
_BEARER_VALUE = re.compile(r"(Bearer\s+)[^\s]+", re.I)


@dataclass(frozen=True)
class ClineConfig:
    command_prefix: tuple[str, ...]
    workspace: Path
    provider: str | None = None
    model: str | None = None
    env_overrides: Mapping[str, str] = field(default_factory=dict, repr=False)
    request_timeout_seconds: float = 1_800.0
    process_exit_timeout_seconds: float = 10.0
    auto_approve: bool = True

    def validate(self) -> None:
        if not self.command_prefix or not self.command_prefix[0].strip():
            raise ValueError("Cline command_prefix must contain an executable")
        if not self.workspace.is_absolute():
            raise ValueError("Cline workspace must be an absolute path")
        if self.request_timeout_seconds <= 0 or self.process_exit_timeout_seconds <= 0:
            raise ValueError("Cline timeouts must be positive")
        if not isinstance(self.env_overrides, Mapping):
            raise ValueError("Cline env_overrides must be a mapping")


class ClineExecutor:
    """Thin native CLI adapter; Cline retains its own tools, plugins, Skills and MCP."""

    def __init__(self, config: ClineConfig):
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

    def command(self, prompt: str, resume_session_id: str | None = None) -> list[str]:
        if not prompt.strip():
            raise ValueError("Cline prompt must not be empty")
        command = [
            *self.config.command_prefix,
            "--json",
            "--auto-approve",
            "true" if self.config.auto_approve else "false",
            "--cwd",
            str(self.config.workspace),
            "--timeout",
            str(max(1, int(self.config.request_timeout_seconds))),
        ]
        if self.config.provider:
            command.extend(["--provider", self.config.provider])
        if self.config.model:
            command.extend(["--model", self.config.model])
        if resume_session_id:
            command.extend(["--id", resume_session_id])
        command.append(prompt)
        return command

    def _child_environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update({key: str(value) for key, value in self.config.env_overrides.items()})
        return env

    def start(self, prompt: str, resume_session_id: str | None = None) -> int:
        if self.process is not None:
            raise ClineError("Cline process has already been started")
        self.config.validate()
        self.config.workspace.mkdir(parents=True, exist_ok=True)
        self.process = subprocess.Popen(
            self.command(prompt, resume_session_id),
            cwd=str(self.config.workspace),
            stdin=subprocess.DEVNULL,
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
        stdout_thread = threading.Thread(target=self._read_stdout, name="cline-stdout", daemon=True)
        stderr_thread = threading.Thread(target=self._read_stderr, name="cline-stderr", daemon=True)
        self._reader_threads = [stdout_thread, stderr_thread]
        stdout_thread.start()
        stderr_thread.start()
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
            raise ClineProcessEnded("Cline closed its event stream")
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

    @classmethod
    def _find_string(cls, value: Any, keys: set[str]) -> str | None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                if str(key) in keys and isinstance(item, str) and item:
                    return item
            for item in value.values():
                found = cls._find_string(item, keys)
                if found:
                    return found
        elif isinstance(value, list):
            for item in value:
                found = cls._find_string(item, keys)
                if found:
                    return found
        return None

    @classmethod
    def session_id_from_event(cls, event: Mapping[str, Any]) -> str | None:
        return cls._find_string(event, {"session_id", "sessionId", "task_id", "taskId", "conversation_id", "conversationId"})

    @classmethod
    def model_from_event(cls, event: Mapping[str, Any]) -> str | None:
        return cls._find_string(event, {"model", "model_id", "modelId", "model_name", "modelName"})

    @classmethod
    def provider_from_event(cls, event: Mapping[str, Any]) -> str | None:
        return cls._find_string(event, {"provider", "provider_id", "providerId", "provider_name", "providerName"})

    @staticmethod
    def _kind(value: Mapping[str, Any]) -> str:
        return str(value.get("type", "")).casefold()

    @classmethod
    def assistant_text(cls, events: list[Mapping[str, Any]]) -> str:
        for event in reversed(events):
            if cls._kind(event) == "run_result":
                for key in ("text", "result", "message"):
                    value = event.get(key)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
        return ""

    @classmethod
    def completed_event(cls, events: list[Mapping[str, Any]]) -> dict[str, Any]:
        for event in reversed(events):
            if cls._kind(event) in {"run_result", "done", "completed", "finish", "finished"}:
                return dict(event)
        return {}

    @classmethod
    def tool_calls(cls, events: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        seen: set[str] = set()

        def visit(value: Any, tool_context: bool = False) -> None:
            if isinstance(value, Mapping):
                kind = cls._kind(value)
                name = value.get("tool_name") or value.get("toolName") or value.get("tool")
                context = (
                    tool_context
                    or "tool" in kind
                    or "call" in kind
                    or "use" in kind
                    or "approval" in kind
                    or str(value.get("contentType", "")).casefold() == "tool"
                    or bool(name)
                )
                if not name and context:
                    name = value.get("name")
                if isinstance(name, str) and name and context:
                    call_id = str(value.get("id") or value.get("tool_call_id") or value.get("toolCallId") or "")
                    unique = call_id or f"{name}:{len(calls)}"
                    if unique not in seen:
                        seen.add(unique)
                        calls.append({"tool_use_id": call_id or None, "name": name})
                for key, item in value.items():
                    visit(item, context or "tool" in str(key).casefold())
            elif isinstance(value, list):
                for item in value:
                    visit(item, tool_context)

        for event in events:
            visit(event)
        return calls

    @classmethod
    def skill_calls(cls, events: list[Mapping[str, Any]]) -> list[str]:
        return [str(call["name"]) for call in cls.tool_calls(events) if "skill" in str(call.get("name", "")).casefold()]

