"""Semantic layer YAML ("business context" in the app):

  database: <name>
  tables:
    <table>:                      # bare name in the default schema, else schema.table
      description: ...
      synonyms: [...]
      columns:
        <column>: {description: ..., values: {code: meaning}, joins: other_table.column, pii: mask|exclude|none}
  metrics:   {<name>: {description, sql, tables: [...]}}   # "terms" in the app. A description or sql, or both
  rules:     [...]
  aliases:   {typed: stored}
  verified_queries: [{question, sql}]

The catalog is the only source of meaning the LLM sees. The live DB supplies names and types,
and every table/column/join the catalog names is checked against it (validate)."""
import json
import re

import yaml

from domain.models import Table
from security.personal import EXCLUDE, level

class _Flow(dict):
    """Dumped on one line, so a table reads like a list of columns."""


class _FlowList(list):
    pass


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(_FlowList, lambda d, v: d.represent_sequence("tag:yaml.org,2002:seq", v, flow_style=True))


_Dumper.add_representer(_Flow, lambda d, v: d.represent_mapping("tag:yaml.org,2002:map", v.items(), flow_style=True))

HEADER = """# Semantic layer: what the AI reads to understand this data source.
# Per table:  description, synonyms (words people use), columns
# Per column: description, values (stored code: meaning), joins (table.column)
#   and, only if you want to keep a column from the AI, pii (mask: no values | exclude: not at all)
# metrics: named business formulas. rules: definitions that apply to every question.
# verified_queries: known-correct question/SQL pairs the AI reuses.
"""


def table_key(t: Table, default_schema: str) -> str:
    return t.name if t.schema == default_schema else f"{t.schema}.{t.name}"


def _key_for_id(table_id: str, default_schema: str) -> str:
    schema, _, name = table_id.partition(".")
    return name if schema == default_schema else table_id


def schema_of(key: str, default_schema: str) -> str:
    return key.partition(".")[0] if "." in key else default_schema


def draft(tables: list[Table], selected: list[str], default_schema: str, database: str,
          values_for=None, with_: list[str] = ()) -> dict:
    """First draft from the live schema: comments become descriptions, foreign keys become joins,
    low-cardinality text columns get their values listed. values_for(table, column) -> list|None.
    with_: tables that are selected already, for the joins."""
    chosen = [t for t in tables if t.id in set(selected)]
    chosen_ids = {t.id for t in chosen} | set(with_)
    out_tables: dict = {}
    for t in chosen:
        cols: dict = {}
        for c in t.columns:
            spec: dict = {"description": c.comment or ("Primary key" if c.isPrimaryKey else "")}
            if c.foreignKey and c.foreignKey["table"] in chosen_ids:
                spec["joins"] = f"{_key_for_id(c.foreignKey['table'], default_schema)}.{c.foreignKey['column']}"
            if values_for and c.dataType == "text" and not c.isPrimaryKey and not c.foreignKey:
                vals = values_for(t, c.name)
                if vals and len(vals) >= 2:
                    spec["values"] = {v: "" for v in vals}
            cols[c.name] = spec
        out_tables[table_key(t, default_schema)] = {
            "description": t.comment or "",
            "synonyms": [],
            "columns": cols,
        }
    return {"database": database, "tables": out_tables, "metrics": {}, "rules": [], "aliases": {},
            "verified_queries": []}


def merge(new: dict, old: dict) -> dict:
    """A fresh draft plus everything the old catalog says about tables and columns that still exist."""
    for key, spec in new["tables"].items():
        was = old["tables"].get(key) or {}
        cols = {c: {**cs, **((was.get("columns") or {}).get(c) or {})} for c, cs in spec["columns"].items()}
        for cs in cols.values():
            if cs.get("joins") and str(cs["joins"]).rpartition(".")[0] not in new["tables"]:
                del cs["joins"]
        new["tables"][key] = {**spec, **was, "columns": cols}
    return {**new, **{k: v for k, v in old.items() if k not in ("tables", "database")}}


