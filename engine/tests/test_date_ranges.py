"""Relative periods handed to the model as concrete dates."""
import datetime
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from llm.prompts import date_ranges  # noqa: E402


def ranges(day):
    out = {}
    for line in date_ranges(day).splitlines():
        name, rest = line.strip(" -").split(": ")
        out[name] = tuple(p.split("'")[1] for p in rest.split(" and "))
    return out


def test_last_month_is_the_whole_calendar_month():
    r = ranges(datetime.date(2026, 12, 21))
    assert r["last month"] == ("2026-11-01", "2026-12-01")
    assert r["this month"] == ("2026-12-01", "2027-01-01")
    assert r["last quarter"] == ("2026-07-01", "2026-10-01")


def test_january_rolls_back_a_year():
    r = ranges(datetime.date(2027, 1, 5))
    assert r["last month"] == ("2026-12-01", "2027-01-01")
    assert r["last quarter"] == ("2026-10-01", "2027-01-01")
    assert r["last year"] == ("2026-01-01", "2027-01-01")
