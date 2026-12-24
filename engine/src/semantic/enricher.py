"""LLM enrichment of a drafted semantic layer."""
import json

from common.logger import get_logger
from domain.models import Table
from llm.client import LlmClient
from llm.prompts import ENRICH
from security.personal import level
from semantic import catalog as semantic

logger = get_logger(__name__)

class SemanticEnricher:
    """Fills empty descriptions and synonyms with the LLM. Never overwrites text a person wrote."""

    def __init__(self, llm: LlmClient):
        self.llm = llm

    def enrich(self, tenant_id: str, cat: dict, live: list[Table], default_schema: str, dialect: str,
               llm_config_id: str | None = None) -> dict:
        by_key = {semantic.table_key(t, default_schema): t for t in live}
        keys = list(cat["tables"])[:40]  # ponytail: one call; batch if people select more
        brief = {}
        for k in keys:
            t, spec = by_key.get(k), cat["tables"][k] or {}
            brief[k] = {"comment": spec.get("description", ""),
                        "columns": {c: {"type": next((x.nativeType for x in (t.columns if t else []) if x.name == c), ""),
                                        "values": [] if level(cs) else list(cs.get("values") or {})[:8]}
                                    for c, cs in semantic.visible_columns(spec).items()}}
        raw = self.llm.complete(tenant_id, [{"role": "user", "content": ENRICH.format(
            dialect=dialect, tables=json.dumps(brief, default=str))}], max_tokens=8000,
            llm_config_id=llm_config_id)
        out = self.llm.parse_json(raw, ("tables",))
        for k, gen in (out.get("tables") or {}).items():
            spec = cat["tables"].get(k)
            if not spec or not isinstance(gen, dict):
                continue
            if not str(spec.get("description") or "").strip() and gen.get("description"):
                spec["description"] = str(gen["description"]).strip()
            if not spec.get("synonyms") and isinstance(gen.get("synonyms"), list):
                spec["synonyms"] = [str(s) for s in gen["synonyms"]][:10]
            for c, text in (gen.get("columns") or {}).items():
                cs = (spec.get("columns") or {}).get(c)
                if cs is not None and not str(cs.get("description") or "").strip() and text:
                    cs["description"] = str(text).strip()
        return cat