def _joins_that_hold(tables: dict) -> None:
    for spec in tables.values():
        for c, cs in (spec.get("columns") or {}).items():
            if cs and cs.get("joins"):
                t, _, col = str(cs["joins"]).rpartition(".")
                if col not in ((tables.get(t) or {}).get("columns") or {}):
                    spec["columns"][c] = {k: v for k, v in cs.items() if k != "joins"}


def join_new(cat: dict, live: list[Table], default_schema: str, new: list[str]) -> None:
    """Foreign keys that lead to the tables in `new`, which were just selected."""
    for t in live:
        cols = (cat["tables"].get(table_key(t, default_schema)) or {}).get("columns") or {}
        for c in t.columns:
            if c.foreignKey and c.name in cols and not (cols[c.name] or {}).get("joins") and (to := _key_for_id(c.foreignKey["table"], default_schema)) in new:
                cols[c.name] = {**(cols[c.name] or {}), "joins": f"{to}.{c.foreignKey['column']}"}


def present(cat: dict, live: list[Table], default_schema: str) -> dict:
    """Without the tables and columns that the database no longer has. The saved text keeps them."""
    there = {table_key(t, default_schema): {c.name for c in t.columns} for t in live}
    tables = {k: {**(s or {}), "columns": {c: cs for c, cs in ((s or {}).get("columns") or {}).items() if c in there[k]}}
              for k, s in cat["tables"].items() if k in there}
    _joins_that_hold(tables)
    return {**cat, "tables": tables}


def same_tables(cat: dict, live: list[Table], default_schema: str, loose: bool = False) -> list[str]:
    """The ids of the tables of this catalog that another database has too: the same name, with every column that is
    documented. loose: most of them, for MongoDB, where fields are known from a sample only."""
    out = []
    for t in live:
        key = table_key(t, default_schema)
        if key in cat["tables"]:
            cols = set((cat["tables"][key] or {}).get("columns") or {})
            missing = len(cols - {c.name for c in t.columns})
            if not missing or (loose and missing < len(cols) / 2):
                out.append(t.id)
    return out


def _names(text, names) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(form)}(?!\w)", str(text or ""), re.I)
               for n in names for form in {n.rpartition(".")[2], n.rpartition(".")[2].replace("_", " ")})


def carry(old: dict, fresh: dict) -> dict:
    """What `old`, the context of another database, says about the tables of `fresh`, a draft of those that both have.
    Values are read from the data, so from the old ones only those with a meaning stay. What names another table goes."""
    tables = {}
    for key, spec in fresh["tables"].items():
        was = old["tables"].get(key) or {}
        cols = {}
        for c, cs in spec["columns"].items():
            before = (was.get("columns") or {}).get(c) or {}
            values = {**(cs.get("values") or {}), **{k: v for k, v in (before.get("values") or {}).items() if v}}
            cols[c] = {k: v for k, v in {**cs, **before, "values": values}.items() if k != "values" or v}
        tables[key] = {**spec, **was, "columns": cols}
    _joins_that_hold(tables)
    gone = [k for k in old["tables"] if k not in tables]
    here = {c.lower() for s in tables.values() for c in s["columns"]}
    lost = {c for k in gone for c in ((old["tables"][k] or {}).get("columns") or {}) if c.lower() not in here}

    def holds(m) -> bool:
        m = m if isinstance(m, dict) else {}
        return set(m.get("tables") or []) <= set(tables) and not (_names(m["sql"], [*named, *lost]) if m.get("sql") else _names(m.get("description"), named))

    kept = {k: v for k, v in old.items() if k not in ("tables", "database")}
    bare = {k.rpartition(".")[2] for k in tables}
    named = [k for k in gone if k.rpartition(".")[2] not in bare]
    kept["rules"] = [r for r in kept.get("rules") or [] if not _names(r, named)]
    kept["metrics"] = {k: m for k, m in (kept.get("metrics") or {}).items() if holds(m)}
    return {**fresh, **{k: v for k, v in kept.items() if v}, "tables": tables}


