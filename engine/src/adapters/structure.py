"""How a table, view or routine is built, read from the database's own catalog, for the SQL Editor's tree, its
Structure tab and row editing."""
import re

from adapters.base import SqlAdapter
from domain.errors import ConnectorError, NotFound


_SELF = "\0"  # stands for the table's own name


def _read(a: SqlAdapter, fn):
    if a.connector == "files":
        with a._open() as conn:
            return fn(lambda sql, *args: [dict(zip([d[0] for d in r.description], row)) for r in [conn.execute(sql, args)] for row in r.fetchall()])
    conn = a.open(readonly=True, timeout_ms=30_000)
    try:
        cur = conn.cursor()

        def rows(sql, *args):
            cur.execute(sql, args)
            return cur.fetchall()
        return fn(rows)
    finally:
        conn.close()


def _grouped(rows: list[dict], **extra) -> list[dict]:
    """One entry per name, its columns in order."""
    out: dict[str, dict] = {}
    for r in rows:
        one = out.setdefault(r["name"], {"name": r["name"], "columns": [], **{k: f(r) for k, f in extra.items()}})
        one["columns"].append(r["col"])
        if "references" in extra:
            one["references"].append(r["rcol"])
    return list(out.values())


_FK = {"table": lambda r: r["rtable"], "references": lambda r: []}
_INDEX = {"unique": lambda r: bool(r["uniq"]), "table": lambda r: r["tbl"], "schema": lambda r: r["sch"]}

# ── PostgreSQL ───────────────────────────────────────────────────────────────────────────────────────────

_PG_INDEXES = """
    select n.nspname as sch, t.relname as tbl, i.relname as name, x.indisunique as uniq, pg_get_indexdef(x.indexrelid) as def,
           pg_get_indexdef(x.indexrelid, k.n, true) as col, x.indisprimary as prim,
           exists (select 1 from pg_constraint c where c.conindid = x.indexrelid) as owned
    from pg_index x join pg_class i on i.oid = x.indexrelid join pg_class t on t.oid = x.indrelid
    join pg_namespace n on n.oid = t.relnamespace cross join lateral generate_series(1, x.indnkeyatts) as k(n)
    where {} order by 1, 2, 3, k.n"""


def _pg(rows, schema, name):
    found = rows("""select c.oid, c.relkind as kind from pg_class c join pg_namespace n on n.oid = c.relnamespace
                    where n.nspname = %s and c.relname = %s and c.relkind in ('r','v','m','p','f')""", schema, name)
    if not found:
        raise NotFound("Table")
    oid, view = found[0]["oid"], found[0]["kind"] in ("v", "m")
    columns = rows("""
        select a.attname as name, format_type(a.atttypid, a.atttypmod) as type, not a.attnotnull as nullable,
               pg_get_expr(d.adbin, d.adrelid) as default, coalesce(col_description(a.attrelid, a.attnum), '') as comment,
               case when a.attgenerated <> '' then 'generated' when a.attidentity = 'a' then 'identity always'
                    when a.attidentity = 'd' then 'identity' else '' end as auto
        from pg_attribute a left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
        where a.attrelid = %s and a.attnum > 0 and not a.attisdropped order by a.attnum""", oid)
    cons = rows("""
        select con.conname as name, con.contype as t, pg_get_constraintdef(con.oid) as def, a.attname as col,
               fn.nspname || '.' || fc.relname as rtable, fa.attname as rcol
        from pg_constraint con left join lateral unnest(con.conkey) with ordinality as k(attnum, ord) on true
        left join pg_attribute a on a.attrelid = con.conrelid and a.attnum = k.attnum
        left join pg_class fc on fc.oid = con.confrelid left join pg_namespace fn on fn.oid = fc.relnamespace
        left join pg_attribute fa on fa.attrelid = con.confrelid and fa.attnum = con.confkey[k.ord]
        where con.conrelid = %s and con.contype in ('p','f','u','c') order by con.contype <> 'p', con.conname, k.ord""", oid)
    idx = rows(_PG_INDEXES.format("x.indrelid = %s"), oid)
    out = {"columns": columns, "primaryKey": [c["col"] for c in cons if c["t"] == "p"],
           "foreignKeys": _grouped([c for c in cons if c["t"] == "f"], **_FK), "indexes": _grouped(idx, **_INDEX),
           "checks": list({c["name"]: {"name": c["name"], "definition": c["def"]} for c in cons if c["t"] == "c"}.values())}
    if view:
        text = rows("select pg_get_viewdef(%s::oid, true) as v", oid)[0]["v"]
        return {**out, "create": f"CREATE {'MATERIALIZED ' if found[0]['kind'] == 'm' else ''}VIEW {_SELF} AS\n{text}"}
    return {**out, "constraints": list({c["name"]: c["def"] for c in cons}.items()),
            "after": list({i["name"]: i["def"] for i in idx if not i["owned"]}.values())}


