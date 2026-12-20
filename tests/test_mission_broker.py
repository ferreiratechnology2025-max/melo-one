import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from control_os.mission_broker import CODEX_IDLE_TIMEOUT_SECONDS, CODEX_MAX_RUNTIME_SECONDS, MissionBroker


class MissionBrokerTests(unittest.TestCase):
    def test_submit_persists_queued_mission_in_own_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("pedido de teste")
                self.assertEqual("QUEUED", mission["status"])
                self.assertTrue(Path(mission["workspace"]).is_dir())
                self.assertEqual("codex", mission["executor"])
                self.assertEqual(mission["mission_id"], broker.show(mission["mission_id"])["mission_id"])
            finally:
                broker.close()

    def test_submit_persists_proportional_preflight_and_prompt_exposes_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                preflight = {
                    "complexity": "light",
                    "purpose": "entrega simples",
                    "acceptance_criteria": [{"id": "file", "criterion": "criar o arquivo solicitado"}],
                    "resources": [],
                    "knowledge": [],
                    "risks": [],
                }
                mission = broker.submit("crie um arquivo", preflight=preflight)
                self.assertEqual("light", mission["preflight"]["complexity"])
                self.assertIn("criar o arquivo solicitado", broker._prompt("crie um arquivo", preflight=preflight))
            finally:
                broker.close()

    def test_original_request_is_preserved_separately_from_dispatch_plan(self):
        cases = [
            ("desenvolvimento", "Implementar o arquivo solicitado preservando a API", "não alterar o avaliador"),
            ("audiovisual", "Produzir o vídeo conforme o briefing completo", "usar o pipeline profissional já existente"),
            ("pesquisa", "Entregar uma síntese verificável", "separar fatos de hipóteses"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                for specialty, plan, original in cases:
                    mission = broker.submit(plan, original_request=f"{original} ({specialty})")
                    self.assertEqual(f"{original} ({specialty})", mission["original_request"])
                    prompt = broker._prompt(plan, original_request=mission["original_request"])
                    self.assertIn(f"{original} ({specialty})", prompt)
                    self.assertIn(plan, prompt)
                    self.assertLess(prompt.index(f"{original} ({specialty})"), prompt.index(plan))
            finally:
                broker.close()

    def test_artifacts_exclude_dependencies_and_caches_but_keep_project_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("coletar somente artefatos pertinentes")
                workspace = Path(mission["workspace"])
                (workspace / "src").mkdir()
                (workspace / "src" / "main.py").write_text("print('ok')", encoding="utf-8")
                (workspace / "node_modules").mkdir()
                (workspace / "node_modules" / "package.js").write_text("dependency", encoding="utf-8")
                (workspace / ".cache").mkdir()
                (workspace / ".cache" / "provider.bin").write_bytes(b"cache")
                self.assertEqual(["src/main.py"], [item["path"] for item in broker.artifacts(mission["mission_id"])])
            finally:
                broker.close()

    def test_artifacts_mark_only_declared_delivery_as_primary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("expor uma entrega declarada")
                workspace = Path(mission["workspace"])
                (workspace / "artifacts").mkdir()
                (workspace / "renders").mkdir()
                (workspace / "renders" / "final.mp4").write_bytes(b"final")
                (workspace / "renders" / "preview.mp4").write_bytes(b"preview")
                (workspace / "artifacts" / "publish_log.json").write_text(
                    json.dumps({"entries": [{"status": "exported", "export_path": "renders/final.mp4"}]}),
                    encoding="utf-8",
                )
                (workspace / "artifacts" / "render_report.json").write_text(
                    json.dumps({"outputs": [{"path": "renders/final.mp4", "resolution": "1080x1920", "duration_seconds": 30.0}]}),
                    encoding="utf-8",
                )
                artifacts = {item["path"]: item for item in broker.artifacts(mission["mission_id"])}
                self.assertTrue(artifacts["renders/final.mp4"]["is_primary"])
                self.assertEqual("primary", artifacts["renders/final.mp4"]["role"])
                self.assertFalse(artifacts["renders/preview.mp4"]["is_primary"])
                self.assertEqual("1080x1920", artifacts["renders/final.mp4"]["metadata"]["resolution"])
                self.assertIn("artifacts/publish_log.json:export_path", artifacts["renders/final.mp4"]["delivery_evidence"])
            finally:
                broker.close()

    def test_artifacts_expose_sha256_and_skip_empty_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("validar integridade de entrega")
                workspace = Path(mission["workspace"])
                (workspace / "empty.txt").write_bytes(b"")
                (workspace / "delivery.txt").write_text("entrega", encoding="utf-8")
                artifacts = broker.artifacts(mission["mission_id"])
                self.assertEqual(["delivery.txt"], [item["path"] for item in artifacts])
                self.assertEqual(64, len(artifacts[0]["sha256"]))
            finally:
                broker.close()

    def test_mission_conversation_association_survives_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("associar missão à conversa")
                broker.append_conversation_message("jarvis-one", "assistant", "missão registrada", mission["mission_id"])
                self.assertEqual("jarvis-one", broker.conversation_for_mission(mission["mission_id"]))
            finally:
                broker.close()

    def test_prompt_preserves_scope_and_no_external_service_instruction(self):
        prompt = MissionBroker._prompt("crie um programa")
        self.assertIn("crie um programa", prompt)
        self.assertIn("não use serviços pagos", prompt)
        self.assertIn("projeto adicional expressamente citado", prompt)
        authorized = MissionBroker._prompt("instale a ferramenta autorizada", feedback="Autorização explícita do proprietário recebida")
        self.assertIn("somente a origem e a operação descritas na autorização", authorized)

    def test_authorized_project_scope_includes_current_root_and_protects_private_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                self.assertEqual([root.resolve()], broker.authorized_project_directories())
                with self.assertRaises(PermissionError):
                    broker.authorized_project_directories([Path("D:/Romel")])
            finally:
                broker.close()

    def test_attachments_are_bounded_to_mission_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("pedido com anexo")
                encoded = base64.b64encode(b"evidencia").decode("ascii")
                saved = broker.save_attachments(mission["mission_id"], [{"name": "evidence.txt", "data": encoded}])
                self.assertEqual(["attachments/evidence.txt"], saved)
                self.assertEqual("evidencia", (Path(mission["workspace"]) / saved[0]).read_text())
                self.assertEqual(mission["mission_id"], broker.list()[0]["mission_id"])
                with self.assertRaises(ValueError):
                    broker.save_attachments(mission["mission_id"], [{"name": "..\\outside.txt", "data": encoded}])
            finally:
                broker.close()

    def test_artifact_snapshot_detects_correction_of_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                workspace = root / "workspace"
                workspace.mkdir()
                artifact = workspace / "delivery.md"
                artifact.write_text("versão inicial", encoding="utf-8")
                before = broker._artifact_snapshot(workspace)
                artifact.write_text("versão corrigida", encoding="utf-8")
                after = broker._artifact_snapshot(workspace)
                self.assertEqual(["delivery.md"], sorted(set(after) - set(before) | {path for path in set(after) & set(before) if after[path] != before[path]}))
            finally:
                broker.close()

    def test_executor_path_is_saved_and_reloaded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake = root / "fake-codex.exe"
            fake.write_text("placeholder", encoding="utf-8")
            db = root / "state.db"
            broker = MissionBroker(root, db, codex_path="missing-codex")
            try:
                broker.update_executor_settings("codex", path=str(fake))
                card = next(item for item in broker.available_executors() if item["id"] == "codex")
                self.assertEqual(card["command"], str(fake))
                broker.update_executor_settings("cline", provider="test-provider", model="test-model")
                self.assertEqual(broker.cline_provider, "test-provider")
                self.assertEqual(broker.cline_model, "test-model")
                with self.assertRaises(ValueError):
                    broker.update_executor_settings("codex", provider="not-supported")
            finally:
                broker.close()
            restored = MissionBroker(root, db, codex_path="missing-codex")
            try:
                card = next(item for item in restored.available_executors() if item["id"] == "codex")
                self.assertEqual(card["command"], str(fake))
                self.assertEqual(restored.cline_provider, "test-provider")
                self.assertEqual(restored.cline_model, "test-model")
            finally:
                restored.close()

    def test_executor_selection_context_uses_cached_fast_path(self):
        with tempfile.TemporaryDirectory() as directory:
            broker = MissionBroker(Path(directory), Path(directory) / "state.db", codex_path="missing-codex")
            try:
                with patch.object(broker, "_claude_info", side_effect=AssertionError("slow probe")), \
                     patch.object(broker, "_cline_info", side_effect=AssertionError("slow probe")), \
                     patch.object(broker, "_goose_info", side_effect=AssertionError("slow probe")), \
                     patch.object(broker, "_hermes_info", side_effect=AssertionError("slow probe")), \
                     patch.object(broker, "_command_version", side_effect=AssertionError("slow probe")):
                    context = broker.executor_selection_context()
                self.assertEqual({"codex", "opencode", "claude_code", "cline", "goose", "hermes"}, {item["id"] for item in context["executors"]})
            finally:
                broker.close()

    def test_executor_validation_requires_execution_and_is_bound_to_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path=sys.executable)
            replacement = root / "replacement-codex.exe"
            replacement.write_text("placeholder", encoding="utf-8")

            def fake_run(mission_id, additional_dirs=None):
                mission = broker.show(mission_id)
                workspace = Path(mission["workspace"])
                (workspace / "melo_executor_probe.txt").write_text("MELO_EXECUTOR_PROBE_OK", encoding="utf-8")
                final = workspace.parent / "fake-final-message.md"
                final.write_text("MELO_EXECUTOR_PROBE_OK", encoding="utf-8")
                broker._update(
                    mission_id,
                    status="COMPLETED",
                    ended_at=broker._now(),
                    return_code=0,
                    final_message=str(final),
                    result_json=json.dumps({"event_count": 1, "telemetry": {"duration_seconds": 0.1, "cost_status": "unknown"}}),
                )
                return broker.show(mission_id)

            try:
                with patch.object(broker, "run", side_effect=fake_run) as run:
                    result = broker.test_executor("codex")
                self.assertTrue(result["ok"])
                self.assertEqual(result["checks"]["execution"], "passed")
                self.assertEqual(result["checks"]["verification"], "passed")
                self.assertEqual(run.call_count, 1)
                self.assertEqual(broker.list(), [])
                self.assertEqual(broker.learned_knowledge(), [])
                card = next(item for item in broker.available_executors() if item["id"] == "codex")
                self.assertEqual(card["validation_status"], "passed")
                self.assertTrue(card["operational"])

                broker.update_executor_settings("codex", path=str(replacement))
                stale = next(item for item in broker.available_executors() if item["id"] == "codex")
                self.assertEqual(stale["validation_status"], "stale")
                self.assertFalse(stale["operational"])
            finally:
                broker.close()

    def test_executor_validation_surfaces_native_cline_hub_cause(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", cline_path=sys.executable)
            broker._cline_info_cache = {
                "version": "test",
                "provider": "agnes",
                "model": "agnes-3.0-flash",
                "configured": True,
                "auth_method": "api_key",
                "operational": False,
            }
            try:
                with patch.object(
                    broker,
                    "run",
                    return_value={
                        "status": "FAILED",
                        "error": "Cline terminou. Causa nativa: Hub command session.create timed out",
                        "result": {"telemetry": {}},
                    },
                ):
                    result = broker.test_executor("cline")
                self.assertFalse(result["ok"])
                self.assertIn("session.create timed out", result["error"])
                self.assertIn("cline doctor fix", result["guidance"])
            finally:
                broker.close()

    def test_automatic_selection_records_allowed_executor_and_reason(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(
                root,
                root / "state.db",
                codex_path="missing-codex",
                opencode_path=sys.executable,
                claude_path="missing-claude",
                goose_path="missing-goose",
            )
            try:
                selection = broker.resolve_automatic_executor("opencode", "adequado para integração técnica")
                self.assertEqual(selection["executor"], "opencode")
                self.assertEqual(selection["selection_mode"], "automatic")
                mission = broker.submit(
                    "delegar integração",
                    executor=selection["executor"],
                    selection_mode=str(selection["selection_mode"]),
                    selection_reason=str(selection["selection_reason"]),
                )
                self.assertEqual(mission["selection_mode"], "automatic")
                self.assertEqual(mission["selection_reason"], "adequado para integração técnica")
            finally:
                broker.close()

    def test_cline_requires_approved_evidence_for_automatic_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(
                root,
                root / "state.db",
                codex_path=sys.executable,
                opencode_path="missing-opencode",
                claude_path="missing-claude",
                cline_path=sys.executable,
                goose_path="missing-goose",
            )
            broker._cline_info_cache = {
                "version": "test",
                "provider": "agnes",
                "model": "agnes-3.0-flash",
                "configured": True,
                "auth_method": "api_key",
                "operational": True,
            }
            try:
                context = broker.executor_selection_context()
                cline = next(item for item in context["executors"] if item["id"] == "cline")
                self.assertFalse(cline["automatic_eligible"])
                self.assertIn("missão concluída e aprovada", cline["automatic_eligibility_reason"])
                self.assertIsNone(broker.resolve_automatic_executor("cline")["executor"])

                mission = broker.submit("prova documental", executor="cline")
                broker._update(mission["mission_id"], status="COMPLETED", quality_status="APPROVED")
                selection = broker.resolve_automatic_executor("cline", "adequado para manutenção curta")
                self.assertEqual("cline", selection["executor"])
                self.assertEqual("automatic", selection["selection_mode"])
            finally:
                broker.close()

    def test_external_run_directory_is_not_imported_as_mission(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                external = root / "runs" / "mission_external"
                external.mkdir(parents=True)
                (external / "cline.events.jsonl").write_text("{}\n", encoding="utf-8")
                self.assertNotIn("mission_external", {item["mission_id"] for item in broker.list()})
            finally:
                broker.close()

    def test_mission_telemetry_separates_known_usage_from_unknown_cost(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("prova de telemetria")
                result = {
                    "telemetry": broker._mission_telemetry(
                        executor="cline",
                        provider="agnes",
                        model="agnes-3.0-flash",
                        version="test",
                        duration_seconds=2.5,
                        events=[{"type": "run_result", "usage": {"inputTokens": 11, "outputTokens": 7}}],
                    )
                }
                broker._update(mission["mission_id"], status="COMPLETED", result_json=json.dumps(result))
                telemetry = broker.show(mission["mission_id"])["result"]["telemetry"]
                self.assertEqual(telemetry["input_tokens"], 11)
                self.assertEqual(telemetry["output_tokens"], 7)
                self.assertIsNone(telemetry["reported_cost"])
                self.assertEqual(telemetry["cost_status"], "unknown")
                self.assertEqual(telemetry["total_input_tokens"], 11)
            finally:
                broker.close()

    def test_codex_completion_requires_native_turn_and_can_recover_json_message(self):
        completed = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "resposta final"}},
            {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
        ]
        incomplete = [completed[0]]
        self.assertTrue(MissionBroker._codex_completion_observed(completed))
        self.assertEqual("resposta final", MissionBroker._codex_assistant_text(completed))
        self.assertFalse(MissionBroker._codex_completion_observed(incomplete))
        self.assertIsNone(MissionBroker._codex_native_error(completed))

    def test_codex_stream_reconciles_when_process_exits_before_stdout_eof(self):
        class FinishedProcess:
            def poll(self):
                return 0

        class RunningProcess:
            def poll(self):
                return None

        self.assertTrue(MissionBroker._codex_process_exited(FinishedProcess()))
        self.assertFalse(MissionBroker._codex_process_exited(RunningProcess()))

    def test_quality_reconciles_completed_codex_evidence_without_reexecution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("avaliar entrega nativa preservada")
                workspace = Path(mission["workspace"])
                (workspace / "entrega.txt").write_text("entrega preservada", encoding="utf-8")
                final_path = workspace.parent / "codex_final_message.md"
                final_path.write_text("Entrega final preservada.", encoding="utf-8")
                native_events = [
                    {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 0}},
                    {"type": "item.completed", "item": {"type": "agent_message", "text": "Entrega final preservada."}},
                    {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}},
                ]
                Path(mission["event_log"]).write_text(
                    "\n".join(json.dumps(event, ensure_ascii=False) for event in native_events) + "\n",
                    encoding="utf-8",
                )
                broker._update(
                    mission["mission_id"],
                    status="RECOVERY_REQUIRED",
                    process_pid=987654,
                    activity_state="STALLED",
                )
                broker.configure_quality_evaluator(lambda *_args: {"decision": "approve", "reason": "evidência suficiente"})

                result = broker.evaluate_quality(mission["mission_id"])

                self.assertEqual("COMPLETED", result["status"])
                self.assertEqual("APPROVED", result["quality_status"])
                self.assertEqual("FINISHED", result["activity_state"])
                self.assertEqual(0, result["return_code"])
                self.assertEqual(str(final_path), result["final_message"])
                self.assertEqual("COMPLETED", result["last_proven_state"])
                self.assertTrue(result["result"]["reconciled_from_native_evidence"])
            finally:
                broker.close()

    def test_codex_timeout_uses_activity_before_the_finite_maximum(self):
        self.assertGreater(CODEX_MAX_RUNTIME_SECONDS, 1_800.0)
        self.assertIsNone(MissionBroker._codex_timeout_reason(1_801.0, 1.0))
        self.assertEqual("idle", MissionBroker._codex_timeout_reason(120.0, CODEX_IDLE_TIMEOUT_SECONDS))
        self.assertEqual("maximum", MissionBroker._codex_timeout_reason(CODEX_MAX_RUNTIME_SECONDS, 1.0))

    def test_codex_timeout_policy_is_provable_with_reduced_limits(self):
        self.assertIsNone(MissionBroker._codex_timeout_reason(4.0, 1.0, max_runtime=5.0, idle_timeout=2.0))
        self.assertEqual("idle", MissionBroker._codex_timeout_reason(4.0, 2.0, max_runtime=5.0, idle_timeout=2.0))
        self.assertEqual("maximum", MissionBroker._codex_timeout_reason(5.0, 1.0, max_runtime=5.0, idle_timeout=2.0))

    def test_event_timestamps_activity_and_native_identity_are_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("registrar atividade nativa")
                event_at = "2026-12-11T03:00:00+00:00"
                with patch.object(broker, "_now", return_value=event_at):
                    broker._persist_event(
                        mission["mission_id"],
                        Path(mission["event_log"]),
                        {"type": "thread.started", "provider": "codex-provider", "model": "codex-model", "version": "codex-test"},
                    )
                observed = broker.show(mission["mission_id"])
                self.assertEqual(event_at, observed["last_activity_at"])
                self.assertEqual("ACTIVE", observed["activity_state"])
                self.assertEqual("codex-provider", observed["native_provider"])
                self.assertEqual("codex-model", observed["native_model"])
                self.assertEqual("codex-test", observed["native_version"])
                self.assertEqual(event_at, broker.event_records(mission["mission_id"])[-1]["at"])
            finally:
                broker.close()

    def test_owned_process_tree_termination_is_scoped_to_root_pid(self):
        class OwnedProcess:
            pid = 43210

            def __init__(self):
                self.poll_calls = 0
                self.terminate_calls = 0

            def poll(self):
                self.poll_calls += 1
                return None if self.poll_calls == 1 else 0

            def terminate(self):
                self.terminate_calls += 1

        process = OwnedProcess()
        with patch("control_os.mission_broker.os.name", "nt"), patch("control_os.mission_broker.subprocess.run") as run:
            MissionBroker._terminate_owned_process(process)
        self.assertEqual(["taskkill", "/PID", "43210", "/T"], run.call_args.args[0])
        self.assertNotIn("/F", run.call_args.args[0])
        self.assertEqual(0, process.terminate_calls)

    def test_codex_native_error_is_preserved_without_accepting_artifact_alone(self):
        events = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "arquivo validado"}},
            {"type": "item.completed", "item": {"type": "error", "message": "runtime indisponível"}},
        ]
        self.assertEqual("runtime indisponível", MissionBroker._codex_native_error(events))
        self.assertFalse(MissionBroker._codex_completion_observed(events))

    def test_capability_request_pauses_mission_until_explicit_authorization(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("usar uma ferramenta ausente")
                diagnosis = {
                    "phase": "execution",
                    "cause_category": "dependency",
                    "cause": "a ferramenta necessária não está instalada",
                    "recoverable": True,
                    "next_action": "request_authorization",
                    "alternative": "instalar a ferramenta oficial e verificar a versão",
                    "executor": "",
                    "resource_paths": [],
                    "resource_request": {
                        "resource": "FFmpeg",
                        "reason": "gerar e verificar o artefato solicitado",
                        "source": "https://ffmpeg.org/download.html",
                        "license": "LGPL/GPL",
                        "cost": "gratuito",
                        "permissions": [],
                        "effects": ["adicionar o executável ao ambiente autorizado"],
                        "operation": "instalar e testar a versão no workspace autorizado",
                        "planned_commands": ["winget install Gyan.FFmpeg.Shared"],
                    },
                    "limitation": "",
                }
                recovered, _ = broker._apply_recovery(mission["mission_id"], diagnosis, [], "dependência ausente")
                self.assertFalse(recovered)
                waiting = broker.show(mission["mission_id"])
                self.assertEqual("WAITING_AUTHORIZATION", waiting["status"])
                request = waiting["capability_requests"][0]
                self.assertEqual("PENDING", request["status"])
                self.assertIn("FFmpeg", request["resource"])

                with patch.object(broker, "start_async", side_effect=lambda mission_id: broker.show(mission_id)) as start:
                    approved = broker.decide_capability_request(request["request_id"], "APPROVED")
                self.assertTrue(start.called)
                self.assertEqual("APPROVED", approved["request"]["status"])
                self.assertEqual("QUEUED", approved["mission"]["status"])
                self.assertIn("Autorização explícita", approved["mission"]["quality_feedback"])
            finally:
                broker.close()

    def test_capability_request_rejects_protected_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("prova de proteção")
                with self.assertRaises(PermissionError):
                    broker.create_capability_request(mission["mission_id"], {
                        "resource": "Ferramenta",
                        "reason": "teste",
                        "source": "https://example.com/tool",
                        "license": "gratuito",
                        "cost": "desconhecido",
                        "permissions": [],
                        "effects": [],
                        "operation": "ler D:\\Romel\\segredo",
                        "planned_commands": [],
                    })
            finally:
                broker.close()

    def test_cancel_queued_is_confirmed_idempotently_and_never_dispatches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("cancelar antes do despacho")
                cancelled = broker.cancel_mission(mission["mission_id"])
                self.assertEqual("CANCELLED", cancelled["status"])
                self.assertEqual("CONFIRMED", cancelled["cancellation_status"])
                self.assertEqual("QUEUED", cancelled["last_proven_state"])
                repeated = broker.cancel_mission(mission["mission_id"])
                self.assertEqual("CANCELLED", repeated["status"])
                self.assertEqual({}, broker._workers)
                self.assertTrue(any(event["type"] == "mission.cancel_confirmed" for event in broker.event_records(mission["mission_id"])))
                self.assertEqual("CANCELLED", broker.start_async(mission["mission_id"])["status"])
            finally:
                broker.close()

    def test_cancel_during_controlled_execution_uses_owned_runtime_and_preserves_evidence(self):
        class ControlledProcess:
            def __init__(self):
                self.alive = True

            def poll(self):
                return None if self.alive else 0

        class ControlledRuntime:
            def __init__(self):
                self.process = ControlledProcess()
                self.cancel_calls = 0

            def cancel(self):
                self.cancel_calls += 1

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("cancelar durante execução")
                workspace = Path(mission["workspace"])
                (workspace / "partial.txt").write_text("artefato preservado", encoding="utf-8")
                broker._update(mission["mission_id"], status="RUNNING", started_at=broker._now(), process_pid=43210)
                runtime = ControlledRuntime()
                broker._register_execution(mission["mission_id"], runtime)
                requested = broker.cancel_mission(mission["mission_id"])
                self.assertEqual("CANCEL_REQUESTED", requested["status"])
                self.assertEqual("REQUESTED", requested["cancellation_status"])
                self.assertEqual(1, runtime.cancel_calls)
                runtime.process.alive = False
                broker._unregister_execution(mission["mission_id"])
                confirmed = broker._maybe_confirm_cancellation(mission["mission_id"])
                self.assertEqual("CANCELLED", confirmed["status"])
                self.assertEqual(["partial.txt"], [item["path"] for item in broker.artifacts(mission["mission_id"])])
                event_types = [event["type"] for event in broker.event_records(mission["mission_id"])]
                self.assertIn("mission.cancel_requested", event_types)
                self.assertIn("mission.cancel_confirmed", event_types)
            finally:
                broker.close()

    def test_cancel_blocks_evaluation_and_learning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("não avaliar após cancelamento")
                broker.cancel_mission(mission["mission_id"])
                calls = []
                broker.configure_quality_evaluator(lambda *_args: calls.append(True) or {"decision": "approve"})
                result = broker.evaluate_quality(mission["mission_id"])
                self.assertEqual("CANCELLED", result["status"])
                self.assertEqual([], calls)
                with self.assertRaises(ValueError):
                    broker.incorporate_knowledge(mission["mission_id"], "não aprender", "knowledge", ["x.md"])
            finally:
                broker.close()

    def test_restart_marks_unknown_execution_for_explicit_recovery_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "state.db"
            first = MissionBroker(root, db_path, codex_path="missing-codex")
            mission = first.submit("recuperar após interrupção")
            first._update(mission["mission_id"], status="RUNNING", started_at=first._now(), native_session_id="native-1")
            first.close()
            second = MissionBroker(root, db_path, codex_path="missing-codex")
            try:
                recovered = second.show(mission["mission_id"])
                self.assertEqual("RECOVERY_REQUIRED", recovered["status"])
                self.assertFalse(recovered["recovery"]["automatic_retry"])
                with self.assertRaises(ValueError):
                    second.recover_mission(mission["mission_id"], "retry")
                with patch.object(second, "start_async", return_value=second.show(mission["mission_id"])) as start:
                    second.recover_mission(mission["mission_id"], "retry", confirm_unknown=True)
                self.assertTrue(start.called)
                self.assertEqual("QUEUED", second.show(mission["mission_id"])["status"])
                self.assertTrue(any(event["type"] == "mission.recovery_required" for event in second.event_records(mission["mission_id"])))
            finally:
                second.close()

    def test_traceability_uses_existing_settings_and_records_missing_historical_executor_mission(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                trace = broker.operational_traceability()
                self.assertIn("Electron/React", trace["canonical_path"])
                self.assertIn("MissionStore", trace["preserved_experimental_path"])
                self.assertEqual("NOT_TRACKED", trace["historical_executors_001"]["status"])
                self.assertEqual("NOT_TRACKED", broker.cognitive_setting("mission.executors-001.status"))
                self.assertEqual("failed_latest_validation", trace["executor_classification"]["cline"]["classification"])
                self.assertEqual("manual", trace["executor_classification"]["goose"]["mode"])
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
