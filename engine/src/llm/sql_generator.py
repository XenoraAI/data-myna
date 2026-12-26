"""LLM side of NL-to-SQL: builds the conversation from the semantic context, asks for SQL,
feeds errors back for a fix, and summarises the rows. Knows nothing about databases."""
import datetime
import hashlib
import json
from collections import OrderedDict

from domain.models import DEFAULT_CURRENCY, SemanticContext
from llm.client import LlmClient, LLMOutputError
from llm.prompts import CUT, MONGO_SYSTEM, SEEN, SQL_SYSTEM, SUGGEST, SUMMARY, TERMS_USED, TOP_N, date_ranges
from semantic import catalog

SUMMARY_ROWS = 50  # what the AI sees of a result when it writes the answer


_CACHE_MAX = 500


class SqlGenerator:
    def __init__(self, llm: LlmClient):
        self.llm = llm
        # Replies that worked, by question and everything the model saw, so a repeated question runs the same SQL.
        # ponytail: per process and lost on restart; move to Redis if the service runs more than one replica.
        self._replies: OrderedDict[str, tuple[str, dict]] = OrderedDict()

    @staticmethod
    def cache_key(tenant_id: str, ds_id: str, messages: list[dict], llm_config_id: str | None = None) -> str:
        """The start messages carry today's date, so relative dates ("last month") re-resolve each day.
        The LLM is part of the key: switching a source's model must not replay the old model's SQL."""
        digest = hashlib.sha256(json.dumps([messages, llm_config_id], sort_keys=True).encode()).hexdigest()
        return f"{tenant_id}:{ds_id}:{digest}"

    def cached(self, key: str) -> tuple[str, dict] | None:
        hit = self._replies.get(key)
        if hit:
            self._replies.move_to_end(key)
        return hit

    def remember(self, key: str, raw: str, out: dict) -> None:
        self._replies[key] = (raw, out)
        self._replies.move_to_end(key)
        while len(self._replies) > _CACHE_MAX:
            self._replies.popitem(last=False)

    def forget(self, tenant_id: str, ds_id: str) -> None:
        """Drop a source's replies: someone disliked an answer, so ask the model again."""
        for k in list(self._replies):
            if k.startswith(f"{tenant_id}:{ds_id}:"):
                self._replies.pop(k, None)

    def start(self, ctx: SemanticContext, dialect: str, instructions: str, question: str, history: list[dict]) -> list[dict]:
        """System prompt + verified examples + earlier turns + the question."""
        system = MONGO_SYSTEM if dialect == "MongoDB" else SQL_SYSTEM
        messages = [{"role": "system", "content": system.format(
            dialect=dialect, top_n=TOP_N.get(dialect, "LIMIT"), today=datetime.date.today().isoformat(), periods=date_ranges(datetime.date.today()),
            instructions=instructions or "(none)",
            glossary=ctx.glossary_text + (TERMS_USED if ctx.catalog.get("metrics") else ""), schema=ctx.schema_text)}]
        for v in catalog.relevant_verified(ctx.catalog, question):
            messages += [{"role": "user", "content": v["question"]},
                         {"role": "assistant", "content": json.dumps({"sql": v["sql"], "explanation": "", "assumptions": []})}]
        for t in history[-6:]:
            reply = {"sql": t["sql"]} if t.get("sql") else {"clarification": t.get("clarification") or "n/a"}
            messages += [{"role": "user", "content": t.get("question", "")},
                         {"role": "assistant", "content": json.dumps(reply)}]
        messages.append({"role": "user", "content": question})
        return messages

    def ask(self, tenant_id: str, messages: list[dict], llm_config_id: str | None = None) -> tuple[str, dict]:
        """(raw reply, parsed JSON with sql or clarification). Raises LLMOutputError on a malformed reply."""
        raw = self.llm.complete(tenant_id, messages, llm_config_id=llm_config_id)
        try:
            return raw, self.llm.parse_json(raw, ("sql", "clarification"))
        except LLMOutputError as e:
            e.raw = raw  # the retry shows the model its own bad reply
            raise

    @staticmethod
    def feed_back(messages: list[dict], raw: str, error: str) -> None:
        messages += [{"role": "assistant", "content": raw or "(no reply)"},
                     {"role": "user", "content": f"That failed with: {error}\nFix it and reply with the JSON object only."}]

    def summarize(self, tenant_id: str, question: str, result: dict,
                  llm_config_id: str | None = None, currency: str = DEFAULT_CURRENCY) -> tuple[str, list[str]]:
        """Short answer from the rows, plus the follow-up questions from its "Next:" line."""
        return split_follow_ups(self._summary(tenant_id, question, result, llm_config_id, currency))

    def suggest(self, tenant_id: str, ctx: SemanticContext, dialect: str,
                llm_config_id: str | None = None) -> list[dict]:
        """Starter questions grouped by topic, from the semantic layer."""
        text = self.llm.complete(tenant_id, [{"role": "user", "content": SUGGEST.format(
            dialect=dialect, glossary=ctx.glossary_text or "(none)", schema=ctx.schema_text)}], max_tokens=800, llm_config_id=llm_config_id)
        topics = self.llm.parse_json(text, ("topics",))["topics"]
        return [{"name": str(t["name"])[:40], "questions": [str(q)[:160] for q in t.get("questions", [])][:3]}
                for t in topics if isinstance(t, dict) and t.get("name") and t.get("questions")][:4]

    def _summary(self, tenant_id: str, question: str, result: dict, llm_config_id: str | None = None,
                 currency: str = DEFAULT_CURRENCY) -> str:
        n = result["rowCount"]
        limits = CUT.format(n=n) if result["truncated"] else SEEN.format(seen=SUMMARY_ROWS, n=n) if n > SUMMARY_ROWS else ""
        return self.llm.complete(tenant_id, [{"role": "user", "content": SUMMARY.format(
            currency=currency, question=question, sql=result["sql"], columns=result["columns"],
            rows=json.dumps(result["rows"][:SUMMARY_ROWS], default=str), limits=limits and f"\n{limits}")}],
            max_tokens=1200, llm_config_id=llm_config_id).strip()



def split_follow_ups(answer: str) -> tuple[str, list[str]]:
    """Strip the "Next: a | b | c" line SUMMARY asks for; return (answer, follow-up questions)."""
    keep, ups = [], []
    for line in answer.splitlines():
        if line.strip().lower().startswith("next:"):
            ups = [q.strip(" -") for q in line.split(":", 1)[1].split("|") if q.strip(" -")][:3]
        else:
            keep.append(line)
    return "\n".join(keep).strip(), ups


__all__ = ["SqlGenerator", "LLMOutputError", "split_follow_ups"]
