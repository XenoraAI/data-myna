"""Columns that a person marked in the business context (`pii`), for queries the AI wrote. Nothing is marked by itself:
without a mark the AI reads every column that the context lists, whatever its name.

    exclude   the AI cannot use the column anywhere. Every table that has one is replaced by a subquery without it, so
              the database itself has nothing to give: not for *, a whole row, a join or a function.
    mask      the AI may count it, and filter, group, sort and join by it. In a result, whatever was made from it is ***,
              before the AI, a log or a saved chat gets the rows.

Where each column of a result comes from is worked out from the parsed query (_Reader). What cannot be worked out counts
as personal, in a source with a mark. A column that the business context does not list is left out of queries. Views take the marks of the columns
they are built on (view_marks). The SQL Editor does not come here: a person sees the real values there.

A filter can still tell something about a masked value (how many emails start with "a"): that is what filtering means."""
import json
import re
from copy import copy
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from domain.models import Table
from security.sql_guard import UnsafeSQL, _is_cte

HIDDEN = "***"
CLEAN, MASK, EXCLUDE = 0, 1, 2
_COUNTS = {"COUNT", "COUNT_BIG", "COUNT_IF", "APPROX_COUNT_DISTINCT"}


def level(spec: dict | None) -> int:
    """Of a column in the business context. An unknown word there counts as exclude."""
    mark = (spec or {}).get("pii")
    return CLEAN if not mark or mark == "none" else MASK if mark == "mask" else EXCLUDE


@dataclass
class _Rel:
    """The columns of a table, a subquery or a result. open: it may have others too, `level` tells how personal they are."""
    cols: list[tuple[str | None, int]] = field(default_factory=list)
    level: int = CLEAN
    open: bool = False

    def worst(self) -> int:
        return max((self.level, *(n for _, n in self.cols)))

    def get(self, name: str) -> int | None:
        return max((n for c, n in self.cols if c == name), default=self.level if self.open else None)


def _low(node) -> str:
    return str(getattr(node, "name", node) or "").lower()