def within(cat: dict, keys: set[str]) -> dict:
    """The catalog with only these tables, and with the joins, terms and rules that do without the others. A rule, or a term
    in plain words, goes only when it names a left-out table and nothing that stays."""
    tables = {k: {**(s or {}), "columns": {c: cs or {} for c, cs in ((s or {}).get("columns") or {}).items()}} for k, s in cat["tables"].items() if k in keys}
    out = carry(cat, {**({"database": cat["database"]} if "database" in cat else {}), "tables": tables})
    stays = {*tables, *(c for s in tables.values() for c in s["columns"])}
    rules = [r for r in cat.get("rules") or [] if r in (out.get("rules") or []) or _names(r, stays)]
    kept = out.get("metrics") or {}
    terms = {k: m for k, m in (cat.get("metrics") or {}).items() if k in kept or (
        isinstance(m, dict) and not m.get("sql") and set(m.get("tables") or []) <= set(tables) and _names(m.get("description"), stays))}
    return {**{k: v for k, v in out.items() if k not in ("rules", "metrics")}, **({"metrics": terms} if terms else {}), **({"rules": rules} if rules else {})}


def facts(cat: dict, default_schema: str) -> dict:
    """How well the tables are described and linked, by schema. For the note where a person chooses schemas."""
    at = lambda key: schema_of(key, default_schema)  # noqa: E731
    needs = undescribed(cat)
    links = {tuple(sorted((at(k), at(to)))) for k, s in cat["tables"].items() for cs in ((s or {}).get("columns") or {}).values()
             if cs and cs.get("joins") and (to := str(cs["joins"]).rpartition(".")[0]) in cat["tables"]}
    return {"tables": [{"schema": at(k), "name": k.partition(".")[2] or k, "described": k not in needs} for k in cat["tables"]],
            "links": sorted([a, b] for a, b in links if a != b)}


def rehomed(cat: dict, was: str, now: str) -> dict:
    """The same MongoDB context for a source that used the database `was` and uses `now`; "" stands for all of them.
    With all of them, a collection has its database in front and a query names it."""
    if bool(was) == bool(now):
        return cat
    lead = f"{was or now}."
    name = (lambda k: f"{lead}{k}") if was else (lambda k: str(k).removeprefix(lead))

    def query(sql):
        try:
            spec = json.loads(sql) if isinstance(sql, str) else dict(sql)
            if was:
                spec = {"database": was, **spec}
            elif spec.get("database") == now:
                del spec["database"]
            return json.dumps(spec, ensure_ascii=False)
        except (ValueError, TypeError):
            return sql

    out = {**cat, "tables": {name(k): {**(s or {}), "columns": {c: {**cs, "joins": name(cs["joins"])} if cs and cs.get("joins") else cs
                                                                for c, cs in ((s or {}).get("columns") or {}).items()}} for k, s in cat["tables"].items()}}
    if cat.get("metrics"):
        out["metrics"] = {k: {**m, "tables": [name(t) for t in m["tables"]]} if isinstance(m, dict) and m.get("tables") else m for k, m in cat["metrics"].items()}
    if cat.get("verified_queries"):
        out["verified_queries"] = [{**v, "sql": query(v.get("sql"))} for v in cat["verified_queries"]]
    return out


def together(cat: dict, more: dict) -> dict:
    """`cat`, and what only `more` has."""
    asked = {same(v["question"]) for v in cat.get("verified_queries") or []}
    out = {**more, **cat, "tables": {**more["tables"], **cat["tables"]}}
    out["rules"] = list(dict.fromkeys([*(cat.get("rules") or []), *(more.get("rules") or [])]))
    out["verified_queries"] = [*(cat.get("verified_queries") or []), *(v for v in more.get("verified_queries") or [] if same(v["question"]) not in asked)]
    for k in ("metrics", "aliases"):
        out[k] = {**(more.get(k) or {}), **(cat.get(k) or {})}
    return {k: v for k, v in out.items() if v or k == "tables"}


