from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .mission_broker import MissionBroker


PROTOCOL_VERSION = "2025-11-25"
SERVER_INFO = {"name": "melo-one", "version": "0.1.0"}
_SECRET_VALUE = re.compile(r"\b(?:sk|pk|cpk)[-_][A-Za-z0-9._-]{8,}\b", re.IGNORECASE)
_BEARER_VALUE = re.compile(r"(?i)(authorization\s*:\s*bearer\s+)\S+")
_SENSITIVE_NAMES = {".env", ".env.local", "provider_secrets.json"}
_SENSITIVE_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}
_MAX_ARTIFACT_BYTES = 200_000
# shortcut: 100 KiB tail, add pagination when callers need full history.
_MAX_EVENT_RESPONSE_BYTES = 100_000


class McpToolError(ValueError):
    pass


def _redact_text(value: str) -> str:
    value = _SECRET_VALUE.sub("[REDACTED]", value)
    return _BEARER_VALUE.sub(r"\1[REDACTED]", value)


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        return {str(key): _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _text_result(value: Any, *, is_error: bool = False) -> dict[str, Any]:
    safe = _redact(value)
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": json.dumps(safe, ensure_ascii=False)}],
    }
    if isinstance(safe, dict):
        result["structuredContent"] = safe
    if is_error:
        result["isError"] = True
    return result


