from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from .database import MissionStore
from .provider import ModelProvider, OllamaProvider, OpenAIChatProvider, ProviderError, SimulatedProvider
from .provider_secrets import ProviderSecretError, ProviderSecretStore


class ManagedProvider(ModelProvider):
    def __init__(
        self,
        provider: ModelProvider,
        profile: dict[str, Any],
        store: MissionStore | None,
        call_recorder: Callable[[dict[str, Any]], Any] | None = None,
        context: Mapping[str, Any] | None = None,
    ):
        self.provider = provider
        self.profile = profile
        self.store = store
        self.call_recorder = call_recorder
        self.context = dict(context or {})
        self.model_name = provider.model_name
        self.adapter_name = profile["adapter"]

    def _invoke(self, operation: str, *args: Any) -> Any:
        retries = int(self.profile.get("retry_limit", 0))
        for attempt in range(1, retries + 2):
            started = time.perf_counter()
            try:
                result = getattr(self.provider, operation)(*args)
            except ProviderError as exc:
                self._record(operation, attempt, int((time.perf_counter() - started) * 1000), "error", exc.code)
                if exc.retryable and attempt <= retries:
                    continue
                raise
            except Exception as exc:
                self._record(operation, attempt, int((time.perf_counter() - started) * 1000), "error", "unexpected")
                raise ProviderError("unexpected", "provider adapter failed") from exc
            self._record(operation, attempt, int((time.perf_counter() - started) * 1000), "succeeded", None)
            return result
        raise ProviderError("retry_exhausted", "provider retry limit exhausted")

    def _record(self, operation: str, attempt: int, duration_ms: int, status: str, error_code: str | None) -> None:
        usage = getattr(self.provider, "last_usage", {}) or {}
        record = {
            **self.context,
            "profile_id": self.profile["id"],
            "adapter": self.profile["adapter"],
            "model": self.model_name,
            "operation": operation,
            "duration_ms": duration_ms,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "reported_cost": getattr(self.provider, "last_cost", None),
            "cost_source": getattr(self.provider, "last_cost_source", None),
            "status": status,
            "error_code": error_code,
            "billing_mode": {"ollama": "local", "openai_chat": "api", "simulated": "test"}.get(self.profile["adapter"], "unknown"),
        }
        if self.store:
            self.store.add_provider_call(
                self.profile["id"], self.profile["adapter"], self.model_name, operation, duration_ms,
                usage.get("input_tokens"), usage.get("output_tokens"), attempt, status, error_code,
            )
        if self.call_recorder:
            try:
                self.call_recorder({**record, "attempt": attempt})
            except Exception:
                pass

    @property
    def endpoint(self) -> str:
        return self.profile.get("base_url", "")

    def plan(self, objective, acceptance, capabilities, feedback=""):
        return self._invoke("plan", objective, acceptance, capabilities, feedback)

    def evaluate(self, objective, acceptance, evidence, feedback=""):
        return self._invoke("evaluate", objective, acceptance, evidence, feedback)

    def interpret(self, system, messages):
        return self._invoke("interpret", system, messages)

    def discover_models(self):
        return self._invoke("discover_models")

    def test_connection(self):
        return self._invoke("test_connection")


