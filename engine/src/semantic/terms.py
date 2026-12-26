"""Business terms ("metrics" in the text): what a word means, and optionally how it is calculated. Here: which calculation
an answer used, so that a person can put it right, and whether a calculation that the AI suggested works at all.

A calculation is an expression (sum(orders.amount)), a condition (orders.paid_on is null), or an expression, WHERE and a
condition. For MongoDB it is JSON: the stages of an aggregation on one collection, one accumulator, or one condition."""
import json
import re

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from adapters.mongo import guard as mongo_guard
from common import config
from domain.errors import ConnectorError
from security import sql_guard
from semantic.catalog import same, schema_of

_DATE = re.compile(r"^\d{4}-\d\d")
_NO_WORD = {"a", "all", "and", "any", "are", "by", "each", "every", "for", "from", "have", "how", "in", "is", "last", "list", "many", "me", "my", "of",
            "our", "per", "show", "the", "their", "these", "this", "to", "top", "what", "which", "with"}


def used(cat: dict, named, sql: str = "") -> list[str]:
    """The terms of the business context that an answer rests on: those that the AI names, and those whose calculation is in the query."""
    terms = {same(k): (k, m or {}) for k, m in (cat.get("metrics") or {}).items()}
    out = [terms[same(n)][0] for n in (named if isinstance(named, list) else []) if same(n) in terms]
    bare = lambda s: re.sub(r'\w+"?\.(?=["\w])|["`\[\]\s]', "", str(s or "").lower())  # noqa: E731  without table names, quotes and spaces
    query = bare(sql)
    out += [k for k, m in terms.values() if isinstance(m, dict) and len(own := bare(m.get("sql"))) > 8 and own in query]
    return list(dict.fromkeys(out))


# ── what an answer calculated ─────────────────────────────────────────────


def _typed(values: list, question: str) -> bool:
    """Whether a condition only repeats what the question says, or is about a period: then nobody has to explain it."""
    return bool(values) and (any(_DATE.match(v) for v in values) or all(v.strip("%").casefold() in question.casefold() for v in values))


def _word(names: list[str], tables: list[str], question: str) -> str:
    """The name in the question that the calculation stands for: a column's, else the word before a table's."""
    plain = [n.replace("_", " ").strip() for n in names]
    word = next((n for n in plain if n.casefold() in question.casefold()), None)
    if not word:
        for t in tables:
            one = re.escape(re.sub(r"(es|s)$", "", t.rpartition(".")[2].replace("_", " ")))
            if (m := re.search(rf"([^\W\d]+)\s+({one})", question, re.I)) and m[1].lower() not in _NO_WORD:
                word = f"{m[1]} {m[2]}"
                break
    word = word or (plain[-1] if plain else "")
    return word[:1].upper() + word[1:80]


