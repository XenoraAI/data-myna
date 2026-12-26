"""LLM enrichment of a drafted semantic layer."""
import json

from common.logger import get_logger
from domain.models import SemanticContext, Table
from llm.client import LlmClient
from llm.prompts import ENRICH, TERM_MONGO, TERM_SQL, TERMS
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

    def suggest_terms(self, tenant_id: str, ctx: SemanticContext, dialect: str, n: int, llm_config_id: str | None = None) -> list[dict]:
        """Business terms as the AI proposes them, not checked yet. It gets names, types, descriptions and the values that
        "Describe with AI" gets too, and the terms and rules that are there."""
        live = {semantic.table_key(t, ctx.default_schema): {c.name: c.nativeType for c in t.columns} for t in ctx.live}
        brief = {k: {"description": (s or {}).get("description") or "", "synonyms": (s or {}).get("synonyms") or [],
                     "columns": {c: {"type": live.get(k, {}).get(c, ""), "description": cs.get("description") or "", "joins": cs.get("joins") or "",
                                     "values": {} if level(cs) else dict(list((cs.get("values") or {}).items())[:8])}
                                 for c, cs in semantic.visible_columns(s or {}).items()}}
                 for k, s in list(ctx.catalog["tables"].items())[:40]}  # ponytail: one request, as many tables as one for descriptions
        raw = self.llm.complete(tenant_id, [{"role": "user", "content": TERMS.format(
            dialect=dialect, n=n, how=TERM_SQL if dialect != "MongoDB" else TERM_MONGO, glossary=ctx.glossary_text or "(none)",
            tables=json.dumps(brief, default=str))}], max_tokens=4000, llm_config_id=llm_config_id)
        found = self.llm.parse_json(raw, ("terms",))["terms"]
        return [t for t in found if isinstance(t, dict)] if isinstance(found, list) else []
