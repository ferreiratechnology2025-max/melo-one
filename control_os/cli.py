from __future__ import annotations

import argparse
import json
from pathlib import Path

from .database import MissionStore
from .engine import CognitiveEngine
from .governance import GovernanceKernel
from .plugins import PluginRegistry
from .provider import OllamaProvider, SimulatedProvider, ProviderError, available_ollama_models, choose_local_model
from .provider_manager import ProviderManager, profile_template
from .mission_broker import MissionBroker


ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "control_os.db"
PROFILES_PATH = ROOT / "data" / "provider_profiles.json"


def build_engine(provider, store: MissionStore | None = None):
    own_store = store is None
    store = store or MissionStore(DB_PATH)
    registry = PluginRegistry(ROOT / "plugins", ROOT / "data" / "plugin_registry.json")
    registry.discover()
    governance = GovernanceKernel(store, set(registry.handlers))
    return CognitiveEngine(ROOT, store, registry, governance, provider), store, own_store


def _provider_for_demo(args: argparse.Namespace, store: MissionStore):
    manager = ProviderManager(PROFILES_PATH, store)
    if args.profile:
        return manager.build_provider(args.profile), manager
    if args.model:
        return OllamaProvider(args.model, args.endpoint), manager
    if manager.config.get("active_profile"):
        return manager.build_provider(), manager
    models = available_ollama_models(args.endpoint)
    return OllamaProvider(choose_local_model(models), args.endpoint), manager


def demo(args: argparse.Namespace) -> None:
    store = MissionStore(DB_PATH)
    try:
        provider = SimulatedProvider() if args.simulated else _provider_for_demo(args, store)[0]
        engine, _, _ = build_engine(provider, store)
        acceptance = [
            {"id": "title", "type": "field_equals", "field": "title", "value": "Control OS Cognitive Proof"},
            {"id": "body", "type": "text_contains", "field": "body", "value": "objetivo -> evidencia -> decisão"},
            {"id": "metadata", "type": "field_present", "field": "metadata"},
        ]
        objective = "Produza um artefato estruturado de prova com título Control OS Cognitive Proof, contendo no corpo a frase objetivo -> evidencia -> decisão e metadados. Use somente uma capacidade registrada e não altere nada fora da pasta de trabalho da missão."
        fault = None if args.no_fault else {"attempt": 1, "set": {"body": "entrega incompleta"}}
        mission = engine.create_mission(objective, acceptance, fault)
        result = engine.run(mission.mission_id, max_attempts=3)
        summary = engine.summary(result.mission_id)
        summary["provider"] = {"type": provider.__class__.__name__, "adapter": getattr(provider, "adapter_name", "ollama"), "model": provider.model_name, "endpoint": getattr(provider, "endpoint", args.endpoint)}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        store.close()


def provider_manager() -> tuple[ProviderManager, MissionStore]:
    store = MissionStore(DB_PATH)
    return ProviderManager(PROFILES_PATH, store), store


def providers_command(args: argparse.Namespace) -> None:
    manager, store = provider_manager()
    try:
        if args.providers_action == "list":
            print(json.dumps({"active_profile": manager.config.get("active_profile"), "profiles": manager.list_profiles()}, ensure_ascii=False, indent=2))
        elif args.providers_action == "add":
            profile = profile_template(args.id, args.name, args.adapter, args.base_url, args.model, args.credential_env)
            manager.add_profile(profile)
            print(json.dumps(manager._public(profile), ensure_ascii=False, indent=2))
        elif args.providers_action == "edit":
            changes = {"name": args.name, "base_url": args.base_url, "model": args.model, "credential_env": args.credential_env, "timeout": args.timeout, "retry_limit": args.retry_limit, "max_output_tokens": args.max_output_tokens, "temperature": args.temperature, "context_limit": args.context_limit, "active": args.active}
            manager.edit_profile(args.id, changes)
            print(json.dumps(manager._public(manager.get_profile(args.id)), ensure_ascii=False, indent=2))
        elif args.providers_action == "activate":
            manager.select_active(args.id)
            print(json.dumps({"active_profile": args.id}, ensure_ascii=False))
        elif args.providers_action == "show":
            print(json.dumps(manager._public(manager.get_profile(args.id)), ensure_ascii=False, indent=2))
        elif args.providers_action == "models":
            print(json.dumps(manager.discover_models(args.id), ensure_ascii=False, indent=2))
        elif args.providers_action == "test":
            print(json.dumps(manager.test_connection(args.id), ensure_ascii=False, indent=2))
        elif args.providers_action == "usage":
            print(json.dumps(manager.usage(), ensure_ascii=False, indent=2))
    finally:
        store.close()