# ── MySQL, MariaDB ───────────────────────────────────────────────────────────────────────────────────────

_MY_INDEXES = """
    select TABLE_SCHEMA as sch, TABLE_NAME as tbl, INDEX_NAME as name, NON_UNIQUE = 0 as uniq, coalesce(COLUMN_NAME, '(expression)') as col
    from information_schema.STATISTICS where TABLE_SCHEMA = %s {} order by TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX"""


def _mysql(rows, schema, name, a):
    columns = rows("""
        select COLUMN_NAME as name, COLUMN_TYPE as type, IS_NULLABLE = 'YES' as nullable, COLUMN_DEFAULT as `default`, COLUMN_COMMENT as comment,
               case when EXTRA like '%%GENERATED%%' and EXTRA not like '%%DEFAULT_GENERATED%%' then 'generated'
                    when EXTRA like '%%auto_increment%%' then 'identity' else '' end as auto
        from information_schema.COLUMNS where TABLE_SCHEMA = %s and TABLE_NAME = %s order by ORDINAL_POSITION""", schema, name)
    if not columns:
        raise NotFound("Table")
    for c in columns:
        c["nullable"] = bool(c["nullable"])
    keys = rows("""
        select CONSTRAINT_NAME as name, COLUMN_NAME as col, concat(REFERENCED_TABLE_SCHEMA, '.', REFERENCED_TABLE_NAME) as rtable,
               REFERENCED_COLUMN_NAME as rcol
        from information_schema.KEY_COLUMN_USAGE where TABLE_SCHEMA = %s and TABLE_NAME = %s order by CONSTRAINT_NAME, ORDINAL_POSITION""",
                schema, name)
    own = rows(f"show create table {a.quoted(schema)}.{a.quoted(name)}")[0]  # also answers for a view
    return {"columns": columns, "primaryKey": [k["col"] for k in keys if k["name"] == "PRIMARY"],
            "foreignKeys": _grouped([k for k in keys if k["rtable"]], **_FK),
            "indexes": _grouped(rows(_MY_INDEXES.format("and TABLE_NAME = %s"), schema, name), **_INDEX), "checks": [],
            "create": (own.get("Create Table") or own.get("Create View") or "")}


# ── SQL Server ───────────────────────────────────────────────────────────────────────────────────────────

_MS_INDEXES = """
    select schema_name(o.schema_id) as sch, o.name as tbl, i.name as name, i.is_unique as uniq, col_name(ic.object_id, ic.column_id) as col,
           i.is_primary_key as prim, i.is_unique_constraint as uc
    from sys.indexes i join sys.objects o on o.object_id = i.object_id and o.is_ms_shipped = 0 and o.type in ('U','V')
    join sys.index_columns ic on ic.object_id = i.object_id and ic.index_id = i.index_id and ic.is_included_column = 0
    where i.name is not null {} order by 1, 2, 3, ic.key_ordinal"""


