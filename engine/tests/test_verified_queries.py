"""Adding a verified question to the YAML text, and choosing which ones the AI sees."""
import pytest

from semantic import catalog

BASE = "# top note\ndatabase: shop\ntables:\n  orders: {description: Orders}  # keep me\n"
NEW = {"question": "Revenue?", "sql": "select 1"}


@pytest.mark.parametrize("tail, before", [
    ("", []),
    ("verified_queries: []  # add 3 or more\nrules: [a]  # r\n", []),
    ("verified_queries:\nrules: [a]\n", []),
    ("verified_queries:", []),
    ("verified_queries: [{question: Old, sql: select 0}]\n", [{"question": "Old", "sql": "select 0"}]),
    ("verified_queries:\n- question: Old\n  sql: select 0  # tested\n# after\nrules: [a]\n", [{"question": "Old", "sql": "select 0"}]),
    ("rules: [a]\nverified_queries:\n    - question: Old\n      sql: |\n        select 0\n        from x\n\n# end", [{"question": "Old", "sql": "select 0\nfrom x\n"}]),
])
def test_adds_the_pair_and_keeps_every_comment(tail, before):
    out = catalog.add_verified(BASE + tail, "  Revenue? ", "select 1\n")
    assert catalog.parse(out)["verified_queries"] == [*before, NEW]
    comments = [w for w in ("# top note", "# keep me", "# add 3 or more", "# r", "# tested", "# after", "# end") if w in BASE + tail]
    assert all(c in out for c in comments)


def test_same_question_replaces_its_entry_only():
    text = BASE + ("verified_queries:\n# first\n- question: revenue?\n  sql: bad\n- question: B\n  sql: b\n"
                   "- question: 'REVENUE?'\n  sql: worse\n# last\nrules: []\n")
    out = catalog.add_verified(text, "Revenue?", "select 1")
    assert catalog.parse(out)["verified_queries"] == [{"question": "B", "sql": "b"}, NEW]
    assert "# first" in out and "# last" in out


@pytest.mark.parametrize("sql", ["select 'a: b' -- note\nfrom t  \nwhere x = \"#1\"", "select '₹' as c", '{"collection": "o", "pipeline": []}',
                                 "select 1\n\n  from t", "\tselect 1\n\tfrom t"])
def test_any_sql_text_survives(sql):
    out = catalog.add_verified(BASE, "Q: why? #1", sql)
    out = catalog.add_verified(out, "Second", sql)
    assert [v["sql"].split() for v in catalog.parse(out)["verified_queries"]] == [sql.split()] * 2


def test_the_closest_questions_are_sent():
    vs = [{"question": f"stock of item {i}", "sql": "x"} for i in range(8)] + [{"question": "revenue by region last month", "sql": "r"}]
    got = catalog.relevant_verified({"verified_queries": vs}, "Revenue by region?")
    assert len(got) == 6 and got[0]["sql"] == "r"
    assert catalog.relevant_verified({"verified_queries": vs[:3]}, "anything") == vs[:3]  # few: all, in their own order
    assert catalog.relevant_verified({}, "x") == []