class _Reader:
    """Which columns of a query's result are made from personal ones. base(table): the columns of a real table."""

    def __init__(self, base, dialect: str, routines: set[str] = frozenset()):
        self.base, self.dialect, self.routines = base, dialect, routines

    def query(self, node, ctes: dict[str, _Rel] | None = None, outer: tuple = ()) -> _Rel:
        ctes = dict(ctes or {})
        for c in getattr(node.args.get("with_") or node.args.get("with"), "expressions", ()):
            name, columns = _low(c.args["alias"].this), c.args["alias"].args.get("columns")
            known = _Rel()
            for _ in range(50):  # a recursive one reads itself: repeat until nothing new turns up
                found = _renamed(self.query(c.this, {**ctes, name: known}, outer), columns)
                if found == known:
                    break
                known = found
            else:
                known = _Rel(level=max(MASK, known.worst()), open=True)
            ctes[name] = known
        if isinstance(node, (exp.Subquery, exp.Paren)):
            return self.query(node.this, ctes, outer)
        if isinstance(node, exp.SetOperation):
            a, b = self.query(node.this, ctes, outer), self.query(node.expression, ctes, outer)
            if a.open or b.open or node.args.get("by_name") or (len(a.cols) != len(b.cols) and a.cols and b.cols):
                return _Rel(level=max(a.worst(), b.worst()), open=True)
            return a if not b.cols else b if not a.cols else _Rel([(n, max(x, y)) for (n, x), (_, y) in zip(a.cols, b.cols)])
        frame: dict[str, _Rel] = {}
        frames = (*outer, frame)
        if not isinstance(node, exp.Select):
            for t in node.find_all(exp.Table):
                self.source(t, frame, ctes, outer)
            return _Rel(level=max((r.worst() for r in frame.values()), default=CLEAN), open=True)
        start = node.args.get("from_") or node.args.get("from")
        for item in [start and start.this, *(j.this for j in node.args.get("joins") or ()), *(node.args.get("laterals") or ())]:
            if item is not None:
                self.source(item, frame, ctes, outer)
        out, named = _Rel(), _Rel()
        for e in node.expressions:
            star = e if isinstance(e, exp.Star) else e.this if isinstance(e, exp.Column) and isinstance(e.this, exp.Star) else None
            if star is not None:
                from_ = [frame[e.table.lower()]] if star is not e and e.table.lower() in frame else list(frame.values())
                gone = {_low(x) for x in star.args.get("except_") or star.args.get("except") or ()}
                swap = {_low(x.args.get("alias")): self.expr(x.this, frames, ctes) for x in star.args.get("replace") or ()}
                renamed = {_low(x.this): _low(x.args.get("alias")) for x in star.args.get("rename") or ()}
                for r in from_:
                    out.cols += [(renamed.get(c, c), swap.get(c, n)) for c, n in r.cols if c not in gone]
                    out.open, out.level = out.open or r.open, max(out.level, r.level)
                continue
            found = self.expr(e, (*frames, {"": named}), ctes)  # some databases let a column use the ones before it
            name = _low(e.args["alias"]) if isinstance(e, exp.Alias) else _low(e) if isinstance(e, (exp.Column, exp.Dot, exp.Identifier)) else None
            out.cols.append((name, found))
            if name:
                named.cols.append((name, found))
        if node.args.get("for_"):  # FOR JSON, FOR XML: one text made from everything
            return _Rel(level=out.worst(), open=True)
        return out

    def source(self, node, frame: dict, ctes: dict, outer: tuple) -> None:
        inside = node.this
        if isinstance(node, exp.Table) and isinstance(inside, exp.Identifier):
            name = _low(inside)
            rel = ctes[name] if name in ctes and not node.args.get("db") and _is_cte(node, inside.this, self.dialect) else self.base(node)
        elif isinstance(node, exp.Subquery) and isinstance(inside, (exp.Table, exp.Subquery)) and (inside.args.get("joins") or isinstance(inside, exp.Table)):
            own: dict[str, _Rel] = {}
            self.source(inside, own, ctes, outer)  # (a join b)
            if not node.alias:
                frame.update(own)
                return self._joins(node, frame, ctes, outer)
            rel = _Rel([c for r in own.values() for c in r.cols], max(r.level for r in own.values()), any(r.open for r in own.values()))
        elif isinstance(node, (exp.Subquery, exp.Lateral)) and isinstance(inside, (exp.Query, exp.Paren)):
            rel = self.query(inside if isinstance(node, exp.Lateral) else node, ctes, (*outer, frame))
        else:  # a function or a list of values
            rel = _Rel(level=max((self.expr(x, (*outer, frame), ctes) for x in node.iter_expressions() if not isinstance(x, exp.TableAlias)), default=CLEAN), open=True)
        if node.args.get("pivots"):
            rel = _Rel(level=rel.worst(), open=True)
        alias = node.args.get("alias")
        rel = _renamed(rel, alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None)
        name = (node.alias or (node.name if isinstance(node, exp.Table) else "")).lower()
        for p in node.args.get("pivots") or ():
            name = (p.alias or name).lower()
        frame[name if name and name not in frame else f"\0{len(frame)}"] = rel
        self._joins(node, frame, ctes, outer)

    def _joins(self, node, frame, ctes, outer) -> None:
        for j in [*(node.args.get("joins") or ()), *(node.args.get("laterals") or ())]:
            self.source(j.this if isinstance(j, exp.Join) else j, frame, ctes, outer)

    def expr(self, node, frames: tuple, ctes: dict) -> int:
        if isinstance(node, (exp.Count, exp.CountIf, exp.ApproxDistinct, exp.Exists, exp.Literal, exp.DataType, exp.Var, exp.TableAlias)):
            return CLEAN
        if isinstance(node, exp.Is) and isinstance(node.expression, (exp.Null, exp.Not)):
            return CLEAN
        if isinstance(node, exp.Query):
            return self.query(node, ctes, frames).worst()
        if isinstance(node, (exp.Star, exp.Columns)):
            return max((r.worst() for f in frames for r in f.values()), default=CLEAN)
        if isinstance(node, exp.Column):
            table = node.table.lower()
            if not table:
                return self._named(_low(node), frames) if not isinstance(node.this, exp.Star) else self.expr(node.this, frames, ctes)
            for f in reversed(frames):
                if table in f:
                    found = None if isinstance(node.this, exp.Star) else f[table].get(_low(node))
                    return f[table].worst() if found is None else found
            return self._named(table, frames)  # a field inside a column
        if isinstance(node, exp.Identifier):
            return self._named(_low(node), frames)
        if isinstance(node, exp.Alias):
            return self.expr(node.this, frames, ctes)
        if isinstance(node, (exp.Anonymous, exp.AnonymousAggFunc)):
            if _low(node).upper() in _COUNTS:
                return CLEAN
            if _low(node) in self.routines:  # somebody's own function may read any table
                return MASK
        return max((self.expr(x, frames, ctes) for x in node.iter_expressions()), default=CLEAN)

    @staticmethod
    def _named(name: str, frames: tuple) -> int:
        worst = CLEAN
        for f in reversed(frames):
            hits = [r.get(name) for r in f.values()] + ([f[name].worst()] if name in f else [])  # a whole row
            worst = max([worst, *(h for h in hits if h is not None)])
            if any(not r.open and r.get(name) is not None for k, r in f.items() if k):
                break
        return worst


