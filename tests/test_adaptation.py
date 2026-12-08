import tempfile
import unittest
from pathlib import Path

from control_os.mission_broker import MissionBroker


class AdaptationTests(unittest.TestCase):
    def test_only_approved_selected_artifacts_become_permanent_knowledge(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("produza documento e skill")
                workspace = Path(mission["workspace"])
                (workspace / "documento.md").write_text("Fato confirmado. Fonte: manual local.", encoding="utf-8")
                (workspace / "skills").mkdir()
                (workspace / "skills" / "SKILL.md").write_text("---\nname: exemplo\n---\nUse somente a fonte.", encoding="utf-8")
                broker._update(mission["mission_id"], status="COMPLETED", quality_status="APPROVED")
                learned = broker.incorporate_knowledge(
                    mission["mission_id"],
                    "Exemplo técnico",
                    "knowledge",
                    ["documento.md", "skills/SKILL.md"],
                    "documento e Skill aprovados",
                )
                self.assertTrue(Path(learned["library_path"], "documento.md").is_file())
                self.assertEqual(1, len(broker.learned_knowledge()))
                context = broker.learned_knowledge_context()
                self.assertIn("Fato confirmado", context[0]["files"][0]["content"])
            finally:
                broker.close()

    def test_rejected_mission_cannot_be_incorporated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("entrega não aprovada")
                Path(mission["workspace"], "documento.md").write_text("incompleto", encoding="utf-8")
                broker._update(mission["mission_id"], status="FAILED", quality_status="REJECTED")
                with self.assertRaises(ValueError):
                    broker.incorporate_knowledge(mission["mission_id"], "Não deve entrar", "knowledge", ["documento.md"])
            finally:
                broker.close()

    def test_new_approved_knowledge_can_supersede_previous_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                first = broker.submit("produza conhecimento inicial")
                Path(first["workspace"], "knowledge.md").write_text("versão antiga", encoding="utf-8")
                broker._update(first["mission_id"], status="COMPLETED", quality_status="APPROVED")
                old = broker.incorporate_knowledge(first["mission_id"], "Procedimento", "knowledge", ["knowledge.md"], "versão antiga")

                second = broker.submit("atualize o conhecimento")
                Path(second["workspace"], "knowledge.md").write_text("versão atualizada", encoding="utf-8")
                broker._update(second["mission_id"], status="COMPLETED", quality_status="APPROVED")
                new = broker.incorporate_knowledge(second["mission_id"], "Procedimento", "knowledge", ["knowledge.md"], "versão atualizada", [old["knowledge_id"]])

                self.assertEqual([new["knowledge_id"]], [item["knowledge_id"] for item in broker.learned_knowledge()])
                self.assertEqual([old["knowledge_id"]], new["superseded"])
            finally:
                broker.close()

    def test_active_knowledge_can_be_corrected_and_deactivated_without_deleting_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("produza conhecimento editável")
                source = Path(mission["workspace"], "knowledge.md")
                source.write_text("fonte original", encoding="utf-8")
                broker._update(mission["mission_id"], status="COMPLETED", quality_status="APPROVED")
                learned = broker.incorporate_knowledge(mission["mission_id"], "Título original", "knowledge", ["knowledge.md"], "resumo original")

                edited = broker.edit_learned_knowledge(learned["knowledge_id"], {"title": "Título corrigido", "kind": "procedure", "summary": "resumo corrigido"})
                self.assertEqual("Título corrigido", edited["title"])
                self.assertEqual("procedure", edited["kind"])
                deactivated = broker.deactivate_learned_knowledge(learned["knowledge_id"])

                self.assertFalse(deactivated["active"])
                self.assertEqual([], broker.learned_knowledge())
                self.assertEqual("fonte original", source.read_text(encoding="utf-8"))
            finally:
                broker.close()

    def test_approved_review_incorporates_only_selected_learning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, root / "state.db", codex_path="missing-codex")
            try:
                mission = broker.submit("produza conhecimento validado")
                Path(mission["workspace"], "knowledge.md").write_text("fato confirmado", encoding="utf-8")
                broker.configure_quality_evaluator(lambda *_: {
                    "decision": "approve",
                    "reason": "entrega validada",
                    "learning": {
                        "should_learn": True,
                        "title": "Conhecimento validado",
                        "kind": "knowledge",
                        "summary": "fato reutilizável",
                        "source_paths": ["knowledge.md"],
                    },
                })
                result = broker.evaluate_quality(mission["mission_id"])
                self.assertEqual("APPROVED", result["quality_status"])
                self.assertEqual(1, len(broker.learned_knowledge()))
                self.assertEqual("knowledge", broker.learned_knowledge()[0]["kind"])
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