def left_out(old: dict, new: dict) -> list[str]:
    """In words, what somebody wrote in `old` and `new` does not have. Empty tables and columns do not count."""
    def written(spec) -> bool:
        spec = spec or {}
        return bool(spec.get("description") or spec.get("synonyms") or any(
            (cs or {}).get("description") not in (None, "", "Primary key") or (cs or {}).get("pii") for cs in (spec.get("columns") or {}).values()))

    tables = [k for k, s in old["tables"].items() if k not in new["tables"] and written(s)]
    out = [f"the descriptions of {', '.join(tables[:5])}{f' and {len(tables) - 5} more tables' if len(tables) > 5 else ''}"] if tables else []
    for key, one, many in (("verified_queries", "verified question", "verified questions"), ("metrics", "term", "terms"), ("rules", "rule", "rules")):
        if n := len(old.get(key) or []) - len(new.get(key) or []):
            out.append(f"{n} {one if n == 1 else many}")
    return out


def grown(text: str, before: dict[str, list[str]], live: list[Table], default_schema: str) -> str:
    """The same business context, with the columns that its tables got since `before` ({table id: columns})."""
    cat, news = parse(text), draft(live, [t.id for t in live if t.id in before], default_schema, "")["tables"]
    added = False
    for t in live:
        key = table_key(t, default_schema)
        if key not in cat["tables"] or before.get(t.id) is None:
            continue
        spec = cat["tables"][key] = cat["tables"][key] or {}
        cols = spec["columns"] = spec.get("columns") or {}
        for c in t.columns:
            if c.name not in before[t.id] and c.name not in cols:
                cols[c.name], added = news[key]["columns"][c.name], True
    if not added:
        return text
    _joins_that_hold(cat["tables"])
    return dump(cat)


def styled(cat: dict) -> dict:
    """Each column on one line."""
    def table(spec):
        if not isinstance(spec, dict):
            return spec
        cols = spec.get("columns")
        return {**spec, **({"synonyms": _FlowList(spec["synonyms"])} if isinstance(spec.get("synonyms"), list) else {}),
                **({"columns": {c: _Flow(cs) if isinstance(cs, dict) else cs for c, cs in cols.items()}} if isinstance(cols, dict) else {})}
    return {**cat, "tables": {k: table(v) for k, v in (cat.get("tables") or {}).items()}}


def write(value: dict) -> str:
    return yaml.dump(value, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=120, default_flow_style=False)


def dump(cat: dict) -> str:
    full = {k: {**(v or {}), "synonyms": (v or {}).get("synonyms") or [], "columns": {c: cs or {} for c, cs in ((v or {}).get("columns") or {}).items()}}
            for k, v in (cat.get("tables") or {}).items()}
    return HEADER + "\n" + write(styled({**cat, "tables": full}))


def parse(text: str) -> dict:
    try:
        cat = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        raise ValueError(f"YAML does not parse{where}: {getattr(e, 'problem', e)}")
    if not isinstance(cat, dict) or not isinstance(cat.get("tables"), dict) or not cat["tables"]:
        raise ValueError("YAML needs a non-empty 'tables:' map")
    return cat


def follow(text: str, renames: list[tuple[str, str, str]], before: list[Table], live: list[Table], default_schema: str) -> str:
    """The same business context after tables were changed. renames: (table, column or "", new name), in order.
    Descriptions move with a new name, what is gone goes, and a new column of a chosen table is added. A column that
    was left out stays out. SQL in metrics and verified queries is not rewritten: the caller checks that it still works."""
    cat = parse(text)
    tables = cat["tables"]
    had = {table_key(t, default_schema): {c.name for c in t.columns} for t in before}

    def real(names, name: str) -> str | None:
        return next((n for n in names if n.lower() == name.lower()), None)

    def joins(change) -> None:
        for spec in tables.values():
            for cs in ((spec or {}).get("columns") or {}).values():
                if cs and cs.get("joins"):
                    cs["joins"] = change(*str(cs["joins"]).rpartition(".")[::2])

    for table, column, new in renames:
        if not column:
            if old := real(had, table):
                had[new] = had.pop(old)
            if old := real(tables, table):
                kept = {new if k == old else k: v for k, v in tables.items() if k == old or k != new}
                tables.clear()
                tables.update(kept)
                joins(lambda t, c: f"{new if t == old else t}.{c}")
                for m in (cat.get("metrics") or {}).values():
                    if isinstance(m, dict) and isinstance(m.get("tables"), list):
                        m["tables"] = [new if t == old else t for t in m["tables"]]
            continue
        if (key := real(had, table)) and (old := real(had[key], column)):
            had[key] = {new if c == old else c for c in had[key]}
        if (key := real(tables, table)) and (old := real((tables[key] or {}).get("columns") or {}, column)):
            tables[key]["columns"] = {new if c == old else c: v for c, v in tables[key]["columns"].items()}
            joins(lambda t, c: f"{t}.{new if t == key and c == old else c}")

    now = {table_key(t, default_schema): {c.name for c in t.columns} for t in live}
    fresh = draft(live, [t.id for t in live], default_schema, "")["tables"]
    for key in [k for k in tables if k not in now]:
        del tables[key]
    for key, spec in tables.items():
        cols = {c: cs for c, cs in ((spec or {}).get("columns") or {}).items() if c in now[key]}
        cols.update({c: fresh[key]["columns"][c] for c in fresh[key]["columns"] if c not in had.get(key, set()) and c not in cols})
        tables[key] = {**(spec or {}), "columns": cols}
    for spec in tables.values():
        for cs in spec["columns"].values():
            if cs and cs.get("joins"):
                t, _, c = str(cs["joins"]).rpartition(".")
                if c not in now.get(t, ()):
                    del cs["joins"]
    return text if not tables or cat == parse(text) else dump(cat)