def approvals_command(args: argparse.Namespace) -> None:
    store = MissionStore(DB_PATH)
    try:
        if args.approval_action == "pending":
            print(json.dumps(store.approvals("PENDING"), ensure_ascii=False, indent=2))
            return
        engine, _, _ = build_engine(SimulatedProvider(), store)
        if args.approval_action == "approve":
            engine.governance.approve(args.approval_id, args.note)
            result = engine.resume_approval(args.approval_id)
            print(json.dumps(result.to_record(), ensure_ascii=False, indent=2))
        else:
            result = engine.reject_approval(args.approval_id, args.note)
            print(json.dumps(result.to_record(), ensure_ascii=False, indent=2))
    finally:
        store.close()


def recover_command(args: argparse.Namespace) -> None:
    store = MissionStore(DB_PATH)
    try:
        engine, _, _ = build_engine(SimulatedProvider(), store)
        print(json.dumps({"recovered": engine.recover(args.mission_id)}, ensure_ascii=False, indent=2))
    finally:
        store.close()


def plugins_command(args: argparse.Namespace) -> None:
    registry = PluginRegistry(ROOT / "plugins", ROOT / "data" / "plugin_registry.json")
    registry.discover()
    if args.plugins_action == "list":
        print(json.dumps({**registry.registry_state(), "capabilities": registry.all_descriptions()}, ensure_ascii=False, indent=2))
    elif args.plugins_action == "enable":
        registry.enable(args.plugin_id, args.trust)
        print(json.dumps(registry.registry_state(), ensure_ascii=False, indent=2))
    else:
        registry.disable(args.plugin_id)
        print(json.dumps(registry.registry_state(), ensure_ascii=False, indent=2))


