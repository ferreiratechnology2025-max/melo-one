from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .dsh_acp import ACPError, ACPProtocolError, ACPTransport


@dataclass(frozen=True)
class OpenCodeAcpConfig:
    """Small configuration boundary for the native OpenCode ACP process."""

    command_prefix: tuple[str, ...]
    workspace: Path
    additional_directories: tuple[Path, ...] = ()
    env_overrides: Mapping[str, str] = field(default_factory=dict, repr=False)
    request_timeout_seconds: float = 30.0
    process_exit_timeout_seconds: float = 10.0
    max_message_bytes: int = 4_000_000

    def validate(self) -> None:
        if not self.command_prefix or not self.command_prefix[0].strip():
            raise ValueError("OpenCode command_prefix must contain an executable")
        if not self.workspace.is_absolute():
            raise ValueError("OpenCode workspace must be an absolute path")
        if any(not item.is_absolute() for item in self.additional_directories):
            raise ValueError("OpenCode additional directories must be absolute")
        if self.request_timeout_seconds <= 0 or self.process_exit_timeout_seconds <= 0:
            raise ValueError("OpenCode timeouts must be positive")
        if self.max_message_bytes <= 0:
            raise ValueError("OpenCode max_message_bytes must be positive")
        if not isinstance(self.env_overrides, Mapping):
            raise ValueError("OpenCode env_overrides must be a mapping")


class OpenCodeAcpExecutor:
    """Native OpenCode ACP adapter; OpenCode retains its own Skills, plugins and MCP."""

    def __init__(self, config: OpenCodeAcpConfig):
        config.validate()
        self.config = config
        self.process: subprocess.Popen[str] | None = None
        self.transport: ACPTransport | None = None
        self.agent_info: dict[str, Any] | None = None
        self.agent_capabilities: dict[str, Any] = {}
        self.session_id: str | None = None
        self.model: str | None = None

    def _child_environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update({key: str(value) for key, value in self.config.env_overrides.items()})
        return env

    def start(self) -> int:
        if self.process is not None:
            raise ACPError("OpenCode executor process has already been started")
        self.config.validate()
        self.config.workspace.mkdir(parents=True, exist_ok=True)
        self.process = subprocess.Popen(
            [*self.config.command_prefix, "acp"],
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

    def initialize(self, client_name: str = "jarvis", client_version: str = "0.1.0") -> dict[str, Any]:
        result = self._require_transport().request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": client_name, "version": client_version},
            },
            timeout=self.config.request_timeout_seconds,
        )
        if result.get("protocolVersion") != 1:
            raise ACPProtocolError("OpenCode negociou uma versão ACP incompatível")
        self.agent_info = result.get("agentInfo") or {}
        self.agent_capabilities = result.get("agentCapabilities") or {}
        if str(self.agent_info.get("name", "")).casefold() != "opencode":
            raise ACPProtocolError("identidade ACP inesperada para o OpenCode")
        return result

    def new_session(self) -> dict[str, Any]:
        params: dict[str, Any] = {"cwd": str(self.config.workspace), "mcpServers": []}
        if self.config.additional_directories:
            params["additionalDirectories"] = [str(item) for item in self.config.additional_directories]
        result = self._require_transport().request(
            "session/new", params, timeout=self.config.request_timeout_seconds
        )
        self._set_session(result)
        return result

    def list_sessions(self) -> dict[str, Any]:
        return self._require_transport().request(
            "session/list",
            {"cwd": str(self.config.workspace)},
            timeout=self.config.request_timeout_seconds,
        )

    def resume_session(self, session_id: str) -> dict[str, Any]:
        if not session_id:
            raise ValueError("session_id is required")
        params: dict[str, Any] = {"sessionId": session_id, "cwd": str(self.config.workspace), "mcpServers": []}
        if self.config.additional_directories:
            params["additionalDirectories"] = [str(item) for item in self.config.additional_directories]
        result = self._require_transport().request(
            "session/resume", params, timeout=self.config.request_timeout_seconds
        )
        self.session_id = session_id
        self._read_model(result)
        return result

    def prompt(self, prompt_text: str, timeout: float | None = None) -> dict[str, Any]:
        if not self.session_id:
            raise ACPError("create or resume an OpenCode ACP session before sending a prompt")
        if not prompt_text.strip():
            raise ValueError("prompt must not be empty")
        return self._require_transport().request(
            "session/prompt",
            {"sessionId": self.session_id, "prompt": [{"type": "text", "text": prompt_text}]},
            timeout=self.config.request_timeout_seconds if timeout is None else timeout,
        )

    def cancel(self) -> None:
        if not self.session_id:
            raise ACPError("there is no active OpenCode ACP session")
        self._require_transport().notify("session/cancel", {"sessionId": self.session_id})

    def close_session(self) -> dict[str, Any]:
        if not self.session_id:
            raise ACPError("there is no active OpenCode ACP session")
        result = self._require_transport().request(
            "session/close", {"sessionId": self.session_id}, timeout=self.config.request_timeout_seconds
        )
        self.session_id = None
        return result

    def next_event(self, timeout: float | None = None) -> dict[str, Any]:
        return self._require_transport().next_event(timeout)

    def next_server_request(self, timeout: float | None = None) -> dict[str, Any]:
        return self._require_transport().next_server_request(timeout)

    def respond_to_server_request(
        self,
        request_id: int | str,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        self._require_transport().respond(request_id, result=result, error=error)

    def close_transport(self) -> int:
        if self.transport is None:
            return self.process.returncode if self.process is not None and self.process.returncode is not None else 0
        code = self.transport.close_transport(self.config.process_exit_timeout_seconds)
        self.transport = None
        self.process = None
        return code

    def _set_session(self, result: dict[str, Any]) -> None:
        session_id = result.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise ACPProtocolError("OpenCode session/new did not return a sessionId")
        self.session_id = session_id
        self._read_model(result)

    def _read_model(self, result: dict[str, Any]) -> None:
        option = next((item for item in result.get("configOptions", []) if item.get("id") == "model"), None)
        self.model = str(option.get("currentValue")) if isinstance(option, dict) and option.get("currentValue") else None

    def _require_transport(self) -> ACPTransport:
        if self.transport is None:
            raise ACPError("OpenCode ACP process is not started")
        return self.transport


def message_text(events: list[dict[str, Any]]) -> str:
    chunks: list[str] = []
    for event in events:
        update = event.get("params", {}).get("update", {})
        if update.get("sessionUpdate") != "agent_message_chunk":
            continue
        content = update.get("content", {})
        if content.get("type") == "text":
            chunks.append(str(content.get("text", "")))
    return "".join(chunks).strip()
