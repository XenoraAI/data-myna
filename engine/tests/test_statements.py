"""Splitting a script, and telling what each statement does. The attempts to hide something matter most here."""
import pytest

from security.sql_guard import UnsafeSQL
from security.statements import comments_kept, inspect, split


def texts(sql, dialect="postgres"):
    return [s.text for s in split(sql, dialect)]


@pytest.mark.parametrize("dialect,sql,parts", [
    ("postgres", "select 1; select 2 ;", ["select 1", "select 2"]),
    ("postgres", "select 'a;b', \"c;d\"; -- x;y\nselect 2 /* ; */ + 1", ["select 'a;b', \"c;d\"", "select 2 /* ; */ + 1"]),
    ("postgres", "do $$ begin perform 1; end $$; select $x$ ; $x$", ["do $$ begin perform 1; end $$", "select $x$ ; $x$"]),
    ("postgres", "select E'it\\'s;'; select '\\'; select 3", ["select E'it\\'s;'", "select '\\'", "select 3"]),
    ("postgres", "call p('a;b'); vacuum t", ["call p('a;b')", "vacuum t"]),
    ("postgres", "create function f() returns int begin atomic select 1; select 2; end; select 3",
     ["create function f() returns int begin atomic select 1; select 2; end", "select 3"]),
    ("mysql", "select 'a\\';b'; select `c;d` # x;\n; select 5--1", ["select 'a\\';b'", "select `c;d`", "select 5--1"]),
    ("mysql", "create procedure p() begin if x then select 1; end if; select case when 1 then 2 end; end; select 9",
     ["create procedure p() begin if x then select 1; end if; select case when 1 then 2 end; end", "select 9"]),
    ("tsql", "select [a;b]\nGO\nselect N'x;'; select 2\ngo\n", ["select [a;b]", "select N'x;'", "select 2"]),
    ("tsql", "create procedure p as select 1; select 2\nGO\nselect 3", ["create procedure p as select 1; select 2", "select 3"]),
    ("tsql", "declare @x int = 1; update t set a = @x where id = 1\nGO\nselect 3", ["declare @x int = 1; update t set a = @x where id = 1", "select 3"]),
    ("tsql", "if 1 = 1 begin select 1; select 2; end; select 3", ["if 1 = 1 begin select 1; select 2; end", "select 3"]),
    ("duckdb", "", []), ("postgres", " -- nothing\n;;", []),
])
def test_split(dialect, sql, parts):
    assert texts(sql, dialect) == parts


def test_split_places():
    sql = "select 'é😀'; select 2"
    assert [sql[s.start:s.end] for s in split(sql, "postgres")] == ["select 'é😀'", "select 2"]


@pytest.mark.parametrize("sql", ["select 'abc", "select $$ abc", "select /* abc"])
def test_an_unfinished_string_is_an_error_not_a_guess(sql):
    with pytest.raises(UnsafeSQL):
        split(sql, "postgres")


@pytest.mark.parametrize("dialect,sql,kind,tables,strong", [
    ("postgres", "insert into a values (1)", "INSERT", ["a"], False),
    ("postgres", "update s.a set x = 1 where id = 1", "UPDATE", ["a"], False),
    ("postgres", "update a set x = 1", "UPDATE", ["a"], True),
    ("postgres", "update a set x = 1 where true", "UPDATE", ["a"], True),
    ("postgres", "delete from a where 1 = 1", "DELETE", ["a"], True),
    ("postgres", "delete from a /* where id = 1 */", "DELETE", ["a"], True),
    ("postgres", "delete from a -- where id = 1", "DELETE", ["a"], True),
    ("postgres", "with x as (delete from a returning *) select * from x", "SELECT", ["a"], True),
    ("postgres", "with x as (delete from a where id = 1 returning *) select * from x", "SELECT", ["a"], False),
    ("postgres", "select * into b from a", "SELECT", [], False),
    ("postgres", "select * from a for update", "SELECT", [], False),
    ("postgres", "select pg_terminate_backend(1)", "SELECT", [], False),
    ("postgres", "drop table a, s.b", "DROP TABLE", ["a", "b"], True),
    ("postgres", "drop view if exists v", "DROP VIEW", ["v"], True),
    ("postgres", "truncate a", "TRUNCATE", ["a"], True),
    ("postgres", "alter table a add column b int", "ALTER TABLE", ["a"], True),
    ("postgres", "create table a (id int)", "CREATE TABLE", ["a"], False),
    ("postgres", "vacuum a", "VACUUM", [], True),
    ("postgres", "selec * from a", "SELEC", [], True),
    ("postgres", "do $$ begin delete from a; end $$", "DO", [], True),
    ("mysql", "replace into a values (1)", "REPLACE", [], False),
    ("mysql", "rename table a to b", "RENAME", [], True),
    ("mysql", "delete a from a join b on a.x = b.x where b.y = 2", "DELETE", ["a"], False),
    ("tsql", "delete from a where id = 1 drop table b", "DELETE", [], True),
    ("tsql", "exec dbo.p", "EXEC", [], True),
    ("tsql", "set identity_insert a on", "SET IDENTITY_INSERT", [], False),
])
def test_what_a_change_does(dialect, sql, kind, tables, strong):
    c = inspect(sql, dialect)
    assert (c.kind, c.strong) == (kind, strong)
    assert c.tables == tables


