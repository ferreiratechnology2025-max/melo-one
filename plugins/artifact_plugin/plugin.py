from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any


def _safe_path(workspace: Path, name: str) -> Path:
    candidate = (workspace / name).resolve()
    root = workspace.resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("path escapes the mission workspace")
    return candidate


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _field(value: Any, name: str) -> Any:
    current = value
    for part in name.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def run(request: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    capability_id = request["capability_id"]
    args = request.get("arguments", {})
    workspace = Path(context["workspace"])
    workspace.mkdir(parents=True, exist_ok=True)
    try:
        if capability_id == "artifact.create":
            name = str(args.get("artifact_name", "artifact.json"))
            path = _safe_path(workspace, name)
            payload = {"title": args.get("title", ""), "body": args.get("body", ""), "metadata": args.get("metadata", {})}
            encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            if len(encoded) > 100000:
                return {"status": "failed", "output": {}, "error": "artifact exceeds execution limit"}
            path.write_bytes(encoded)
            return {"status": "succeeded", "output": {"artifact_path": str(path), "sha256": _sha256(path), "bytes": len(encoded)}, "evidence": [{"type": "artifact_written", "path": str(path)}], "duration_ms": int((time.perf_counter() - started) * 1000)}
        if capability_id == "artifact.inspect":
            path = Path(args["artifact_path"]).resolve()
            root = workspace.resolve()
            if path != root and root not in path.parents:
                return {"status": "failed", "output": {}, "error": "artifact path escapes workspace"}
            data = json.loads(path.read_text(encoding="utf-8"))
            checks = []
            for criterion in args.get("criteria", []):
                kind = criterion.get("type")
                field_value = _field(data, criterion.get("field", ""))
                if kind == "field_present":
                    passed = field_value is not None
                elif kind == "field_equals":
                    passed = field_value == criterion.get("value")
                elif kind == "text_contains":
                    passed = isinstance(field_value, str) and criterion.get("value", "") in field_value
                else:
                    passed = False
                checks.append({"criterion_id": criterion.get("id"), "type": kind, "passed": passed, "observed": field_value})
            return {"status": "succeeded", "output": {"evidence": checks, "all_passed": all(item["passed"] for item in checks), "sha256": _sha256(path), "artifact_path": str(path)}, "evidence": checks, "duration_ms": int((time.perf_counter() - started) * 1000)}
        if capability_id == "artifact.publish":
            path = Path(args["artifact_path"]).resolve()
            root = workspace.resolve()
            if path != root and root not in path.parents:
                return {"status": "failed", "output": {}, "error": "artifact path escapes workspace"}
            marker = path.with_suffix(path.suffix + ".published")
            marker.write_text(json.dumps({"artifact": str(path), "approved": True}), encoding="utf-8")
            return {"status": "succeeded", "output": {"publication_marker": str(marker)}, "evidence": [{"type": "publication_marker", "path": str(marker)}], "duration_ms": int((time.perf_counter() - started) * 1000)}
        return {"status": "failed", "output": {}, "error": f"unsupported capability: {capability_id}"}
    except (OSError, ValueError, json.JSONDecodeError, KeyError) as exc:
        return {"status": "failed", "output": {}, "error": str(exc), "duration_ms": int((time.perf_counter() - started) * 1000)}