def calculation(query: str, question: str, cat: dict, default_schema: str, dialect: str) -> dict | None:
    """{name, sql, tables} for an answer that adds up, counts, or chooses rows by something the question does not say.
    None for a list, and for what cannot be read."""
    try:
        return (_from_sql if dialect else _from_pipeline)(query, question, cat["tables"], default_schema, dialect)
    except (sqlglot.errors.SqlglotError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _from_sql(query, question, known, default_schema, dialect) -> dict | None:
    tree = sqlglot.parse_one(query, read=dialect)
    keys = {k.lower(): k for k in known}
    for select in tree.find_all(exp.Select):
        sums = [e for e in select.expressions if e.find(exp.AggFunc)]
        real = {}  # as the query calls a table -> its name in the business context
        for t in [*select.find_all(exp.Table)]:
            schema = t.db or default_schema
            if key := keys.get(t.name.lower() if schema.lower() == default_schema.lower() else f"{schema}.{t.name}".lower()):
                real[t.alias_or_name.lower()] = key
        where = select.args.get("where")
        why = [c for c in (where.this.flatten() if isinstance(where.this, exp.And) else [where.this]) if not _typed(_values(c), question)] if where else []
        if not real or not (sums or why):
            continue

        def said(node, real=real) -> str:
            node = node.copy()
            for c in node.find_all(exp.Column):
                if key := real.get(c.table.lower()):
                    *schema, table = key.split(".", 1)
                    c.set("table", exp.to_identifier(table))
                    c.set("db", exp.to_identifier(schema[0]) if schema else None)
            return node.sql(dialect=dialect)

        names = [e.alias for e in sums if e.alias]
        name = _word(names, list(real.values()), question)
        best = next((e for e in sums if e.alias.replace("_", " ").casefold() == name.casefold()), sums[-1] if sums else None)
        text = said(best.unalias()) if best else ""
        cond = " AND ".join(said(c) for c in why)
        return {"name": name, "sql": f"{text} WHERE {cond}" if text and cond else text or cond, "tables": list(dict.fromkeys(real.values()))}
    return None


def _values(node) -> list[str]:
    return [x.name for x in node.find_all(exp.Literal)]


def _json_values(v) -> list[str]:
    if isinstance(v, dict):
        return [x for y in v.values() for x in _json_values(y)]
    if isinstance(v, list):
        return [x for y in v for x in _json_values(y)]
    return [str(v)] if isinstance(v, (str, int, float)) and not isinstance(v, bool) and not str(v).startswith("$") else []


def _from_pipeline(query, question, known, default_schema, _dialect) -> dict | None:
    spec = json.loads(query)
    at = spec.get("database") or default_schema
    key = next(k for k in known if k == (spec["collection"] if at == default_schema else f"{at}.{spec['collection']}"))
    steps, names, group = [], [], None
    for stage in spec["pipeline"]:
        [(op, body)] = stage.items()
        if op == "$match":
            if why := {k: v for k, v in body.items() if not _typed(_json_values(v), question)}:
                steps.append({op: why})
        elif op == "$unwind":
            steps.append(stage)
        elif op == "$group":
            names, group = [k for k in body if k != "_id"], body
            break
        elif op in ("$count", "$sortByCount"):
            names, group = [body if op == "$count" else "count"], {}
            group = {names[0]: {"$sum": 1}}
            break
    if not group and not any("$match" in s for s in steps):
        return None
    name = _word(names, [key], question)
    if names:
        best = next((n for n in names if n.replace("_", " ").casefold() == name.casefold()), names[-1])
        steps.append({"$group": {"_id": None, best: group[best]}})
    return {"name": name, "sql": json.dumps(steps, ensure_ascii=False, default=str), "tables": [key]}


# ── what the AI suggested ─────────────────────────────────────────────────


def trial(formula: str, tables: list[str], fields: dict[str, set[str]], default_schema: str, dialect: str) -> tuple[str, list[str]]:
    """(a query that shows whether this calculation works, the values and numbers that its conditions compare with).
    fields: the columns of each table. The query still has to pass the guard."""
    if not tables or any(t not in fields for t in tables):
        raise ConnectorError("TERM", "It uses a table that is not selected.")
    return _trial_sql(formula, tables, default_schema, dialect) if dialect else _trial_pipeline(formula, tables, fields, default_schema)


def _trial_sql(formula, tables, default_schema, dialect) -> tuple[str, list[str]]:
    try:
        depth, at = 0, None
        for t in sqlglot.tokenize(formula, read=dialect):
            depth += (t.token_type == TokenType.L_PAREN) - (t.token_type == TokenType.R_PAREN)
            if t.token_type == TokenType.WHERE and not depth and at is None:
                at = t
        what, cond = (formula[:at.start], formula[at.end + 1:]) if at else (formula, None)
        one = sqlglot.parse_one(f"select {what}", read=dialect)
        if not isinstance(one, exp.Select) or len(one.expressions) != 1 or one.args.get("from") or one.args.get("from_"):
            raise ConnectorError("TERM", "It is not one calculation.")
        what = one.expressions[0].unalias()
        if cond is None and isinstance(what.unnest(), (exp.Predicate, exp.Connector, exp.Not)):
            what, cond = exp.Literal.number(1), what
        else:
            cond = sqlglot.condition(cond, dialect=dialect) if cond else None
        query = exp.select(exp.alias_(what, "term"))
        for i, t in enumerate(tables):  # nothing is read, so they need no join
            schema = schema_of(t, default_schema)
            table = exp.table_(t.removeprefix(f"{schema}."), db=schema or None, quoted=True)
            query = query.from_(table) if not i else query.join(table, join_type="cross")
        if cond is not None:
            query = query.where(cond)
    except (sqlglot.errors.SqlglotError, ValueError) as e:
        raise ConnectorError("TERM", "It cannot be read.") from e
    compared = [v for p in query.find_all(exp.Predicate, exp.Interval, exp.Case) for v in _values(p) if v not in ("0", "1")]
    return query.sql(dialect=dialect), list(dict.fromkeys(compared))


def _trial_pipeline(formula, tables, fields, default_schema) -> tuple[str, list[str]]:
    if len(tables) != 1:
        raise ConnectorError("TERM", "It uses more than one collection.")
    try:
        steps = json.loads(formula)
    except ValueError as e:
        raise ConnectorError("TERM", "It cannot be read.") from e
    if isinstance(steps, dict):
        first = next(iter(steps), "")
        steps = [steps] if first in ("$match", "$group") else [{"$group": {"_id": None, "term": steps}}] if first.startswith("$") and first not in ("$expr", "$and", "$or", "$nor") else [{"$match": steps}]
    if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) and len(s) == 1 for s in steps):
        raise ConnectorError("TERM", "It is not a list of stages.")
    [key], made = tables, set()
    known = fields[key]

    def there(path: str) -> None:
        inner = {c.rpartition(".")[0] for c in known}  # a list whose entries were not looked into has no names below it
        if path.split(".")[0] not in made and path != "_id" and not any(
                c == path or c.startswith(f"{path}.") or (path.startswith(f"{c}.") and c not in inner) for c in known):
            raise ConnectorError("TERM", f"There is no field {path}.")

    def refs(v) -> None:
        if isinstance(v, str) and v.startswith("$") and not v.startswith("$$"):
            there(v[1:])
        for x in v.values() if isinstance(v, dict) else v if isinstance(v, list) else ():
            refs(x)

    def named(cond) -> None:
        for k, v in cond.items():
            if k in ("$and", "$or", "$nor"):
                for c in v:
                    named(c)
            elif not k.startswith("$"):
                there(k)

    compared: list[str] = []
    for step in steps:
        [(op, body)] = step.items()
        if op == "$match":
            named(body)
            compared += [v for v in _json_values(body) if v not in ("0", "1")]
        elif op == "$lookup":
            raise ConnectorError("TERM", "It uses more than one collection.")
        refs(body)
        if op in ("$group", "$project"):
            made = set(body)
            known = set() if op == "$group" else known
        elif op in ("$addFields", "$set"):
            made |= {k.split(".")[0] for k in body}
        elif op == "$count":
            made, known = {body}, set()
    schema = schema_of(key, default_schema) if not default_schema else default_schema
    spec = {**({} if default_schema else {"database": schema}), "collection": key if default_schema else key.removeprefix(f"{schema}."),
            "pipeline": [{"$match": {"$expr": False}}, *steps]}  # no document gets through
    return json.dumps(spec, default=str), list(dict.fromkeys(compared))


def check(adapter, ctx, formula: str, tables: list[str], covered) -> list[str]:
    """Raises when a calculation does not work on the selected tables. Otherwise what its conditions compare with.
    covered: refuses columns that are kept from the AI. The database looks at the query, and no rows are read."""
    fields = {k: set((s or {}).get("columns") or {}) for k, s in ctx.catalog["tables"].items()}
    query, compared = trial(formula, tables, fields, ctx.default_schema, adapter.sqlglot_dialect)
    if adapter.sqlglot_dialect:
        adapter.explain(covered(sql_guard.validate(query, ctx.allowed, ctx.default_schema, 1, adapter.sqlglot_dialect)))
    else:
        adapter.run_readonly(covered(mongo_guard(query, ctx.allowed, ctx.default_schema)), 1, min(5000, config.SQL_TIMEOUT_MS))
    return compared