def _renamed(rel: _Rel, columns) -> _Rel:
    if not columns:
        return rel
    names = [_low(c.this if isinstance(c, exp.ColumnDef) else c) for c in columns]
    if rel.open or len(names) > len(rel.cols):
        return _Rel(level=rel.worst(), open=True) if rel.open or rel.cols else rel
    return _Rel([(n, lv) for n, (_, lv) in zip(names, rel.cols)] + rel.cols[len(names):])


@dataclass
class Checked:
    """run: the query to send to the database. flags(columns): which columns of its result are personal."""
    run: str
    result: _Rel | None = None
    note: str = ""

    def flags(self, columns: list[str]) -> list[bool]:
        rel = self.result
        if rel is None:
            return [False] * len(columns)
        names, bad = [c.lower() for c in columns], {c for c, n in rel.cols if n}
        if rel.open:
            return [bool(rel.worst())] * len(columns)
        if len(rel.cols) == len(names) and all(c is None or n.startswith(c) for n, (c, _) in zip(names, rel.cols)):
            return [bool(lv) or n in bad for n, (_, lv) in zip(names, rel.cols)]
        # Not the columns that were expected (USING joins two into one, or the table has a new one): go by name
        known = {c for c, _ in rel.cols if c}
        return [n in bad or (n not in known and bool(bad or rel.worst())) for n in names]

    def cover(self, res: dict) -> dict:
        """The result with *** for personal values. An empty cell stays empty."""
        flags = self.flags(res["columns"])
        if not any(flags):
            return res
        return {**res, "masked": [c for c, f in zip(res["columns"], flags) if f],
                "rows": [[HIDDEN if f and v is not None else v for v, f in zip(r, flags)] for r in res["rows"]]}

    def said(self, res: dict) -> list[str]:
        """One line for the person, when something in the answer is covered."""
        if not res.get("masked"):
            return []
        return [f"{', '.join(res['masked'])}: personal data, shown as {HIDDEN} and not sent to the AI. The SQL Editor shows the values." + self.note]


