import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from control_os.mission_broker import MissionBroker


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
            broker._cline_info = lambda: {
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
            broker._cline_info = lambda: {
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


if __name__ == "__main__":
    unittest.main()