def _mssql(rows, schema, name):
    from adapters.sqlserver import _type_text
    found = rows("""select object_id as oid, rtrim(type) as t, object_definition(object_id) as def from sys.objects
                    where schema_name(schema_id) = %s and name = %s and type in ('U','V')""", schema, name)
    if not found:
        raise NotFound("Table")
    oid = found[0]["oid"]
    columns = [{"name": r["name"], "type": _type_text(r), "nullable": bool(r["nullable"]), "default": r["def"] or r["comp"],
                "comment": r["comment"] or "", "auto": "generated" if r["comp"] or r["type"] == "timestamp" else "identity always" if r["ident"] else ""}
               for r in rows("""
        select c.name as name, c.max_length as len, c.precision as p, c.scale as s, c.is_nullable as nullable, c.is_identity as ident,
               coalesce(b.name, t.name) as type, dc.definition as def, cc.definition as comp, cast(d.value as nvarchar(4000)) as comment
        from sys.columns c join sys.types t on t.user_type_id = c.user_type_id left join sys.types b on b.user_type_id = c.system_type_id
        left join sys.default_constraints dc on dc.object_id = c.default_object_id
        left join sys.computed_columns cc on cc.object_id = c.object_id and cc.column_id = c.column_id
        left join sys.extended_properties d on d.class = 1 and d.major_id = c.object_id and d.minor_id = c.column_id and d.name = 'MS_Description'
        where c.object_id = %s order by c.column_id""", oid)]
    idx = rows(_MS_INDEXES.format("and i.object_id = %s"), oid)
    fks = _grouped(rows("""
        select f.name as name, col_name(fc.parent_object_id, fc.parent_column_id) as col,
               object_schema_name(fc.referenced_object_id) + '.' + object_name(fc.referenced_object_id) as rtable,
               col_name(fc.referenced_object_id, fc.referenced_column_id) as rcol
        from sys.foreign_keys f join sys.foreign_key_columns fc on fc.constraint_object_id = f.object_id
        where f.parent_object_id = %s order by f.name, fc.constraint_column_id""", oid), **_FK)
    checks = [{"name": r["name"], "definition": f"CHECK {r['def']}"}
              for r in rows("select name, definition as def from sys.check_constraints where parent_object_id = %s", oid)]
    out = {"columns": columns, "primaryKey": [i["col"] for i in idx if i["prim"]], "foreignKeys": fks, "indexes": _grouped(idx, **_INDEX), "checks": checks}
    if found[0]["t"] == "V":
        return {**out, "create": (found[0]["def"] or "")}
    q = lambda names: ", ".join(f"[{n.replace(']', ']]')}]" for n in names)  # noqa: E731
    dotted = lambda t: ".".join(q([p]) for p in t.split(".", 1))  # noqa: E731
    keyed = _grouped([i for i in idx if i["prim"] or i["uc"]], prim=lambda r: r["prim"])
    return {**out, "constraints": [
        *((k["name"], f"{'PRIMARY KEY' if k['prim'] else 'UNIQUE'} ({q(k['columns'])})") for k in keyed),
        *((f["name"], f"FOREIGN KEY ({q(f['columns'])}) REFERENCES {dotted(f['table'])} ({q(f['references'])})") for f in fks),
        *((c["name"], c["definition"]) for c in checks)],
        "after": [f"CREATE {'UNIQUE ' if i['unique'] else ''}INDEX {q([i['name']])} ON {_SELF} ({q(i['columns'])})"
                  for i in _grouped([i for i in idx if not i["prim"] and not i["uc"]], **_INDEX)]}


# ── loaded files ─────────────────────────────────────────────────────────────────────────────────────────


