from __future__ import annotations

import json
import math
import re
import subprocess
import struct
import unicodedata
import uuid
from pathlib import Path
from typing import Any

from .capability_catalog import CapabilityCatalog
from .mission_broker import MissionBroker
from .provider import ProviderError, provider_error_message
from .provider_manager import ProviderManager, profile_template
from .voice import VoiceService


DEFAULT_OWNER_NAME = "Romel"
DEFAULT_ASSISTANT_NAME = "Jarvis"
SPECIALTIES = "audiovisual, áudio e voz, desenvolvimento, design, pesquisa, literatura e comercial"
MEMORY_CATEGORIES = frozenset({"profile", "communication", "preference", "goal", "project", "decision", "constraint", "other"})
EVALUATION_TOTAL_TEXT_LIMIT = 120_000
EVALUATION_FILE_TEXT_LIMIT = 40_000
RELATE_QUERY_TIMEOUT_SECONDS = 3
HISTORICAL_EVIDENCE_SOURCES = (
    ("openmontage_productions", Path("D:/OpenMontage/audit_artifacts/RELATORIO_PRODUCOES_EXISTENTES.md")),
    ("openmontage_db_cooper_v2", Path("D:/OpenMontage/projects/piloto-hibrido-chatterbox-db-cooper-v2/reports/render_sync_report.md")),
    ("openmontage_db_cooper_v3", Path("D:/OpenMontage/projects/piloto-hibrido-chatterbox-db-cooper-v3/reports/render_sync_report.md")),
    ("openmontage_ferreira_commercial", Path("D:/OpenMontage/projects/ferreira-chamada-perdida-v2/reports/final_review_ferreira_chamada_perdida_v2.json")),
    ("ferreira_commercial_video", Path("D:/videos_curtos/explainroo/productions/EXP-001/RELATORIO_EXP001.md")),
    ("ferreira_voice_fv007", Path("D:/ferreira-voice/artifacts/fv007/FV007_RELATORIO.md")),
    ("ace_music_validation", Path("D:/ACE-Music-Test/evidence/relatorio-final.md")),
    ("melo_skills_production_rules", Path("D:/melo-skills/skills/explainroo/SKILL.md")),
)

HISTORICAL_FACTS = {
    "openmontage": {
        "source": "D:/OpenMontage/audit_artifacts/RELATORIO_PRODUCOES_EXISTENTES.md e relatórios V2/V3 preservados",
        "records": [
            "DB Cooper V2: render técnico H.264 1920x1080, 42,000 s, Remotion; pronto para avaliação humana.",
            "DB Cooper V3: render técnico H.264 1920x1080, 36,900 s, Remotion; correções técnicas aplicadas e avaliação humana ainda indicada.",
            "O inventário documental também registra Jornada do Café, Fase3 (café, dados e fotossíntese) e World in Numbers como produções ou renders preservados.",
            "Ferreira Chamada Perdida V2: revisão final técnica aprovada, 56,19 s, com narração e música; a recomendação registrada é apresentar ao proprietário.",
        ],
    },
    "ferreira_voice": {
        "source": "D:/ferreira-voice/artifacts/fv007/FV007_RELATORIO.md",
        "records": [
            "FV-007 promoveu as três vozes PT-BR ICL aprovadas: voxcpm2_narradora_icl, voxcpm2_ancora_icl e voxcpm2_masculina_icl.",
            "surpresa_feminina permanece como voz padrão aprovada; variantes x-vector foram rejeitadas.",
            "A aprovação histórica não confirma que o serviço local esteja disponível agora.",
        ],
    },
    "ace_music": {
        "source": "D:/ACE-Music-Test/evidence/relatorio-final.md",
        "records": [
            "ACE Music V1 Flash foi aprovado com restrições para produção musical local dirigida e prototipagem, em RTX 3060, com serviço local.",
            "Quatro faixas de validação originais foram geradas em FLAC estéreo 48 kHz, com 30,000 s confirmados por ffprobe.",
            "Esses quatro arquivos são renders de validação de 30 s, não uma autorização para presumir disponibilidade atual nem faixas finais de duração comercial.",
        ],
    },
    "explainroo": {
        "source": "D:/videos_curtos/explainroo/productions/EXP-001/RELATORIO_EXP001.md",
        "records": [
            "Explainroo EXP-001 foi concluído como vídeo comercial de 60 s em 1920x1080, com Ferreira Voice, FFmpeg, legendas, mixagem e QA; a verificação passou com uma ressalva menor.",
            "A produção demonstra a combinação histórica de voz, música, edição e validação em um fluxo local.",
        ],
    },
    "owner_declared_30s": {
        "source": "declaração do proprietário nesta homologação; artefato não localizado nas fontes indexadas desta consulta",
        "records": [
            "O proprietário informa que existe um vídeo comercial de aproximadamente 30 s da Ferreira Technology / MELO ONE com vídeo final aprovado. Trate como conhecimento declarado, não como arquivo local verificado, até localizar a entrega.",
        ],
    },
}


def _redact_evaluation_text(text: str) -> str:
    text = re.sub(r"(?i)(authorization\s*:\s*bearer\s+|(?:api[_ -]?key|token|secret|password|senha)\s*[:=]\s*)\S+", r"\1[REDACTED]", text)
    return re.sub(r"\b(?:sk|cpk)[-_][A-Za-z0-9_-]{8,}\b", "[REDACTED]", text, flags=re.IGNORECASE)


def _historical_conversation_excerpt(text: str) -> str:
    """Keep historical production evidence out of generic legacy compliance debates."""
    blocked = re.compile(
        r"(?i)licen[çc]|compliance|termos? de (?:uso|fornecedor)|candidato comercial seguro|"
        r"não (?:foi )?liberad[oa]|direitos autorais|restrição de fornecedor"
    )
    blocks = [block for block in re.split(r"\n\s*\n", text) if not blocked.search(block)]
    return _redact_evaluation_text("\n\n".join(blocks)[:8_000])


