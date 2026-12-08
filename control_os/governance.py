from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .contracts import AuthorizationDecision, Mission, fingerprint, new_id
from .database import MissionStore


class GovernanceKernel:
    """Deterministic authority boundary; model output is never a permission grant."""

    def __init__(
        self,
        store: MissionStore,
        allowed_capabilities: set[str] | None = None,
        allowed_executor_tools: set[str] | None = None,
    ):
        self.store = store
        self.allowed_capabilities = allowed_capabilities
        self.allowed_executor_tools = set(allowed_executor_tools or set())

    def policy_fingerprint(self) -> str:
        return fingerprint({"version": "1", "allowed_capabilities": sorted(self.allowed_capabilities or [])})

    def authorize(self, mission: Mission, request: dict[str, Any], capability: dict[str, Any], approval_id: str | None = None) -> AuthorizationDecision:
        policy_fp = self.policy_fingerprint()
        operation_fp = fingerprint({"mission_id": mission.mission_id, "plan_version": mission.plan_version, "plugin_id": request.get("plugin_id"), "plugin_version": request.get("plugin_version"), "plugin_hash": request.get("plugin_hash"), "capability_id": request.get("capability_id"), "arguments": request.get("arguments", {}), "policy_fingerprint": policy_fp})
        capability_id = request.get("capability_id")
        if request.get("mission_id") != mission.mission_id or request.get("plan_version") != mission.plan_version:
            return AuthorizationDecision("BLOCKED", "operation is not bound to the current mission plan", operation_fp)
        if not capability_id or self.allowed_capabilities is not None and capability_id not in self.allowed_capabilities:
            return AuthorizationDecision("BLOCKED", "capability is not authorized", operation_fp)
        if capability_id.startswith(("governance.", "policy.", "permissions.")):
            return AuthorizationDecision("BLOCKED", "cognitive layer cannot change authority policy", operation_fp)
        arguments = request.get("arguments", {})
        if any(key in arguments for key in ("grant_permissions", "modify_policy", "secrets", "arbitrary_shell")):
            return AuthorizationDecision("BLOCKED", "self-elevation or unrestricted access request", operation_fp)
        required = set(capability.get("permissions", []))
        declared = set(capability.get("declared_permissions", required))
        if not required.issubset(declared):
            return AuthorizationDecision("BLOCKED", "capability permission declaration is invalid", operation_fp)
        if capability.get("requires_approval", False):
            if not approval_id:
                approval_id = new_id("approval")
                self.store.add_approval(approval_id, mission.mission_id, operation_fp, mission.plan_version, request, policy_fp)
                return AuthorizationDecision("NEEDS_APPROVAL", "human approval required for this operation", operation_fp, approval_id)
            record = self.store.approval(approval_id)
            if not record or record["mission_id"] != mission.mission_id or record["operation_fingerprint"] != operation_fp or record["plan_version"] != mission.plan_version or record["policy_fingerprint"] != policy_fp:
                return AuthorizationDecision("BLOCKED", "approval is not bound to this exact operation", operation_fp, approval_id)
            if record["status"] != "APPROVED":
                return AuthorizationDecision("NEEDS_APPROVAL", "approval is pending or rejected", operation_fp, approval_id)
        return AuthorizationDecision("AUTHORIZED", "operation is within the deterministic policy", operation_fp, approval_id)

    def authorize_executor_run(
        self,
        mission: Mission,
        envelope: dict[str, Any],
        approval_id: str | None = None,
    ) -> AuthorizationDecision:
        """Authorize one exact agent-executor dispatch, independently of plugin calls."""
        required = (
            "mission_id", "plan_version", "executor_id", "executor_version",
            "dsh_version", "app_asar_sha256", "profile_name", "provider_name", "model_name",
            "workspace", "overlay_sha256", "policy_sha256", "prompt_text",
        )
        missing = [key for key in required if key not in envelope or envelope[key] in (None, "")]
        if missing:
            return AuthorizationDecision("BLOCKED", f"executor envelope missing fields: {', '.join(missing)}", "")
        if envelope["mission_id"] != mission.mission_id or envelope["plan_version"] != mission.plan_version:
            return AuthorizationDecision("BLOCKED", "executor request is not bound to the current mission plan", "")
        if not isinstance(envelope["prompt_text"], str) or not envelope["prompt_text"].strip():
            return AuthorizationDecision("BLOCKED", "executor prompt must be non-empty text", "")
        if len(envelope["prompt_text"].encode("utf-8")) > 500_000:
            return AuthorizationDecision("BLOCKED", "executor prompt exceeds the configured size limit", "")
        workspace = Path(str(envelope["workspace"]))
        if not workspace.is_absolute():
            return AuthorizationDecision("BLOCKED", "executor workspace must be an absolute path", "")
        for key in ("app_asar_sha256", "overlay_sha256", "policy_sha256"):
            if not re.fullmatch(r"[A-Fa-f0-9]{64}", str(envelope[key])):
                return AuthorizationDecision("BLOCKED", f"{key} must be a SHA-256 fingerprint", "")
        mcp_servers = envelope.get("mcp_servers", [])
        tool_allowlist = envelope.get("tool_allowlist", [])
        effect_key = envelope.get("effect_key", "default")
        if not isinstance(effect_key, str) or not effect_key.strip():
            return AuthorizationDecision("BLOCKED", "effect_key must be a non-empty string", "")
        if not isinstance(mcp_servers, list) or not all(isinstance(item, dict) for item in mcp_servers):
            return AuthorizationDecision("BLOCKED", "mcp_servers must be a list of objects", "")
        if not isinstance(tool_allowlist, list) or not all(isinstance(item, str) and item for item in tool_allowlist):
            return AuthorizationDecision("BLOCKED", "tool_allowlist must be a list of non-empty IDs", "")
        environment_keys = envelope.get("environment_keys", [])
        if not isinstance(environment_keys, list) or not all(isinstance(item, str) and item for item in environment_keys):
            return AuthorizationDecision("BLOCKED", "environment_keys must contain variable names only", "")
        if len(tool_allowlist) != len(set(tool_allowlist)):
            return AuthorizationDecision("BLOCKED", "tool_allowlist contains duplicate IDs", "")
        if any(item.startswith(("governance.", "policy.", "permissions.")) for item in tool_allowlist):
            return AuthorizationDecision("BLOCKED", "executor allowlist cannot contain authority-management capabilities", "")
        if mcp_servers:
            return AuthorizationDecision("BLOCKED", "MCP dispatch is not enabled until secret-safe MCP configuration is implemented", "")
        if not set(tool_allowlist).issubset(self.allowed_executor_tools):
            return AuthorizationDecision("BLOCKED", "executor tool allowlist exceeds the deterministic Control OS policy", "")

        prompt_sha256 = hashlib.sha256(envelope["prompt_text"].encode("utf-8")).hexdigest().upper()
        bound = {
            "mission_id": mission.mission_id,
            "plan_version": mission.plan_version,
            "executor_id": str(envelope["executor_id"]),
            "executor_version": str(envelope["executor_version"]),
            "dsh_version": str(envelope["dsh_version"]),
            "app_asar_sha256": str(envelope["app_asar_sha256"]).upper(),
            "profile_name": str(envelope["profile_name"]),
            "provider_name": str(envelope["provider_name"]),
            "model_name": str(envelope["model_name"]),
            "workspace": str(workspace.resolve()),
            "overlay_path": str(envelope.get("overlay_path") or ""),
            "overlay_sha256": str(envelope["overlay_sha256"]).upper(),
            "policy_sha256": str(envelope["policy_sha256"]).upper(),
            "prompt_sha256": prompt_sha256,
            "mcp_servers": mcp_servers,
            "tool_allowlist": sorted(tool_allowlist),
            "timeout_seconds": envelope.get("timeout_seconds"),
            "max_output_bytes": envelope.get("max_output_bytes"),
            "environment_keys": sorted(environment_keys),
            "effect_key": effect_key,
        }
        policy_fp = fingerprint({
            "kernel_policy": self.policy_fingerprint(),
            "executor_policy_sha256": bound["policy_sha256"],
            "overlay_sha256": bound["overlay_sha256"],
            "mcp_servers": mcp_servers,
            "tool_allowlist": sorted(tool_allowlist),
            "allowed_executor_tools": sorted(self.allowed_executor_tools),
        })
        operation_fp = fingerprint({**bound, "policy_fingerprint": policy_fp})
        request = {
            "kind": "executor_run",
            **bound,
            "prompt_text": envelope["prompt_text"],
            "effect_key": effect_key,
            "policy_fingerprint": policy_fp,
            "operation_fingerprint": operation_fp,
        }

        if approval_id is None:
            approval_id = new_id("approval")
            self.store.add_approval(approval_id, mission.mission_id, operation_fp, mission.plan_version, request, policy_fp)
            return AuthorizationDecision("NEEDS_APPROVAL", "human approval required for this exact executor request", operation_fp, approval_id)

        record = self.store.approval(approval_id)
        if (
            not record
            or record["mission_id"] != mission.mission_id
            or record["operation_fingerprint"] != operation_fp
            or record["plan_version"] != mission.plan_version
            or record["policy_fingerprint"] != policy_fp
        ):
            return AuthorizationDecision("BLOCKED", "approval is not bound to this exact executor request", operation_fp, approval_id)
        if record["status"] == "PENDING":
            return AuthorizationDecision("NEEDS_APPROVAL", "executor approval is still pending", operation_fp, approval_id)
        if record["status"] != "APPROVED":
            return AuthorizationDecision("BLOCKED", "executor approval is no longer usable", operation_fp, approval_id)
        return AuthorizationDecision("AUTHORIZED", "exact executor request has an approved one-time authorization", operation_fp, approval_id)

    def approve(self, approval_id: str, note: str = "approved by owner") -> None:
        record = self.store.approval(approval_id)
        if not record:
            raise KeyError(f"approval not found: {approval_id}")
        if record["status"] != "PENDING":
            raise ValueError("approval is no longer pending")
        self.store.decide_approval(approval_id, "APPROVED", note)

    def reject(self, approval_id: str, note: str = "rejected by owner") -> None:
        record = self.store.approval(approval_id)
        if not record:
            raise KeyError(f"approval not found: {approval_id}")
        if record["status"] != "PENDING":
            raise ValueError("approval is no longer pending")
        self.store.decide_approval(approval_id, "REJECTED", note)

