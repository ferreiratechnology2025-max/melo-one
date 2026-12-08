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


class ClaudeCodeError(RuntimeError):
    """Base error for the native Claude Code CLI adapter."""


class ClaudeCodeProcessEnded(ClaudeCodeError):
    pass


_END = object()
_SECRET_KEY = re.compile(r"(password|senha|token|secret|credential|api[_-]?key|authorization)", re.I)
_SECRET_VALUE = re.compile(r"\b(?:sk|pk|cpk)-[A-Za-z0-9._-]{8,}\b", re.I)
_BEARER_VALUE = re.compile(r"(Bearer\s+)[^\s]+", re.I)


@dataclass(frozen=True)
class ClaudeCodeConfig:
    command_prefix: tuple[str, ...]
    workspace: Path
    model: str | None = None
    additional_directories: tuple[Path, ...] = ()
    settings: Mapping[str, Any] = field(default_factory=dict, repr=False)
    env_overrides: Mapping[str, str] = field(default_factory=dict, repr=False)
    request_timeout_seconds: float = 1_800.0
    process_exit_timeout_seconds: float = 10.0

    def validate(self) -> None:
        if not self.command_prefix or not self.command_prefix[0].strip():
            raise ValueError("Claude Code command_prefix must contain an executable")
        if not self.workspace.is_absolute():
            raise ValueError("Claude Code workspace must be an absolute path")
        if any(not item.is_absolute() for item in self.additional_directories):
            raise ValueError("Claude Code additional directories must be absolute")
        if self.request_timeout_seconds <= 0 or self.process_exit_timeout_seconds <= 0:
            raise ValueError("Claude Code timeouts must be positive")
        if not isinstance(self.settings, Mapping) or not isinstance(self.env_overrides, Mapping):
            raise ValueError("Claude Code settings and env_overrides must be mappings")


class ClaudeCodeExecutor:
    """Thin native CLI adapter; Claude Code retains its own tools, plugins and Skills."""

    def __init__(self, config: ClaudeCodeConfig):
        config.validate()
        self.config = config
        self.process: subprocess.Popen[str] | None = None
        self.session_id: str | None = None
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
            raise ValueError("Claude Code prompt must not be empty")
        command = [
            *self.config.command_prefix,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "auto",
            "--permission-prompts",
            "none",
            "--settings",
            json.dumps(dict(self.config.settings), ensure_ascii=False, separators=(",", ":")),
        ]
        if self.config.model:
            command.extend(["--model", self.config.model])
        if resume_session_id:
            command.extend(["--resume", resume_session_id])
        for directory in self.config.additional_directories:
            command.extend(["--add-dir", str(directory)])
        return command

    def _child_environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update({key: str(value) for key, value in self.config.env_overrides.items()})
        return env

    def start(self, prompt: str, resume_session_id: str | None = None) -> int:
        if self.process is not None:
            raise ClaudeCodeError("Claude Code process has already been started")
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
        stdout_thread = threading.Thread(target=self._read_stdout, name="claude-code-stdout", daemon=True)
        stderr_thread = threading.Thread(target=self._read_stderr, name="claude-code-stderr", daemon=True)
        self._reader_threads = [stdout_thread, stderr_thread]
        stdout_thread.start()
        stderr_thread.start()
        return int(self.process.pid)

    def resume(self, session_id: str, prompt: str) -> int:
        if not session_id.strip():
            raise ValueError("Claude Code session_id is required to resume")
        return self.start(prompt, resume_session_id=session_id)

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
            raise ClaudeCodeProcessEnded("Claude Code closed its event stream")
        return self.parse_event(str(item))

    def drain_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        while True:
            try:
                events.append(self.next_event(0))
            except (TimeoutError, ClaudeCodeProcessEnded):
                return events

    def wait(self) -> int:
        if self.process is None:
            return 0
        return int(self.process.wait())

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

    @property
    def cancelled(self) -> bool:
        return self._cancelled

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
    def session_id_from_event(event: Mapping[str, Any]) -> str | None:
        for key in ("session_id", "sessionId", "thread_id", "threadId"):
            value = event.get(key)
            if isinstance(value, str) and value:
                return value
        message = event.get("message")
        if isinstance(message, Mapping):
            value = message.get("session_id")
            if isinstance(value, str) and value:
                return value
        return None

    @staticmethod
    def model_from_event(event: Mapping[str, Any]) -> str | None:
        for key in ("model", "model_name", "modelName"):
            value = event.get(key)
            if isinstance(value, str) and value:
                return value
        message = event.get("message")
        if isinstance(message, Mapping):
            value = message.get("model")
            if isinstance(value, str) and value:
                return value
        usage = event.get("modelUsage")
        if isinstance(usage, Mapping) and len(usage) == 1:
            return str(next(iter(usage)))
        return None

    @staticmethod
    def result_text(event: Mapping[str, Any]) -> str:
        value = event.get("result")
        return value.strip() if isinstance(value, str) else ""

    @staticmethod
    def tool_calls(events: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        seen: set[str] = set()
        for event in events:
            message = event.get("message")
            blocks = message.get("content") if isinstance(message, Mapping) else None
            if not isinstance(blocks, list):
                continue
            for block in blocks:
                if not isinstance(block, Mapping) or block.get("type") != "tool_use":
                    continue
                tool_id = str(block.get("id", ""))
                if tool_id and tool_id in seen:
                    continue
                if tool_id:
                    seen.add(tool_id)
                calls.append({"tool_use_id": tool_id or None, "name": str(block.get("name", ""))})
        return calls

    @classmethod
    def skill_calls(cls, events: list[Mapping[str, Any]]) -> list[str]:
        return [call["name"] for call in cls.tool_calls(events) if call.get("name", "").casefold() == "skill"]