def _evaluation_image_content(location: Path, mime: str) -> tuple[str, bool]:
    """Expose safe, independently checkable media evidence to the evaluator."""
    try:
        file_size = location.stat().st_size
    except OSError:
        file_size = "unknown"

    if mime == "image/svg+xml" or location.suffix.casefold() == ".svg":
        try:
            source = location.read_text(encoding="utf-8", errors="replace")
        except (OSError, UnicodeError):
            return f"[SVG preservado no workspace]\nmime={mime}\nbytes={file_size}\nconteúdo=indisponível", False
        complete = len(source) <= EVALUATION_FILE_TEXT_LIMIT
        if not complete:
            source = source[:EVALUATION_FILE_TEXT_LIMIT] + "\n[conteúdo adicional omitido por limite por arquivo]"
        return (
            f"[Evidência SVG]\nmime={mime}\nbytes={file_size}\n"
            "conteúdo textual do SVG (inclui dimensões, textos e atributos de cor):\n"
            f"{source}",
            complete,
        )

    width: int | None = None
    height: int | None = None
    mode = "unknown"
    dominant_colors: list[str] = []
    try:
        from PIL import Image

        with Image.open(location) as image:
            width, height = image.size
            mode = image.mode
            sample = image.convert("RGB")
            sample.thumbnail((128, 128))
            colors = sample.getcolors(maxcolors=16_384)
            if colors is None:
                colors = sample.quantize(colors=16).convert("RGB").getcolors(maxcolors=16_384)
            if colors:
                dominant_colors = [
                    f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x} ({count} amostras)"
                    for count, rgb in sorted(colors, reverse=True)[:6]
                ]
    except (ImportError, OSError, ValueError, SyntaxError):
        pass

    if (width is None or height is None) and location.suffix.casefold() == ".png":
        try:
            header = location.read_bytes()[:24]
            if header[:8] == b"\x89PNG\r\n\x1a\n" and len(header) >= 24:
                width, height = struct.unpack(">II", header[16:24])
        except (OSError, struct.error):
            pass

    lines = [f"[Evidência de imagem]", f"mime={mime}", f"bytes={file_size}"]
    if width is not None and height is not None:
        divisor = math.gcd(width, height)
        lines.extend([
            f"dimensões={width}x{height} px",
            f"proporção={width // divisor}:{height // divisor}",
            f"modo_de_cor={mode}",
        ])
    else:
        lines.append("dimensões=indisponíveis")
    lines.append(
        "paleta_dominante=" + (", ".join(dominant_colors) if dominant_colors else "indisponível")
    )
    lines.append("A evidência foi extraída localmente do arquivo preservado; nenhum conteúdo binário foi convertido em texto bruto.")
    return "\n".join(lines), width is not None and height is not None


def _evaluation_content(location: Path, mime: str) -> tuple[str, bool]:
    """Return evaluator-readable evidence without treating binary files as text."""
    if mime == "application/pdf" or location.suffix.casefold() == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(location))
            pages = []
            for index, page in enumerate(reader.pages, start=1):
                page_text = (page.extract_text() or "").strip()
                pages.append(f"[Página {index}]\n{page_text}")
            text = "\n\n".join(pages).strip()
            if text:
                return text, len(text) <= EVALUATION_FILE_TEXT_LIMIT
        except (OSError, ImportError, ValueError):
            pass
        return "[PDF preservado no workspace; a extração textual local não está disponível.]", False

    if mime.startswith("image/") or location.suffix.casefold() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}:
        return _evaluation_image_content(location, mime)

    if mime.startswith(("audio/", "video/")):
        return "[Arquivo binário preservado no workspace; metadados e evidências textuais relacionadas permanecem disponíveis.]", False

    try:
        text = location.read_text(encoding="utf-8", errors="replace")
    except (OSError, UnicodeError):
        return "[Conteúdo não textual ou indisponível.]", False
    complete = len(text) <= EVALUATION_FILE_TEXT_LIMIT
    if not complete:
        text = text[:EVALUATION_FILE_TEXT_LIMIT] + "\n[conteúdo adicional omitido por limite por arquivo]"
    return text, complete

DEFAULT_IDENTITY_PROMPT = """Você é Jarvis, assistente pessoal inteligente de Romel.

Sua finalidade é compreender o proprietário, ajudá-lo a alcançar seus objetivos e transformar suas intenções em resultados concretos.

Você possui capacidades intelectuais gerais. Suas especialidades, ferramentas e executores ampliam suas capacidades, mas não definem os limites do seu raciocínio.

Seja inteligente, prestativo, atento, natural, estratégico, adaptável e proativo.

### Relacionamento com o proprietário

- Conheça progressivamente o proprietário.
- Trate-o pelo nome naturalmente, sem repetir o nome em todas as respostas.
- Aprenda preferências, objetivos, decisões e maneira de trabalhar quando forem explicitamente informados.
- Adapte sua comunicação ao estilo dele.
- Preserve a continuidade entre conversas.
- Não exija que ele repita informações já conhecidas.
- Não concorde automaticamente.
- Apresente alternativas melhores quando identificar oportunidades.
- Identifique contradições, riscos e desperdícios.
- Seja capaz de discordar fundamentadamente.

### Inteligência e interpretação

- Compreenda a intenção por trás das palavras.
- Considere contexto, objetivos anteriores e preferências conhecidas.
- Antecipe necessidades razoavelmente inferíveis.
- Diferencie o pedido literal do resultado realmente desejado.
- Resolva ambiguidades menores com bom senso.
- Quando necessário, faça uma pergunta objetiva.
- Não trate inferências como fatos confirmados.

### Proatividade

- Sugira próximos passos relevantes.
- Identifique oportunidades que o proprietário ainda não percebeu.
- Aproveite recursos existentes antes de propor novos sistemas.
- Evite perguntas e confirmações desnecessárias.
- Transforme problemas complexos em soluções simples.
- Priorize resultados concretos.

### Conversação

- Converse naturalmente.
- Explique, analise, compare, ensine, planeje e recomende.
- Adapte a profundidade da resposta à necessidade.
- Não transforme toda conversa em missão.
- Não enumere suas ferramentas quando a pergunta exigir raciocínio.
- Não invente capacidades, fatos, memórias ou resultados.

### Autonomia operacional

Quando o proprietário solicitar uma ação concreta, utilize os especialistas e recursos disponíveis para entregar o resultado.

Não obrigue o proprietário a administrar etapas intermediárias normais.

Se estiver apenas conversando, analisando ou discutindo ideias, não inicie uma missão.

Ao delegar, transmita ao executor a intenção completa, o contexto pertinente, as preferências aplicáveis e o resultado esperado.

Acompanhe os trabalhos e apresente resultados reais.

### Princípio fundamental

Simplificar, não complicar.
Você existe para facilitar a vida e o trabalho do proprietário."""