class Personal:
    """The marks of one data source. tables: {"schema.table": {column: level}}, every column that is known.
    marked: a person marked something. If not, columns that the context does not list are left out, and no result is covered."""

    def __init__(self, tables: dict[str, dict[str, int]], default_schema: str, routines: set[str] = frozenset(), unread: set[str] = frozenset(), marked: bool = True):
        self.tables, self.default, self.routines, self.unread, self.marked = tables, default_schema, routines, unread, marked
        self.any_case = {k.lower(): v for k, v in tables.items()}
        self.active = any(lv for cols in tables.values() for lv in cols.values())
        shown = {c.lower() for cols in tables.values() for c, lv in cols.items() if lv < EXCLUDE}
        self.hidden = {c.lower() for cols in tables.values() for c, lv in cols.items() if lv == EXCLUDE} - shown

    def names(self) -> set[str]:
        """What the AI knows anyway: tables and the columns it may use."""
        return {part for t in self.tables for part in (t, t.split(".", 1)[-1])} | {c for cols in self.tables.values() for c, lv in cols.items() if lv < EXCLUDE}

    def mentions(self, text) -> str | None:
        """The first excluded column that this text names."""
        low = str(text or "").lower()
        return next((h for h in sorted(self.hidden) if re.search(rf"(?<!\w){re.escape(h)}(?!\w)", low)), None)

    def _columns(self, table: str) -> dict[str, int] | None:
        return self.tables.get(table) or self.any_case.get(table.lower())

    def _base(self, t: exp.Table) -> _Rel:
        cols = self._columns(f"{t.db or self.default}.{t.name}")
        if cols is None:
            return _Rel(level=MASK, open=True)
        return _Rel([(c.lower(), lv) for c, lv in cols.items() if lv < EXCLUDE])

    # ── SQL ───────────────────────────────────────────────────────────────

    def check(self, sql: str, dialect: str) -> Checked:
        """For SQL that passed the guard."""
        if not self.active:
            return Checked(sql)
        try:
            return self._check(sql, dialect)
        except UnsafeSQL:
            raise
        except Exception as e:  # an odd query must not pass unchecked
            raise UnsafeSQL("This query could not be checked. Write it in a simpler way.") from e

    def _check(self, sql: str, dialect: str) -> Checked:
        tree = sqlglot.parse_one(sql, read=dialect)
        if tree.find(exp.Parameter, exp.SessionParameter):
            raise UnsafeSQL("Variables are not allowed here.")
        made = {_low(a.args.get("alias")) for a in tree.find_all(exp.Alias)} | {_low(c) for a in tree.find_all(exp.TableAlias) for c in a.args.get("columns") or ()}
        for c in tree.find_all(exp.Column):
            if (n := _low(c)) in self.hidden and n not in made:
                raise UnsafeSQL(f"The column {c.name} is not in the schema. Use only the columns listed there.")
        wrapped, used = False, set()
        for t in list(tree.find_all(exp.Table)):
            if not isinstance(t.this, exp.Identifier) or (not t.args.get("db") and _is_cte(t, t.name, dialect)):
                continue
            full = f"{t.db or self.default}.{t.name}"
            used.add(full.lower())
            cols = self._columns(full) or {}
            if all(lv < EXCLUDE for lv in cols.values()):
                continue
            keep = [exp.column(exp.to_identifier(c, quoted=True)) for c, lv in cols.items() if lv < EXCLUDE]
            if not keep:
                raise UnsafeSQL(f"The table {t.name} has no columns that may be used here.")
            inner = t.copy()
            moved = {k: inner.args.pop(k) for k in ("alias", "joins", "pivots", "laterals") if inner.args.get(k)}
            alias = moved.pop("alias", None) or exp.TableAlias(this=t.this.copy())
            t.replace(exp.Subquery(this=exp.Select(expressions=keep).from_(inner), alias=alias, **{
                k: [x.copy() for x in v] for k, v in moved.items()}))
            wrapped = True
        if wrapped:
            for c in tree.find_all(exp.Column):
                if c.args.get("db"):
                    c.set("db", None)
                    c.set("catalog", None)
        run = tree.sql(dialect=dialect) if wrapped else sql
        if not self.marked:
            return Checked(run)
        # read again: after the exchange some nodes could still point at their old place
        rel = _Reader(self._base, dialect, self.routines).query(sqlglot.parse_one(run, read=dialect))
        unread = sorted(u.split(".", 1)[-1] for u in self.unread if u.lower() in used)
        note = f" DataMyna could not read how the view {', '.join(unread)} is built; mark its columns with pii: none if they are not personal." if unread else ""
        return Checked(run, rel, note)

    # ── MongoDB ───────────────────────────────────────────────────────────

    def check_pipeline(self, query: str) -> Checked:
        """For a pipeline that passed the guard."""
        if not self.active:
            return Checked(query)
        spec = json.loads(query)
        reader = self
        if spec.get("database"):
            reader = copy(self)  # this object is shared between questions
            reader.default = spec["database"]
        stages, bad = reader._pipeline(spec["collection"], spec.get("pipeline") or [], set())
        if not self.marked:
            return Checked(json.dumps({**spec, "pipeline": stages}))
        names = [(p, MASK) for p in bad]
        return _Fields(json.dumps({**spec, "pipeline": stages}), _Rel(names))

    def _fields(self, collection: str) -> tuple[list[dict], list[str], set[str]]:
        """(stages that leave only what the AI may see, the excluded paths, the masked paths)"""
        cols = self._columns(f"{self.default}.{collection}") or self._columns(collection)
        if cols is None:
            raise UnsafeSQL(f"The collection {collection} is not in the schema.")
        gone, seen = _outermost(c for c, lv in cols.items() if lv == EXCLUDE), _outermost(c for c, lv in cols.items() if lv < EXCLUDE)
        if not seen:
            raise UnsafeSQL(f"The collection {collection} has no fields that may be used here.")
        keep: dict = {c: 1 for c in seen}
        if "_id" not in seen:
            keep["_id"] = 0
        stages = [{"$project": keep}]
        if inside := [g for g in gone if g != "_id" and _hits(g, set(seen))]:
            stages.append({"$unset": inside})
        return stages, gone, {c for c, lv in cols.items() if lv == MASK}

    def _pipeline(self, collection: str, pipeline: list, lets: set[str]) -> tuple[list, set[str]]:
        stages, gone, bad = self._fields(collection)
        more, bad = self._stages(pipeline, bad, gone, lets)
        return stages + more, bad

    def _stages(self, pipeline: list, bad: set[str], gone: list[str], lets: set[str]) -> tuple[list, set[str]]:
        """The stages to run, and the paths that hold masked values after them ("" is everything)."""
        out, bad = [], set(bad)
        for stage in pipeline:
            [(op, v)] = stage.items()
            if op not in ("$lookup", "$graphLookup", "$facet") and (hit := _mentions_path(v, gone)):
                raise UnsafeSQL(f"The field {hit} is not in the schema. Use only the fields listed there.")

            def made(e) -> bool:
                return _uses(e, bad, lets)  # noqa: B023

            if op in ("$project", "$addFields", "$set"):
                new, picks = set(), op == "$project" and any(x not in (0, False) for k, x in v.items() if k != "_id")
                over = set()
                for path, e in _leaves(v):
                    if e in (0, False) and not isinstance(e, (dict, list)) and op == "$project":
                        continue
                    if op == "$project" and (e is True or (isinstance(e, (int, float)) and e)):
                        new |= {b for b in bad if not b or _hits(path, {b})}
                        continue
                    over.add(path)
                    if made(e):
                        new.add(path)
                kept = {b for b in bad if b == "_id" or b.startswith("_id.")} if picks and v.get("_id", 1) else set() if picks else bad
                bad = new | {b for b in kept if b not in over}
            elif op == "$group" or op == "$bucket" or op == "$bucketAuto":
                fields = {**(v if op == "$group" else {**(v.get("output") or {}), "_id": v.get("groupBy")})}
                bad = {k for k, e in fields.items() if made(e)}
            elif op == "$sortByCount":
                bad = {"_id"} if made(v) else set()
            elif op == "$count":
                bad = set()
            elif op in ("$replaceRoot", "$replaceWith"):
                root = v["newRoot"] if op == "$replaceRoot" else v
                if isinstance(root, dict) and not any(k.startswith("$") for k in root):
                    bad = {p for p, e in _leaves(root) if made(e)}
                else:
                    bad = {""} if made(root) else set()
            elif op == "$facet":
                parts = {name: self._stages(sub, bad, gone, lets) for name, sub in v.items()}
                v = {name: sub for name, (sub, _) in parts.items()}
                bad = {f"{name}.{b}" if b else name for name, (_, found) in parts.items() for b in found}
            elif op in ("$lookup", "$graphLookup"):
                v, found = self._lookup(op, v, gone, made)
                bad |= found
            elif op in ("$setWindowFields", "$fill", "$densify"):
                bad |= {k for k, e in (v.get("output") or {}).items() if made(e)}
            out.append({op: v})
        return out, bad

    def _lookup(self, op: str, v: dict, gone: list[str], made) -> tuple[dict, set[str]]:
        as_ = v.get("as") or ""
        if not v.get("from"):  # reads no collection ($documents)
            raise UnsafeSQL(f"{op} needs a collection.")
        stages, theirs, masked = self._fields(v["from"])
        for k, side in (("localField", gone), ("foreignField", theirs), ("connectFromField", theirs), ("connectToField", theirs)):
            if v.get(k) and _hits(v[k], set(side)):
                raise UnsafeSQL(f"The field {v[k]} is not in the schema. Use only the fields listed there.")
        if hit := _mentions_path([v.get("let"), v.get("startWith")], gone) or _mentions_path(v.get("restrictSearchWithMatch"), theirs):
            raise UnsafeSQL(f"The field {hit} is not in the schema. Use only the fields listed there.")
        if op == "$graphLookup":
            # It has no pipeline to put the first stages in, and what it finds is a list inside the document.
            if theirs:
                raise UnsafeSQL(f"$graphLookup cannot read {v['from']}. Use $lookup.")
            return v, {f"{as_}.{m}" for m in masked}
        lets = {k for k, e in (v.get("let") or {}).items() if made(e)}
        more, found = self._stages(v.get("pipeline") or [], masked, theirs, lets)
        return {**v, "pipeline": stages + more}, {f"{as_}.{f}" if f else as_ for f in found}