@pytest.mark.parametrize("dialect,sql", [
    *(("postgres", s) for s in (
        "commit", "begin", "start transaction", "rollback", "savepoint a", "abort", "end", "prepare transaction 'x'", "set role postgres",
        "/* x */ commit", "copy a to '/tmp/x'", "copy a from program 'id'", "copy a from stdin", "prepare p as delete from a", "execute p",
        "select pg_read_file('/etc/passwd')", "select lo_import('/etc/passwd')", "select * from dblink('x', 'delete from a') as t(i int)",
        "do $$ begin copy a to program 'sh'; end $$", "do $x$ begin perform pg_read_file('x'); end $x$",
        "create function f() returns void as 'copy a from program ''id''' language sql", "with x as (select pg_ls_dir('/')) delete from a",
        'select "pg_read_file"(\'/etc/passwd\')', "lock table a", "load 'x'", "alter system set x = 1")),
    *(("mysql", s) for s in (
        "load data infile '/etc/passwd' into table a", "select 1 into outfile '/tmp/x'", "select 1 into/**/dumpfile '/tmp/x'",
        "select 1 /*! into outfile '/tmp/x' */", "insert into a values (1) /*!50000 , (2) */", "insert into a values (1) /*M! , (2) */",
        "select load_file('/etc/passwd')", "set autocommit = 1", "set global x = 1", "prepare s from 'drop table a'", "delimiter //",
        "lock tables a write", "use mysql", "kill 1", "shutdown", "load xml infile 'x' into table a", "source x.sql")),
    *(("tsql", s) for s in (
        "exec xp_cmdshell 'dir'", "exec [xp_cmdshell] 'dir'", "exec master..xp_cmdshell 'dir'", "exec/**/xp_cmdshell 'dir'", "xp_cmdshell 'dir'",
        "exec('drop table a')", "execute (@x)", "exec sp_executesql N'drop table a'", "bulk insert a from 'x'", "delete from a where id = 1 commit",
        "begin tran", "update a set x = 1 where id = 1 rollback transaction", "select * from openrowset('x', 'y', 'z')",
        "insert into a select * from openrowset(bulk 'x', single_clob) t", "insert into a exec xp_cmdshell 'dir'", "backup database x to disk = 'y'",
        "exec sp_configure 'x', 1", "reconfigure", "exec sp_OACreate 'x'", "declare @s varchar(9) = 'xp_cmdshell'; exec @s 'dir'", "shutdown",
        "create procedure p as exec xp_cmdshell 'dir'", "sp_executesql N'drop table a'", "insert into a exec ('drop table b')")),
])
def test_what_stays_blocked(dialect, sql):
    with pytest.raises(UnsafeSQL):
        inspect(sql, dialect)


@pytest.mark.parametrize("dialect,sql", [
    ("postgres", "insert into log values ('commit; xp_cmdshell; copy a to program')"), ("postgres", 'update a set "commit" = 1 where id = 1'),
    ("mysql", "insert into log values ('/*! x */')"), ("tsql", "update a set note = 'exec xp_cmdshell' where id = 1"),
    ("postgres", "insert into a (note) values ('x') -- commit"),
])
def test_words_in_data_are_only_data(dialect, sql):
    inspect(sql, dialect)


def test_comments_kept():
    assert comments_kept("select 1 -- a\n, 2 /* b */", "SELECT 1, /* a */ 2 /* b */", "postgres")
    assert not comments_kept("select 1 -- a\n, 2 /* b */", "SELECT 1, 2 /* b */", "postgres")
