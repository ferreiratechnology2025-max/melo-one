from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import ExecutionResult, PluginManifest


@dataclass
class BackendInfo:
    name: str
    available: bool
    safe_for_untrusted: bool
    reason: str


def detect_isolation_backends() -> list[BackendInfo]:
    docker = shutil.which("docker")
    docker_available = False
    docker_reason = "Docker CLI not found"
    if docker:
        try:
            result = subprocess.run([docker, "info"], capture_output=True, text=True, timeout=5)
            docker_available = result.returncode == 0
            docker_reason = "Docker Engine responded" if docker_available else "Docker Engine is not running"
        except (OSError, subprocess.TimeoutExpired):
            docker_reason = "Docker Engine check failed"
    wsl = shutil.which("wsl")
    wsl_available = False
    wsl_reason = "WSL command not found"
    if wsl:
        try:
            result = subprocess.run([wsl, "-l", "-v"], capture_output=True, timeout=5)
            wsl_available = result.returncode == 0 and b"Running" in result.stdout
            wsl_reason = "a WSL distribution is running" if wsl_available else "WSL is installed but no distribution is running"
        except (OSError, subprocess.TimeoutExpired):
            wsl_reason = "WSL check failed"
    return [
        BackendInfo("docker", docker_available, docker_available, docker_reason),
        BackendInfo("wsl2", wsl_available, False, wsl_reason),
        BackendInfo("windows_sandbox", False, False, "not enabled or not available in preflight"),
        BackendInfo("subprocess", True, False, "process boundary only; filesystem/network isolation is not proven"),
    ]


class SubprocessPluginRuntime:
    backend_name = "subprocess"
    safe_for_untrusted = False

    def __init__(self, project_root: Path, python_executable: str | None = None):
        self.project_root = Path(project_root)
        self.python_executable = python_executable or sys.executable

    def execute(self, manifest: PluginManifest, plugin_dir: Path, request: dict[str, Any], context: dict[str, Any]) -> ExecutionResult:
        if manifest.runtime != "python3.11":
            return ExecutionResult("failed", {}, error=f"runtime not available: {manifest.runtime}")
        execution_id = f"plugin_exec_{uuid.uuid4().hex}"
        workspace = Path(context["workspace"]).resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
        host_env = {"PYTHONPATH": str(self.project_root)}
        child_context = {"mission_id": context.get("mission_id"), "attempt": context.get("attempt"), "workspace": str(workspace), "allowed_env": [], "environment": {**environment, **host_env}}
        child_request = {"execution_id": execution_id, "capability_id": request["capability_id"], "arguments": request.get("arguments", {}), "context": child_context}
        command = [self.python_executable, "-m", "control_os.plugin_host", "--plugin-dir", str(plugin_dir), "--entrypoint", manifest.entrypoint]
        started = time.perf_counter()
        try:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=workspace, env={"PYTHONPATH": str(self.project_root), "SYSTEMROOT": environment.get("SYSTEMROOT", ""), "WINDIR": environment.get("WINDIR", ""), "PATH": environment.get("PATH", ""), "TEMP": environment.get("TEMP", ""), "TMP": environment.get("TMP", "")}, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            stdout, stderr = process.communicate(json.dumps(child_request, ensure_ascii=False) + "\n", timeout=manifest.timeout_seconds)
        except subprocess.TimeoutExpired:
            self._terminate(process)
            return ExecutionResult("timeout", {}, error="plugin exceeded its declared timeout", duration_ms=int((time.perf_counter() - started) * 1000))
        except OSError as exc:
            return ExecutionResult("failed", {}, error=f"plugin process could not start: {exc}")
        if process.returncode != 0 and not stdout.strip():
            return ExecutionResult("failed", {}, error=f"plugin process exited with code {process.returncode}: {stderr[-500:]}", duration_ms=int((time.perf_counter() - started) * 1000))
        if len(stdout.encode("utf-8")) > manifest.max_output_bytes:
            self._terminate(process)
            return ExecutionResult("failed", {}, error="plugin output exceeded declared limit", duration_ms=int((time.perf_counter() - started) * 1000))
        try:
            response = json.loads(stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            return ExecutionResult("failed", {}, error="plugin host returned invalid protocol data", duration_ms=int((time.perf_counter() - started) * 1000))
        response["duration_ms"] = int((time.perf_counter() - started) * 1000)
        return ExecutionResult(response.get("status", "failed"), response.get("output", {}), response.get("evidence", []), response.get("error"), response["duration_ms"])

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=5)
        else:
            process.kill()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