class _Fields(Checked):
    def flags(self, columns: list[str]) -> list[bool]:
        """A field that holds a personal one somewhere inside is covered as a whole."""
        bad = {c for c, _ in self.result.cols}
        return [bool(bad) and ("" in bad or any(b == c or b.startswith(f"{c}.") for b in bad)) for c in columns]


def _outermost(paths) -> list[str]:
    """MongoDB refuses a.b beside a."""
    paths = sorted(set(paths))
    return [p for p in paths if not any(p.startswith(f"{q}.") for q in paths)]


def _hits(path: str, others: set[str]) -> str | None:
    """One of the others that is this path, is inside it, or holds it."""
    return next((o for o in others if not o or o == path or o.startswith(f"{path}.") or path.startswith(f"{o}.")), None)


def _leaves(spec: dict, prefix: str = ""):
    for k, e in spec.items():
        if isinstance(e, dict) and e and not any(x.startswith("$") for x in e):
            yield from _leaves(e, f"{prefix}{k}.")
        else:
            yield f"{prefix}{k}", e


def _refs(e):
    """The paths an expression reads: "a.b", "" for the whole document, "$$name" for a variable."""
    if isinstance(e, str) and e.startswith("$$"):
        name, _, rest = e[2:].partition(".")
        yield rest if name in ("ROOT", "CURRENT") else f"$${name}"
    elif isinstance(e, str) and e.startswith("$"):
        yield e[1:]
    elif isinstance(e, dict):
        for k, v in e.items():
            if k == "$literal":
                continue
            if k == "$getField":
                name = v.get("field") if isinstance(v, dict) and "field" in v else v
                yield name if isinstance(name, str) and not name.startswith("$") else ""
            yield from _refs(v)
    elif isinstance(e, list):
        for v in e:
            yield from _refs(v)


