import tempfile
import unittest
import sys
from pathlib import Path

from control_os.mission_broker import MissionBroker


class QualityTests(unittest.TestCase):
    def test_rejected_delivery_records_correction_without_trusting_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("entregue documento.md e skills/SKILL.md")
                Path(mission["workspace"], "documento.md").write_text("incompleto", encoding="utf-8")
                broker.configure_quality_evaluator(lambda *_: {
                    "decision": "reject",
                    "reason": "a Skill obrigatória não foi produzida",
                    "correction": "crie skills/SKILL.md e verifique o conteúdo",
                    "provider": "agnes",
                    "model": "agnes-3.0-flash",
                    "artifact_count": 1,
                })
                result = broker.evaluate_quality(mission["mission_id"])
                self.assertEqual("FAILED", result["status"])
                self.assertEqual("REJECTED", result["quality_status"])
                self.assertEqual("crie skills/SKILL.md e verifique o conteúdo", result["quality_correction"])
                self.assertIn("não foi produzida", result["error"])
            finally:
                broker.close()

    def test_approved_delivery_is_distinguished_from_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("entregue um documento verificável")
                Path(mission["workspace"], "documento.md").write_text("fonte: exemplo", encoding="utf-8")
                broker.configure_quality_evaluator(lambda *_: {
                    "decision": "approve",
                    "reason": "os critérios foram satisfeitos pelas evidências",
                    "provider": "agnes",
                    "model": "agnes-3.0-flash",
                    "artifact_count": 1,
                })
                result = broker.evaluate_quality(mission["mission_id"])
                self.assertEqual("COMPLETED", result["status"])
                self.assertEqual("APPROVED", result["quality_status"])
            finally:
                broker.close()

    def test_rejection_is_retried_with_feedback_before_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("entregue o arquivo solicitado")
                Path(mission["workspace"], "entrega.md").write_text("artefato", encoding="utf-8")
                decisions = iter((
                    {"decision": "reject", "reason": "falta uma verificação", "correction": "execute a verificação"},
                    {"decision": "approve", "reason": "verificação concluída"},
                ))
                broker.configure_quality_evaluator(lambda *_: next(decisions))

                def fake_run(mission_id, _additional_dirs=None):
                    broker._update(mission_id, status="COMPLETED", ended_at=broker._now(), error=None)
                    return broker.show(mission_id)

                broker.run = fake_run  # type: ignore[method-assign]
                result = broker._run_with_quality(mission["mission_id"])
                self.assertEqual("COMPLETED", result["status"])
                self.assertEqual("APPROVED", result["quality_status"])
                self.assertEqual(1, result["quality_cycles"])
                self.assertEqual("execute a verificação", result["quality_feedback"])
            finally:
                broker.close()

    def test_recovery_diagnosis_stops_repeated_strategy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("entregue um documento verificável")
                Path(mission["workspace"], "entrega.md").write_text("artefato", encoding="utf-8")
                broker.configure_quality_evaluator(lambda *_: {
                    "decision": "reject",
                    "reason": "a verificação ainda falta",
                    "correction": "execute a verificação",
                })
                broker.configure_failure_diagnoser(lambda *_: {
                    "cause_category": "quality",
                    "cause": "a verificação não foi executada",
                    "recoverable": True,
                    "next_action": "retry_alternative",
                    "alternative": "use uma verificação local diferente",
                })

                def fake_run(mission_id, _additional_dirs=None):
                    broker._update(mission_id, status="COMPLETED", ended_at=broker._now(), error=None)
                    return broker.show(mission_id)

                broker.run = fake_run  # type: ignore[method-assign]
                result = broker._run_with_quality(mission["mission_id"])
                self.assertEqual("FAILED", result["status"])
                self.assertEqual("REJECTED", result["quality_status"])
                self.assertEqual("repeated_strategy", result["recovery"]["status"])
                self.assertIn("mesma estratégia", result["error"])
                self.assertEqual(1, result["quality_cycles"])
            finally:
                broker.close()

    def test_recovery_can_switch_to_another_available_automatic_executor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path=sys.executable, opencode_path=sys.executable)
            try:
                mission = broker.submit("entregue um documento verificável", executor="codex")
                Path(mission["workspace"], "entrega.md").write_text("artefato", encoding="utf-8")
                decisions = iter((
                    {"decision": "reject", "reason": "o executor não concluiu a verificação", "correction": "verifique novamente"},
                    {"decision": "approve", "reason": "a verificação foi confirmada"},
                ))
                broker.configure_quality_evaluator(lambda *_: next(decisions))
                broker.configure_failure_diagnoser(lambda *_: {
                    "cause_category": "executor",
                    "cause": "o executor atual falhou na verificação",
                    "recoverable": True,
                    "next_action": "switch_executor",
                    "alternative": "delegar a verificação ao OpenCode",
                    "executor": "opencode",
                })
                used_executors = []

                def fake_run(mission_id, _additional_dirs=None):
                    current = broker.show(mission_id)
                    used_executors.append(current["executor"])
                    broker._update(mission_id, status="COMPLETED", ended_at=broker._now(), error=None)
                    return broker.show(mission_id)

                broker.run = fake_run  # type: ignore[method-assign]
                result = broker._run_with_quality(mission["mission_id"])
                self.assertEqual("COMPLETED", result["status"])
                self.assertEqual(["codex", "opencode"], used_executors)
                self.assertEqual("recovery", result["selection_mode"])
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