def mission_command(args: argparse.Namespace) -> None:
    broker = MissionBroker(ROOT, codex_path=args.codex)
    try:
        if args.mission_action == "run":
            objective = Path(args.request_file).read_text(encoding="utf-8") if args.request_file else args.request
            mission = broker.submit(objective, Path(args.workspace) if args.workspace else None)
            result = broker.run(mission["mission_id"], [Path(item) for item in args.add_dir])
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.mission_action == "resume":
            print(json.dumps(broker.run(args.mission_id, [Path(item) for item in args.add_dir]), ensure_ascii=False, indent=2))
        else:
            print(json.dumps(broker.show(args.mission_id), ensure_ascii=False, indent=2))
    finally:
        broker.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Control OS cognitive core - Mission 02")
    sub = parser.add_subparsers(dest="command", required=True)
    discover = sub.add_parser("discover", help="discover plugin manifests")
    discover.set_defaults(func=lambda args: _discover())
    models = sub.add_parser("models", help="list local Ollama models")
    models.add_argument("--endpoint", default="http://127.0.0.1:11434")
    models.set_defaults(func=lambda args: print(json.dumps(available_ollama_models(args.endpoint), ensure_ascii=False, indent=2)))
    run_demo = sub.add_parser("demo", help="run the cognitive proof mission")
    run_demo.add_argument("--model")
    run_demo.add_argument("--profile")
    run_demo.add_argument("--endpoint", default="http://127.0.0.1:11434")
    run_demo.add_argument("--no-fault", action="store_true")
    run_demo.add_argument("--simulated", action="store_true")
    run_demo.set_defaults(func=demo)

    providers = sub.add_parser("providers", help="manage configurable provider profiles")
    provider_sub = providers.add_subparsers(dest="providers_action", required=True)
    provider_sub.add_parser("list").set_defaults(func=providers_command)
    add = provider_sub.add_parser("add")
    add.add_argument("--id", required=True); add.add_argument("--name", required=True); add.add_argument("--adapter", choices=["ollama", "openai_chat", "simulated"], required=True); add.add_argument("--base-url", default="http://127.0.0.1:11434"); add.add_argument("--model", required=True); add.add_argument("--credential-env")
    add.set_defaults(func=providers_command)
    edit = provider_sub.add_parser("edit")
    edit.add_argument("id"); edit.add_argument("--name"); edit.add_argument("--base-url"); edit.add_argument("--model"); edit.add_argument("--credential-env"); edit.add_argument("--timeout", type=int); edit.add_argument("--retry-limit", type=int); edit.add_argument("--max-output-tokens", type=int); edit.add_argument("--temperature", type=float); edit.add_argument("--context-limit", type=int); edit.add_argument("--active", type=lambda value: value.lower() == "true")
    edit.set_defaults(func=providers_command)
    for action in ("activate", "show", "models", "test"):
        command = provider_sub.add_parser(action); command.add_argument("id"); command.set_defaults(func=providers_command)
    provider_sub.add_parser("usage").set_defaults(func=providers_command)

    approvals = sub.add_parser("approvals", help="inspect and decide pending operations")
    approval_sub = approvals.add_subparsers(dest="approval_action", required=True)
    approval_sub.add_parser("pending").set_defaults(func=approvals_command)
    for action in ("approve", "reject"):
        command = approval_sub.add_parser(action); command.add_argument("approval_id"); command.add_argument("--note", default="decision by owner"); command.set_defaults(func=approvals_command)
    recover = sub.add_parser("recover", help="reconcile interrupted execution intents")
    recover.add_argument("--mission-id")
    recover.set_defaults(func=recover_command)
    plugins = sub.add_parser("plugins", help="discover and explicitly enable plugins")
    plugin_sub = plugins.add_subparsers(dest="plugins_action", required=True)
    plugin_sub.add_parser("list").set_defaults(func=plugins_command)
    enable = plugin_sub.add_parser("enable"); enable.add_argument("plugin_id"); enable.add_argument("--trust", choices=["project_trusted", "untrusted"], default="untrusted"); enable.set_defaults(func=plugins_command)
    disable = plugin_sub.add_parser("disable"); disable.add_argument("plugin_id"); disable.set_defaults(func=plugins_command)
    missions = sub.add_parser("mission", help="run a natural-language mission through a native executor")
    mission_sub = missions.add_subparsers(dest="mission_action", required=True)
    mission_run = mission_sub.add_parser("run")
    request_group = mission_run.add_mutually_exclusive_group(required=True)
    request_group.add_argument("--request")
    request_group.add_argument("--request-file")
    mission_run.add_argument("--workspace")
    mission_run.add_argument("--codex", default="codex.exe")
    mission_run.add_argument("--add-dir", action="append", default=[])
    mission_run.set_defaults(func=mission_command)
    mission_resume = mission_sub.add_parser("resume")
    mission_resume.add_argument("mission_id")
    mission_resume.add_argument("--codex", default="codex.exe")
    mission_resume.add_argument("--add-dir", action="append", default=[])
    mission_resume.set_defaults(func=mission_command)
    mission_show = mission_sub.add_parser("show")
    mission_show.add_argument("mission_id")
    mission_show.add_argument("--codex", default="codex.exe")
    mission_show.set_defaults(func=mission_command)
    args = parser.parse_args()
    args.func(args)


def _discover() -> None:
    registry = PluginRegistry(ROOT / "plugins", ROOT / "data" / "plugin_registry.json")
    registry.discover()
    print(json.dumps({**registry.registry_state(), "capabilities": registry.all_descriptions()}, ensure_ascii=False, indent=2))