class ProviderManager:
    VERSION = 1

    def __init__(self, config_path: Path, store: MissionStore | None = None, call_recorder: Callable[[dict[str, Any]], Any] | None = None):
        self.config_path = Path(config_path)
        self.store = store
        self.call_recorder = call_recorder
        self.secrets = ProviderSecretStore(self.config_path.with_name("provider_secrets.json"))
        self.adapters: dict[str, Callable[[dict[str, Any]], ModelProvider]] = {
            "ollama": self._ollama,
            "openai_chat": self._openai_chat,
            "simulated": self._simulated,
        }
        self.config = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.config_path.exists():
            return {"version": self.VERSION, "active_profile": None, "profiles": []}
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        if raw.get("version") != self.VERSION or not isinstance(raw.get("profiles"), list):
            raise ValueError("unsupported provider profile configuration")
        normalized = False
        for profile in raw["profiles"]:
            if str(profile.get("credential_env", "")).strip().casefold() in {"none", "null"}:
                profile["credential_env"] = None
                normalized = True
            self.validate(profile)
        if normalized:
            self.config = raw
            self.save()
        return raw

    def save(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(self.config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def register_adapter(self, name: str, factory: Callable[[dict[str, Any]], ModelProvider]) -> None:
        self.adapters[name] = factory

    def validate(self, profile: dict[str, Any]) -> None:
        required = ("id", "name", "adapter", "model", "timeout", "retry_limit", "max_output_tokens", "temperature", "capabilities", "active")
        missing = [key for key in required if key not in profile]
        if missing:
            raise ValueError(f"provider profile missing fields: {', '.join(missing)}")
        if profile["adapter"] not in self.adapters:
            raise ValueError(f"unknown provider adapter: {profile['adapter']}")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", profile["id"]):
            raise ValueError("provider profile id contains invalid characters")
        endpoint = profile.get("base_url", "")
        if profile["adapter"] != "simulated":
            parsed = urlparse(endpoint)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("provider base_url must be an HTTP(S) URL")
            if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("remote provider endpoints must use HTTPS")
        if not isinstance(profile["timeout"], int) or profile["timeout"] <= 0:
            raise ValueError("timeout must be a positive integer")
        if not isinstance(profile["retry_limit"], int) or profile["retry_limit"] < 0:
            raise ValueError("retry_limit must be a non-negative integer")
        if not isinstance(profile["max_output_tokens"], int) or profile["max_output_tokens"] <= 0:
            raise ValueError("max_output_tokens must be positive")
        if not isinstance(profile["temperature"], (int, float)) or not 0 <= profile["temperature"] <= 2:
            raise ValueError("temperature must be between 0 and 2")
        if profile.get("context_limit") is not None and (not isinstance(profile["context_limit"], int) or profile["context_limit"] <= 0):
            raise ValueError("context_limit must be positive when configured")
        if any(key.lower() in {"api_key", "token", "password", "secret", "credential"} for key in profile):
            raise ValueError("profiles must reference credentials, never store credential values")
        if profile.get("credential_env") and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", profile["credential_env"]):
            raise ValueError("credential_env must be a valid environment variable name")

    def add_profile(self, profile: dict[str, Any], credential: str | None = None) -> None:
        self.validate(profile)
        if any(item["id"] == profile["id"] for item in self.config["profiles"]):
            raise ValueError("provider profile already exists")
        self.config["profiles"].append(profile)
        try:
            self.save()
            if credential is not None:
                self.set_credential(profile["id"], credential)
        except Exception:
            self.config["profiles"] = [item for item in self.config["profiles"] if item["id"] != profile["id"]]
            self.save()
            raise

    def edit_profile(self, profile_id: str, changes: dict[str, Any], credential: str | None = None) -> None:
        profile = self.get_profile(profile_id)
        updated = {**profile, **{key: value for key, value in changes.items() if value is not None}}
        self.validate(updated)
        self.config["profiles"] = [updated if item["id"] == profile_id else item for item in self.config["profiles"]]
        self.save()
        if credential is not None:
            self.set_credential(profile_id, credential)

    def set_credential(self, profile_id: str, credential: str | None) -> None:
        self.get_profile(profile_id)
        self.secrets.set(profile_id, credential.strip() if credential else None)

    def _credential(self, profile: dict[str, Any]) -> str | None:
        try:
            direct = self.secrets.get(profile["id"])
        except ProviderSecretError as exc:
            raise ProviderError("credential_storage", str(exc)) from exc
        if direct:
            return direct
        credential_env = profile.get("credential_env")
        if credential_env:
            import os
            key = os.environ.get(credential_env)
            if not key:
                raise ProviderError("missing_credential", f"credential environment variable {credential_env} is not set")
            return key
        return None

    def get_profile(self, profile_id: str) -> dict[str, Any]:
        for profile in self.config["profiles"]:
            if profile["id"] == profile_id:
                return dict(profile)
        raise KeyError(f"provider profile not found: {profile_id}")

    def list_profiles(self) -> list[dict[str, Any]]:
        return [self._public(profile) for profile in self.config["profiles"]]

    def _public(self, profile: dict[str, Any]) -> dict[str, Any]:
        safe = dict(profile)
        safe["credential_configured"] = bool(profile.get("credential_env")) or self.secrets.has(profile["id"])
        safe["credential_env_ref"] = profile.get("credential_env")
        safe.pop("credential_env", None)
        return safe

    def select_active(self, profile_id: str) -> None:
        profile = self.get_profile(profile_id)
        if not profile.get("active", True):
            raise ValueError("cannot select an inactive provider profile")
        self.config["active_profile"] = profile_id
        self.save()

    def active_profile(self) -> dict[str, Any]:
        profile_id = self.config.get("active_profile")
        if not profile_id:
            raise ValueError("no active provider profile selected")
        return self.get_profile(profile_id)

    def build_provider(self, profile_id: str | None = None, context: Mapping[str, Any] | None = None) -> ManagedProvider:
        profile = self.get_profile(profile_id) if profile_id else self.active_profile()
        self.validate(profile)
        provider = self.adapters[profile["adapter"]](profile)
        return ManagedProvider(provider, profile, self.store, self.call_recorder, context)

    def test_connection(self, profile_id: str | None = None) -> dict[str, Any]:
        return self.build_provider(profile_id).test_connection()

    def discover_models(self, profile_id: str | None = None) -> list[dict[str, Any]]:
        return self.build_provider(profile_id).discover_models()

    def usage(self) -> list[dict[str, Any]]:
        return self.store.provider_calls() if self.store else []

    def _ollama(self, profile: dict[str, Any]) -> ModelProvider:
        return OllamaProvider(profile["model"], profile.get("base_url", "http://127.0.0.1:11434"), profile["timeout"], profile["temperature"], profile["max_output_tokens"], profile.get("context_limit"))

    def _openai_chat(self, profile: dict[str, Any]) -> ModelProvider:
        return OpenAIChatProvider(profile["model"], profile["base_url"], profile.get("credential_env"), profile["timeout"], profile["temperature"], profile["max_output_tokens"], profile.get("context_limit"), self._credential(profile))

    def _simulated(self, profile: dict[str, Any]) -> ModelProvider:
        return SimulatedProvider()


def profile_template(profile_id: str, name: str, adapter: str, base_url: str, model: str, credential_env: str | None = None) -> dict[str, Any]:
    return {"id": profile_id, "name": name, "adapter": adapter, "base_url": base_url, "model": model, "credential_env": credential_env, "context_limit": None, "max_output_tokens": 2048, "temperature": 0.1, "timeout": 180, "retry_limit": 0, "capabilities": ["plan", "evaluate"], "policy": "no automatic paid fallback", "active": True}
