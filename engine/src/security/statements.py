"""Statements a person wrote in the SQL Editor: where each one starts and ends, and what it would change.

Used only for the editor. The read-only guard (sql_guard.py) still decides what counts as a read; everything it
refuses is a change, and inspect() says which kind, or refuses it for good. AI-written SQL never comes here.

inspect() is not a sandbox: the database's own permissions decide what a login may do. It keeps out commands that
end the transaction the app relies on, and those that reach files, programs or other servers."""
import re
from dataclasses import dataclass, field
from functools import cache

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.tokens import TokenType

from security.sql_guard import UnsafeSQL


@dataclass
class Statement:
    text: str
    start: int  # places in the whole text
    end: int


@dataclass
class Change:
    kind: str                     # "UPDATE", "DROP TABLE"
    tables: list[str] = field(default_factory=list)
    strong: bool = False          # ask twice
    why: str = ""
    structure: bool = False       # not only rows: tables, views, permissions... or unknown


@cache
def _tokenizer(dialect: str):
    """sqlglot reads the rest of a command it does not know (CALL, DO) as one string, up to the next semicolon,
    even one inside quotes. Without COMMANDS it reads real tokens."""
    d = Dialect.get_or_raise(dialect)
    return type("Tokenizer", (type(d).tokenizer_class,), {"COMMANDS": set()})(dialect=d)


def tokens(sql: str, dialect: str) -> list:
    try:
        return _tokenizer(dialect).tokenize(sql)
    except sqlglot.errors.SqlglotError as e:
        raise UnsafeSQL("A quote or comment in this text is not closed.") from e


_ROUTINES = {"PROCEDURE", "PROC", "FUNCTION", "TRIGGER", "EVENT", "PACKAGE"}
_CLOSES_NO_BLOCK = {"IF", "LOOP", "WHILE", "REPEAT", "FOR"}  # END IF


def _word(t) -> str:
    """The first word of a token (some are two: "LOCK TABLES")."""
    return "" if t.token_type in (TokenType.STRING, TokenType.IDENTIFIER) else (t.text.upper().split() or [""])[0]


def split(sql: str, dialect: str) -> list[Statement]:
    """Semicolons in strings, comments, $$ bodies and BEGIN ... END blocks do not split. T-SQL also ends at GO, and
    there a routine or a DECLARE goes on to the end of its batch."""
    out: list[Statement] = []
    now: list = []
    depth = 0

    def close(limit: int):
        nonlocal now, depth
        if now:
            start, end = now[0].start, now[-1].end + 1
            if dialect == "mysql" and "/*" in sql[end:limit]:  # the server may run it: inspect() has to see it
                end = limit
            out.append(Statement(sql[start:end].rstrip(), start, start + len(sql[start:end].rstrip())))
        now, depth = [], 0

    toks = tokens(sql, dialect)
    for i, t in enumerate(toks):
        word, last = _word(t), _word(toks[i - 1]) if i else ""
        if dialect == "tsql" and word == "GO":
            line = sql[sql.rfind("\n", 0, t.start) + 1:].split("\n", 1)[0]
            if re.fullmatch(r"\s*GO\s*(--.*)?", line, re.I):
                close(t.start)
                continue
            if re.fullmatch(r"\s*GO\s+\d+\s*", line, re.I):
                raise UnsafeSQL("GO with a number is not supported. Run the statement again instead.")
        first = [_word(x) for x in now[:12]]
        routine = first[:1] in (["CREATE"], ["ALTER"]) and not _ROUTINES.isdisjoint(first)
        batch = dialect == "tsql" and (routine or first[:1] == ["DECLARE"])
        if t.token_type == TokenType.SEMICOLON and not depth and not batch:
            close(t.start)
            continue
        if not now and t.token_type == TokenType.SEMICOLON:
            continue
        if routine or dialect == "tsql":
            following = _word(toks[i + 1]) if i + 1 < len(toks) else ""
            if (word == "BEGIN" and following not in ("TRAN", "TRANSACTION")) or (word == "CASE" and last != "END"):
                depth += 1
            elif word == "END" and following not in _CLOSES_NO_BLOCK:
                depth = max(0, depth - 1)
        now.append(t)
    while now and now[-1].token_type == TokenType.SEMICOLON:  # the end of a batch
        now.pop()
    close(len(sql))
    return out