class JarvisMcp:
    """Small MCP facade over the existing cognitive layer and mission broker."""

    def __init__(self, broker: MissionBroker, cognitive: Any | None = None):
        self.broker = broker
        self.cognitive = cognitive

    @staticmethod
    def tools() -> list[dict[str, Any]]:
        return [
            {
                "name": "jarvis_chat",
                "description": "Conversa com o MELO ONE; Agnes interpreta a intenção e pode delegar uma missão.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "message": {"type": "string", "description": "Mensagem do proprietário."},
                        "conversation_id": {"type": "string", "default": "jarvis-main"},
                    },
                    "required": ["message"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "jarvis_list_missions",
                "description": "Lista missões, estados, executores e avaliações do MELO ONE.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "jarvis_get_mission",
                "description": "Consulta o estado e o resultado de uma missão específica.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"mission_id": {"type": "string"}},
                    "required": ["mission_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "jarvis_get_mission_events",
                "description": "Consulta os eventos registrados de uma missão.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"mission_id": {"type": "string"}},
                    "required": ["mission_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "jarvis_list_artifacts",
                "description": "Lista os artefatos entregues no workspace autorizado de uma missão.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"mission_id": {"type": "string"}},
                    "required": ["mission_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "jarvis_read_artifact",
                "description": "Lê um artefato textual do workspace autorizado de uma missão.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "mission_id": {"type": "string"},
                        "path": {"type": "string", "description": "Caminho relativo ao workspace da missão."},
                    },
                    "required": ["mission_id", "path"],
                    "additionalProperties": False,
                },
            },
        ]

    @staticmethod
    def _mission_summary(mission: dict[str, Any]) -> dict[str, Any]:
        fields = (
            "mission_id", "objective", "executor", "status", "quality_status", "quality_reason",
            "quality_cycles", "selection_mode", "selection_reason", "started_at", "ended_at",
            "return_code", "final_message", "workspace", "error",
        )
        return _redact({key: mission.get(key) for key in fields if mission.get(key) is not None})

    def _artifact_list(self, mission_id: str) -> list[dict[str, Any]]:
        result = []
        for item in self.broker.artifacts(mission_id):
            name = Path(str(item["path"])).name.casefold()
            suffix = Path(str(item["path"])).suffix.casefold()
            if name in _SENSITIVE_NAMES or suffix in _SENSITIVE_SUFFIXES:
                continue
            result.append({key: item[key] for key in ("path", "size", "mime")})
        return result

    def _read_artifact(self, mission_id: str, relative_path: str) -> dict[str, Any]:
        if not relative_path or "\\" in relative_path:
            raise McpToolError("path deve ser relativo e usar barras '/'")
        parts = relative_path.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise McpToolError("path de artefato inválido")
        name = Path(relative_path).name.casefold()
        suffix = Path(relative_path).suffix.casefold()
        if name in _SENSITIVE_NAMES or suffix in _SENSITIVE_SUFFIXES:
            raise McpToolError("artefato sensível não pode ser exposto")
        allowed = {item["path"] for item in self.broker.artifacts(mission_id)}
        if relative_path not in allowed:
            raise McpToolError("artefato não encontrado no workspace autorizado")
        workspace = self.broker.authorized_workspace(mission_id)
        path = (workspace / Path(*parts)).resolve()
        try:
            path.relative_to(workspace)
        except ValueError as exc:
            raise McpToolError("artefato fora do workspace autorizado") from exc
        if not path.is_file():
            raise McpToolError("artefato não encontrado")
        if path.stat().st_size > _MAX_ARTIFACT_BYTES:
            raise McpToolError("artefato excede o limite de leitura MCP")
        return {"mission_id": mission_id, "path": relative_path, "content": path.read_text(encoding="utf-8", errors="replace")}

    @staticmethod
    def _bounded_events(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        selected: list[dict[str, Any]] = []
        response_bytes = 2  # []
        for record in reversed(records[-200:]):
            record_bytes = len(json.dumps(record, ensure_ascii=False).encode("utf-8"))
            separator_bytes = 2 if selected else 0
            if selected and response_bytes + separator_bytes + record_bytes > _MAX_EVENT_RESPONSE_BYTES:
                break
            if not selected and response_bytes + record_bytes > _MAX_EVENT_RESPONSE_BYTES:
                selected.append({
                    "sequence": record["sequence"],
                    "type": record["type"],
                    "payload": {"truncated": True, "original_bytes": record_bytes},
                })
                break
            selected.append(record)
            response_bytes += separator_bytes + record_bytes
        return list(reversed(selected))

    def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "jarvis_chat":
            if self.cognitive is None:
                raise McpToolError("camada cognitiva não configurada")
            message = str(arguments.get("message", "")).strip()
            if not message:
                raise McpToolError("message é obrigatório")
            if len(message) > 20_000:
                raise McpToolError("message excede o limite de 20.000 caracteres")
            conversation_id = str(arguments.get("conversation_id", "jarvis-main")).strip() or "jarvis-main"
            return self.cognitive.handle(conversation_id[:200], message)
        if name == "jarvis_list_missions":
            limit = int(arguments.get("limit", 20))
            if not 1 <= limit <= 50:
                raise McpToolError("limit deve estar entre 1 e 50")
            return {"missions": [self._mission_summary(item) for item in self.broker.list(limit)]}
        mission_id = str(arguments.get("mission_id", "")).strip()
        if not mission_id:
            raise McpToolError("mission_id é obrigatório")
        if name == "jarvis_get_mission":
            return self._mission_summary(self.broker.show(mission_id))
        if name == "jarvis_get_mission_events":
            return {"mission_id": mission_id, "events": _redact(self._bounded_events(self.broker.event_records(mission_id)))}
        if name == "jarvis_list_artifacts":
            return {"mission_id": mission_id, "artifacts": self._artifact_list(mission_id)}
        if name == "jarvis_read_artifact":
            return self._read_artifact(mission_id, str(arguments.get("path", "")))
        raise McpToolError(f"ferramenta desconhecida: {name}")

    @staticmethod
    def _reply(request_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    def handle(self, request: dict[str, Any]) -> dict[str, Any] | None:
        request_id = request.get("id")
        if request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return self._error(request_id, -32600, "requisição JSON-RPC inválida") if "id" in request else None
        method = request["method"]
        if method in {"notifications/initialized", "notifications/tools/list_changed"}:
            return None
        if method == "ping":
            return self._reply(request_id, {})
        if method == "server/discover":
            return self._reply(request_id, {
                "protocolVersion": "2026-07-28",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": "Use jarvis_chat para conversar e acompanhar missões pelos demais recursos.",
            })
        if method == "initialize":
            return self._reply(request_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": "Use jarvis_chat para conversar e acompanhar missões pelos demais recursos.",
            })
        if method == "tools/list":
            return self._reply(request_id, {"tools": self.tools()})
        if method in {"resources/list", "prompts/list"}:
            return self._reply(request_id, {"resources" if method == "resources/list" else "prompts": []})
        if method != "tools/call":
            return self._error(request_id, -32601, f"método não suportado: {method}") if "id" in request else None
        params = request.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return self._error(request_id, -32602, "params.name é obrigatório") if "id" in request else None
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            return self._error(request_id, -32602, "params.arguments deve ser um objeto") if "id" in request else None
        try:
            return self._reply(request_id, _text_result(self._call(params["name"], arguments)))
        except (KeyError, McpToolError, ValueError, OSError) as exc:
            return self._reply(request_id, _text_result({"error": str(exc)}, is_error=True))

