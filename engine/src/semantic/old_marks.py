"""Up to version 1.2.0 the app marked columns as personal by itself, from their names. It no longer does, and takes those
marks away once. Saved data does not say who made a mark: one that is the same as the app's own goes, any other was made
by a person and stays."""
import re
import sqlite3

import yaml

from common.logger import get_logger
from repository import db
from semantic import catalog

logger = get_logger(__name__)
DONE = "own_marks_removed"
_RULES = [
    (re.compile(r"ssn|aadhaar|aadhar|pan_?(no|number)?$|passport|tax_id|national_id|card_?(no|number)|iban|account_?(no|number)|salary|ctc|password|secret|token", re.I), "exclude"),
    (re.compile(r"e-?mail|phone|mobile|msisdn|dob|birth|address|street|pincode|zip|postal|ip_?addr", re.I), "mask"),
]


def _the_apps(column: str) -> str | None:
    """The mark that version 1.2.0 gave a column with this name. Do not change these rules."""
    return next((mark for rx, mark in _RULES if rx.search(column)), None)


def _marked(cat: dict) -> list[tuple[str, str]]:
    return [(t, c) for t, spec in (cat.get("tables") or {}).items() if isinstance(spec, dict) and isinstance(spec.get("columns"), dict)
            for c, s in spec["columns"].items() if isinstance(s, dict) and s.get("pii") and s["pii"] == _the_apps(str(c))]


def _get(node, key):
    return next(((i, k, v) for i, (k, v) in enumerate(node.value) if k.value == key), None)


def without(text: str) -> str:
    """The business context without the app's own marks. Everything else in it stays as it was written."""
    cat = catalog.parse(text)
    todo = _marked(cat)
    if not todo:
        return text
    root, cuts = yaml.compose(text, Loader=yaml.SafeLoader), set()
    for t, c in todo:
        del cat["tables"][t]["columns"][c]["pii"]
    try:
        for t, c in todo:
            spec = root
            for key in ("tables", t, "columns", c):
                spec = _get(spec, key)[2]
            i, k, v = _get(spec, "pii")
            if not spec.flow_style:
                cuts.add((text.rindex("\n", 0, k.start_mark.index) + 1, text.find("\n", v.end_mark.index) + 1 or len(text)))
            elif i:
                cuts.add((spec.value[i - 1][1].end_mark.index, v.end_mark.index))
            else:
                cuts.add((k.start_mark.index, spec.value[1][0].start_mark.index if len(spec.value) > 1 else v.end_mark.index))
        out = text
        for a, b in sorted(cuts, reverse=True):
            out = out[:a] + out[b:]
        if _same(catalog.parse(out), cat):
            return out
    except (TypeError, AttributeError, ValueError):  # an unusual way to write it
        pass
    return catalog.dump(cat)


def _same(a: dict, b: dict) -> bool:
    def plain(cat):
        return {**cat, "tables": {t: {**s, "columns": {c: x or {} for c, x in s["columns"].items()}} if isinstance(s, dict) and isinstance(s.get("columns"), dict) else s
                                  for t, s in cat["tables"].items()}}
    return plain(a) == plain(b)


def remove() -> None:
    """At the start, once for this data."""
    if db.preference(DONE):
        return
    try:
        found = []
        for r in db.rows("select id, semantic_yaml from datasources where semantic_yaml is not null"):
            try:
                if (text := without(r["semantic_yaml"])) != r["semantic_yaml"]:
                    found.append((text, r["id"]))
            except ValueError:  # not readable, so nothing works with it until a person corrects it
                logger.warning("the business context of %s could not be read", r["id"])
        if found:
            db.back_up()
        with db.transaction():
            for text, ds_id in found:
                db.execute("update datasources set semantic_yaml = ? where id = ?", text, ds_id)
            db.set_preference(DONE, True)
    except (OSError, sqlite3.Error) as e:  # a full disk: the app opens, and tries again at the next start
        logger.warning("the old marks are still there: %s", e)