# ── what stays blocked ───────────────────────────────────────────────────────────────────────────────────

_TX = "Each run is one transaction that DataMyna starts and ends itself."
_OWN = "Every run has its own connection, so this would have no effect."
_FILES = "Commands that reach files, programs or other servers are blocked."
_DYNAMIC = "SQL inside a string cannot be checked. Write the statement itself."
_FIRST = {
    **dict.fromkeys(("COMMIT", "ROLLBACK", "BEGIN", "START", "SAVEPOINT", "SAVE", "RELEASE", "END", "ABORT", "XA"), _TX),
    **dict.fromkeys(("SET", "RESET", "USE", "LOCK", "UNLOCK", "DISCARD", "LISTEN", "UNLISTEN", "HANDLER", "CHECKPOINT"), _OWN),
    **dict.fromkeys(("COPY", "LOAD", "BULK", "BACKUP", "RESTORE", "INSTALL", "UNINSTALL", "ATTACH", "DETACH", "IMPORT", "EXPORT", "SOURCE"), _FILES),
    **dict.fromkeys(("SHUTDOWN", "KILL", "RECONFIGURE", "DBCC", "RESTART", "CLONE", "PURGE", "CHANGE"), "Commands that control the server are blocked."),
    **dict.fromkeys(("PREPARE", "DEALLOCATE"), _DYNAMIC),
    "DELIMITER": "DELIMITER is not needed here: a routine is read up to the END of its BEGIN.",
}
_ANYWHERE = [(re.compile(p, re.I), why) for p, why in (
    (r"\bxp_\w+|\bsp_oa\w+|\bopen(rowset|query|datasource)\b|\bbulk insert\b|\binto (out|dump)file\b|\bload (data|xml|local|index)\b"
     r"|\bload_file\b|\bsys_(exec|eval)\b|\b(pg_read|pg_ls|pg_file|pg_stat_file|pg_logdir)\w*|\blo_(im|ex)port\b|\bdblink\w*"
     r"|\bcopy\b[^;]*?\b(from|to) (program\b|')", _FILES),
    (r"\bsp_(configure|addlinkedserver|addextendedproc)\b|\balter system\b", "Commands that control the server are blocked."),
    (r"\bsp_executesql\b", _DYNAMIC))]
_TSQL_ANYWHERE = [(re.compile(p, re.I), why) for p, why in (
    (r"\b(commit|rollback)\b|\b(begin|save) (distributed )?tran(saction)?\b", _TX),
    (r"\bexec(ute)? ?(\(|@)", _DYNAMIC), (r"\bshutdown\b", "Commands that control the server are blocked."))]


def _plain(sql: str, toks: list, inside: bool) -> str:
    """The statement without comments and without data: one space between tokens. inside: also what is in strings,
    for statements whose strings are code."""
    out = []
    for t in toks:
        if t.token_type == TokenType.HEREDOC_STRING:
            out.append(re.sub(r"--[^\n]*|/\*.*?\*/|\s+", " ", t.text, flags=re.S))
        elif t.token_type != TokenType.IDENTIFIER and "'" in sql[t.start:t.end + 1]:
            out.append(re.sub(r"\s+", " ", t.text) if inside else "'")
        elif t.token_type == TokenType.STRING:  # MySQL: "text"
            out.append(t.text if inside else "'")
        else:
            out.append(" ".join(t.text.split()))
    return " ".join(out)


