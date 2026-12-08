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


class GooseError(RuntimeError):
    """Base error for the native Goose CLI adapter."""


class GooseProcessEnded(GooseError):
    pass


_END = object()
_SECRET_KEY = re.compile(r"(password|senha|token|secret|credential|api[_-]?key|authorization)", re.I)
_SECRET_VALUE = re.compile(r"\b(?:sk|pk|cpk)-[A-Za-z0-9._-]{8,}\b", re.I)
_BEARER_VALUE = re.compile(r"(Bearer\s+)[^\s]+", re.I)


@dataclass(frozen=True)
class GooseConfig:
    command_prefix: tuple[str, ...]
    workspace: Path
    provider: str | None = None
    model: str | None = None
    session_name: str | None = None
    system_prompt: str | None = None
    env_overrides: Mapping[str, str] = field(default_factory=dict, repr=False)
    request_timeout_seconds: float = 1_800.0
    process_exit_timeout_seconds: float = 10.0
    max_turns: int = 100

    def validate(self) -> None:
        if not self.command_prefix or not self.command_prefix[0].strip():
            raise ValueError("Goose command_prefix must contain an executable")
        if not self.workspace.is_absolute():
            raise ValueError("Goose workspace must be an absolute path")
        if self.request_timeout_seconds <= 0 or self.process_exit_timeout_seconds <= 0:
            raise ValueError("Goose timeouts must be positive")
        if self.max_turns < 1:
            raise ValueError("Goose max_turns must be positive")
        if not isinstance(self.env_overrides, Mapping):
            raise ValueError("Goose env_overrides must be a mapping")


class GooseExecutor:
    """Thin native CLI adapter; Goose retains its own extensions, tools and Skills."""

    def __init__(self, config: GooseConfig):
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
            raise ValueError("Goose prompt must not be empty")
        command = [*self.config.command_prefix, "run", "--output-format", "stream-json", "--max-turns", str(self.config.max_turns)]
        if not resume_session_id:
            command.extend(["--name", self.config.session_name or self.config.workspace.name])
        if self.config.provider:
            command.extend(["--provider", self.config.provider])
        if self.config.model:
            command.extend(["--model", self.config.model])
        if self.config.system_prompt:
            command.extend(["--system", self.config.system_prompt])
        if resume_session_id:
            command.extend(["--resume", "--session-id", resume_session_id])
        command.extend(["--text", prompt])
        return command

    def _child_environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update({key: str(value) for key, value in self.config.env_overrides.items()})
        return env

    def start(self, prompt: str, resume_session_id: str | None = None) -> int:
        if self.process is not None:
            raise GooseError("Goose process has already been started")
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
        stdout_thread = threading.Thread(target=self._read_stdout, name="goose-stdout", daemon=True)
        stderr_thread = threading.Thread(target=self._read_stderr, name="goose-stderr", daemon=True)
        self._reader_threads = [stdout_thread, stderr_thread]
        stdout_thread.start()
        stderr_thread.start()
        return int(self.process.pid)

    def resume(self, session_id: str, prompt: str) -> int:
        if not session_id.strip():
            raise ValueError("Goose session_id is required to resume")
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
            raise GooseProcessEnded("Goose closed its event stream")
        return self.parse_event(str(item))

    def drain_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        while True:
            try:
                events.append(self.next_event(0))
            except (TimeoutError, GooseProcessEnded):
                return events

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
        found = cls._find_string(event, {"session_id", "sessionId", "goose_session_id"})
        if found:
            return found
        raw = event.get("raw")
        match = re.search(r"\b\d{8}_\d+\b", raw) if isinstance(raw, str) else None
        return match.group(0) if match else None

    @classmethod
    def model_from_event(cls, event: Mapping[str, Any]) -> str | None:
        return cls._find_string(event, {"model", "model_name", "modelName", "requestedModel"})

    @classmethod
    def provider_from_event(cls, event: Mapping[str, Any]) -> str | None:
        return cls._find_string(event, {"provider", "provider_name", "providerName"})

    @classmethod
    def _text_fragments(cls, value: Any) -> list[str]:
        chunks: list[str] = []
        if isinstance(value, Mapping):
            kind = str(value.get("type", "")).casefold()
            if kind in {"text", "text_delta", "textdelta"} and isinstance(value.get("text"), str):
                chunks.append(value["text"])
            elif isinstance(value.get("text"), str) and str(value.get("role", "")).casefold() == "assistant":
                chunks.append(value["text"])
            for key in ("message", "content", "response", "result", "output", "text"):
                if key in value and not (key == "text" and chunks):
                    chunks.extend(cls._text_fragments(value[key]))
        elif isinstance(value, list):
            for item in value:
                chunks.extend(cls._text_fragments(item))
        elif isinstance(value, str):
            chunks.append(value)
        return chunks

    @classmethod
    def assistant_text(cls, events: list[Mapping[str, Any]]) -> str:
        chunks: list[str] = []
        for event in events:
            kind = str(event.get("type", "")).casefold()
            if kind in {"complete", "result", "finish", "finished", "done"}:
                chunks.extend(cls._text_fragments(event))
            elif kind in {"assistant", "message", "response"}:
                message = event.get("message")
                if isinstance(message, Mapping) and str(message.get("role", "")).casefold() == "assistant":
                    chunks.extend(cls._text_fragments(message))
        result: list[str] = []
        seen: set[str] = set()
        for chunk in chunks:
            text = str(chunk).strip()
            if text and text not in seen:
                seen.add(text)
                result.append(text)
        return "\n".join(result).strip()

    @classmethod
    def tool_calls(cls, events: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        seen: set[str] = set()

        def visit(value: Any, tool_context: bool = False) -> None:
            if isinstance(value, Mapping):
                kind = str(value.get("type", "")).casefold()
                name = value.get("name") or value.get("tool_name") or value.get("tool")
                is_tool = tool_context or "tool" in kind or "call" in kind or "extension" in kind or "skill" in kind
                if isinstance(name, str) and is_tool:
                    call_id = str(value.get("id") or value.get("tool_call_id") or "")
                    unique = call_id or f"{name}:{len(calls)}"
                    if unique not in seen:
                        seen.add(unique)
                        arguments = value.get("arguments") if isinstance(value.get("arguments"), Mapping) else value.get("input")
                        skill = arguments.get("name") if isinstance(arguments, Mapping) and isinstance(arguments.get("name"), str) else None
                        calls.append({"tool_use_id": call_id or None, "name": name, "skill": skill})
                for key, item in value.items():
                    visit(item, tool_context or str(key).casefold() in {"toolcall", "toolrequest", "toolresult"})
            elif isinstance(value, list):
                for item in value:
                    visit(item, tool_context)

        for event in events:
            visit(event)
        return calls

    @classmethod
    def skill_calls(cls, events: list[Mapping[str, Any]]) -> list[str]:
        skills: list[str] = []
        for call in cls.tool_calls(events):
            name = str(call.get("name", ""))
            if "skill" in name.casefold() or name.casefold().startswith("skills__") or name.casefold() == "load_skill":
                skills.append(str(call.get("skill") or name))
        return skills

    @classmethod
    def completed_event(cls, events: list[Mapping[str, Any]]) -> Mapping[str, Any]:
        for event in reversed(events):
            if str(event.get("type", "")).casefold() in {"complete", "completed", "result", "finish", "finished", "done"}:
                return event
        return {}