def _duckdb(rows, name):
    own = rows("select sql, false as view from duckdb_tables() where table_name = ? union all "
               "select sql, true from duckdb_views() where view_name = ? and not internal", name, name)
    if not own:
        raise NotFound("Table")
    cons = rows("""select constraint_name as name, constraint_type as t, constraint_text as def, constraint_column_names as cols,
                          referenced_table as rtable, referenced_column_names as rcols from duckdb_constraints() where table_name = ?""", name)
    return {"columns": rows("""select column_name as name, data_type as type, is_nullable as nullable, column_default as "default",
                                      coalesce(comment, '') as comment, '' as auto
                               from duckdb_columns() where table_name = ? order by column_index""", name),
            "primaryKey": [c for k in cons if k["t"] == "PRIMARY KEY" for c in k["cols"]],
            "foreignKeys": [{"name": k["name"], "columns": k["cols"], "table": k["rtable"], "references": k["rcols"]} for k in cons if k["t"] == "FOREIGN KEY"],
            "indexes": [i for i in _duckdb_indexes(rows) if i["table"] == name],
            "checks": [{"name": k["name"], "definition": k["def"]} for k in cons if k["t"] == "CHECK"], "create": own[0]["sql"], "view": own[0]["view"]}


def _duckdb_indexes(rows):
    return [{"name": i["name"], "columns": i["cols"].strip("[]").split(", "), "unique": i["uniq"], "table": i["tbl"], "schema": "main"} for i in rows(
        "select index_name as name, table_name as tbl, is_unique as uniq, expressions as cols from duckdb_indexes() order by table_name, index_name")]


# ── what the editor asks for ─────────────────────────────────────────────────────────────────────────────


def _built(a: SqlAdapter, table: str, s: dict) -> str:
    lines = []
    for c in s["columns"]:
        auto, default = c["auto"], c["default"]
        if a.connector == "sqlserver":
            typed = ("rowversion" if c["type"] == "timestamp" else f"AS {default}") if auto == "generated" else c["type"] + (
                " IDENTITY" if auto else "") + (f" DEFAULT {default}" if default else "")
        else:
            typed = c["type"] + (f" GENERATED ALWAYS AS ({default}) STORED" if auto == "generated"
                                 else f" GENERATED {'ALWAYS' if 'always' in auto else 'BY DEFAULT'} AS IDENTITY" if auto
                                 else f" DEFAULT {default}" if default else "")
        lines.append(f"{a.quoted(c['name'])} {typed}{'' if c['nullable'] or typed.startswith('AS ') else ' NOT NULL'}")
    lines += [f"CONSTRAINT {a.quoted(n)} {d}" for n, d in s["constraints"]]
    return f"CREATE TABLE {table} (\n  " + ",\n  ".join(lines) + "\n)"


def structure(a: SqlAdapter, schema: str, name: str) -> dict:
    """Columns, keys and indexes, and the CREATE statement: the database's own, or one built here (createIsBuilt)."""
    read = {"postgres": lambda rows: _pg(rows, schema, name), "sqlserver": lambda rows: _mssql(rows, schema, name),
            "files": lambda rows: _duckdb(rows, name)}.get(a.connector, lambda rows: _mysql(rows, schema, name, a))
    s = _read(a, read)
    table = f"{a.quoted(schema)}.{a.quoted(name)}"
    built = "create" not in s
    if built:
        create = ";\n\n".join([_built(a, table, s), *(d.replace(_SELF, table) for d in s["after"])]) + ";"
    else:
        create = s["create"].replace(_SELF, table)
    return {**{k: s[k] for k in ("columns", "primaryKey", "foreignKeys", "indexes", "checks")}, "create": create, "createIsBuilt": built,
            "view": bool(s.get("view"))}


def indexes(a: SqlAdapter) -> list[dict]:
    if a.connector == "files":
        return _read(a, _duckdb_indexes)
    if a.connector == "postgres":
        return _read(a, lambda rows: _by_table(rows(_PG_INDEXES.format(
            "n.nspname not in ('pg_catalog', 'information_schema') and n.nspname not like 'pg\\_%%'"))))
    if a.connector == "sqlserver":
        return _read(a, lambda rows: _by_table(rows(_MS_INDEXES.format(""))))
    return _read(a, lambda rows: _by_table(rows(_MY_INDEXES.format(""), a.default_schema())))


