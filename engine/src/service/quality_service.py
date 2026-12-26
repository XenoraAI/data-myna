"""The Quality page: answers that need a look, and testing verified questions.

A test asks the AI the question again, without showing it the saved query, runs both queries read-only and compares the
rows. It runs only when the person starts it: each one is a request to their AI provider."""
import re
from collections import Counter
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

from adapters.mongo import guard as mongo_guard
from domain.errors import ConnectionFailed, NotFound
from llm import consent
from repository import db, quality_repo
from security import sql_guard
from semantic import catalog
from service.agent_service import needs_forecast
from service.sql_query_service import EVERY, SqlQueryService, checked, fits, limits, run_capped, schemas_read, verified_of

SHOWN = 100  # rows of each result that are kept to look at


# ── comparing two results ─────────────────────────────────────────────────


def _cell(v) -> str | None:
    """One value as text, so 40, 40.0 and 39.99999999999999 are equal, and so are a date and its midnight."""
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else f"{v:.12g}"
    if v is None or isinstance(v, bool):
        return None if v is None else str(int(v))
    return re.sub(r"^(\d{4}-\d\d-\d\d)[ T]00:00:00(\+00:00)?$", r"\1", str(v))


def _decimals(column) -> int:
    return max((-Decimal(f"{v:.12g}").as_tuple().exponent for v in column if isinstance(v, float)), default=0)


def _rounded(column, places: int) -> list | None:
    """None when that would change a value by more than 1 %."""
    out = []
    for v in column:
        if isinstance(v, float):
            exact = Decimal(f"{v:.12g}")
            v = exact.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
            if abs(v - exact) > abs(exact) / 100:
                return None
            v = float(v)
        out.append(_cell(v))
    return out


def _alike(a, b) -> tuple[list, list]:
    """Two columns as text. When one has been rounded, to two places or more, the other is rounded the same way."""
    da, db_ = _decimals(a), _decimals(b)
    if da != db_ and max(da, db_) > 2:
        places = max(2, min(da, db_))
        x, y = _rounded(a, places), _rounded(b, places)
        if x is not None and y is not None:
            return x, y
    return [_cell(v) for v in a], [_cell(v) for v in b]


def matching_columns(saved: list[list], got: list[list]) -> list[int] | None:
    """For each saved column, its position in `got`, when `got` has the same rows. Row order, column order and
    extra columns do not matter: the AI often adds a count or a name. None when a value is missing or different."""
    if len(saved) != len(got):
        return None
    want, have = list(zip(*saved)), list(zip(*got))

    def pick(chosen: list[int], left: list, right: list) -> list[int] | None:
        if Counter(zip(*left)) != Counter(zip(*right)):
            return None  # values paired up differently
        if len(chosen) == len(want):
            return chosen
        tried = []
        for i, col in enumerate(have):
            if i not in chosen and col not in tried:
                tried.append(col)
                a, b = _alike(want[len(chosen)], col)
                if (found := pick([*chosen, i], [*left, a], [*right, b])) is not None:
                    return found
        return None

    return pick([], [], [])


_ORDER = re.compile(r"\b(top|bottom|first|last|highest|lowest|largest|smallest|biggest|best|worst|most|least|newest|oldest|latest|earliest|rank(ed|ing)?|sort(ed)?|order(ed)? by|ascending|descending)\b", re.I)


def wants_order(question: str) -> bool:
    return bool(_ORDER.search(question))


def same_order(saved: list[list], got: list[list]) -> bool:
    """got: the same rows, with the columns of `saved`. The column that the saved rows are sorted by must read the same,
    so rows that are equal in it may change places."""
    want, have = list(zip(*saved)), list(zip(*got))

    def is_sorted(col) -> bool:
        try:
            steps = [(a > b) - (a < b) for a, b in zip(col, col[1:])]
        except TypeError:  # an empty cell among them
            return False
        return any(steps) and not {1, -1} <= set(steps)

    by = [i for i, col in enumerate(want) if is_sorted(col)]
    equal = [a == b for a, b in (_alike(w, h) for w, h in zip(want, have))]
    return any(equal[i] for i in by) if by else all(equal)


# ── use cases ─────────────────────────────────────────────────────────────


def _sample(res: dict) -> dict:
    return {"sql": res["sql"], "columns": res["columns"], "rows": res["rows"][:SHOWN], "rowCount": res["rowCount"]}


def _without(rows: list[list], columns: list[str], masked: set[str]) -> list[list]:
    return [[v for v, c in zip(r, columns) if c not in masked] for r in rows]


