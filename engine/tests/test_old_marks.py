"""Marks that version 1.2.0 and older gave to columns by themselves are taken away once, and nothing else changes."""
import json
import sqlite3

import yaml

from fastapi.testclient import TestClient

import main
from files import store
from repository import db
from semantic import catalog, old_marks
from test_app_data import forget, home  # noqa: F401

FLOW = """# my notes
database: shop
tables:
  people:   # everybody
    description: 'Our "people"'
    synonyms: [staff, team]
    columns:
      id: {description: Primary key}
      email: {description: '', pii: mask}
      phone: {pii: mask}   # with the country
      ssn: {pii: exclude, description: 'Number, with a # in it'}
      city: {description: Town, pii: mask}
      salary: {description: Per year, pii: mask}
      birth_date: {description: '', pii: none, values: {a: b}}
      zip: {description: '', pii: mask, joins: places.zip}
rules: [email means the work address]
verified_queries:
- {question: 'pii: mask?', sql: select email from people}
"""
BLOCK = """tables:
  people:
    columns:
      email:
        # the work address
        description: Mail
        pii: mask
      address:
        pii: "mask"
      note:
        pii: exclude
        description: Free text
      token:
        pii: exclude
"""


def pii(text: str) -> dict:
    return {c: s["pii"] for c, s in yaml.safe_load(text)["tables"]["people"]["columns"].items() if s and "pii" in s}


def test_only_the_apps_own_marks_go():
    out = old_marks.without(FLOW)
    assert pii(out) == {"city": "mask", "salary": "mask", "birth_date": "none"}  # the app would not have set these
    assert out == (FLOW.replace("email: {description: '', pii: mask}", "email: {description: ''}").replace("phone: {pii: mask}", "phone: {}")
                   .replace("ssn: {pii: exclude, d", "ssn: {d").replace("zip: {description: '', pii: mask, j", "zip: {description: '', j"))
    out = old_marks.without(BLOCK)
    assert pii(out) == {"note": "exclude"} and "# the work address" in out and "description: Mail" in out
    assert old_marks.without(out) == out


def test_an_unusual_text_loses_the_marks_too():
    text = "tables:\n  people:\n    columns:\n      email: &m {description: Mail, pii: mask}\n      e_mail: *m\n      city: {}\n"
    out = yaml.safe_load(old_marks.without(text))["tables"]["people"]["columns"]
    assert out == {"email": {"description": "Mail"}, "e_mail": {"description": "Mail"}, "city": {}}


def test_once_at_the_start_and_marks_made_later_stay(home):  # noqa: F811
    old = sqlite3.connect(home / "app.db", isolation_level=None)
    old.executescript(f"begin; {db.MIGRATIONS[0]}; pragma user_version = 1; commit;")
    for i, text in (("ds_1", FLOW), ("ds_2", "tables: ["), ("ds_3", None)):
        old.execute("insert into datasources (id, tenant_id, name, connector, status, created_at, updated_at, semantic_yaml, config) values (?, 'local', ?, 'files', 'Connected', 'x', 'x', ?, '{}')", (i, i, text))
    before = old.execute("select * from datasources order by id").fetchall()
    old.close()
    db.open_checked()
    old_marks.remove()
    after = [tuple(r) for r in db.connection().execute("select * from datasources order by id")]
    assert [[b for b, a in zip(x, y) if a != b] for x, y in zip(before, after)] == [[FLOW], [], []]
    assert pii(db.row("select semantic_yaml from datasources where id = 'ds_1'")["semantic_yaml"]).keys() == {"city", "salary", "birth_date"}
    [copy] = (home / "backups").glob("app-*.db")
    assert sqlite3.connect(copy).execute("select semantic_yaml from datasources where id = 'ds_1'").fetchone()[0] == FLOW
    db.execute("update datasources set semantic_yaml = ? where id = 'ds_1'", FLOW)  # now a person marks the same columns
    old_marks.remove()
    assert db.row("select semantic_yaml from datasources where id = 'ds_1'")["semantic_yaml"] == FLOW
    assert db.connection().execute("pragma user_version").fetchone()[0] == 1
    forget(home)


def test_undoing_a_load_does_not_bring_them_back(tmp_path):
    (tmp_path / "people.csv").write_text("id,email,ssn\n1,a@x.no,7\n")
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as api:
        for old, left in ((True, {}), (False, {"email": "mask"})):
            t = api.post("/files/preview", json={"path": str(tmp_path / "people.csv")}).json()[0]
            item = {k: t[k] for k in ("path", "file", "sheet", "delimiter", "encoding", "table") if k in t}
            ds = api.post("/datasources/files", json={"name": f"Old {old}", "items": [item], "enrich": False, "settings": {}}).json()["id"]
            try:
                text = api.get(f"/datasources/{ds}").json()["semanticYaml"]
                assert not pii(text)
                cat = catalog.parse(text)
                cat["tables"]["people"]["columns"]["email"]["pii"] = "mask"
                assert api.patch(f"/datasources/{ds}", json={"semanticYaml": catalog.dump(cat)}).status_code == 200
                assert api.post(f"/datasources/{ds}/refresh", json={}).status_code == 200
                if old:  # as version 1.2.0 wrote the copy, before the marks were taken away
                    kept = store._beside(ds)[1]
                    was = json.loads(kept.read_text("utf-8"))
                    del was["config"]["ownMarks"]
                    kept.write_text(json.dumps(was), "utf-8")
                    assert api.patch(f"/datasources/{ds}", json={"semanticYaml": text}).status_code == 200
                r = api.post(f"/datasources/{ds}/undo-load", json={})
                assert r.status_code == 200, r.text
                assert pii(r.json()["semanticYaml"]) == left and "ownMarks" not in json.dumps(r.json())
            finally:
                api.delete(f"/datasources/{ds}")
