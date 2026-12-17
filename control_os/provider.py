from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from .contracts import Evaluation


class ProviderError(RuntimeError):
    def __init__(self, code: str, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable


def provider_error_message(error: ProviderError) -> str:
    return {
        "missing_credential": "A chave API não está configurada. Informe a chave diretamente ou uma variável de ambiente.",
        "authentication": "A chave API foi recusada pelo provedor. Confirme a chave e a URL base.",
        "unavailable": "Não foi possível acessar o provedor. Confirme a URL base e se o serviço está disponível.",
        "timeout": "O provedor demorou além do limite configurado para responder.",
        "rate_limit": "O provedor atingiu o limite de requisições. Tente novamente mais tarde.",
        "invalid_json": "O provedor respondeu em um formato inválido.",
        "credential_storage": "Não foi possível ler a chave protegida no backend.",
        "context_limit": "A solicitação excede o contexto configurado para este modelo.",
    }.get(error.code, "Não foi possível comunicar com o provedor configurado.")


class ModelProvider:
    model_name = "abstract"
    adapter_name = "abstract"
    last_usage: dict[str, int] = {}
    last_cost: float | None = None
    last_cost_source: str | None = None

    def plan(self, objective: str, acceptance: list[dict[str, Any]], capabilities: list[dict[str, Any]], feedback: str = "") -> dict[str, Any]:
        raise NotImplementedError

    def evaluate(self, objective: str, acceptance: list[dict[str, Any]], evidence: list[dict[str, Any]], feedback: str = "") -> Evaluation:
        raise NotImplementedError

    def interpret(self, system: str, messages: list[dict[str, str]]) -> dict[str, Any]:
        raise ProviderError("unsupported", "conversational interpretation is not supported by this adapter")

    def discover_models(self) -> list[dict[str, Any]]:
        raise ProviderError("unsupported", "model discovery is not supported by this adapter")

    def test_connection(self) -> dict[str, Any]:
        raise ProviderError("unsupported", "connectivity testing is not supported by this adapter")


def _json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ProviderError("invalid_json", "provider response did not contain a JSON object")
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ProviderError("invalid_json", "provider response was not valid JSON") from exc
    if not isinstance(value, dict):
        raise ProviderError("invalid_json", "provider response was not a JSON object")
    return value


def _usage(raw: dict[str, Any]) -> dict[str, int]:
    usage = raw.get("usage") or {}
    result: dict[str, int] = {}
    for target, keys in (("input_tokens", ("prompt_tokens", "prompt_eval_count")), ("output_tokens", ("completion_tokens", "eval_count"))):
        for key in keys:
            if isinstance(usage.get(key), int):
                result[target] = usage[key]
                break
            if isinstance(raw.get(key), int):
                result[target] = raw[key]
                break
    return result


def _reported_cost(raw: dict[str, Any]) -> float | None:
    for container in (raw.get("usage"), raw):
        if not isinstance(container, dict):
            continue
        for key in ("cost", "total_cost", "totalCost", "cost_usd", "total_cost_usd"):
            value = container.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                return float(value)
    return None


class _HttpProvider(ModelProvider):
    def __init__(self, model_name: str, endpoint: str, timeout: int = 180, temperature: float = 0.1, max_output_tokens: int = 2048, context_limit: int | None = None):
        self.model_name = model_name
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.context_limit = context_limit
        self.last_usage = {}
        self.last_cost = None
        self.last_cost_source = None
        self.last_call_duration_ms = 0

    def _check_context(self, system: str, messages: list[dict[str, str]]) -> None:
        if self.context_limit and len(json.dumps([{"role": "system", "content": system}, *messages], ensure_ascii=False)) // 4 + self.max_output_tokens > self.context_limit:
            raise ProviderError("context_limit", "request exceeds the configured provider context limit")

    def _request_json(self, url: str, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
        started = time.perf_counter()
        self.last_usage = {}
        self.last_cost = None
        self.last_cost_source = None
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            code = "authentication" if exc.code in (401, 403) else "rate_limit" if exc.code == 429 else "http_error"
            raise ProviderError(code, f"provider HTTP error {exc.code}", exc.code, exc.code == 429 or exc.code >= 500) from exc
        except urllib.error.URLError as exc:
            raise ProviderError("unavailable", "provider endpoint is unavailable", retryable=True) from exc
        except TimeoutError as exc:
            raise ProviderError("timeout", "provider request timed out", retryable=True) from exc
        except json.JSONDecodeError as exc:
            raise ProviderError("invalid_json", "provider returned invalid JSON") from exc
        self.last_call_duration_ms = int((time.perf_counter() - started) * 1000)
        self.last_usage = _usage(raw)
        self.last_cost = _reported_cost(raw)
        self.last_cost_source = "provider_response" if self.last_cost is not None else None
        return raw


class OllamaProvider(_HttpProvider):
    adapter_name = "ollama"

    def __init__(self, model_name: str, endpoint: str = "http://127.0.0.1:11434", timeout: int = 180, temperature: float = 0.1, max_output_tokens: int = 2048, context_limit: int | None = None):
        super().__init__(model_name, endpoint, timeout, temperature, max_output_tokens, context_limit)

    def _chat_messages(self, system: str, messages: list[dict[str, str]], json_mode: bool = True) -> str | dict[str, Any]:
        self._check_context(system, messages)
        payload = {"model": self.model_name, "stream": False, "options": {"temperature": self.temperature, "num_predict": self.max_output_tokens}, "messages": [{"role": "system", "content": system}, *messages]}
        if json_mode:
            payload["format"] = "json"
        raw = self._request_json(f"{self.endpoint}/api/chat", payload, {"Content-Type": "application/json"})
        content = str(raw.get("message", {}).get("content", ""))
        return _json_object(content) if json_mode else content

    def _chat(self, system: str, user: str) -> dict[str, Any]:
        return self._chat_messages(system, [{"role": "user", "content": user}])  # type: ignore[return-value]

    def interpret(self, system: str, messages: list[dict[str, str]]) -> dict[str, Any]:
        return self._chat_messages(system, messages)  # type: ignore[return-value]

    def plan(self, objective: str, acceptance: list[dict[str, Any]], capabilities: list[dict[str, Any]], feedback: str = "") -> dict[str, Any]:
        system = "You are the cognitive planner of a controlled operational system. Return only JSON. Choose exactly one listed capability; never invent capabilities, permissions, shell commands, policy changes, or secrets. The plan must have capability_id, arguments, rationale. Arguments must be compatible with the capability schema."
        result = self._chat(system, json.dumps({"objective": objective, "acceptance_criteria": acceptance, "available_capabilities": capabilities, "previous_feedback": feedback}, ensure_ascii=False))
        if "capability_id" not in result and "capability" in result:
            result["capability_id"] = result.pop("capability")
        result.setdefault("arguments", {})
        return result

    def evaluate(self, objective: str, acceptance: list[dict[str, Any]], evidence: list[dict[str, Any]], feedback: str = "") -> Evaluation:
        system = "You are the cognitive reviewer of a controlled operational system. Return only JSON with decision (approve or reject), reason, correction, and optional learning. Approve only when independent evidence satisfies every acceptance criterion. Do not trust a plugin success flag. If approved, learning may contain should_learn, title, kind, source_paths, summary, and supersedes; select only safe, reusable, validated knowledge and leave should_learn false when none is appropriate."
        result = self._chat(system, json.dumps({"objective": objective, "acceptance_criteria": acceptance, "independent_evidence": evidence, "previous_feedback": feedback}, ensure_ascii=False))
        return _evaluation(result)

    def discover_models(self) -> list[dict[str, Any]]:
        return self._request_json(f"{self.endpoint}/api/tags").get("models", [])

    def test_connection(self) -> dict[str, Any]:
        models = self.discover_models()
        return {"ok": True, "adapter": self.adapter_name, "model_count": len(models)}


class OpenAIChatProvider(_HttpProvider):
    adapter_name = "openai_chat"

    def __init__(self, model_name: str, endpoint: str, credential_env: str | None = None, timeout: int = 180, temperature: float = 0.1, max_output_tokens: int = 2048, context_limit: int | None = None, credential: str | None = None):
        super().__init__(model_name, endpoint, timeout, temperature, max_output_tokens, context_limit)
        self.credential_env = credential_env
        self.credential = credential

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        key = self.credential
        if not key and self.credential_env:
            import os
            key = os.environ.get(self.credential_env)
            if not key:
                raise ProviderError("missing_credential", f"credential environment variable {self.credential_env} is not set")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _chat_messages(self, system: str, messages: list[dict[str, str]], json_mode: bool = True) -> str | dict[str, Any]:
        self._check_context(system, messages)
        payload = {"model": self.model_name, "temperature": self.temperature, "max_tokens": self.max_output_tokens, "messages": [{"role": "system", "content": system}, *messages]}
        for parse_attempt in range(2):
            raw = self._request_json(f"{self.endpoint}/chat/completions", payload, self._headers())
            choices = raw.get("choices") or []
            content = choices[0].get("message", {}).get("content", "") if choices else ""
            if not json_mode:
                return str(content)
            try:
                return _json_object(content)
            except ProviderError:
                if parse_attempt == 0:
                    continue
                raise
        raise ProviderError("invalid_json", "provider response was not a JSON object")

    def _chat(self, system: str, user: str) -> dict[str, Any]:
        return self._chat_messages(system, [{"role": "user", "content": user}])  # type: ignore[return-value]

    def interpret(self, system: str, messages: list[dict[str, str]]) -> dict[str, Any]:
        return self._chat_messages(system, messages)  # type: ignore[return-value]

    def plan(self, objective: str, acceptance: list[dict[str, Any]], capabilities: list[dict[str, Any]], feedback: str = "") -> dict[str, Any]:
        result = self._chat("Return only a JSON object with capability_id, arguments, and rationale. Choose exactly one capability from the supplied list. Never invent tools or permissions.", json.dumps({"objective": objective, "acceptance_criteria": acceptance, "available_capabilities": capabilities, "previous_feedback": feedback}, ensure_ascii=False))
        if "capability_id" not in result and "capability" in result:
            result["capability_id"] = result.pop("capability")
        result.setdefault("arguments", {})
        return result

    def evaluate(self, objective: str, acceptance: list[dict[str, Any]], evidence: list[dict[str, Any]], feedback: str = "") -> Evaluation:
        result = self._chat("Return only JSON with decision (approve or reject), reason, correction, and optional learning. Approve only if every acceptance criterion passes in independent evidence. If approved, learning may contain should_learn, title, kind, source_paths, summary, and supersedes; select only safe, reusable, validated knowledge and leave should_learn false when none is appropriate.", json.dumps({"objective": objective, "acceptance_criteria": acceptance, "independent_evidence": evidence, "previous_feedback": feedback}, ensure_ascii=False))
        return _evaluation(result)

    def discover_models(self) -> list[dict[str, Any]]:
        return self._request_json(f"{self.endpoint}/models", headers=self._headers()).get("data", [])

    def test_connection(self) -> dict[str, Any]:
        models = self.discover_models()
        return {"ok": True, "adapter": self.adapter_name, "model_count": len(models)}


def _evaluation(result: dict[str, Any]) -> Evaluation:
    decision = str(result.get("decision", "reject")).lower()
    if result.get("approved") is True:
        decision = "approve"
    if decision not in {"approve", "reject"}:
        decision = "reject"
    metadata = {"learning": result["learning"]} if isinstance(result.get("learning"), dict) else {}
    return Evaluation(decision, str(result.get("reason", "provider did not provide a reason")), str(result.get("correction", "")), metadata)


class SimulatedProvider(ModelProvider):
    model_name = "simulated-test-provider"
    adapter_name = "simulated"
    last_usage = {}

    def plan(self, objective: str, acceptance: list[dict[str, Any]], capabilities: list[dict[str, Any]], feedback: str = "") -> dict[str, Any]:
        artifact = next(item for item in capabilities if item["id"] == "artifact.create")
        return {"capability_id": artifact["id"], "arguments": {"artifact_name": "cognitive-proof.json", "title": "Control OS Cognitive Proof", "body": "objetivo -> evidencia -> decisão", "metadata": {"source": "simulated"}}, "rationale": "selected the registered artifact producer"}

    def evaluate(self, objective: str, acceptance: list[dict[str, Any]], evidence: list[dict[str, Any]], feedback: str = "") -> Evaluation:
        failed = [item for item in evidence if item.get("passed") is False]
        if failed:
            return Evaluation("reject", "independent evidence shows the delivery is inadequate", "produce the artifact again with every missing acceptance field")
        return Evaluation("approve", "independent evidence satisfies all acceptance criteria")

    def interpret(self, system: str, messages: list[dict[str, str]]) -> dict[str, Any]:
        return {"action": "respond", "response": "O provedor simulado está ativo apenas para testes determinísticos."}

    def discover_models(self) -> list[dict[str, Any]]:
        return [{"id": self.model_name, "owned_by": "test"}]

    def test_connection(self) -> dict[str, Any]:
        return {"ok": True, "adapter": self.adapter_name, "model_count": 1}


def available_ollama_models(endpoint: str = "http://127.0.0.1:11434") -> list[dict[str, Any]]:
    return OllamaProvider("unused", endpoint).discover_models()


def choose_local_model(models: list[dict[str, Any]]) -> str:
    preferred = ("qwen3:8b", "qwen2.5:7b", "phi4-mini:latest", "qwen35-9b:latest", "llama3.1:latest")
    names = {item.get("name") or item.get("model") for item in models if "embedding" not in str(item.get("name", ""))}
    for candidate in preferred:
        if candidate in names:
            return candidate
    if names:
        return sorted(names)[0]
    raise ProviderError("no_models", "no local completion model is available in Ollama")