class QualityService:
    def __init__(self, queries: SqlQueryService):
        self.queries = queries

    def page(self, tenant_id: str, source: str) -> dict:
        """What the page shows. Asks neither the AI nor a database."""
        verified = []
        for row in self.queries.repo.list_(tenant_id):
            text = row["semantic_yaml"] or ""
            if source not in ("", row["id"]) or "verified_queries" not in text:
                continue
            tests = quality_repo.tests(row["id"])
            questions = []
            for v in verified_of(catalog.parse(text)):
                test = tests.get(catalog.same(v["question"]))
                if test and test.pop("sql") != v["sql"]:
                    test = None  # it was about another query
                questions.append({"question": v["question"], "sql": v["sql"], "test": test})
            if questions:
                verified.append({"source": row["id"], "questions": questions})
        return {**quality_repo.answers(source), "verified": verified}

    @staticmethod
    def resolve(chat: str, answer: str, done: bool) -> None:
        if not quality_repo.resolve(chat, answer, done):
            raise NotFound("Answer")

    def test(self, tenant_id: str, ds_id: str, question: str) -> dict:
        """status: passed, different, failed (no answer), or skipped (it says nothing, and the AI was not asked)."""
        q = self.queries
        ds, adapter = q.ready(tenant_id, ds_id)
        saved = next((v for v in verified_of(catalog.parse(ds.semantic_yaml)) if catalog.same_question(v["question"], question)), None)
        if not saved:
            raise NotFound("Verified question")
        model = consent.own_model(ds.name, ds.settings)  # never another provider than the source's own
        ds.settings = {**ds.settings, "answers": {**(ds.settings.get("answers") or {}), "llmConfigId": model}}
        with q.watch(ds):
            # The saved query says which schemas the question is about. One that can't be read fails before the AI is asked.
            try:
                about = schemas_read(adapter, [saved["sql"]])
                ctx = q.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds_id}", about)
            except ConnectionFailed:
                raise
            except Exception:
                ctx = q.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds_id}", EVERY)
            result = self._compare(tenant_id, ds, adapter, ctx, saved)
        result = {**result, "model": model, "at": db.now()}
        quality_repo.keep_test(ds_id, catalog.same(saved["question"]), saved["sql"], result)
        return result

    def _compare(self, tenant_id: str, ds, adapter, ctx, saved: dict) -> dict:
        def said(status: str, message: str = "", expected=None, actual=None) -> dict:
            return {"status": status, "message": message, "expected": expected, "actual": actual}

        if needs_forecast(saved["question"]):  # the saved query holds only the past months
            return said("skipped", "This asks for a prediction, and a prediction changes with every month, so there is nothing to compare.")
        shown = verified_of(ctx.catalog)
        max_rows, timeout_ms = limits(ds)
        try:
            safe = (sql_guard.validate(saved["sql"], ctx.allowed, ctx.default_schema, max_rows, adapter.sqlglot_dialect)
                    if adapter.sqlglot_dialect else mongo_guard(saved["sql"], ctx.allowed, ctx.default_schema))
            if saved not in shown and fits(ctx, adapter.sqlglot_dialect, saved["sql"]):  # one that does not fit fails below
                return said("skipped", "The saved query uses personal data that the AI may not see, so the AI can't be tested on it.")
            query = checked(ctx, adapter, safe)
            expected = {**query.cover(run_capped(adapter, query.run, max_rows, timeout_ms)), "sql": saved["sql"]}
        except ConnectionFailed:
            raise
        except Exception as e:  # differs by driver
            return said("failed", f"The saved query does not run any more: {(str(e).strip().splitlines() or [type(e).__name__])[0]}")
        if expected["truncated"]:
            return said("skipped", f"The saved query finds more than {max_rows:,} rows, too many to compare.")
        if not expected["rows"]:
            return said("skipped", "The saved query finds no rows now, so there is nothing to compare.")
        masked = set(expected.get("masked") or [])
        if masked >= set(expected["columns"]):
            return said("skipped", "The saved query returns only personal data, so there is nothing to compare.")

        others = [v for v in shown if v is not saved and v != saved]
        got = self.queries.answer(tenant_id, ds, adapter, replace(ctx, catalog={**ctx.catalog, "verified_queries": others}), saved["question"], [],
                                  execute=True, summarize=False, fresh=True)
        if got["status"] == "clarification_needed":
            return said("failed", f"The AI asked back: {got['clarification']}", _sample(expected))
        if got["status"] != "ok":
            return said("failed", f"The AI found no query that runs. {got.get('error') or ''}".strip(), _sample(expected))
        both = _sample(expected), _sample(got)
        note = f"Not compared, because it is personal data: {', '.join(sorted(masked))}." if masked else ""
        want = _without(expected["rows"], expected["columns"], masked)
        have = _without(got["rows"], got["columns"], set(got.get("masked") or []))
        if got["truncated"]:
            return said("different", f"The query of the AI finds more than {max_rows:,} rows.", *both)
        columns = matching_columns(want, have)
        if columns is None:
            return said("different", note, *both)
        if wants_order(saved["question"]) and not same_order(want, [[r[i] for i in columns] for r in have]):
            return said("different", " ".join(filter(None, ["The rows are the same, in another order.", note])), *both)
        return said("passed", note, *both)