def _by_table(rows: list[dict]) -> list[dict]:
    tables: dict[tuple, list] = {}  # MySQL: every table has an index called PRIMARY
    for r in rows:
        tables.setdefault((r["sch"], r["tbl"]), []).append(r)
    return [i for t in tables.values() for i in _grouped(t, **_INDEX)]


def routines(a: SqlAdapter) -> list[dict]:
    """[{id, schema, name, kind, arguments}]. The id is what definition() takes."""
    if a.connector == "files":
        return []
    if a.connector == "postgres":
        return _read(a, lambda rows: rows("""
            select p.oid::text as id, n.nspname as schema, p.proname as name, case p.prokind when 'p' then 'procedure' else 'function' end as kind,
                   pg_get_function_identity_arguments(p.oid) as arguments
            from pg_proc p join pg_namespace n on n.oid = p.pronamespace
            where n.nspname not in ('pg_catalog', 'information_schema') and p.prokind in ('f', 'p')
              and not exists (select 1 from pg_depend d where d.objid = p.oid and d.deptype = 'e') order by 2, 3"""))
    if a.connector == "sqlserver":
        return _read(a, lambda rows: rows("""
            select cast(object_id as varchar(20)) as id, schema_name(schema_id) as [schema], name as name,
                   case when type = 'P' then 'procedure' else 'function' end as kind, '' as arguments
            from sys.objects where type in ('P','FN','IF','TF') and is_ms_shipped = 0 order by 2, 3"""))
    return _read(a, lambda rows: rows("""
        select concat(lower(ROUTINE_TYPE), ':', ROUTINE_NAME) as id, ROUTINE_SCHEMA as `schema`, ROUTINE_NAME as name,
               lower(ROUTINE_TYPE) as kind, '' as arguments
        from information_schema.ROUTINES where ROUTINE_SCHEMA = %s order by ROUTINE_NAME""", a.default_schema()))


def views(a: SqlAdapter) -> dict[str, str]:
    """{"schema.view": how it is built}, for the views whose definition this login may read."""
    sql = {"files": "select 'main' as sch, view_name as name, sql as def from duckdb_views() where not internal",
           "postgres": "select n.nspname as sch, c.relname as name, pg_get_viewdef(c.oid) as def from pg_class c join pg_namespace n "
                       "on n.oid = c.relnamespace where c.relkind in ('v', 'm') and n.nspname not in ('pg_catalog', 'information_schema')",
           "sqlserver": "select schema_name(o.schema_id) as sch, o.name as name, object_definition(o.object_id) as def from sys.objects o "
                        "where o.type = 'V' and o.is_ms_shipped = 0"}.get(
        a.connector, "select TABLE_SCHEMA as sch, TABLE_NAME as name, VIEW_DEFINITION as def from information_schema.VIEWS")
    return {f"{r['sch']}.{r['name']}": r["def"] for r in _read(a, lambda rows: rows(sql)) if r["def"]}


def definition(a: SqlAdapter, routine: str) -> str:
    text = None
    if a.connector in ("postgres", "sqlserver") and re.fullmatch(r"\d{1,18}", routine):
        sql = "select pg_get_functiondef(%s::oid) as d" if a.connector == "postgres" else "select object_definition(%s) as d"
        text = _read(a, lambda rows: rows(sql, int(routine)))[0]["d"]
    elif a.connector in ("mysql", "mariadb"):
        kind, _, name = routine.partition(":")
        if kind in ("function", "procedure"):
            text = _read(a, lambda rows: rows(f"show create {kind} {a.quoted(name)}"))[0].get(f"Create {kind.capitalize()}")
    if not text:
        raise ConnectorError("NO_DEFINITION", "The database does not show this definition to your login.")
    return text