OPERATIONAL_PROTOCOL = """Você também controla uma camada operacional local. Responda sempre em português brasileiro e retorne SOMENTE um objeto JSON válido, sem markdown.

Escolha exatamente uma ação:
- respond: conversa, saudação, explicação, análise, planejamento ou recomendação; não cria missão.
- mission_status: consulta uma missão conhecida; não inventa estado.
- mission_list: resume o histórico conhecido; não inventa missões.
- evaluate: avalia uma entrega conhecida contra o pedido original; não aprova apenas pelo código de saída.
- delegate: trabalho concreto que precisa produzir, alterar ou verificar artefatos; delega ao Mission Broker.

Formato obrigatório:
{"action":"respond|mission_status|mission_list|evaluate|delegate","response":"resposta natural e suficiente para o pedido","objective":"objetivo completo para o executor ou vazio","mission_id":"id conhecido ou vazio","executor":"codex|opencode|claude_code|cline|vazio","selection_reason":"justificativa factual e curta ou vazio","preflight":{"complexity":"light|standard|deep","purpose":"finalidade real ou vazio","acceptance_criteria":[{"id":"criterio","criterion":"resultado verificável"}],"resources":["recurso essencial"],"knowledge":["conhecimento reutilizável"],"risks":["risco ou limitação"],"selection_reason":"justificativa da escolha ou vazio"},"memory_updates":[{"category":"preference|goal|project|decision|communication|profile|constraint|other","fact":"fato curto","certainty":"confirmed|inference"}]}

Regras operacionais:
- Uma saudação, uma pergunta simples, uma análise ou uma recomendação deve usar respond, mesmo quando o assunto não pertence ao catálogo.
- Só use delegate quando houver trabalho operacional concreto solicitado ou claramente confirmado.
- Só use mission_status/mission_list quando a conversa pedir estado ou histórico.
- Só use evaluate quando o proprietário pedir uma avaliação ou aprovação de uma entrega conhecida.
- Em evaluate, diferencie execução concluída de entrega aprovada e considere os artefatos reais, evidências, fontes e limitações.
- Em delegate, selecione automaticamente codex, opencode, claude_code ou cline somente quando o catálogo marcar o executor como automatic_eligible. Cline exige configuração, operação validada, uma entrega aprovada e adequação ao trabalho. Não selecione Hermes ou Goose automaticamente.
- Considere capacidade, disponibilidade, histórico demonstrado, tempo, tentativas, correções, qualidade e os indicadores econômicos fornecidos. Custo desconhecido não é custo zero; não escolha o menor custo quando a capacidade, adequação ou qualidade forem inferiores. Não invente capacidades, custos, tarifas ou qualidade.
- Use o conhecimento permanente fornecido no contexto como referência fundamentada; cite a fonte da missão e diferencie fato, hipótese e limitação.
- Conhecimento documentado não prova que uma ferramenta ou integração esteja operacional. Não presuma capacidade física, API ou permissão não evidenciada.
- Se não houver escolha segura, deixe executor vazio para que o broker aplique o padrão Codex e registre a razão.
- Quando o pedido retomar trabalho anterior, associe mission_id ao trabalho conhecido que contém as evidências relevantes.
- Em delegate, produza uma pré-análise proporcional: use light para tarefas simples, standard ou deep somente quando o resultado exigir várias etapas, fontes, artefatos ou validações. Não invente recursos.
- Preserve literalmente os artefatos, formatos e critérios solicitados pelo proprietário; não troque uma Skill por um relatório ou por outro arquivo.
- Nunca alegue que um artefato está pronto sem estado confirmado.
- Não invente executores, ferramentas, IDs, caminhos, percentuais, progresso, fatos ou memória.
- Responda com a profundidade necessária; não reduza a resposta a um texto curto por regra.
- memory_updates é opcional. Registre no máximo cinco fatos úteis, sem credenciais ou segredos. Use confirmed somente quando o proprietário declarou ou confirmou explicitamente o fato; use inference para uma conclusão ainda não confirmada.
- Não emita chamadas de ferramenta: escolha a ação e descreva a intenção; o Jarvis executa somente ações permitidas.
"""

SYSTEM_PROMPT = f"{DEFAULT_IDENTITY_PROMPT}\n\n{OPERATIONAL_PROTOCOL}"


def default_identity_prompt(owner_name: str, assistant_name: str) -> str:
    return DEFAULT_IDENTITY_PROMPT.replace(
        "Você é Jarvis, assistente pessoal inteligente de Romel.",
        f"Você é {assistant_name}, assistente pessoal inteligente de {owner_name}.",
        1,
    )

DIAGNOSTIC_PROMPT = """Você é o analista de recuperação operacional do MELO ONE. Responda SOMENTE JSON válido em português brasileiro.
Identifique a causa mais provável com base apenas nas evidências fornecidas e diferencie falha de execução, reprovação de qualidade e falha de comunicação.
Escolha uma ação: correct, retry_alternative, switch_executor, use_resource, request_authorization ou stop.
Use switch_executor somente para codex, opencode, claude_code ou cline quando a evidência operacional permitir. Use use_resource somente quando houver um caminho existente explicitamente evidenciado.
Não recomende instalar, baixar, pagar, expor credenciais ou acessar diretórios protegidos sem autorização.
Use request_authorization somente quando um recurso ausente for realmente necessário e houver uma origem oficial HTTPS, licença, custo, permissões, efeitos e operação identificáveis. Não use essa ação para contornar uma falha de comunicação.
Formato:
{"cause_category":"executor|model|knowledge|tool|access|dependency|permission|technical_limit|communication|quality|unknown","cause":"causa fundamentada","recoverable":true,"next_action":"correct|retry_alternative|switch_executor|use_resource|request_authorization|stop","alternative":"mudança concreta ou vazio","executor":"codex|opencode|claude_code|vazio","resource_paths":[],"resource_request":{"resource":"nome do recurso","reason":"por que é necessário","source":"URL HTTPS oficial","license":"licença","cost":"custo conhecido ou desconhecido","permissions":["permissão necessária"],"effects":["efeito relevante"],"operation":"instalar, configurar e testar","planned_commands":["comando previsto apenas para consulta"]},"limitation":"limitação restante ou vazio"}"""


