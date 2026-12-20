from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any


PROJECT_STATES = {"Ativo", "Em avaliação", "Em desenvolvimento", "Referência", "Indisponível"}
CATEGORIES = {
    "audiovisual",
    "audio",
    "engineering_development",
    "digital_experiences",
    "documents_automation",
    "research_intelligence",
}
CAPABILITY_STATES = {
    "operacional_no_contrato", "integrada", "baseline_aprovado", "validado_com_limitacoes", "documentada",
    "rotas_documentadas", "candidata_com_evidencia", "biblioteca_de_padrao", "fonte_canonica", "nao_confirmada",
    "validada_com_servico_inativo", "documentada_com_modelos_presentes", "modelo_principal_documentado",
    "disponivel_como_skill", "pdf_homologado", "distribuicao_local_homologada", "nao_localizada",
    "bloqueada_por_auditoria", "operacional_segundo_relate", "consulta_read_only_confirmada",
}
EXECUTOR_STATES = {
    "presente_no_codigo", "usa_mission_broker", "configurado_pelo_proprietario", "adaptador_existente", "nao_e_executor",
    "nao_verificado_nesta_sessao", "selecao_por_rota", "nao_reexecutado", "nao_confirmado", "nao_e_runtime", "indisponivel",
    "indisponivel_nesta_verificacao", "cli_disponivel", "disponivel_pelo_tunel_oficial", "controlado_por_autorizacao",
    "disponivel_pelo_conector_oficial",
}


def _terms(value: str) -> set[str]:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return set(re.findall(r"[a-z0-9]{3,}", normalized))


class CapabilityCatalog:
    """Read-only index over the owner-approved capability manifest."""

    def __init__(self, manifest_path: Path):
        self.manifest_path = Path(manifest_path).resolve()
        self._manifest = self._load()

    @classmethod
    def default(cls) -> "CapabilityCatalog":
        return cls(Path(__file__).resolve().parent.parent / "data" / "capabilities_manifest.json")

    def _load(self) -> dict[str, Any]:
        payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != "1.0":
            raise ValueError("unsupported capability manifest schema")
        entries = payload.get("capabilities")
        if not isinstance(entries, list) or not entries:
            raise ValueError("capability manifest must contain capabilities")
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("capability manifest entries must be objects")
            for field in ("capability_id", "name", "category", "description", "project_state", "capability_state", "executor_state"):
                if not isinstance(entry.get(field), str) or not entry[field].strip():
                    raise ValueError(f"capability manifest field is required: {field}")
            capability_id = entry["capability_id"]
            if capability_id in seen:
                raise ValueError(f"duplicate capability_id: {capability_id}")
            seen.add(capability_id)
            if entry["category"] not in CATEGORIES:
                raise ValueError(f"unsupported capability category: {entry['category']}")
            if entry["project_state"] not in PROJECT_STATES:
                raise ValueError(f"unsupported project state: {entry['project_state']}")
            if entry["capability_state"] not in CAPABILITY_STATES:
                raise ValueError(f"unsupported capability state: {entry['capability_state']}")
            if entry["executor_state"] not in EXECUTOR_STATES:
                raise ValueError(f"unsupported executor state: {entry['executor_state']}")
            if not isinstance(entry.get("directory"), (str, type(None))):
                raise ValueError(f"invalid directory for capability: {capability_id}")
            for field in ("examples", "instructions", "dependencies", "requirements", "entrypoints", "formats_supported", "validation", "permissions", "limitations", "related_capabilities", "docs"):
                if not isinstance(entry.get(field, []), list) or not all(isinstance(item, str) for item in entry.get(field, [])):
                    raise ValueError(f"capability field must be a string list: {capability_id}.{field}")
        return payload

    @property
    def manifest_sha256(self) -> str:
        return hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()

    @property
    def entries_count(self) -> int:
        return len(self._manifest["capabilities"])

    def _discovery(self, entry: dict[str, Any]) -> dict[str, Any]:
        directory = entry.get("directory")
        directory_exists = bool(directory and Path(directory).is_dir())
        docs = entry.get("docs", [])
        docs_present = [doc for doc in docs if Path(doc).is_file()]
        return {
            "directory_exists": directory_exists,
            "docs_present": docs_present,
            "docs_missing": [doc for doc in docs if doc not in docs_present],
            "checked_read_only": True,
        }

    def _copy_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        result = dict(entry)
        result["discovery"] = self._discovery(entry)
        return result

    def list(self, query: str = "", category: str = "", state: str = "") -> list[dict[str, Any]]:
        query_terms = _terms(query)
        result: list[tuple[int, dict[str, Any]]] = []
        for entry in self._manifest["capabilities"]:
            if category and entry["category"] != category:
                continue
            if state and entry["project_state"] != state:
                continue
            searchable = " ".join(
                [entry["name"], entry["description"], entry["purpose"], entry["category"], *entry.get("examples", []), *entry.get("limitations", [])]
            )
            entry_terms = _terms(searchable)
            if query_terms and not query_terms.intersection(entry_terms):
                continue
            score = len(query_terms.intersection(entry_terms)) if query_terms else 0
            result.append((score, self._copy_entry(entry)))
        result.sort(key=lambda item: (-item[0], item[1]["name"].casefold()))
        return [entry for _, entry in result]

    def context(self, request: str, limit: int = 8) -> dict[str, Any]:
        matches = self.list(request)
        if not matches:
            matches = self.list()
        compact = []
        for entry in matches[:limit]:
            compact.append({
                key: entry.get(key)
                for key in ("capability_id", "name", "category", "description", "project_state", "capability_state", "executor_state", "directory", "examples", "requirements", "limitations", "related_capabilities")
            })
        return {"request": request, "matches": compact, "manifest_sha256": self.manifest_sha256}

    def system_summary(self) -> str:
        active = [entry for entry in self._manifest["capabilities"] if entry["project_state"] in {"Ativo", "Em avaliação", "Em desenvolvimento"}]
        names = ", ".join(entry["name"] for entry in active)
        return (
            f"Catálogo local de capacidades em {self.manifest_path}; {self.entries_count} registros aprovados, "
            f"índice somente leitura. Recursos ativos, em avaliação ou desenvolvimento: {names}. "
            "Antes de concluir que um trabalho não é possível, consulte o catálogo e diferencie capacidade, executor e autorização."
        )