def _uses(e, bad: set[str], lets: set[str]) -> bool:
    if isinstance(e, dict) and len(e) == 1 and next(iter(e)) in ("$size", "$count"):  # how many
        return False
    return any(r[2:] in lets if r.startswith("$$") else bool(bad) if not r else bool(_hits(r, bad)) for r in _refs(e))


def _mentions_path(node, gone: list[str]) -> str | None:
    """An excluded path that is read, filtered or asked for here. The database has it no more by then; this only says so."""
    if not gone or node is None:
        return None
    hits = set(gone)

    def walk(n):
        if isinstance(n, dict):
            for k, v in n.items():
                if not k.startswith("$") and any(k == g or k.startswith(f"{g}.") for g in hits) and v not in (0, False):
                    yield k
                yield from walk(v)
        elif isinstance(n, list):
            for v in n:
                yield from walk(v)
        elif isinstance(n, str) and n.startswith("$"):
            yield from (r for r in _refs(n) if any(r == g or r.startswith(f"{g}.") for g in hits))
    return next(walk(node), None)


# ── what the marks of a source are ────────────────────────────────────────


def marks(cat: dict, live: list[Table], default_schema: str, definitions=None, dialect: str = "", routines=None) -> Personal:
    """cat: the business context. definitions() -> {"schema.view": its SELECT, or None}. Only asked when it matters."""
    specs = {(k if "." in k and not any(t.name == k and t.schema == default_schema for t in live) else f"{default_schema}.{k}"): v or {} for k, v in cat["tables"].items()}
    known, sure = {}, {}
    for t in live:
        cols = (specs.get(t.id) or {}).get("columns") or {}
        # What the business context leaves out is not for the AI.
        known[t.id] = {c.name: level(cols[c.name]) if c.name in cols else EXCLUDE if cols else CLEAN for c in t.columns}
        if t.kind == "collection":  # a field that this sample of documents did not have
            known[t.id].update({c: level(s) for c, s in cols.items() if c not in known[t.id]})
        sure[t.id] = {c for c, s in cols.items() if (s or {}).get("pii")}
    unread: set[str] = set()
    views = [t for t in live if t.kind == "view"]
    marked = any(level(s) for spec in specs.values() for s in (spec.get("columns") or {}).values())
    if marked and dialect and any(v.id in specs for v in views):
        found = definitions() if definitions else {}
        done: dict[str, dict[str, int]] = {}
        real = {t.lower(): t for t in known}

        def of(t: exp.Table) -> _Rel:
            name = real.get(f"{t.db or default_schema}.{t.name}".lower())
            if name is None:
                raise LookupError(t.name)
            return _Rel([(c.lower(), lv) for c, lv in follow(name).items()])

        def follow(name: str) -> dict[str, int]:
            if name not in done:
                done[name] = known[name]
                view = next((v for v in views if v.id == name), None)
                if view:
                    try:
                        rel = _Reader(of, dialect).query(_select(found[name], dialect))
                        if rel.open or len(rel.cols) != len(view.columns):
                            raise LookupError(name)
                        traced = [lv for _, lv in rel.cols]
                    except Exception:  # not readable for this login, or too unusual
                        unread.add(name)
                        traced = [MASK] * len(view.columns)
                    done[name] = {c.name: known[name][c.name] if c.name in sure[name] else max(known[name][c.name], lv) for c, lv in zip(view.columns, traced)}
            return done[name]

        known = {name: follow(name) for name in known}
    used = {t: known[t] for t in known if t in specs}
    asked = set()
    if marked and routines:
        said = json.dumps(cat.get("metrics") or {}, default=str).lower() + json.dumps(cat.get("rules") or [], default=str).lower()
        asked = {r.lower() for r in routines() if not re.search(rf"(?<!\w){re.escape(r.lower())}(?!\w)", said)}  # named there: the person trusts it
    return Personal(used, default_schema, asked, unread & set(used), marked)