def _refuse(sql: str, dialect: str, toks: list) -> None:
    first = _word(toks[0])
    second = _word(toks[1]) if len(toks) > 1 else ""
    if dialect == "mysql":
        at = 0
        for t in [*toks, None]:  # the server runs what is in /*! ... */, and the parser takes it for a comment
            if re.search(r"/\*M?!", sql[at:t.start if t else len(sql)]):
                raise UnsafeSQL("Comments that the server runs (/*! ... */) are not allowed. Write the statement without them.")
            at = t.end + 1 if t else at
    if first in _FIRST and not (dialect == "tsql" and (first, second) == ("SET", "IDENTITY_INSERT")):
        raise UnsafeSQL(f"{first} is not allowed. {_FIRST[first]}")
    if first == "EXECUTE" and dialect != "tsql":
        raise UnsafeSQL(f"EXECUTE is not allowed. {_DYNAMIC}")
    inside = first in ("DO", "EXEC", "EXECUTE", "DECLARE", "IF", "WHILE") or (
        first in ("CREATE", "ALTER") and not _ROUTINES.isdisjoint(_word(t) for t in toks[:12]))
    text = _plain(sql, toks, inside)
    for rule, why in _ANYWHERE:
        if m := rule.search(text):
            raise UnsafeSQL(f"Not allowed: {m[0].strip(' (')[:40]}. {why}")
    if dialect == "tsql":  # no semicolon is needed there, so these can follow any statement
        words = _plain(sql, [t for t in toks if t.token_type != TokenType.IDENTIFIER], False)
        for rule, why in _TSQL_ANYWHERE:
            if m := rule.search(words):
                raise UnsafeSQL(f"Not allowed: {m[0].strip(' (@').upper()}. {why}")


