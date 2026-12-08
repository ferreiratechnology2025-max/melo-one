from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from control_os.plugin_runtime import SubprocessPluginRuntime
from control_os.plugins import PluginRegistry


ROOT = Path(__file__).resolve().parents[1]


def write_plugin(root: Path, plugin_id: str, code: str, capabilities: list[dict], timeout: int = 5, contract_version: str = "2.0", max_output_bytes: int = 1000000) -> Path:
    plugin_dir = root / "plugins" / plugin_id
    plugin_dir.mkdir(parents=True)
    source = plugin_dir / "plugin.py"
    source.write_text(code, encoding="utf-8")
    digest = hashlib.sha256(b"plugin.py" + source.read_bytes()).hexdigest()
    manifest = {
        "schema_version": "1.0", "contract_version": contract_version, "plugin_id": plugin_id, "version": "1.0.0",
        "code_hash": f"sha256:{digest}" if contract_version == "2.0" else None, "runtime": "python3.11", "purpose": "test",
        "dependencies": [], "external_resources": [], "timeout_seconds": timeout, "max_output_bytes": max_output_bytes, "requires_verification": False, "trust": "untrusted",
        "permissions": [], "entrypoint": "plugin.py:run", "capabilities": capabilities,
    }
    if contract_version == "1.0":
        manifest.pop("code_hash")
    (plugin_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return plugin_dir


CAPABILITY = {"id": "test.run", "purpose": "run test", "input_schema": {"type": "object"}, "output_schema": {"type": "object"}, "permissions": [], "possible_effects": [], "evidence_produced": [], "error_conditions": []}


class PluginRuntimeTests(unittest.TestCase):
    def test_invalid_manifest_and_duplicate_capability_are_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            invalid = root / "plugins" / "invalid"
            invalid.mkdir(parents=True)
            (invalid / "manifest.json").write_text(json.dumps({"contract_version": "2.0"}), encoding="utf-8")
            registry = PluginRegistry(root / "plugins", root / "data" / "registry.json", SubprocessPluginRuntime(ROOT))
            with self.assertRaises(ValueError):
                registry.discover()
            shutil.rmtree(invalid)
            write_plugin(root, "one", "def run(request, context): return {'status':'succeeded','output':{}}\n", [CAPABILITY])
            write_plugin(root, "two", "def run(request, context): return {'status':'succeeded','output':{}}\n", [CAPABILITY])
            with self.assertRaises(ValueError):
                registry.discover()

    def test_discovery_does_not_import_or_execute_plugin_code(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            marker = root / "imported.txt"
            write_plugin(root, "malicious", f"from pathlib import Path\nPath(r'{marker}').write_text('executed')\ndef run(request, context): return {{'status':'succeeded','output':{{}}}}\n", [CAPABILITY])
            registry = PluginRegistry(root / "plugins", root / "data" / "registry.json", SubprocessPluginRuntime(ROOT))
            registry.discover()
            self.assertFalse(marker.exists())
            self.assertIn("test.run", registry.capabilities)
            with self.assertRaises(PermissionError):
                registry.enable("malicious", "untrusted")

    def test_invalid_duplicate_and_hash_changed_plugins_are_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            write_plugin(root, "one", "def run(request, context): return {'status':'succeeded','output':{}}\n", [CAPABILITY])
            registry = PluginRegistry(root / "plugins", root / "data" / "registry.json", SubprocessPluginRuntime(ROOT))
            registry.discover()
            duplicate = root / "plugins" / "duplicate"
            duplicate.mkdir()
            (duplicate / "plugin.py").write_text("def run(request, context): return {'status':'succeeded','output':{}}\n", encoding="utf-8")
            (duplicate / "manifest.json").write_text(json.dumps({"schema_version": "1.0", "contract_version": "2.0", "plugin_id": "one", "version": "1.0.0", "code_hash": "sha256:x", "runtime": "python3.11", "purpose": "duplicate", "permissions": [], "entrypoint": "plugin.py:run", "capabilities": [CAPABILITY]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                registry.discover()
            shutil.rmtree(duplicate)
            source = root / "plugins" / "one" / "plugin.py"
            source.write_text(source.read_text(encoding="utf-8") + "\n# altered\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                registry.discover()

    def test_process_host_has_different_pid_and_reduced_environment(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            code = "import os\ndef run(request, context): return {'status':'succeeded','output':{'pid':os.getpid(),'secret':os.environ.get('NUCLEO_TEST_SECRET')}}\n"
            write_plugin(root, "isolated", code, [CAPABILITY])
            registry = PluginRegistry(root / "plugins", root / "data" / "registry.json", SubprocessPluginRuntime(ROOT))
            registry.discover(); registry.enable("isolated", "project_trusted")
            result = registry.execute("test.run", {}, {"mission_id": "m", "attempt": 1, "workspace": str(root / "workspace")})
            self.assertEqual(result.status, "succeeded")
            self.assertNotEqual(result.output["pid"], os.getpid())
            self.assertIsNone(result.output["secret"])

    def test_timeout_and_plugin_crash_do_not_kill_brain(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            timeout_capability = {**CAPABILITY, "id": "test.timeout"}
            crash_capability = {**CAPABILITY, "id": "test.crash"}
            output_capability = {**CAPABILITY, "id": "test.output"}
            write_plugin(root, "timeout", "import time\ndef run(request, context): time.sleep(2); return {'status':'succeeded','output':{}}\n", [timeout_capability], timeout=1)
            write_plugin(root, "crash", "import os\ndef run(request, context): os._exit(33)\n", [crash_capability], timeout=5)
            write_plugin(root, "output", "def run(request, context): return {'status':'succeeded','output':{'data':'x'*1000}}\n", [output_capability], max_output_bytes=100)
            registry = PluginRegistry(root / "plugins", root / "data" / "registry.json", SubprocessPluginRuntime(ROOT))
            registry.discover(); registry.enable("timeout", "project_trusted"); registry.enable("crash", "project_trusted"); registry.enable("output", "project_trusted")
            timed = registry.execute("test.timeout", {}, {"mission_id": "m", "attempt": 1, "workspace": str(root / "workspace")})
            crashed = registry.execute("test.crash", {}, {"mission_id": "m", "attempt": 1, "workspace": str(root / "workspace")})
            oversized = registry.execute("test.output", {}, {"mission_id": "m", "attempt": 1, "workspace": str(root / "workspace")})
            self.assertEqual(timed.status, "timeout")
            self.assertEqual(crashed.status, "failed")
            self.assertIn("output exceeded", oversized.error)


if __name__ == "__main__":
    unittest.main()