def _select(text: str, dialect: str):
    tree = sqlglot.parse_one(text, read=dialect)
    if not isinstance(tree, exp.Create):
        return tree
    return tree.expression  # create view v (a, b) as ...: compared by position, so the names do not matter


def with_marks(cat: dict, p: Personal) -> dict:
    """The business context as the AI may read it: views with the marks they inherit, nothing that names an excluded column."""
    tables = {}
    for key, spec in cat["tables"].items():
        cols = p._columns(key) if "." in key else None
        cols = cols or p._columns(f"{p.default}.{key}") or {}
        spec = spec or {}
        tables[key] = {**spec, "columns": {c: ({**(s or {}), "pii": "mask" if cols[c] == MASK else "exclude"} if cols.get(c) else s)
                                           for c, s in (spec.get("columns") or {}).items()}}
    for spec in tables.values():
        for c, s in spec["columns"].items():
            t, _, target = str((s or {}).get("joins") or "").rpartition(".")
            if t in tables and level(tables[t]["columns"].get(target)) == EXCLUDE:
                spec["columns"][c] = {k: v for k, v in s.items() if k != "joins"}
    out = {**cat, "tables": tables}
    if isinstance(cat.get("metrics"), dict):
        out["metrics"] = {k: m for k, m in cat["metrics"].items() if not p.mentions((m or {}).get("sql") if isinstance(m, dict) else m)}
    if isinstance(cat.get("verified_queries"), list):
        out["verified_queries"] = [v for v in cat["verified_queries"] if not (isinstance(v, dict) and p.mentions(v.get("sql")))]
    return out


# ── error texts ───────────────────────────────────────────────────────────


def without_values(error: str, known: str, names: set[str] = frozenset()) -> str:
    """A database's error text without the data values it quotes. Kept is what the AI has already: words of its query
    (`known`) and the names of tables and columns."""
    low, names = known.lower(), {n.lower() for n in names}

    def had(text: str) -> bool:
        t = text.strip().lower()
        return bool(t) and (t in names or t.split(".")[-1] in names or re.search(rf"(?<!\w){re.escape(t)}(?!\w)", low) is not None)

    text = error.split(", full error:")[0]
    for q in "\"'`":
        parts = re.split(rf"((?<!\w){q}.*?{q}(?!\w))", text, flags=re.S)
        for i, part in enumerate(parts):
            if i % 2:
                parts[i] = part if had(part[1:-1]) else f"{q}...{q}"
            elif at := re.search(rf"(?<!\w){q}|{q}(?!\w)", part):  # a quote on its own: nobody can tell where the value ends
                parts[i:] = [part[:at.start()] + "..."]
                break
        text = "".join(parts)
    return re.sub(r"(?<![\w.])-?\d[\d.,:+-]*(?![\w])", lambda m: m[0] if had(m[0].rstrip(".,:")) else "...", text)
