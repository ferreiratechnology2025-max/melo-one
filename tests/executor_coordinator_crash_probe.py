from __future__ import annotations

import argparse
import json
import os
import queue
import threading
import time
from pathlib import Path

from control_os.database import MissionStore
from control_os.executor_coordinator import ExecutorAdapterSpec, ExecutorCoordinator
from control_os.governance import GovernanceKernel


class CrashFixture:
    def __init__(self, request: dict, mode: str, counter_path: Path, control_path: Path) -> None:
        self.request = request
        self.mode = mode
        self.counter_path = counter_path
        self.control_path = control_path

    def start(self) -> int:
        return os.getpid()

    def initialize(self, client_name: str = "control-os", client_version: str = "0.1.0") -> dict:
        return {"protocolVersion": 1, "agentInfo": {"name": "crash-fixture"}, "agentCapabilities": {}}

    def new_session(self) -> dict:
        return {"sessionId": "crash-fixture-session"}

    def list_sessions(self) -> dict:
        return {"sessions": []}

    def resume_session(self, session_id: str) -> dict:
        return {"sessionId": session_id}

    def _increment(self) -> None:
        current = json.loads(self.counter_path.read_text(encoding="utf-8")) if self.counter_path.exists() else {"prompts": 0, "effects": 0}
        current["prompts"] += 1
        self.counter_path.write_text(json.dumps(current, sort_keys=True), encoding="utf-8")

    def _write_effect(self) -> None:
        binding = self.request["_evidence_binding"]
        marker = {**binding, "source": "crash-fixture", "state": "completed"}
        path = Path(binding["marker_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(json.dumps(marker, sort_keys=True).encode())
        current = json.loads(self.counter_path.read_text(encoding="utf-8"))
        current["effects"] += 1
        self.counter_path.write_text(json.dumps(current, sort_keys=True), encoding="utf-8")

    def prompt(self, prompt_text: str, timeout: float | None = None) -> dict:
        self._increment()
        if self.mode == "before_effect":
            os._exit(91)
        if self.mode == "after_effect":
            self._write_effect()
            os._exit(92)
        if self.mode == "during_execution":
            while True:
                time.sleep(0.05)
        while not self.control_path.exists():
            time.sleep(0.01)
        if self.mode == "during_cancel":
            os._exit(93)
        return {"stopReason": "cancelled"}

    def cancel(self) -> None:
        return None

    def close_session(self) -> dict:
        return {"closed": True}

    def next_event(self, timeout: float | None = None) -> dict:
        raise queue.Empty

    def next_server_request(self, timeout: float | None = None) -> dict:
        raise queue.Empty

    def respond_to_server_request(self, request_id, result=None, error=None) -> None:
        return None

    def close_transport(self) -> int:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--mission", required=True)
    parser.add_argument("--approval", required=True)
    parser.add_argument("--mode", choices=("before_effect", "during_execution", "after_effect", "during_cancel"), required=True)
    parser.add_argument("--counter", required=True)
    parser.add_argument("--control", required=True)
    args = parser.parse_args()
    store = MissionStore(Path(args.db))
    spec = ExecutorAdapterSpec("crash-fixture", "1.0.0", capabilities=("prompt",), limitations=("test-only",))

    def factory(request: dict) -> CrashFixture:
        return CrashFixture(request, args.mode, Path(args.counter), Path(args.control))

    coordinator = ExecutorCoordinator(
        store, GovernanceKernel(store, set()), factory, adapters=[(spec, factory)],
        event_timeout_seconds=0.01, cancel_grace_seconds=0.05, cleanup_timeout_seconds=0.05,
    )
    if args.mode == "during_cancel":
        def cancel_watchdog() -> None:
            watch_store = MissionStore(Path(args.db))
            try:
                while not watch_store.executor_runs(args.mission):
                    time.sleep(0.01)
                while not Path(args.control).exists():
                    time.sleep(0.01)
                run_id = watch_store.executor_runs(args.mission)[0]["run_id"]
                coordinator.cancel(run_id)
            finally:
                watch_store.close()
            os._exit(93)

        threading.Thread(target=cancel_watchdog, daemon=True).start()
    coordinator.dispatch(args.approval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