_WHEN = re.compile(r"date|time|month|_(at|on)$|^(day|created|updated)", re.I)
_HOW_MUCH = re.compile(r"amount|total|price|cost|revenue|sales|quantity|qty|value|budget|target|spend|profit|balance|hours|score", re.I)
_KIND = re.compile(r"status|state|type|category|channel|region|city|country|segment|department|method|priority|gender|brand|stage|plan$", re.I)


def starters(cat: dict) -> list[dict]:
    """Simple first questions, made from the names of the tables and columns alone: no AI, no look at the data."""
    topics, bare = [], [k.rpartition(".")[2] for k in cat.get("tables") or {}]
    for key, spec in (cat.get("tables") or {}).items():
        cols = {c: cs or {} for c, cs in ((spec or {}).get("columns") or {}).items() if not level(cs) and not (cs or {}).get("joins")}
        table = key.rpartition(".")[2].replace("_", " ")
        if bare.count(key.rpartition(".")[2]) > 1:
            table += f" in {key.partition('.')[0]}"
        plain = {c: c.replace("_", " ") for c in cols}
        when = next((c for c in cols if _WHEN.search(c)), None)
        # money in full before a discount, a tax or a count of pieces
        amounts = sorted((c for c in cols if c != when and _HOW_MUCH.search(c) and not cols[c].get("values")),
                         key=lambda c: (bool(re.search(r"discount|tax|fee|unit", c, re.I)), not re.search(r"amount|total|revenue|sales", c, re.I)))
        much = plain[amounts[0]] if amounts else None
        kind = next((plain[c] for c in cols if cols[c].get("values")), None) or next((plain[c] for c in cols if _KIND.search(c)), None)
        what = f"{'Average' if re.search('price|score', much) else 'Total'} {much}" if much else f"Number of {table}"
        topics.append({"name": table[:1].upper() + table[1:40], "questions": [
            *([f"{what} by month"] if when else []), *([f"{what} by {kind}"] if kind else []),
            f"How many {table} are there?" if key.endswith("s") else f"How many rows are in {table}?"]})
    return sorted(topics, key=lambda t: -len(t["questions"]))[:4]


def same(question) -> str:
    return " ".join(str(question).casefold().split())


def same_question(a, b) -> bool:
    return same(a) == same(b)


def relevant_verified(cat: dict, question: str, n: int = 6) -> list[dict]:
    """The verified queries closest to the question.
    ponytail: shared words only; use embeddings if sources grow to hundreds of verified questions."""
    vs = cat.get("verified_queries") or []
    if len(vs) <= n:
        return vs
    words = lambda s: set(re.findall(r"\w+", str(s).casefold()))  # noqa: E731
    asked = words(question)
    score = lambda v: len(asked & words(v["question"])) / (len(asked | words(v["question"])) or 1)  # noqa: E731
    return sorted(vs, key=score, reverse=True)[:n]


