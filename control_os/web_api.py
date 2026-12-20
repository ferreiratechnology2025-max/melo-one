from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from .capability_catalog import CapabilityCatalog
from .cognitive import CognitiveAssistant
from .mission_broker import MissionBroker
from .mcp_server import JarvisMcp
from .provider import ProviderError, provider_error_message
from .voice import VoiceError


MAX_BODY_BYTES = 25 * 1024 * 1024
TERMINAL_STATES = {"COMPLETED", "FAILED", "CANCELLED", "RECOVERY_REQUIRED"}


def _configuration_error_message(error: ValueError) -> str:
    messages = {
        "provider profile id contains invalid characters": "O identificador interno do perfil é inválido; ele é gerado automaticamente a partir do nome.",
        "provider profile already exists": "Já existe um perfil com esse identificador interno.",
        "provider base_url must be an HTTP(S) URL": "Informe uma URL base HTTP(S) válida.",
        "remote provider endpoints must use HTTPS": "Provedores remotos devem usar HTTPS.",
        "credential_env must be a valid environment variable name": "O nome da variável deve conter apenas letras, números e sublinhado, sem começar por número.",
        "unsupported provider profile configuration": "A configuração de provedores não é compatível com esta versão.",
    }
    return messages.get(str(error), str(error))


class RequestError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class JarvisHTTPServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = True

    def __init__(self, address, handler, broker: MissionBroker, static_root: Path, cognitive: CognitiveAssistant | None = None):
        super().__init__(address, handler)
        self.broker = broker
        self.static_root = static_root.resolve()
        self.cognitive = cognitive
        self.capability_catalog = getattr(cognitive, "capability_catalog", None) or CapabilityCatalog.default()


class JarvisRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "JarvisUI/001"

    @property
    def jarvis(self) -> JarvisHTTPServer:
        return self.server  # type: ignore[return-value]

    def log_message(self, format: str, *args) -> None:
        return

    def _json(self, payload: object, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        try:
            payload = json.loads(self._read_body().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RequestError("JSON inválido") from exc
        if not isinstance(payload, dict):
            raise RequestError("o corpo deve ser um objeto JSON")
        return payload

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise RequestError("Content-Length inválido") from exc
        if length <= 0 or length > MAX_BODY_BYTES:
            raise RequestError("corpo ausente ou maior que o limite local de 25 MB", 413)
        return self.rfile.read(length)

    def _parts(self) -> list[str]:
        path = urlparse(self.path).path.rstrip("/")
        return [unquote(part) for part in path.split("/") if part]

    def do_GET(self) -> None:
        try:
            parts = self._parts()
            if parts == ["mcp"]:
                self._json({"error": "MCP usa POST /mcp"}, 405)
                return
            if parts == ["api", "health"]:
                self._json({
                    "ok": True,
                    "service": "jarvis",
                    "executor": self.jarvis.broker.default_executor(),
                    "executors": self.jarvis.broker.available_executors(probe=False),
                    "traceability": self.jarvis.broker.operational_traceability(probe=False),
                })
                return
            if parts == ["api", "traceability"]:
                self._json(self.jarvis.broker.operational_traceability())
                return
            if parts == ["api", "executors"]:
                query = parse_qs(urlparse(self.path).query)
                probe = query.get("probe", ["false"])[0].casefold() in {"1", "true", "yes"}
                self._json({
                    "executors": self.jarvis.broker.available_executors(probe=probe),
                    "default": self.jarvis.broker.default_executor(),
                })
                return
            if parts == ["api", "capabilities"]:
                query = parse_qs(urlparse(self.path).query)
                capabilities = self.jarvis.capability_catalog.list(
                    query.get("q", [""])[0],
                    query.get("category", [""])[0],
                    query.get("state", [""])[0],
                )
                self._json({
                    "capabilities": capabilities,
                    "count": len(capabilities),
                    "manifest_sha256": self.jarvis.capability_catalog.manifest_sha256,
                    "read_only": True,
                })
                return
            if parts == ["api", "voice", "config"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                self._json(self.jarvis.cognitive.voice_config())
                return
            if parts == ["api", "missions"]:
                self._json({"missions": self.jarvis.broker.list()})
                return
            if parts == ["api", "knowledge"]:
                self._json({"knowledge": self.jarvis.broker.learned_knowledge()})
                return
            if parts == ["api", "capability-requests"]:
                self._json({"requests": self.jarvis.broker.capability_requests()})
                return
            if parts == ["api", "cognitive", "config"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                self._json(self.jarvis.cognitive.public_config())
                return
            if parts == ["api", "cognitive", "conversations", "latest"]:
                self._json({"conversation_id": self.jarvis.broker.cognitive_setting("ui.active_conversation_id", "") or ""})
                return
            if len(parts) == 4 and parts[:3] == ["api", "cognitive", "drafts"]:
                conversation_id = parts[3]
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", conversation_id):
                    raise RequestError("identificador de conversa inválido", 400)
                self._json({"text": self.jarvis.broker.cognitive_setting(f"ui.draft.{conversation_id}", "") or ""})
                return
            if parts[:3] == ["api", "cognitive", "missions"] and len(parts) == 5 and parts[4] == "conversation":
                self._json({"conversation_id": self.jarvis.broker.conversation_for_mission(parts[3])})
                return
            if len(parts) == 4 and parts[:2] == ["api", "missions"] and parts[3] == "capability-requests":
                self._json({"requests": self.jarvis.broker.capability_requests(parts[2])})
                return
            if len(parts) == 4 and parts[:3] == ["api", "cognitive", "conversations"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                self._json({"messages": self.jarvis.cognitive.conversation(parts[3])})
                return
            if len(parts) >= 3 and parts[:2] == ["api", "missions"]:
                mission_id = parts[2]
                if len(parts) == 3:
                    self._json(self.jarvis.broker.show(mission_id))
                    return
                if len(parts) == 4 and parts[3] == "events":
                    self._json({"events": self.jarvis.broker.event_records(mission_id)})
                    return
                if len(parts) == 4 and parts[3] == "artifacts":
                    self._json({"artifacts": self.jarvis.broker.artifacts(mission_id)})
                    return
                if len(parts) == 5 and parts[3:5] == ["events", "stream"]:
                    self._stream_events(mission_id)
                    return
                if len(parts) >= 5 and parts[3] == "artifacts":
                    self._serve_artifact(mission_id, parts[4:])
                    return
            self._serve_static()
        except KeyError as exc:
            self._json({"error": str(exc)}, 404)
        except PermissionError as exc:
            self._json({"error": str(exc)}, 403)
        except RequestError as exc:
            self._json({"error": str(exc)}, exc.status)
        except BrokenPipeError:
            return
        except Exception as exc:
            self._json({"error": f"erro interno: {type(exc).__name__}"}, 500)

    def do_POST(self) -> None:
        try:
            parts = self._parts()
            if parts == ["mcp"]:
                request = self._read_json()
                response = JarvisMcp(self.jarvis.broker, self.jarvis.cognitive).handle(request)
                if response is None:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._json(response)
                return
            if parts == ["api", "missions"]:
                payload = self._read_json()
                objective = str(payload.get("objective", "")).strip()
                if not objective:
                    raise RequestError("descreva a missão antes de enviar")
                attachments = payload.get("attachments", [])
                if not isinstance(attachments, list):
                    raise RequestError("attachments deve ser uma lista")
                requested_executor = payload.get("executor")
                if requested_executor is not None and not isinstance(requested_executor, str):
                    raise RequestError("executor deve ser um identificador de texto")
                mission = self.jarvis.broker.submit(objective, executor=requested_executor)
                self.jarvis.broker.save_attachments(mission["mission_id"], attachments)
                self.jarvis.broker.start_async(mission["mission_id"])
                self._json(self.jarvis.broker.show(mission["mission_id"]), 201)
                return
            if parts == ["api", "executors", "default"]:
                payload = self._read_json()
                executor = str(payload.get("executor", "")).strip()
                if not executor:
                    raise RequestError("informe o executor padrão")
                self._json({"default": self.jarvis.broker.set_default_executor(executor), "executors": self.jarvis.broker.available_executors()})
                return
            if parts == ["api", "executors", "settings"]:
                payload = self._read_json()
                executor = str(payload.get("executor", "")).strip()
                if not executor:
                    raise RequestError("informe o executor")
                if "path" in payload and not isinstance(payload["path"], str):
                    raise RequestError("path deve ser um caminho de texto")
                for field in ("provider", "model"):
                    if field in payload and not isinstance(payload[field], str):
                        raise RequestError(f"{field} deve ser um texto")
                path = payload.get("path") if isinstance(payload.get("path"), str) else None
                provider = payload.get("provider") if isinstance(payload.get("provider"), str) else None
                model = payload.get("model") if isinstance(payload.get("model"), str) else None
                enabled = payload.get("enabled") if isinstance(payload.get("enabled"), bool) else None
                automatic_allowed = payload.get("automatic_allowed") if isinstance(payload.get("automatic_allowed"), bool) else None
                self._json(self.jarvis.broker.update_executor_settings(executor, path=path, provider=provider, model=model, enabled=enabled, automatic_allowed=automatic_allowed))
                return
            if parts == ["api", "executors", "test"]:
                payload = self._read_json()
                executor = str(payload.get("executor", "")).strip()
                if not executor:
                    raise RequestError("informe o executor")
                if payload.get("confirm_cost") is not True:
                    raise RequestError("o teste real pode consumir tokens do provedor; confirme antes de continuar", 409)
                result = self.jarvis.broker.start_executor_test(executor)
                self._json({
                    "result": result,
                    "executors": self.jarvis.broker.available_executors(),
                    "default": self.jarvis.broker.default_executor(),
                })
                return
            if parts == ["api", "cognitive", "messages"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                payload = self._read_json()
                conversation_id = str(payload.get("conversation_id", "jarvis-main"))
                content = str(payload.get("message", "")).strip()
                attachments = payload.get("attachments", [])
                if not isinstance(attachments, list):
                    raise RequestError("attachments deve ser uma lista")
                self._json(self.jarvis.cognitive.handle(conversation_id, content, attachments))
                return
            if parts == ["api", "cognitive", "identity"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                self._json(self.jarvis.cognitive.update_identity(self._read_json()))
                return
            if parts == ["api", "voice", "config"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                self._json(self.jarvis.cognitive.update_voice_config(self._read_json()))
                return
            if parts == ["api", "voice", "synthesize"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                payload = self._read_json()
                values = {key: payload[key] for key in ("selected_voice", "voice", "rate", "volume") if key in payload}
                self._audio(self.jarvis.cognitive.synthesize_voice(str(payload.get("text", "")), values))
                return
            if parts == ["api", "voice", "transcribe"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                self._json({"text": self.jarvis.cognitive.transcribe_voice(self._read_body(), self.headers.get("Content-Type", ""))})
                return
            if len(parts) == 4 and parts[:2] == ["api", "capability-requests"]:
                payload = self._read_json() if int(self.headers.get("Content-Length", "0")) else {}
                decision = "APPROVED" if parts[3] == "approve" else "REJECTED" if parts[3] == "reject" else ""
                if not decision:
                    raise RequestError("ação de autorização inválida")
                self._json(self.jarvis.broker.decide_capability_request(str(parts[2]), decision, str(payload.get("note", ""))))
                return
            if len(parts) == 4 and parts[:2] == ["api", "knowledge"]:
                knowledge_id, action = str(parts[2]), parts[3]
                if action == "edit":
                    self._json({"knowledge": self.jarvis.broker.edit_learned_knowledge(knowledge_id, self._read_json())})
                    return
                if action == "deactivate":
                    self._json({"knowledge": self.jarvis.broker.deactivate_learned_knowledge(knowledge_id)})
                    return
            if len(parts) == 5 and parts[:3] == ["api", "cognitive", "memories"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                memory_id = int(parts[3])
                if parts[4] == "edit":
                    self._json(self.jarvis.cognitive.edit_memory(memory_id, self._read_json()))
                    return
                if parts[4] == "delete":
                    self._json(self.jarvis.cognitive.delete_memory(memory_id))
                    return
            if len(parts) == 5 and parts[:3] == ["api", "cognitive", "conversations"] and parts[4] == "delete":
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                self._json(self.jarvis.cognitive.delete_conversation(parts[3]))
                return
            if len(parts) == 5 and parts[:3] == ["api", "cognitive", "conversations"] and parts[4] == "activate":
                conversation_id = parts[3]
                if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", conversation_id):
                    raise RequestError("identificador de conversa inválido", 400)
                self.jarvis.broker.set_cognitive_setting("ui.active_conversation_id", conversation_id)
                self._json({"conversation_id": conversation_id})
                return
            if len(parts) == 4 and parts[:3] == ["api", "cognitive", "drafts"]:
                conversation_id = parts[3]
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", conversation_id):
                    raise RequestError("identificador de conversa inválido", 400)
                payload = self._read_json()
                text = payload.get("text", "")
                if not isinstance(text, str) or len(text) > 100_000:
                    raise RequestError("rascunho inválido", 400)
                self.jarvis.broker.set_cognitive_setting(f"ui.draft.{conversation_id}", text)
                self._json({"text": text})
                return
            if parts == ["api", "cognitive", "profiles"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                self._json(self.jarvis.cognitive.add_profile(self._read_json()), 201)
                return
            if len(parts) == 5 and parts[:3] == ["api", "cognitive", "profiles"]:
                if not self.jarvis.cognitive:
                    raise RequestError("camada cognitiva não configurada", 503)
                profile_id, action = parts[3], parts[4]
                if action == "activate":
                    self._json(self.jarvis.cognitive.activate_profile(profile_id))
                    return
                if action == "test":
                    self._json({"result": self.jarvis.cognitive.test_profile(profile_id)})
                    return
                if action == "save-test-activate":
                    payload = self._read_json()
                    changes = {
                        "name": payload.get("name"),
                        "adapter": payload.get("adapter"),
                        "base_url": payload.get("base_url", payload.get("baseUrl")),
                        "model": payload.get("model"),
                        "credential_env": payload.get("credential_env", payload.get("credentialEnv")),
                        "api_key": payload.get("api_key", payload.get("apiKey")),
                        "timeout": payload.get("timeout"),
                        "max_output_tokens": payload.get("max_output_tokens", payload.get("maxOutputTokens")),
                        "temperature": payload.get("temperature"),
                        "context_limit": payload.get("context_limit", payload.get("contextLimit")),
                    }
                    self._json(self.jarvis.cognitive.save_test_activate_profile(profile_id, changes))
                    return
                if action == "edit":
                    payload = self._read_json()
                    changes = {
                        "name": payload.get("name"),
                        "adapter": payload.get("adapter"),
                        "base_url": payload.get("base_url", payload.get("baseUrl")),
                        "model": payload.get("model"),
                        "credential_env": payload.get("credential_env", payload.get("credentialEnv")),
                        "api_key": payload.get("api_key", payload.get("apiKey")),
                        "timeout": payload.get("timeout"),
                        "max_output_tokens": payload.get("max_output_tokens", payload.get("maxOutputTokens")),
                        "temperature": payload.get("temperature"),
                        "context_limit": payload.get("context_limit", payload.get("contextLimit")),
                        "active": payload.get("active"),
                    }
                    self._json(self.jarvis.cognitive.edit_profile(profile_id, changes))
                    return
            if len(parts) == 4 and parts[:2] == ["api", "missions"]:
                mission_id, action = parts[2], parts[3]
                if action == "quality":
                    self._json(self.jarvis.broker.evaluate_quality(mission_id))
                    return
                if action == "incorporate":
                    payload = self._read_json()
                    source_paths = payload.get("source_paths", payload.get("sourcePaths", []))
                    if not isinstance(source_paths, list):
                        raise RequestError("source_paths deve ser uma lista")
                    self._json(self.jarvis.broker.incorporate_knowledge(
                        mission_id,
                        str(payload.get("title", "")),
                        str(payload.get("kind", "knowledge")),
                        [str(item) for item in source_paths],
                        str(payload.get("summary", "")),
                    ), 201)
                    return
                if action == "resume":
                    if self.jarvis.broker.show(mission_id).get("status") == "RECOVERY_REQUIRED":
                        raise RequestError("a missão interrompida exige uma estratégia explícita em /recover", 409)
                    self.jarvis.broker.start_async(mission_id)
                    self._json(self.jarvis.broker.show(mission_id))
                    return
                if action == "recover":
                    payload = self._read_json()
                    strategy = str(payload.get("strategy", "")).strip()
                    confirm_unknown = payload.get("confirm_unknown") is True
                    self._json(self.jarvis.broker.recover_mission(mission_id, strategy, confirm_unknown=confirm_unknown))
                    return
                if action == "open-folder":
                    workspace = self.jarvis.broker.authorized_workspace(mission_id)
                    try:
                        if os.name == "nt":
                            os.startfile(str(workspace))  # type: ignore[attr-defined]
                        else:
                            webbrowser.open(workspace.as_uri())
                    except OSError as exc:
                        self._json({"opened": False, "path": str(workspace), "error": str(exc)}, 200)
                    else:
                        self._json({"opened": True, "path": str(workspace)})
                    return
                if action == "cancel":
                    mission = self.jarvis.broker.cancel_mission(mission_id)
                    self._json(mission, 202 if mission.get("status") == "CANCEL_REQUESTED" else 200)
                    return
            self._json({"error": "rota não encontrada"}, 404)
        except KeyError as exc:
            self._json({"error": str(exc)}, 404)
        except PermissionError as exc:
            self._json({"error": str(exc)}, 403)
        except RequestError as exc:
            self._json({"error": str(exc)}, exc.status)
        except ValueError as exc:
            self._json({"error": _configuration_error_message(exc)}, 400)
        except ProviderError as exc:
            self._json({"error": provider_error_message(exc)}, 502)
        except VoiceError as exc:
            self._json({"error": str(exc)}, 503)
        except BrokenPipeError:
            return
        except Exception as exc:
            self._json({"error": f"erro interno: {type(exc).__name__}"}, 500)

    def _serve_artifact(self, mission_id: str, relative_parts: list[str]) -> None:
        if any(part in {"", ".", ".."} or "\\" in part for part in relative_parts):
            raise RequestError("caminho de artefato inválido", 400)
        workspace = self.jarvis.broker.authorized_workspace(mission_id)
        relative = Path(*relative_parts).as_posix()
        listed_paths = {item["path"] for item in self.jarvis.broker.artifacts(mission_id)}
        if relative not in listed_paths:
            raise RequestError("artefato não encontrado", 404)
        artifact = (workspace.joinpath(*relative_parts)).resolve()
        try:
            artifact.relative_to(workspace)
        except ValueError as exc:
            raise PermissionError("artefato fora do workspace autorizado") from exc
        if not artifact.is_file():
            raise RequestError("artefato não encontrado", 404)
        mime, _ = mimetypes.guess_type(artifact.name)
        size = artifact.stat().st_size
        start = 0
        end = size - 1
        status = 200
        range_header = self.headers.get("Range", "")
        if range_header:
            if not range_header.startswith("bytes=") or "," in range_header:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            requested = range_header[6:].split("-", 1)
            try:
                if len(requested) != 2:
                    raise ValueError
                if requested[0] == "":
                    suffix = int(requested[1])
                    if suffix <= 0:
                        raise ValueError
                    start = max(0, size - suffix)
                else:
                    start = int(requested[0])
                    end = int(requested[1]) if requested[1] else end
                    if start < 0 or start >= size or end < start:
                        raise ValueError
                    end = min(end, size - 1)
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            status = 206
        content_length = 0 if size == 0 else max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Disposition", f"inline; filename*=UTF-8''{quote(artifact.name)}")
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(content_length))
        self.end_headers()
        with artifact.open("rb") as handle:
            handle.seek(start)
            remaining = content_length
            while remaining:
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _audio(self, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _stream_events(self, mission_id: str) -> None:
        self.jarvis.broker.show(mission_id)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        last_sequence = 0
        last_snapshot = None
        deadline = time.monotonic() + 6 * 60 * 60
        try:
            while time.monotonic() < deadline:
                mission = self.jarvis.broker.show(mission_id)
                snapshot = (
                    mission.get("status"),
                    mission.get("activity_state"),
                    mission.get("last_activity_at"),
                    mission.get("last_event"),
                    mission.get("native_provider"),
                    mission.get("native_model"),
                    mission.get("native_version"),
                )
                if snapshot != last_snapshot:
                    self._sse("status", {"mission": mission})
                    last_snapshot = snapshot
                for event in self.jarvis.broker.event_records(mission_id):
                    if event["sequence"] > last_sequence:
                        self._sse("event", event)
                        last_sequence = event["sequence"]
                if mission["status"] in TERMINAL_STATES:
                    self._sse("done", {"mission": mission, "artifacts": self.jarvis.broker.artifacts(mission_id)})
                    return
                time.sleep(0.5)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def _sse(self, event: str, payload: object) -> None:
        raw = json.dumps(payload, ensure_ascii=False)
        self.wfile.write(f"event: {event}\ndata: {raw}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _serve_static(self) -> None:
        relative = unquote(urlparse(self.path).path.lstrip("/")) or "index.html"
        candidate = (self.jarvis.static_root / relative).resolve()
        try:
            candidate.relative_to(self.jarvis.static_root)
        except ValueError:
            self._json({"error": "arquivo fora da interface"}, 403)
            return
        if not candidate.is_file():
            candidate = self.jarvis.static_root / "index.html"
        if not candidate.is_file():
            self._json({"error": "interface ainda não compilada; execute npm run build em ui"}, 503)
            return
        data = candidate.read_bytes()
        mime, _ = mimetypes.guess_type(candidate.name)
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    parser = argparse.ArgumentParser(description="Jarvis local UI/API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4318)
    parser.add_argument("--data-dir", default=None, help="diretório persistente fora da instalação")
    parser.add_argument("--static-root", default=None, help="diretório da interface compilada")
    parser.add_argument("--codex", default="codex.exe")
    parser.add_argument("--opencode", default=None)
    parser.add_argument("--opencode-model", default=None)
    parser.add_argument("--claude", default=None)
    parser.add_argument("--claude-model", default=None)
    parser.add_argument("--cline", default=None)
    parser.add_argument("--cline-provider", default=None)
    parser.add_argument("--cline-model", default=None)
    parser.add_argument("--goose", default=None)
    parser.add_argument("--goose-provider", default=None)
    parser.add_argument("--goose-model", default=None)
    parser.add_argument("--hermes-python", default=None)
    parser.add_argument("--hermes-provider", default=None)
    parser.add_argument("--hermes-model", default=None)
    parser.add_argument("--hermes-base-url", default=None)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()

    root = Path(args.data_dir).expanduser().resolve() if args.data_dir else Path(__file__).resolve().parent.parent
    root.mkdir(parents=True, exist_ok=True)
    if args.data_dir:
        os.environ["MELO_KNOWLEDGE_ROOT"] = str(root / "data" / "learned_knowledge")
    static_root = Path(args.static_root).expanduser().resolve() if args.static_root else root / "ui" / "dist"
    broker = MissionBroker(
        root,
        codex_path=args.codex,
        opencode_path=args.opencode,
        opencode_model=args.opencode_model,
        claude_path=args.claude,
        claude_model=args.claude_model,
        cline_path=args.cline,
        cline_provider=args.cline_provider,
        cline_model=args.cline_model,
        goose_path=args.goose,
        goose_provider=args.goose_provider,
        goose_model=args.goose_model,
        hermes_python_path=args.hermes_python,
        hermes_provider=args.hermes_provider,
        hermes_model=args.hermes_model,
        hermes_base_url=args.hermes_base_url,
    )
    cognitive = CognitiveAssistant(root, broker)
    server = JarvisHTTPServer((args.host, args.port), JarvisRequestHandler, broker, static_root, cognitive)
    actual_port = int(server.server_address[1])
    url = f"http://{args.host}:{actual_port}/"
    print(f"Jarvis disponível em {url}", flush=True)
    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        broker.close()


if __name__ == "__main__":
    main()
