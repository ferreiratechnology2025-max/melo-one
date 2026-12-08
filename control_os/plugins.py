from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .contracts import ExecutionResult, PluginManifest
from .plugin_runtime import SubprocessPluginRuntime


class PluginRegistry:
    """Declarative registry: discovery reads metadata and hashes only; it never imports plugins."""

    def __init__(self, plugins_root: Path, registry_path: Path | None = None, runtime: SubprocessPluginRuntime | None = None):
        self.plugins_root = Path(plugins_root)
        self.registry_path = Path(registry_path or self.plugins_root.parent / "data" / "plugin_registry.json")
        self.runtime = runtime or SubprocessPluginRuntime(self.plugins_root.parent)
        self.manifests: dict[str, PluginManifest] = {}
        self.plugin_dirs: dict[str, Path] = {}
        self.code_hashes: dict[str, str] = {}
        self.capabilities: dict[str, dict[str, Any]] = {}
        self.capability_plugins: dict[str, str] = {}
        self.handlers: dict[str, None] = {}
        self.enabled_plugins: dict[str, dict[str, Any]] = {}

    def discover(self) -> list[PluginManifest]:
        self.manifests.clear()
        self.plugin_dirs.clear()
        self.code_hashes.clear()
        self.capabilities.clear()
        self.capability_plugins.clear()
        self.handlers.clear()
        for manifest_path in sorted(self.plugins_root.glob("*/manifest.json")):
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = PluginManifest.from_dict(raw)
            if manifest.plugin_id in self.manifests:
                raise ValueError(f"duplicate plugin id: {manifest.plugin_id}")
            if manifest.timeout_seconds <= 0:
                raise ValueError("plugin timeout must be positive")
            if manifest.max_output_bytes <= 0:
                raise ValueError("plugin max_output_bytes must be positive")
            plugin_dir = manifest_path.parent.resolve()
            code_hash = self._code_hash(plugin_dir)
            if manifest.contract_version == "2.0" and manifest.code_hash != code_hash:
                raise ValueError(f"plugin code hash mismatch: {manifest.plugin_id}")
            self.manifests[manifest.plugin_id] = manifest
            self.plugin_dirs[manifest.plugin_id] = plugin_dir
            self.code_hashes[manifest.plugin_id] = code_hash
            for capability in manifest.capabilities:
                capability_id = capability["id"]
                if capability_id in self.capabilities:
                    raise ValueError(f"duplicate capability id: {capability_id}")
                self.capabilities[capability_id] = capability
                self.capability_plugins[capability_id] = manifest.plugin_id
        self._load_enabled()
        return list(self.manifests.values())

    @staticmethod
    def _code_hash(plugin_dir: Path) -> str:
        digest = hashlib.sha256()
        for path in sorted(path for path in plugin_dir.rglob("*") if path.is_file() and path.name != "manifest.json" and "__pycache__" not in path.parts):
            digest.update(path.relative_to(plugin_dir).as_posix().encode("utf-8"))
            digest.update(path.read_bytes())
        return f"sha256:{digest.hexdigest()}"

    def _load_enabled(self) -> None:
        if not self.registry_path.exists():
            self.enabled_plugins = {}
            return
        raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        self.enabled_plugins = {}
        for plugin_id, registration in raw.get("enabled_plugins", {}).items():
            if plugin_id not in self.manifests:
                continue
            if registration.get("version") != self.manifests[plugin_id].version or registration.get("code_hash") != self.code_hashes[plugin_id]:
                continue
            self.enabled_plugins[plugin_id] = registration
        for capability_id, plugin_id in self.capability_plugins.items():
            if plugin_id in self.enabled_plugins:
                self.handlers[capability_id] = None

    def _save_enabled(self) -> None:
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self.registry_path.write_text(json.dumps({"version": 2, "enabled_plugins": self.enabled_plugins}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def enable(self, plugin_id: str, trust: str = "untrusted") -> None:
        manifest = self.manifests.get(plugin_id)
        if not manifest:
            raise KeyError(f"plugin not found: {plugin_id}")
        if trust != "project_trusted" and not self.runtime.safe_for_untrusted:
            raise PermissionError("untrusted plugins are blocked because no safe isolation backend is available")
        self.enabled_plugins[plugin_id] = {"version": manifest.version, "code_hash": self.code_hashes[plugin_id], "trust": trust}
        self._save_enabled()
        self._load_enabled()

    def disable(self, plugin_id: str) -> None:
        self.enabled_plugins.pop(plugin_id, None)
        self._save_enabled()
        self._load_enabled()

    def capability(self, capability_id: str) -> dict[str, Any]:
        plugin_id = self.capability_plugins.get(capability_id)
        if not plugin_id or plugin_id not in self.enabled_plugins:
            raise KeyError(f"capability is not enabled: {capability_id}")
        capability = dict(self.capabilities[capability_id])
        manifest = self.manifests[plugin_id]
        capability.update({"plugin_id": plugin_id, "plugin_version": manifest.version, "plugin_hash": self.code_hashes[plugin_id], "declared_permissions": manifest.permissions})
        return capability

    def descriptions(self) -> list[dict[str, Any]]:
        return [self.capability(capability_id) for capability_id in sorted(self.handlers)]

    def all_descriptions(self) -> list[dict[str, Any]]:
        descriptions = []
        for capability_id, capability in sorted(self.capabilities.items()):
            plugin_id = self.capability_plugins[capability_id]
            manifest = self.manifests[plugin_id]
            item = dict(capability)
            item.update({"plugin_id": plugin_id, "plugin_version": manifest.version, "plugin_hash": self.code_hashes[plugin_id], "enabled": plugin_id in self.enabled_plugins, "runtime": manifest.runtime})
            descriptions.append(item)
        return descriptions

    def registry_state(self) -> dict[str, Any]:
        return {"plugins": [{"plugin_id": plugin_id, "version": manifest.version, "contract_version": manifest.contract_version, "code_hash": self.code_hashes[plugin_id], "enabled": plugin_id in self.enabled_plugins, "trust": self.enabled_plugins.get(plugin_id, {}).get("trust", "disabled")} for plugin_id, manifest in sorted(self.manifests.items())]}

    def verifier_for(self, capability_id: str) -> str | None:
        return self.capability(capability_id).get("verifier_capability")

    def execute(self, capability_id: str, arguments: dict[str, Any], context: dict[str, Any]) -> ExecutionResult:
        capability = self.capability(capability_id)
        plugin_id = capability["plugin_id"]
        manifest = self.manifests[plugin_id]
        request = {"plugin_id": plugin_id, "plugin_version": manifest.version, "plugin_hash": self.code_hashes[plugin_id], "capability_id": capability_id, "arguments": arguments}
        return self.runtime.execute(manifest, self.plugin_dirs[plugin_id], request, context)
