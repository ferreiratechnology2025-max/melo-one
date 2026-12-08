from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import sys
from pathlib import Path


def _load_handler(plugin_dir: Path, entrypoint: str):
    module_name, function_name = entrypoint.split(":", 1)
    module_path = (plugin_dir / module_name).resolve()
    if plugin_dir.resolve() not in module_path.parents:
        raise ValueError("entrypoint escapes plugin directory")
    spec = importlib.util.spec_from_file_location(f"nucleo_runtime_plugin_{plugin_dir.name}", module_path)
    if spec is None or spec.loader is None:
        raise ImportError("plugin entrypoint cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, function_name)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plugin-dir", required=True)
    parser.add_argument("--entrypoint", required=True)
    args = parser.parse_args()
    try:
        request = json.loads(sys.stdin.readline())
        context = request.get("context", {})
        workspace = Path(context["workspace"]).resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        os.chdir(workspace)
        allowed = set(context.get("allowed_env", []))
        os.environ.clear()
        for key in allowed:
            if key in context.get("environment", {}):
                os.environ[key] = str(context["environment"][key])
        handler = _load_handler(Path(args.plugin_dir), args.entrypoint)
        with contextlib.redirect_stdout(sys.stderr):
            result = handler(request, {"mission_id": context.get("mission_id"), "attempt": context.get("attempt"), "workspace": str(workspace)})
        if not isinstance(result, dict):
            raise ValueError("plugin returned a non-object result")
        response = {"execution_id": request.get("execution_id"), **result}
    except Exception as exc:
        response = {"execution_id": None, "status": "failed", "output": {}, "evidence": [], "error": str(exc)}
    sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