# Loaded files: only what makes, changes or removes tables, views and rows. DuckDB itself is locked too (adapters/files.py).
_DUCKDB_FIRST = {"INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "CREATE", "ALTER", "DROP", "COMMENT", "WITH", "SELECT", "FROM"}
_DUCKDB_OBJECTS = {"TABLE", "VIEW", "INDEX"}
_DUCKDB_FUNCTIONS = re.compile(r"\b(read_\w+|\w+_scan|glob|sniff_csv|parquet_\w+|which_secret|duckdb_secrets|getenv) ?\(", re.I)


def _refuse_duckdb(sql: str, toks: list) -> None:
    words = [_word(t) for t in toks]
    if words[0] not in _DUCKDB_FIRST:
        raise UnsafeSQL(f"{words[0] or toks[0].text} is not allowed for loaded files.")
    if words[0] in ("CREATE", "ALTER", "DROP"):
        what = next((w for w in words[1:] if w not in ("OR", "REPLACE", "UNIQUE")), "")
        if what not in _DUCKDB_OBJECTS:
            raise UnsafeSQL(f"{words[0]} {what} is not allowed for loaded files. Only tables, views and indexes can be made here.")
    if m := _DUCKDB_FUNCTIONS.search(_plain(sql, toks, False)):
        raise UnsafeSQL(f"Not allowed: {m[1]}. {_FILES}")


# ── what a change does ───────────────────────────────────────────────────────────────────────────────────

_ROWS = (exp.Insert, exp.Update, exp.Delete, exp.Merge)
_UNSURE = "DataMyna cannot tell what this does."


def _names(node) -> list[str]:
    return [node.name] if isinstance(node, exp.Table) else [t.name for t in node.find_all(exp.Table)][:1] if node else []


def _targets(node) -> list[str]:
    if isinstance(node, exp.TruncateTable):
        return [n for t in node.expressions for n in _names(t)]
    if isinstance(node, exp.Delete) and node.args.get("tables"):
        return [n for t in node.args["tables"] for n in _names(t)]
    if isinstance(node, exp.Drop) and node.args.get("tables"):
        return [n for t in node.args["tables"] for n in _names(t)]
    return _names(node.this) if isinstance(node.this, exp.Expression) else []


def _every_row(node) -> bool:
    where = node.args.get("where")
    return not where or not where.find(exp.Column)


def inspect(sql: str, dialect: str) -> Change:
    """What this one statement would change. Raises UnsafeSQL for what is never allowed."""
    toks = tokens(sql, dialect)
    _refuse(sql, dialect, toks)
    if dialect == "duckdb":
        _refuse_duckdb(sql, toks)
    first = _word(toks[0]) or toks[0].text.upper()
    try:
        trees = [t for t in sqlglot.parse(sql, read=dialect) if t is not None]
    except sqlglot.errors.SqlglotError:
        trees = []
    tree = trees[0] if len(trees) == 1 else None
    if dialect == "duckdb" and tree and (other := [t for t in tree.find_all(exp.Table) if t.catalog or t.db.lower() not in ("", "main")]):
        raise UnsafeSQL(f"Not allowed: {other[0].sql('duckdb')}. A loaded file source has only its own tables.")
    if tree is None or isinstance(tree, (exp.Command, exp.Execute, exp.IfBlock)) or tree.find(exp.Command):
        if first == "REPLACE":  # INSERT, for a parser that does not know it
            return Change("REPLACE")
        if first == "SET":
            return Change("SET IDENTITY_INSERT")
        return Change(first, strong=True, structure=True, why="Runs code that DataMyna cannot check." if first in ("DO", "CALL", "EXEC", "EXECUTE")
                      else _UNSURE)

    kind = first if first != "WITH" else tree.key.upper()
    if isinstance(tree, (exp.Drop, exp.Create, exp.Alter)):
        kind = f"{first} {str(tree.args.get('kind') or '').upper()}".strip()
    found = list(tree.find_all(*_ROWS, exp.Drop, exp.Alter, exp.TruncateTable))
    change = Change(kind, structure=not isinstance(tree, (*_ROWS, exp.Query)) or tree.find(exp.Into) is not None)
    if isinstance(tree, exp.Create):
        change.tables = _targets(tree)
        if tree.args.get("replace") and kind.endswith("TABLE"):
            change.strong, change.why = True, "Removes the old table with its rows."
        if not _ROUTINES.isdisjoint(kind.split()):
            return change  # what is in its body runs later
    if isinstance(tree, exp.Comment):
        change.tables = [tree.this.table] if isinstance(tree.this, exp.Column) else _targets(tree)
    for node in found:
        change.tables += [t for t in _targets(node) if t not in change.tables]
        why = ("Has no condition, so it changes every row." if isinstance(node, exp.Update) and _every_row(node)
               else "Has no condition, so it deletes every row." if isinstance(node, exp.Delete) and _every_row(node)
               else "Deletes every row." if isinstance(node, exp.TruncateTable)
               else "Removes it for good, with everything in it." if isinstance(node, exp.Drop)
               else "Changes how the table is built, which can lose data." if isinstance(node, exp.Alter) else "")
        if why and not change.strong:
            change.strong, change.why = True, why
    return change


def renamed(sql: str, dialect: str) -> tuple[str, str, str] | None:
    """(table, column or "", new name) for ALTER ... RENAME."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.SqlglotError:
        return None
    [act, *_] = (tree.args.get("actions") if isinstance(tree, exp.Alter) else None) or [None]
    if isinstance(act, exp.RenameColumn):
        return tree.this.name, act.this.name, act.args["to"].name
    if isinstance(act, exp.AlterRename):
        to = next((o for o in tree.args.get("options") or [] if isinstance(o, exp.ToTableProperty)), None)  # RENAME a TO b, without COLUMN
        return (tree.this.name, act.this.name, to.this.name) if to else (tree.this.name, "", act.this.name)
    return None


_ALL_DATABASES = "This reaches every database on the server. Name one database."


def databases_named(sql: str, dialect: str, known: list[str]) -> list[str]:
    """The databases that a change names, spelled as the server lists them (known). One that is not known is
    returned as written. PostgreSQL cannot reach another database from a statement, except to alter it as a whole."""
    toks = tokens(sql, dialect)
    folded = {k.lower(): k for k in known}
    listed = lambda n: n if n in known else folded.get(n.lower())  # noqa: E731
    found: list[str] = []
    whole = {"DATABASE", "SCHEMA"} if dialect == "mysql" else {"DATABASE"}
    for i, t in enumerate(toks):  # DROP DATABASE IF EXISTS a, b
        if _word(t) in whole:
            rest = [x for x in toks[i + 1:] if _word(x) not in ("IF", "NOT", "EXISTS")]
            while rest and (name := listed(rest[0].text)):
                found.append(name)
                rest = rest[2:] if len(rest) > 1 and rest[1].token_type == TokenType.COMMA else []
    if dialect == "postgres":
        return found
    try:
        trees = [t for t in sqlglot.parse(sql, read=dialect) if t is not None]
    except sqlglot.errors.SqlglotError:
        trees = []
    known_to_parser = len(trees) == 1 and isinstance(trees[0], (*_ROWS, exp.Query, exp.TruncateTable, exp.Drop, exp.Alter, exp.Create)) \
        and not trees[0].find(exp.Command) and _ROUTINES.isdisjoint(_word(t) for t in toks[:12])
    if known_to_parser:
        for t in trees[0].find_all(exp.Table):
            if dialect == "tsql" and isinstance(t.this, exp.Dot):
                raise UnsafeSQL(f"Not allowed: a table on another server. {_FILES}")
            name = t.catalog if dialect == "tsql" else t.db
            if name:
                found.append(listed(name) or name)
        for dot in trees[0].find_all(exp.Dot):  # a function there can change data too
            if name := listed(dot.this.name):
                found.append(name)
        return found
    i = 0
    while i < len(toks):  # a.b.c in text that the parser does not read
        first, dots = toks[i], 0
        while i + 1 < len(toks) and toks[i + 1].token_type == TokenType.DOT:
            dots += 1
            i += 1 if i + 2 < len(toks) and toks[i + 2].token_type == TokenType.DOT else 2  # a..b
        i += 1
        if dialect == "mysql" and dots and first.token_type == TokenType.STAR:
            raise UnsafeSQL(_ALL_DATABASES)
        if dialect == "tsql" and dots > 2:
            raise UnsafeSQL(f"Not allowed: a name with four parts. {_FILES}")
        if dots >= (2 if dialect == "tsql" else 1) and (name := listed(first.text)):
            found.append(name)
    return found


# SQL Server's own procedures that only show something. Not sp_spaceused: it can update the numbers it shows.
_SHOW_PROCEDURES = ("sp_help", "sp_helptext", "sp_helpindex", "sp_helpconstraint", "sp_helpdb", "sp_columns", "sp_tables", "sp_pkeys", "sp_fkeys",
                    "sp_statistics", "sp_databases", "sp_stored_procedures", "sp_who")
_ARGUMENT = r"(@ ?\w+ = )?('|\w+)"
_SHOW_PROCEDURE = re.compile(rf"(exec(ute)? )?(sys \. )?({'|'.join(_SHOW_PROCEDURES)})( {_ARGUMENT}( , {_ARGUMENT})*)?", re.I)
_EXPLAIN = re.compile(r"explain( (analyze|verbose|extended|partitions|format = \w+))*( \( [\w ,]+ \))? $", re.I)
_DESCRIBE = re.compile(r"(describe|desc|explain) \w+( \. \w+)?( \w+)?", re.I)


def only_shows(sql: str, dialect: str) -> str | None:
    """For SHOW, DESCRIBE, EXPLAIN and a few procedures of SQL Server that surely change nothing: the query that is
    explained, which the read-only guard still has to check, or "" without one. None: anything else. It must run on a
    read-only connection all the same."""
    toks = tokens(sql, dialect)
    try:
        _refuse(sql, dialect, toks)
    except UnsafeSQL:
        return None
    text = _plain(sql, toks, False)
    if dialect == "tsql":
        return "" if _SHOW_PROCEDURE.fullmatch(text) else None
    if _word(toks[0]) == "SHOW":
        return ""
    query = next((t for t in toks if _word(t) in ("SELECT", "WITH")), None)
    if query and _EXPLAIN.fullmatch(_plain(sql, toks[:toks.index(query)], False) + " "):
        return sql[query.start:]
    return "" if dialect != "postgres" and _DESCRIBE.fullmatch(text) else None


def misspelled_read(sql: str, dialect: str) -> bool:
    """For text that the parser cannot read: does it start like a query, with nothing in it that changes data?"""
    words = [_word(t) for t in tokens(sql, dialect)]
    return words[:1] in (["SELECT"], ["WITH"]) and {"INSERT", "UPDATE", "DELETE", "MERGE", "INTO"}.isdisjoint(words)


def comments_kept(before: str, after: str, dialect: str) -> bool:
    def said(sql):
        return sorted(" ".join(c.split()) for t in tokens(sql, dialect) for c in t.comments)
    return said(before) == said(after)
