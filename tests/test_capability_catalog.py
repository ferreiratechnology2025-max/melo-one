import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from control_os.capability_catalog import CapabilityCatalog
from control_os.cognitive import CognitiveAssistant
from control_os.mission_broker import MissionBroker


class CapabilityCatalogTests(unittest.TestCase):
    def test_manifest_is_read_only_and_keeps_project_and_executor_states_separate(self) -> None:
        catalog = CapabilityCatalog.default()
        self.assertGreaterEqual(catalog.entries_count, 20)
        entries = {item["capability_id"]: item for item in catalog.list()}
        self.assertEqual(entries["lumreels"]["project_state"], "Indisponível")
        self.assertFalse(entries["lumreels"]["discovery"]["directory_exists"])
        self.assertEqual(entries["ferreira-voice"]["project_state"], "Ativo")
        self.assertIn("indisponivel", entries["ferreira-voice"]["executor_state"])
        self.assertTrue(entries["ferreira-voice"]["discovery"]["checked_read_only"])

    def test_query_finds_local_capabilities_without_scanning_or_executing(self) -> None:
        catalog = CapabilityCatalog.default()
        names = {item["name"] for item in catalog.list("narrar voz")}
        self.assertIn("Ferreira Voice", names)
        self.assertIn("Chatterbox", names)
        context = catalog.context("vídeo vertical")
        self.assertTrue(context["matches"])
        self.assertIn("lumreels", {item["capability_id"] for item in context["matches"]})

    def test_invalid_manifest_is_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            path.write_text(json.dumps({"schema_version": "1.0", "capabilities": [{"capability_id": "same", "name": "A", "category": "audio", "description": "a", "project_state": "Ativo", "capability_state": "documentada", "executor_state": "nao_confirmado"}, {"capability_id": "same", "name": "B", "category": "audio", "description": "b", "project_state": "Ativo", "capability_state": "documentada", "executor_state": "nao_confirmado"}]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate capability_id"):
                CapabilityCatalog(path)

    def test_permissions_and_manifest_integrity_are_explicit(self) -> None:
        catalog = CapabilityCatalog.default()
        raw = catalog.manifest_path.read_text(encoding="utf-8").casefold()
        self.assertEqual(len(catalog.manifest_sha256), 64)
        self.assertTrue(all(isinstance(item.get("permissions"), list) for item in catalog.list()))
        self.assertNotRegex(raw, r"(?:api[_ -]?key|bearer\s+[a-z0-9_-]{8,}|sk-[a-z0-9_-]{8,})")

    def test_jarvis_receives_catalog_matches_before_answering(self) -> None:
        class CaptureProvider:
            def __init__(self) -> None:
                self.system = ""
                self.messages = []

            def interpret(self, system, messages):
                self.system = system
                self.messages = messages
                return {"action": "respond", "response": "Vou consultar os recursos locais.", "memory_updates": []}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            assistant = CognitiveAssistant(root, broker)
            provider = CaptureProvider()
            assistant.providers.build_provider = lambda **_kwargs: provider
            assistant.providers.active_profile = lambda: {"id": "catalog-test", "model": "test", "adapter": "simulated"}
            try:
                assistant.handle("catalog-test", "Conseguimos narrar um vídeo?")
                payload = json.loads(provider.messages[-1]["content"])
                names = {item["name"] for item in payload["context"]["capability_catalog"]["matches"]}
                self.assertIn("Ferreira Voice", names)
                self.assertIn("Catálogo de Capacidades", provider.system)
            finally:
                broker.close()

    def test_jarvis_receives_relate_and_mission_history_without_writing_sources(self) -> None:
        class CaptureProvider:
            def __init__(self) -> None:
                self.messages = []

            def interpret(self, _system, messages):
                self.messages = messages
                return {"action": "respond", "response": "Contexto consultado.", "memory_updates": []}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            assistant = CognitiveAssistant(root, broker)
            provider = CaptureProvider()
            assistant.providers.build_provider = lambda **_kwargs: provider
            assistant.providers.active_profile = lambda: {"id": "history-test", "model": "test", "adapter": "simulated"}
            mission = broker.submit("produzir vídeo com OpenMontage", executor="codex")
            relate = {
                "data": [{
                    "m.memory_id": "memory-openmontage",
                    "m.kind": "milestone",
                    "m.title": "OpenMontage utilizado em produção",
                    "m.content": "OpenMontage foi utilizado em uma produção aprovada.",
                    "m.recorded_at": "2026-12-20T00:00:00Z",
                }]
            }
            try:
                with patch(
                    "control_os.cognitive.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(relate), ""),
                ):
                    assistant.handle("history-test", "OpenMontage já foi utilizado? Está disponível agora?")
                payload = json.loads(provider.messages[-1]["content"])
                historical = payload["context"]["historical_evidence"]
                self.assertEqual(historical["relate"]["records"][0]["title"], "OpenMontage utilizado em produção")
                self.assertEqual(historical["mission_history"][0]["mission_id"], mission["mission_id"])
                self.assertIn("não comprova disponibilidade atual", historical["interpretation"])
            finally:
                broker.close()

    def test_local_historical_sources_are_read_only_and_missing_files_are_explicit(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            assistant = CognitiveAssistant(root, broker)
            source = root / "evidence.md"
            source.write_text(
                "OpenMontage final.mp4 aprovado em auditoria local.\n\n"
                "Licenciamento pendente e nenhum candidato comercial seguro.\n\n"
                "Jornada do Café preservada para avaliação técnica.",
                encoding="utf-8",
            )
            try:
                with patch("control_os.cognitive.HISTORICAL_EVIDENCE_SOURCES", (("fixture", source), ("missing", root / "absent.md"))):
                    result = assistant._local_historical_context("O que já produzimos com OpenMontage?", {"matches": []})
                self.assertTrue(result["consulted"])
                self.assertTrue(result["sources"][0]["located"])
                self.assertIn("OpenMontage", result["sources"][0]["excerpt"])
                self.assertIn("Jornada do Café", result["sources"][0]["excerpt"])
                self.assertNotIn("Licenciamento pendente", result["sources"][0]["excerpt"])
                self.assertFalse(result["sources"][1]["located"])
                self.assertIn("Licenciamento pendente", source.read_text(encoding="utf-8"))
                self.assertIn("facts", result)
            finally:
                broker.close()

    def test_historical_prompt_preserves_owner_declarations_and_separates_availability(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "missions.db", codex_path="codex-not-installed")
            try:
                assistant = CognitiveAssistant(root, broker)
                prompt = assistant._system_prompt()
                self.assertIn("A ausência de um resultado de busca não prova", prompt)
                self.assertIn("Não confunda versão de produção", prompt)
                self.assertIn("ressalvas genéricas antigas de licenciamento", prompt)
            finally:
                broker.close()