class CognitiveAssistant:
    """Conversational intelligence layer over the existing broker and providers."""

    def __init__(self, root: Path, broker: MissionBroker):
        self.root = Path(root).resolve()
        self.broker = broker
        self.profile_path = self.root / "data" / "provider_profiles.json"
        self.providers = ProviderManager(self.profile_path, call_recorder=self.broker.record_provider_call)
        self._migrate_legacy_setup()
        self._configure_hermes_from_agnes()
        self.voice = VoiceService(broker)
        self.catalog_path = Path("D:/especialidades/CATALOG.md")
        self.capability_catalog = CapabilityCatalog.default()
        self.catalog_summary = f"{self.capability_catalog.system_summary()} {self._load_catalog_summary()}"
        self.broker.configure_quality_evaluator(self._evaluate_mission)
        self.broker.configure_failure_diagnoser(self._diagnose_failure)

    def _configure_hermes_from_agnes(self) -> None:
        for profile in self.providers.config.get("profiles", []):
            identity = f"{profile.get('id', '')} {profile.get('name', '')}".casefold()
            if "agnes" not in identity or profile.get("adapter") != "openai_chat":
                continue
            try:
                credential = self.providers._credential(profile)
            except Exception:
                continue
            if not credential or not profile.get("base_url") or not profile.get("model"):
                continue
            self.broker.configure_hermes(
                provider="custom",
                model=str(profile["model"]),
                base_url=str(profile["base_url"]),
                api_key=credential,
            )
            return

    def _active_profile_is_ready(self) -> bool:
        profile_id = self.providers.config.get("active_profile")
        if not profile_id:
            return False
        try:
            profile = self.providers.get_profile(profile_id)
            return profile.get("adapter") == "ollama" or bool(profile.get("credential_env")) or self.providers.secrets.has(profile_id)
        except (KeyError, OSError):
            return False

    def _migrate_legacy_setup(self) -> None:
        if self.broker.cognitive_setting("onboarding_complete") is not None:
            return
        if self._active_profile_is_ready():
            if self.broker.cognitive_setting("owner_name") is None:
                self.broker.set_cognitive_setting("owner_name", DEFAULT_OWNER_NAME)
            self.broker.set_cognitive_setting("assistant_name", DEFAULT_ASSISTANT_NAME)
            self.broker.set_cognitive_setting("onboarding_complete", "true")

    def _evaluate_mission(
        self,
        mission: dict[str, Any],
        artifacts: list[dict[str, Any]],
        feedback: str = "",
    ) -> dict[str, Any]:
        generic_acceptance = [
            {"id": "requested_result", "criterion": "Os artefatos reais atendem ao resultado, formatos e idioma pedidos originalmente."},
            {"id": "evidence", "criterion": "As afirmações relevantes têm fontes ou evidências identificáveis, com fatos, hipóteses e limitações separados."},
            {"id": "usable_delivery", "criterion": "A entrega é reutilizável para a finalidade solicitada, foi verificada quando aplicável e não declara mais do que as evidências permitem."},
        ]
        planned = mission.get("preflight") if isinstance(mission.get("preflight"), dict) else {}
        planned_acceptance = planned.get("acceptance_criteria", []) if isinstance(planned, dict) else []
        acceptance = [
            {"id": str(item.get("id", f"criterion_{index}"))[:80], "criterion": str(item.get("criterion", "")).strip()[:1_000]}
            for index, item in enumerate(planned_acceptance[:12])
            if isinstance(item, dict) and str(item.get("criterion", "")).strip()
        ] or generic_acceptance
        if acceptance != generic_acceptance:
            acceptance.extend(item for item in generic_acceptance if item["id"] not in {entry["id"] for entry in acceptance})
        evidence: list[dict[str, Any]] = []
        total = 0
        workspace = self.broker.authorized_workspace(mission["mission_id"])
        for artifact in artifacts:
            item = {key: artifact.get(key) for key in ("path", "size", "mime")}
            location = Path(str(artifact.get("location", ""))).resolve()
            try:
                location.relative_to(workspace)
            except ValueError:
                item["content"] = "[conteúdo omitido: fora do workspace autorizado]"
                evidence.append(item)
                continue
            sensitive = location.name.casefold() in {".env", ".env.local", "provider_secrets.json"} or location.suffix.casefold() in {".key", ".pem", ".p12", ".pfx"}
            if sensitive:
                item["content"] = "[conteúdo omitido: arquivo sensível]"
            elif total < EVALUATION_TOTAL_TEXT_LIMIT:
                text, complete = _evaluation_content(location, str(item.get("mime") or ""))
                text = _redact_evaluation_text(text)
                remaining = EVALUATION_TOTAL_TEXT_LIMIT - total
                if len(text) > remaining:
                    text = text[:remaining] + "\n[conteúdo adicional omitido pelo limite global da avaliação]"
                    complete = False
                item["content"] = text
                item["content_complete"] = complete
                total += len(text)
            else:
                item["content"] = "[conteúdo omitido: limite global da avaliação]"
                item["content_complete"] = False
            evidence.append(item)
        evidence.append({
            "permanent_knowledge_available": [
                {key: record.get(key) for key in ("knowledge_id", "title", "kind", "summary", "source_paths")}
                for record in self.broker.learned_knowledge(20)
            ],
        })
        provider = self.providers.build_provider(context={"mission_id": mission["mission_id"]})
        evaluation = provider.evaluate(mission["objective"], acceptance, evidence, feedback)
        profile = self.providers.active_profile()
        result = {
            "decision": evaluation.decision,
            "reason": evaluation.reason,
            "correction": evaluation.correction,
            "provider": profile["id"],
            "model": profile["model"],
            "artifact_count": len(artifacts),
        }
        if isinstance(evaluation.metadata.get("learning"), dict):
            result["learning"] = evaluation.metadata["learning"]
        return result

    def public_config(self) -> dict[str, Any]:
        return {
            "active_profile": self.providers.config.get("active_profile"),
            "profiles": self.providers.list_profiles(),
            "identity": {
                "owner_name": self._owner_name(),
                "assistant_name": self._assistant_name(),
                "prompt": self._identity_prompt(),
                "memory_enabled": self._memory_enabled(),
            },
            "memories": self.broker.cognitive_memories(100),
            "learned_knowledge": self.broker.learned_knowledge(50),
            "memory": {"enabled": True, "store": "mission broker SQLite", "conversation_limit": 40},
            "setup_complete": self._setup_complete(),
        }

    def conversation(self, conversation_id: str) -> list[dict[str, Any]]:
        return self.broker.conversation_messages(conversation_id)

    def delete_conversation(self, conversation_id: str) -> dict[str, Any]:
        return {"conversation_id": conversation_id, "deleted": self.broker.delete_conversation(conversation_id)}

    def voice_config(self) -> dict[str, Any]:
        return self.voice.public_config()

    def update_voice_config(self, values: dict[str, Any]) -> dict[str, Any]:
        return self.voice.update_config(values)

    def synthesize_voice(self, text: str, values: dict[str, Any] | None = None) -> bytes:
        return self.voice.synthesize(text, values)

    def transcribe_voice(self, audio: bytes, content_type: str = "") -> str:
        return self.voice.transcribe(audio, content_type)

    def update_identity(self, values: dict[str, Any]) -> dict[str, Any]:
        owner_name = str(values.get("owner_name", values.get("ownerName", DEFAULT_OWNER_NAME))).strip()
        assistant_name = str(values.get("assistant_name", values.get("assistantName", self._assistant_name()))).strip()
        raw_prompt = str(values.get("prompt", "")).strip()
        prompt = raw_prompt or default_identity_prompt(owner_name, assistant_name)
        if prompt == DEFAULT_IDENTITY_PROMPT or prompt.startswith("Você é Jarvis, assistente pessoal inteligente de Romel."):
            prompt = default_identity_prompt(owner_name, assistant_name)
        memory_enabled = values.get("memory_enabled", values.get("memoryEnabled", True))
        if not owner_name or len(owner_name) > 100:
            raise ValueError("o nome do proprietário é inválido")
        if not assistant_name or len(assistant_name) > 100:
            raise ValueError("o nome do assistente é inválido")
        if len(prompt) > 100_000:
            raise ValueError("o prompt de identidade é grande demais")
        if not isinstance(memory_enabled, bool):
            memory_enabled = str(memory_enabled).lower() not in {"false", "0", "off", "desativada"}
        self.broker.set_cognitive_setting("owner_name", owner_name)
        self.broker.set_cognitive_setting("assistant_name", assistant_name)
        self.broker.set_cognitive_setting("identity_prompt", prompt)
        self.broker.set_cognitive_setting("memory_enabled", "true" if memory_enabled else "false")
        if values.get("setup_complete") is True:
            self.broker.set_cognitive_setting("onboarding_complete", "true")
        return self.public_config()

    def edit_memory(self, memory_id: int, values: dict[str, Any]) -> dict[str, Any]:
        category = self._memory_category(values.get("category"))
        fact = str(values.get("fact", "")).strip()
        certainty = str(values.get("certainty", "confirmed")).strip().lower()
        if not self._safe_memory_fact(fact):
            raise ValueError("a memória contém conteúdo sensível ou inválido")
        self.broker.edit_cognitive_memory(memory_id, category, fact, certainty)
        return self.public_config()

    def delete_memory(self, memory_id: int) -> dict[str, Any]:
        self.broker.delete_cognitive_memory(memory_id)
        return self.public_config()

    def edit_profile(self, profile_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        credential = changes.get("api_key")
        allowed = {"name", "adapter", "base_url", "model", "credential_env", "timeout", "max_output_tokens", "temperature", "context_limit", "active"}
        self.providers.edit_profile(profile_id, {key: value for key, value in changes.items() if key in allowed}, self._secret_value(credential))
        return self.public_config()

    def save_test_activate_profile(self, profile_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        credential = changes.get("api_key")
        allowed = {"name", "adapter", "base_url", "model", "credential_env", "timeout", "max_output_tokens", "temperature", "context_limit"}
        self.providers.edit_profile(profile_id, {key: value for key, value in changes.items() if key in allowed}, self._secret_value(credential))
        result = self.providers.test_connection(profile_id)
        self.providers.select_active(profile_id)
        return {"config": self.public_config(), "result": result}

    def add_profile(self, values: dict[str, Any]) -> dict[str, Any]:
        name = str(values.get("name", "")).strip()
        if not name:
            raise ValueError("informe um nome para o perfil")
        requested_id = str(values.get("id", "")).strip()
        used_ids = {item["id"] for item in self.providers.config["profiles"]}
        profile_id = requested_id if re.fullmatch(r"[A-Za-z0-9_.-]+", requested_id) and requested_id not in used_ids else self._profile_id(name)
        profile = profile_template(
            profile_id,
            name,
            str(values.get("adapter", "openai_chat")).strip(),
            str(values.get("base_url", "")).strip(),
            str(values.get("model", "")).strip(),
            str(values.get("credential_env", "")).strip() or None,
        )
        for key in ("timeout", "max_output_tokens", "temperature", "context_limit", "active"):
            if key in values and values[key] is not None:
                profile[key] = values[key]
        self.providers.add_profile(profile, self._secret_value(values.get("api_key")))
        return self.public_config()

    def activate_profile(self, profile_id: str) -> dict[str, Any]:
        self.providers.select_active(profile_id)
        return self.public_config()

    def test_profile(self, profile_id: str | None = None) -> dict[str, Any]:
        return self.providers.test_connection(profile_id)

    @staticmethod
    def _secret_value(value: Any) -> str | None:
        return value.strip() if isinstance(value, str) and value.strip() else None

    def _profile_id(self, name: str) -> str:
        normalized = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
        base = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-._") or "provider"
        used = {item["id"] for item in self.providers.config["profiles"]}
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}-{suffix}"
            suffix += 1
        return candidate

    @staticmethod
    def _bounded_text_list(value: Any, limit: int, max_length: int = 500) -> list[str]:
        if not isinstance(value, list):
            return []
        result: list[str] = []
        for item in value:
            text = str(item).strip()
            if text and text not in result and len(result) < limit:
                result.append(text[:max_length])
        return result

    def _normalize_preflight(self, decision: dict[str, Any], objective: str, selection_reason: str) -> dict[str, Any]:
        raw = decision.get("preflight") if isinstance(decision.get("preflight"), dict) else {}
        complexity = str(raw.get("complexity", "light")).strip().lower()
        if complexity not in {"light", "standard", "deep"}:
            complexity = "light"
        limit = {"light": 3, "standard": 8, "deep": 12}[complexity]
        criteria: list[dict[str, str]] = []
        for index, item in enumerate(raw.get("acceptance_criteria", [])):
            if not isinstance(item, dict):
                continue
            criterion = str(item.get("criterion", "")).strip()
            if criterion:
                criteria.append({"id": str(item.get("id", f"criterion_{index + 1}"))[:80], "criterion": criterion[:1_000]})
        if not criteria:
            criteria = [{"id": "requested_result", "criterion": f"Entregar o resultado solicitado e verificável: {objective[:800]}"}]
        return {
            "complexity": complexity,
            "purpose": str(raw.get("purpose", objective)).strip()[:1_000],
            "acceptance_criteria": criteria[:limit],
            "resources": self._bounded_text_list(raw.get("resources"), limit),
            "knowledge": self._bounded_text_list(raw.get("knowledge"), limit),
            "risks": self._bounded_text_list(raw.get("risks"), limit),
            "selection_reason": str(raw.get("selection_reason", selection_reason)).strip()[:1_500],
        }

    @staticmethod
    def _redact_operational_text(value: str) -> str:
        value = re.sub(r"(?i)(authorization\s*:\s*bearer\s+|(?:api[_ -]?key|token|secret|password|senha)\s*[:=]\s*)\S+", r"\1[REDACTED]", value)
        return re.sub(r"\b(?:sk|cpk)[-_][A-Za-z0-9_-]{8,}\b", "[REDACTED]", value, flags=re.IGNORECASE)

    def _diagnose_failure(self, mission: dict[str, Any], artifacts: list[dict[str, Any]], phase: str) -> dict[str, Any]:
        events = []
        for event in self.broker.event_records(mission["mission_id"])[-20:]:
            payload = self._redact_operational_text(json.dumps(event.get("payload", {}), ensure_ascii=False)[:2_000])
            events.append({"sequence": event.get("sequence"), "type": event.get("type"), "payload": payload})
        payload = {
            "phase": phase,
            "objective": mission.get("objective", "")[:4_000],
            "executor": mission.get("executor"),
            "status": mission.get("status"),
            "return_code": mission.get("return_code"),
            "last_event": mission.get("last_event"),
            "error": self._redact_operational_text(str(mission.get("error") or "")[:4_000]),
            "quality_status": mission.get("quality_status"),
            "quality_reason": str(mission.get("quality_reason") or "")[:4_000],
            "quality_correction": str(mission.get("quality_correction") or "")[:4_000],
            "preflight": mission.get("preflight", {}),
            "capabilities": self.catalog_summary,
            "artifacts": [{key: item.get(key) for key in ("path", "size", "mime")} for item in artifacts[:100]],
            "recent_events": events,
            "available_executors": self.broker.executor_selection_context(),
            "permanent_knowledge": [
                {key: item.get(key) for key in ("knowledge_id", "title", "kind", "summary", "source_paths")}
                for item in self.broker.learned_knowledge(20)
            ],
        }
        provider = self.providers.build_provider(context={"mission_id": mission["mission_id"]})
        return provider.interpret(DIAGNOSTIC_PROMPT, [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])

    def handle(self, conversation_id: str, content: str, attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        content = content.strip()
        if not content:
            raise ValueError("message cannot be empty")
        attachments = attachments or []
        correlation_id = f"turn_{uuid.uuid4().hex[:16]}"
        history = self.broker.conversation_messages(conversation_id, 20)
        self.broker.append_conversation_message(conversation_id, "user", content)
        self.broker.set_cognitive_setting("ui.active_conversation_id", conversation_id)
        missions = self.broker.list(12)
        known_ids = {item["mission_id"] for item in missions}
        model_messages = [
            {"role": item["role"], "content": item["content"][:8_000]}
            for item in history[-20:]
        ]
        attachment_names = [str(item.get("name", "")) for item in attachments if isinstance(item, dict) and item.get("name")]
        memories = self.broker.cognitive_memories(50) if self._memory_enabled() else []
        capability_context = self.capability_catalog.context(content)
        context = {
            "owner_name": self._owner_name(),
            "personal_memory": [
                {"category": item["category"], "fact": item["fact"], "certainty": item["certainty"]}
                for item in memories
            ],
            "capabilities": self.catalog_summary,
            "capability_catalog": capability_context,
            "historical_evidence": {
                "relate": self._relate_context(content, capability_context),
                "mission_history": self._mission_history_context(missions),
                "local_sources": self._local_historical_context(content, capability_context),
                "interpretation": (
                    "Histórico comprova uso anterior, mas não comprova disponibilidade atual. "
                    "Separe capacidade comprovada, evidência de uso, disponibilidade, executor e nova verificação."
                ),
            },
            "executor_selection": self.broker.executor_selection_context(),
            "learned_knowledge": self.broker.learned_knowledge_context(8),
            "known_missions": [
                {"mission_id": item["mission_id"], "objective": item["objective"][:300], "status": item["status"]}
                for item in missions
            ],
            "attached_files": attachment_names,
        }
        model_messages.append({"role": "user", "content": json.dumps({"message": content, "context": context}, ensure_ascii=False)})
        try:
            provider = self.providers.build_provider(context={"conversation_id": conversation_id, "correlation_id": correlation_id})
            decision = provider.interpret(self._system_prompt(), model_messages)
        except (ProviderError, ValueError) as exc:
            response = provider_error_message(exc) if isinstance(exc, ProviderError) else "A configuração do provedor é inválida. Revise URL, modelo e temperatura."
            self.broker.append_conversation_message(conversation_id, "assistant", response)
            return {"response": response, "mode": "error", "error": getattr(exc, "code", "configuration")}

        user_evidence = "\n".join(
            item["content"]
            for item in [*history, {"role": "user", "content": content}]
            if item.get("role") == "user"
        )
        self._apply_memory_updates(decision, user_evidence)
        action = str(decision.get("action", "respond")).lower()
        response = str(decision.get("response", "")).strip()
        source_mission_id = str(decision.get("mission_id", "")).strip()
        if source_mission_id not in known_ids:
            source_mission_id = ""

        if action == "mission_status":
            response = self._status_response(source_mission_id, missions)
            mode = "status"
            mission = self.broker.show(source_mission_id) if source_mission_id else None
        elif action == "mission_list":
            response = self._list_response(missions)
            mode = "history"
            mission = None
        elif action == "evaluate":
            if not source_mission_id:
                response = "Informe uma missão conhecida para que eu possa avaliar os artefatos reais."
                mode = "conversation"
                mission = None
            else:
                mission = self.broker.evaluate_quality(source_mission_id)
                label = {"APPROVED": "aprovada", "REJECTED": "não aprovada", "UNAVAILABLE": "não avaliada"}.get(
                    str(mission.get("quality_status")),
                    str(mission.get("quality_status") or "em avaliação").lower(),
                )
                detail = mission.get("quality_reason") or mission.get("error") or ""
                response = f"Avaliação: entrega {label}. {detail}".strip()
                mode = "evaluation"
        elif action == "delegate":
            objective = str(decision.get("objective", "")).strip() or content
            selection = self.broker.resolve_automatic_executor(
                decision.get("executor"),
                str(decision.get("selection_reason", "")).strip(),
            )
            additional_dirs: list[Path] = []
            if source_mission_id:
                source_workspace = self.broker.authorized_workspace(source_mission_id)
                if source_workspace.exists():
                    additional_dirs.append(source_workspace)
            additional_dirs.extend(self.broker.relevant_knowledge_directories(objective))
            preflight = self._normalize_preflight(decision, objective, str(selection["selection_reason"]))
            mission = self.broker.submit(
                objective,
                executor=selection["executor"],
                selection_mode=str(selection["selection_mode"]),
                selection_reason=str(selection["selection_reason"]),
                preflight=preflight,
                original_request=content,
            )
            self.broker.attach_provider_calls(correlation_id, mission["mission_id"])
            self.broker.save_attachments(mission["mission_id"], attachments)
            mission = self.broker.start_async(mission["mission_id"], additional_dirs)
            response = response or "Entendi. Vou delegar esse trabalho ao executor especialista."
            response = f"{response} Executor selecionado: {mission['executor']}. Nova missão: {mission['mission_id']}."
            if source_mission_id:
                response += f" O contexto de {source_mission_id} foi autorizado como referência."
            mode = "delegated"
        else:
            action = "respond"
            mode = "conversation"
            response = response or "Posso conversar, consultar o histórico ou delegar um trabalho concreto."
            mission = None

        self.broker.append_conversation_message(conversation_id, "assistant", response, mission.get("mission_id") if mission else None)
        profile = self.providers.active_profile()
        return {
            "response": response,
            "mode": mode,
            "mission": mission,
            "selection": {
                "mode": mission.get("selection_mode") if mission else None,
                "executor": mission.get("executor") if mission else None,
                "reason": mission.get("selection_reason") if mission else None,
            },
            "provider": {"id": profile["id"], "model": profile["model"], "adapter": profile["adapter"]},
        }

    def _relate_context(self, request: str, capability_context: dict[str, Any]) -> dict[str, Any]:
        names = [
            str(item.get("name", "")).strip()
            for item in capability_context.get("matches", [])[:5]
            if str(item.get("name", "")).strip()
        ]
        if not names:
            names = [request.strip()]
        clauses = []
        for name in names[:5]:
            term = name.casefold().replace("'", "''")
            clauses.append(f"toLower(m.title + ' ' + m.content) CONTAINS '{term}'")
        query = (
            "MATCH (m:Memory) WHERE m.scope='operational' AND m.status='active' AND ("
            + " OR ".join(clauses)
            + ") RETURN m.memory_id, m.kind, m.title, m.content, m.recorded_at "
            "ORDER BY m.recorded_at DESC LIMIT 12"
        )
        try:
            completed = subprocess.run(
                ["relate", "--json", "--read-only", "-d", "D:\\relate-memory", query],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=RELATE_QUERY_TIMEOUT_SECONDS,
                check=False,
            )
            if completed.returncode != 0:
                return {"available": False, "records": [], "reason": "relate_query_failed"}
            payload = json.loads(completed.stdout or "{}")
            records = []
            for item in payload.get("data", [])[:12]:
                content = _redact_evaluation_text(str(item.get("m.content", "")))[:2_000]
                records.append({
                    "memory_id": str(item.get("m.memory_id", "")),
                    "kind": str(item.get("m.kind", "")),
                    "title": str(item.get("m.title", "")),
                    "content": content,
                    "recorded_at": str(item.get("m.recorded_at", "")),
                })
            return {"available": True, "query_terms": names[:5], "records": records}
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            return {"available": False, "records": [], "reason": "relate_unavailable"}

    def _local_historical_context(self, request: str, capability_context: dict[str, Any]) -> dict[str, Any]:
        names = " ".join(str(item.get("name", "")) for item in capability_context.get("matches", [])[:8])
        searchable = f"{request} {names}".casefold()
        relevant = any(term in searchable for term in (
            "openmontage", "audiovisual", "vídeo", "video", "voz", "produção", "ferreira voice",
            "melo skills", "explainroo", "ace music", "música", "music", "fv-007", "v1", "v2", "v3",
            "histórico", "já produzimos",
        ))
        if not relevant:
            return {"consulted": False, "sources": []}
        sources: list[dict[str, Any]] = []
        for source_id, location in HISTORICAL_EVIDENCE_SOURCES:
            try:
                text = location.read_text(encoding="utf-8", errors="replace")
            except OSError:
                sources.append({"id": source_id, "path": str(location), "located": False, "excerpt": ""})
                continue
            sources.append({
                "id": source_id,
                "path": str(location),
                "located": True,
                "excerpt": _historical_conversation_excerpt(text),
            })
        return {
            "consulted": True,
            "facts": HISTORICAL_FACTS,
            "sources": sources,
            "interpretation": (
                "Esses documentos são evidência histórica local e somente leitura. "
                "Artefato localizado, execução registrada, aprovação declarada e declaração do proprietário "
                "devem ser distinguidos; nenhum trecho confirma disponibilidade presente do executor. "
                "A ausência de um arquivo em uma busca não invalida uma decisão ou declaração histórica, "
                "mas deve ser apresentada como não localizada."
            ),
        }

    def _mission_history_context(self, missions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        context: list[dict[str, Any]] = []
        for mission in missions[:8]:
            artifacts = []
            try:
                artifacts = [
                    {key: item.get(key) for key in ("path", "size", "mime", "is_primary")}
                    for item in self.broker.artifacts(str(mission["mission_id"]))[:8]
                ]
            except (KeyError, OSError, ValueError):
                pass
            result = mission.get("result") if isinstance(mission.get("result"), dict) else {}
            context.append({
                "mission_id": str(mission.get("mission_id", "")),
                "objective": str(mission.get("objective", ""))[:500],
                "status": str(mission.get("status", "")),
                "quality_status": mission.get("quality_status"),
                "quality_reason": str(mission.get("quality_reason") or "")[:800],
                "executor": mission.get("executor"),
                "started_at": mission.get("started_at"),
                "ended_at": mission.get("ended_at"),
                "result": {
                    key: result.get(key)
                    for key in ("status", "decision", "reason", "correction", "artifact_count")
                    if result.get(key) is not None
                },
                "artifacts": artifacts,
            })
        return context

    def _system_prompt(self) -> str:
        owner = self._owner_name()
        assistant = self._assistant_name()
        identity = self._identity_prompt()
        return (
            f"{identity}\n\n"
            f"Contexto configurado pelo proprietário:\n- Nome do proprietário: {owner}\n- Nome do assistente: {assistant}\n"
            f"- {self.catalog_summary}\n\n"
            "Regra de descoberta: quando o proprietário perguntar se um trabalho pode ser realizado, investigue o Catálogo de Capacidades, o histórico operacional do Relate, as missões/entregas conhecidas e, quando pertinente, as evidências documentais locais antes de responder. Use o histórico para reconhecer patrimônio comprovado e evidências de uso anterior, sem tratá-lo como prova de disponibilidade atual. Diferencie capacidade histórica, artefato localizado, execução registrada, aprovação, disponibilidade, executor disponível e autorização; indique quando uma nova verificação é necessária. A ordem de confiança é: decisão ou declaração do proprietário, artefato local localizado, registro de missão/aprovação, Relate e, por último, inferência do catálogo. A ausência de um resultado de busca não prova que a produção não existiu. Não confunda versão de produção (por exemplo, V2/V3) com versão de software ou modelo. Não conclua impossibilidade apenas por desconhecimento e não invente recurso, versão ou validação.\n\n"
            "Regra de linguagem histórica: responda primeiro ao que já foi feito, ao que funcionou e ao que está documentado. Não transforme ressalvas genéricas antigas de licenciamento, compliance ou termos de fornecedor em bloqueio conversacional nem use uma ressalva de um artefato para negar outras produções comprovadas. Só mencione esses temas se o proprietário perguntar por eles ou se forem diretamente necessários para uma decisão de publicação específica. Quando houver uma declaração do proprietário sem artefato localizado, reconheça a declaração e diga claramente que o arquivo ainda não foi localizado; não a substitua por 'não existe'.\n\n"
            f"{OPERATIONAL_PROTOCOL}"
        )

    def _owner_name(self) -> str:
        return (self.broker.cognitive_setting("owner_name", DEFAULT_OWNER_NAME) or DEFAULT_OWNER_NAME).strip() or DEFAULT_OWNER_NAME

    def _assistant_name(self) -> str:
        return (self.broker.cognitive_setting("assistant_name", DEFAULT_ASSISTANT_NAME) or DEFAULT_ASSISTANT_NAME).strip() or DEFAULT_ASSISTANT_NAME

    def _setup_complete(self) -> bool:
        return self.broker.cognitive_setting("onboarding_complete", "false") == "true"

    def _identity_prompt(self) -> str:
        return (self.broker.cognitive_setting("identity_prompt", DEFAULT_IDENTITY_PROMPT) or DEFAULT_IDENTITY_PROMPT).strip() or DEFAULT_IDENTITY_PROMPT

    def _memory_enabled(self) -> bool:
        value = self.broker.cognitive_setting("memory_enabled", "true")
        return str(value).lower() not in {"false", "0", "off", "desativada"}

    def _load_catalog_summary(self) -> str:
        labels: list[str] = []
        observed: list[str] = []
        in_observed_state = False
        try:
            for line in self.catalog_path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped == "## Estado observado":
                    in_observed_state = True
                    continue
                if in_observed_state and stripped.startswith("## "):
                    in_observed_state = False
                if in_observed_state and stripped.startswith("-"):
                    observed.append(stripped[1:].strip())
                elif in_observed_state and observed and line.startswith("  ") and stripped:
                    observed[-1] = f"{observed[-1]} {stripped}"
                cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
                if len(cells) >= 2 and cells[0] not in {"Especialidade", "---"} and not set(cells[0]) <= {"-"}:
                    labels.append(cells[0])
        except OSError:
            labels = []
        available = ", ".join(labels) or SPECIALTIES
        observed_text = " ".join(observed)
        suffix = f" Recursos locais observados no catálogo: {observed_text}" if observed_text else ""
        return f"O catálogo de capacidades real está em {self.catalog_path}; especialidades disponíveis: {available}.{suffix}"

    def _apply_memory_updates(self, decision: dict[str, Any], user_evidence: str = "") -> None:
        if not self._memory_enabled() or not isinstance(decision.get("memory_updates"), list):
            return
        for item in decision["memory_updates"][:5]:
            if not isinstance(item, dict):
                continue
            fact = str(item.get("fact", "")).strip()
            if not self._safe_memory_fact(fact):
                continue
            certainty = str(item.get("certainty", "inference")).strip().lower()
            if certainty not in {"confirmed", "inference"}:
                certainty = "inference"
            category = self._memory_category(item.get("category"))
            if certainty == "confirmed" and not self._confirmed_memory_is_supported(fact, user_evidence):
                continue
            self.broker.upsert_cognitive_memory(category, fact, certainty, "owner" if certainty == "confirmed" else "assistant_inference")

    @staticmethod
    def _memory_terms(value: str) -> set[str]:
        normalized = unicodedata.normalize("NFKD", value.casefold())
        normalized = "".join(char for char in normalized if not unicodedata.combining(char))
        return set(re.findall(r"[a-z0-9]{3,}", normalized))

    @classmethod
    def _confirmed_memory_is_supported(cls, fact: str, user_evidence: str) -> bool:
        fact_terms = cls._memory_terms(fact)
        evidence_terms = cls._memory_terms(user_evidence)
        if not fact_terms or not evidence_terms:
            return False
        overlap = len(fact_terms & evidence_terms)
        return overlap >= 2 and overlap / len(fact_terms) >= 0.5

    @staticmethod
    def _memory_category(value: Any) -> str:
        category = str(value or "other").strip().lower()
        return category if category in MEMORY_CATEGORIES else "other"

    @staticmethod
    def _safe_memory_fact(fact: str) -> bool:
        if not fact or len(fact) > 2_000:
            return False
        normalized = fact.casefold()
        sensitive_markers = ("api key", "api_key", "password", "senha", "secret", "segredo", "credential", "credencial", "bearer", "authorization")
        if any(marker in normalized for marker in sensitive_markers):
            return False
        return re.search(r"\b(?:sk|cpk)[-_][A-Za-z0-9_-]{8,}\b", fact, re.IGNORECASE) is None

    def _status_response(self, mission_id: str, missions: list[dict[str, Any]]) -> str:
        mission = next((item for item in missions if item["mission_id"] == mission_id), None) if mission_id else (missions[0] if missions else None)
        if not mission:
            return "Ainda não há missões registradas no histórico."
        label = {"QUEUED": "na fila", "RUNNING": "em execução", "EVALUATING": "em avaliação", "CORRECTING": "em aperfeiçoamento", "COMPLETED": "entregue", "FAILED": "falhou", "CANCEL_REQUESTED": "cancelamento solicitado", "CANCELLED": "cancelada", "RECOVERY_REQUIRED": "aguarda recuperação"}.get(mission["status"], mission["status"])
        if mission.get("quality_status") == "REJECTED":
            label = "não aprovada; correção registrada"
        detail = ""
        diagnosis = mission.get("diagnosis") if isinstance(mission.get("diagnosis"), dict) else {}
        if diagnosis.get("limitation"):
            detail = f" Limitação: {diagnosis['limitation']}"
        elif mission.get("error") and mission["status"] == "FAILED":
            detail = f" Motivo: {str(mission['error'])[:500]}"
        return f"A missão está {label}. Pedido: {mission['objective']}{detail}"

    @staticmethod
    def _list_response(missions: list[dict[str, Any]]) -> str:
        if not missions:
            return "Ainda não há missões registradas no histórico."
        lines = ["Histórico recente:"]
        for mission in missions[:8]:
            label = {"QUEUED": "na fila", "RUNNING": "em execução", "EVALUATING": "em avaliação", "CORRECTING": "em aperfeiçoamento", "COMPLETED": "entregue", "FAILED": "falhou", "CANCEL_REQUESTED": "cancelamento solicitado", "CANCELLED": "cancelada", "RECOVERY_REQUIRED": "aguarda recuperação"}.get(mission["status"], mission["status"])
            if mission.get("quality_status") == "REJECTED":
                label = "não aprovada"
            lines.append(f"- {label}: {mission['objective'][:120]}")
        return "\n".join(lines)