class _BlockDumper(yaml.SafeDumper):
    """Multi-line SQL as a readable | block."""


_BlockDumper.add_representer(str, lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", v, style="|" if "\n" in v else None))


def content_end(node, text: str) -> int:
    """End of the line holding the node's last value. PyYAML ends a block node at the next token,
    which would take the comments after it too."""
    while not isinstance(node, yaml.ScalarNode) and node.value and not node.flow_style:
        node = node.value[-1][1] if isinstance(node, yaml.MappingNode) else node.value[-1]
    end = len(text[:node.end_mark.index].rstrip())
    nl = text.find("\n", end)
    return len(text) if nl < 0 else nl


def add_verified(text: str, question: str, sql: str, replaces: str = "") -> str:
    """The same YAML text, comments included, with this pair in verified_queries.
    The same question again replaces its entry, and so does `replaces`, the question before an edit."""
    new = {"question": " ".join(question.split()), "sql": "\n".join(line.rstrip() for line in sql.strip().splitlines())}
    return _changed(text, "verified_queries", lambda v: isinstance(v, dict) and same(v.get("question")) in (same(question), same(replaces or question)), [new])


def remove_verified(text: str, question: str) -> str:
    return _changed(text, "verified_queries", lambda v: isinstance(v, dict) and same_question(v.get("question"), question), [])


def add_rule(text: str, rule: str) -> str:
    rule = " ".join(rule.split())
    return _changed(text, "rules", lambda v: v == rule, [rule])


def with_term(cat: dict, name: str, term: dict, replaces: str = "") -> dict:
    """The catalog with this term, in the place of the one with the same name or of `replaces`. What else was written there stays."""
    name, old = " ".join(name.split()), cat.get("metrics") or {}
    out, put = {}, False
    for k, m in old.items():
        if same(k) not in (same(name), same(replaces or name)):
            out[k] = m
        elif not put:
            out[name], put = {**{a: b for a, b in (m or {}).items() if a not in ("description", "sql", "tables")}, **term}, True
    return {**cat, "metrics": out if put else {**out, name: term}}


def _changed(text: str, key: str, drop, new: list) -> str:
    """The same YAML text with the list under `key` changed: without the items that `drop` names, and with the new ones."""
    old = parse(text)
    items = old.get(key) or []
    kept = [v for v in items if not drop(v)]
    if not new and len(kept) == len(items):
        return text

    def block(items: list, indent: int = 0) -> str:
        out = yaml.dump(items, Dumper=_BlockDumper, sort_keys=False, allow_unicode=True, width=10**9, default_flow_style=False)
        return "\n".join(" " * indent + line if line else line for line in out.rstrip("\n").split("\n"))

    node = next((v for k, v in yaml.compose(text, Loader=yaml.SafeLoader).value if k.value == key), None)
    if node is None:
        out = f"{text.rstrip()}\n{key}:\n{block(new)}\n"
    elif isinstance(node, yaml.SequenceNode) and not node.flow_style:
        indent = node.start_mark.column
        end = content_end(node, text)
        out = f"{text[:end]}\n{block(new, indent)}{text[end:]}" if new else text
        for item, v in reversed(list(zip(node.value, items))):  # last first, so earlier positions hold
            if v not in kept:
                out = out[:text.rfind("\n", 0, item.start_mark.index) + 1] + out[content_end(item, text) + 1:]
    else:  # [] or [{...}] or nothing after the key: written again as a block, a comment on that line stays there
        end = node.end_mark.index
        nl = text.find("\n", end)
        nl = len(text) if nl < 0 else nl
        start, rest = text[:node.start_mark.index].rstrip(), text[end:nl].rstrip()
        out = f"{start}{rest}\n{block([*kept, *new])}{text[nl:]}" if kept or new else f"{start} []{rest}{text[nl:]}"
    try:
        now = parse(out)
        ok = {**now, key: now.get(key) or []} == {**old, key: [*kept, *new]}
    except ValueError:
        ok = False
    if not ok:  # unusual YAML (anchors, odd layout): never save a guess
        raise ValueError(f"This could not be changed automatically. Change it under {key}, with Edit as text in the settings of the data source.")
    return out


def validate(text: str, live: list[Table], default_schema: str) -> dict:
    """Drift check, as findings."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        cat = parse(text)
    except ValueError as e:
        return {"ok": False, "errors": [str(e)], "warnings": [], "tables": [], "coverage": 0}
    live_by_key = {table_key(t, default_schema): t for t in live}
    cols = {k: {c.name for c in t.columns} for k, t in live_by_key.items()}
    for t, spec in cat["tables"].items():
        if t not in cols:
            errors.append(f"table {t} is not in the database")
            continue
        spec = spec or {}
        if not isinstance(spec, dict):
            errors.append(f"table {t}: must be a map (description, synonyms, columns)")
            continue
        if not isinstance(spec.get("synonyms") or [], list):
            errors.append(f"table {t}: synonyms must be a list")
        if not isinstance(spec.get("columns") or {}, dict):
            errors.append(f"table {t}: columns must be a map")
            continue
        if not str(spec.get("description") or "").strip():
            warnings.append(f"{t} has no description")
        for c, cspec in (spec.get("columns") or {}).items():
            if c not in cols[t]:
                errors.append(f"column {t}.{c} is not in the database")
                continue
            cspec = cspec or {}
            if not isinstance(cspec, dict):
                errors.append(f"column {t}.{c}: must be a map (description, values, joins, pii)")
                continue
            if not isinstance(cspec.get("values") or {}, dict):
                errors.append(f"column {t}.{c}: values must be a map of stored code: meaning")
            target = cspec.get("joins")
            if target:
                jt, _, jc = str(target).rpartition(".")
                if jt not in cols or jc not in cols[jt]:
                    errors.append(f"join {t}.{c} -> {target}: target is not in the database")
                elif jt not in cat["tables"]:
                    warnings.append(f"join {t}.{c} -> {target}: {jt} is not in this catalog, the AI cannot use it")
            if cspec.get("pii") not in (None, "mask", "exclude", "none"):
                errors.append(f"column {t}.{c}: pii must be mask, exclude or none")
        undocumented = cols[t] - set(spec.get("columns") or {})
        if undocumented:
            warnings.append(f"{t}: columns not in the catalog are hidden from the AI: {', '.join(sorted(undocumented))}")
    metrics = cat.get("metrics") or {}
    if not isinstance(metrics, dict):
        errors.append("metrics must be a map")
        metrics = {}
    for m, spec in metrics.items():
        spec = spec or {}
        if not isinstance(spec, dict):
            errors.append(f"term {m}: must be a map (description, sql, tables)")
            continue
        if not str(spec.get("sql") or "").strip() and not str(spec.get("description") or "").strip():
            errors.append(f"term {m} needs a description or sql")
        used = spec.get("tables") or []
        if not isinstance(used, list):
            errors.append(f"term {m}: tables must be a list")
            used = []
        for t in used:
            if t not in cat["tables"]:
                errors.append(f"term {m} uses unknown table {t}")
    if cat.get("rules") is not None and not isinstance(cat.get("rules"), list):
        errors.append("rules must be a list")
    if not isinstance(cat.get("aliases") or {}, dict):
        errors.append("aliases must be a map of typed: stored")
    verified = cat.get("verified_queries") or []
    if not isinstance(verified, list):
        errors.append("verified_queries must be a list")
        verified = []
    for i, v in enumerate(verified):
        if not isinstance(v, dict) or not v.get("question") or not v.get("sql"):
            errors.append(f"verified_queries[{i}] needs question and sql")
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "tables": list(cat["tables"]), "coverage": coverage(cat)}


def undescribed(cat: dict) -> dict[str, dict]:
    """The tables with an empty description, their own or a column's, as the AI may see them."""
    out = {}
    for key, spec in cat["tables"].items():
        spec = spec if isinstance(spec, dict) else {}
        cols = {c: {k: v for k, v in cs.items() if k != "values" or not level(cs)} for c, cs in visible_columns(spec).items()}
        if any(not str(x.get("description") or "").strip() for x in (spec, *cols.values())):
            out[key] = {**spec, "synonyms": spec.get("synonyms") or [], "columns": cols}
    return out


def fill(cat: dict, written: dict[str, dict]) -> list[dict]:
    """Puts the descriptions of `written` where `cat` has none. [{table, itself, columns}]: what was filled."""
    added = []
    for key, gen in written.items():
        if key not in cat["tables"]:
            continue
        spec = cat["tables"][key] = cat["tables"][key] or {}
        itself = not str(spec.get("description") or "").strip() and bool(gen.get("description"))
        if itself:
            spec["description"] = gen["description"]
        if not spec.get("synonyms") and gen.get("synonyms"):
            spec["synonyms"] = gen["synonyms"]
        cols, names = spec.get("columns") or {}, []
        for c, cs in cols.items():
            text = (gen["columns"].get(c) or {}).get("description")
            if text and not str((cs or {}).get("description") or "").strip():
                cols[c] = {**(cs or {}), "description": text}
                names.append(c)
        if itself or names:
            added.append({"table": key, "itself": itself, "columns": names})
    return added


def coverage(cat: dict) -> int:
    total = done = 0
    for spec in (cat.get("tables") or {}).values():
        spec = spec if isinstance(spec, dict) else {}  # validate() reports wrong shapes
        cols = spec.get("columns")
        total += 1
        done += bool(str(spec.get("description") or "").strip())
        for cs in (cols if isinstance(cols, dict) else {}).values():
            total += 1
            done += isinstance(cs, dict) and bool(str(cs.get("description") or "").strip())
    return round(done * 100 / total) if total else 0


def allowed_ids(cat: dict, default_schema: str) -> set[str]:
    """schema.table ids the guard lets queries touch, in the catalog's case (the guard compares exactly)."""
    return {k if "." in k else f"{default_schema}.{k}" for k in cat.get("tables", {})}


def visible_columns(spec: dict) -> dict:
    """Columns the AI may see: everything documented except pii: exclude."""
    return {c: (s or {}) for c, s in (spec.get("columns") or {}).items() if level(s) < EXCLUDE}


def render(cat: dict, live: list[Table], default_schema: str) -> str:
    """Prompt text: types from the DB, meaning and joins from the catalog."""
    by_key = {table_key(t, default_schema): t for t in live}
    out = []
    for key, spec in cat["tables"].items():
        spec = spec or {}
        t = by_key.get(key)
        kind = (t.kind.upper() if t else "TABLE")
        out.append(f"{kind} {key}  -- {str(spec.get('description') or '').strip()}")
        if spec.get("synonyms"):
            out.append(f"  (also called: {', '.join(map(str, spec['synonyms']))})")
        types = {c.name: c for c in (t.columns if t else [])}
        for c, cs in visible_columns(spec).items():
            col = types.get(c)
            tags = ["PK"] if col and col.isPrimaryKey else []
            if cs.get("joins"):
                tags.append(f"JOIN {cs['joins']}")
            if level(cs):
                tags.append("HIDDEN VALUES: never select them, only count, filter or match")
            line = f"  {c} {col.nativeType if col else ''}" + (f" [{' '.join(tags)}]" if tags else "")
            if cs.get("description"):
                line += f"  -- {cs['description']}"
            if cs.get("values") and not level(cs):
                line += "; values: " + " | ".join(f"'{k}'" + (f" = {v}" if v else "") for k, v in cs["values"].items())
            out.append(line)
        out.append("")
    return "\n".join(out)


def glossary(cat: dict) -> str:
    lines = [f"- {r}" for r in cat.get("rules") or []]
    for name, m in (cat.get("metrics") or {}).items():
        m = m or {}
        lines.append(f"- metric {name}: {m.get('description', '')} = {m['sql']}" if m.get("sql") else f"- \"{name}\" means: {m.get('description', '')}")
    if cat.get("aliases"):
        lines.append("- Other names for stored values (typed -> stored): " +
                     "; ".join(f"{k} -> {v}" for k, v in cat["aliases"].items()))
    return "\n".join(lines) + "\n" if lines else "(none)\n"
