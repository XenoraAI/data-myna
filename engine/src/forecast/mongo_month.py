"""The month of a date in MongoDB, for the agent's `forecast` tool. A collection may keep dates as dates, as text or as
numbers, and mix them. The model names the field and writes "@month" where the month belongs; this code looks at how the
field is stored in every document and puts the expression there. So nobody guesses whether 03/04/2026 is March or April."""
import json

from domain.errors import ConnectorError

TOKEN = "@month"
SAMPLE = 2000  # documents that are looked at when all of them take too long
_NAMES = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_PART = r"(0?[1-9]|[12]\d|3[01])"
_ISO = r"^((?:19|20)\d{2})[-/.](0?[1-9]|1[0-2])(?:[-/.]\d{1,2})?(?:[T ].*)?$"
_JOINED = r"^((?:19|20)\d{2})(0[1-9]|1[0-2])(?:\d{2})?$"  # 20260304 or 202603
_SLASH = rf"^{_PART}[-/.]{_PART}[-/.]((?:19|20)\d{{2}})(?:[ ,T].*)?$"
_NAMED = rf"^(?:[a-z]{{3,9}},? +)?(?:\d{{1,2}}[ -])?({_NAMES})[a-z]*[ ,.-]+(?:\d{{1,2}},? +)?((?:19|20)\d{{2}})\b.*$"
_SECONDS, _MILLIS = r"^[1-4]\d{9}$", r"^[1-4]\d{12}$"
# Turning text or numbers into a month without date_field would be the guess that this module is here to prevent.
_BY_HAND = ("$dateFromString", "$dateToString", "$toDate", "$convert", "$substr", "$substrCP", "$substrBytes", "$dateTrunc", "$dateToParts", "$year", "$month", "$split")


def _text(path: str) -> dict:
    """The value as text, when it is text or a number, else ""."""
    x = f"${path}"
    return {"$trim": {"input": {"$switch": {"branches": [
        {"case": {"$eq": [{"$type": x}, "string"]}, "then": x},
        {"case": {"$in": [{"$type": x}, ["int", "long", "double", "decimal"]]},
         "then": {"$ifNull": [{"$toString": {"$convert": {"input": x, "to": "long", "onError": None, "onNull": None}}}, ""]}}], "default": ""}}}}


def _is(path: str, regex: str) -> dict:
    return {"$regexMatch": {"input": _text(path), "regex": regex, "options": "i"}}


def _found(path: str, regex: str, then) -> dict:
    return {"$let": {"vars": {"m": {"$regexFind": {"input": _text(path), "regex": regex, "options": "i"}}}, "in": then}}


def _part(i: int) -> dict:
    return {"$arrayElemAt": ["$$m.captures", i]}


def _joined(year, month) -> dict:
    """year and month as text -> 'YYYY-MM'"""
    two = {"$concat": ["0", month]}
    return {"$concat": [year, "-", {"$substrCP": [two, {"$subtract": [{"$strLenCP": two}, 2]}, 2]}]}


def _kinds(path: str) -> dict:
    x = f"${path}"
    return {"$switch": {"branches": [
        {"case": {"$in": [{"$type": x}, ["date", "timestamp"]]}, "then": "date"},
        {"case": {"$in": [{"$type": x}, ["missing", "null", "undefined"]]}, "then": "missing"},
        {"case": {"$eq": [{"$type": x}, "array"]}, "then": "list"},
        *({"case": _is(path, r), "then": k} for k, r in (("iso", _ISO), ("joined", _JOINED), ("slash", _SLASH), ("named", _NAMED),
                                                         ("seconds", _SECONDS), ("millis", _MILLIS)))], "default": "other"}}


def _expression(path: str, kinds: set[str], day_first: bool, timezone: str):
    """Only what this field needs, so the query stays readable."""
    x = f"${path}"

    def month(date) -> dict:
        return {"$dateToString": {"format": "%Y-%m", "date": date, **({"timezone": timezone} if timezone else {})}}

    def since(factor: int) -> dict:
        return month({"$toDate": {"$multiply": [{"$toLong": _text(path)}, factor]}})

    then = {"date": lambda: month(x), "iso": lambda: _found(path, _ISO, _joined(_part(0), _part(1))),
            "joined": lambda: _found(path, _JOINED, _joined(_part(0), _part(1))),
            "slash": lambda: _found(path, _SLASH, _joined(_part(2), _part(1 if day_first else 0))),
            "named": lambda: _found(path, _NAMED, _joined(_part(1), {"$toString": {"$toInt": {"$add": [1, {"$divide": [
                {"$indexOfCP": [_NAMES.replace("|", ""), {"$toLower": _part(0)}]}, 3]}]}}})),
            "seconds": lambda: since(1000), "millis": lambda: since(1)}
    case = {"date": {"$in": [{"$type": x}, ["date", "timestamp"]]}, "iso": _is(path, _ISO), "joined": _is(path, _JOINED), "slash": _is(path, _SLASH),
            "named": _is(path, _NAMED), "seconds": _is(path, _SECONDS), "millis": _is(path, _MILLIS)}
    if kinds <= {"date", "missing"}:
        return month(x)
    return {"$switch": {"branches": [{"case": case[k], "then": then[k]()} for k in then if k in kinds], "default": None}}


def _nodes(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _nodes(v)
    elif isinstance(node, list):
        for v in node:
            yield from _nodes(v)
    else:
        yield node


def _put(node, what):
    if isinstance(node, dict):
        return {k: _put(v, what) for k, v in node.items()}
    if isinstance(node, list):
        return [_put(v, what) for v in node]
    return what if node == TOKEN else node


def _counted_twice(pipeline: list) -> str | None:
    """The list that $unwind took apart, when the next $group adds up something of the whole document."""
    joined, lists = set(), []
    for stage in pipeline:
        op, v = next(iter(stage.items()))
        if op in ("$lookup", "$graphLookup") and isinstance(v, dict):
            joined.add(v.get("as"))  # ponytail: mostly one match (a customer); several are not noticed
        elif op == "$unwind":
            path = str(v.get("path") if isinstance(v, dict) else v).lstrip("$")
            if path not in joined:
                lists.append(path)
        elif op in ("$group", "$count", "$sortByCount") and lists:
            if op != "$group":
                return lists[0]
            for name, how in v.items():
                if name != "_id" and isinstance(how, dict) and ({"$sum", "$count", "$avg"} & set(how)):
                    if not any(isinstance(n, str) and n.startswith("$") and (n[1:] + ".").startswith(lists[-1] + ".") for n in _nodes(list(how.values()))):
                        return lists[-1]
            return None
    return None


def prepare(args: dict, run) -> tuple[dict, list[str]]:
    """(the query with the month in it, what to tell the person). run(query) -> rows: checked like any query of the AI."""
    query = args["sql"]
    if isinstance(query, str):
        try:
            query = json.loads(query)
        except json.JSONDecodeError as e:
            raise ConnectorError("BAD_JSON", f'sql must be JSON {{"collection": ..., "pipeline": [...]}}: {e.msg}')
    pipeline = query.get("pipeline") if isinstance(query, dict) else None
    if not isinstance(pipeline, list) or not all(isinstance(s, dict) and len(s) == 1 for s in pipeline):
        raise ConnectorError("BAD_PIPELINE", 'sql must be {"collection": ..., "pipeline": [...]}, each stage with one operator.')
    notes = []
    if at := _counted_twice(pipeline):
        if not args.get("counts_list_entries"):
            raise ConnectorError("COUNTED_TWICE", f'After $unwind of "{at}" a document is there once for each entry of that list, so this $group counts it several times. '
                                 f'Leave out $unwind, or $group by _id first, or use $size or a $sum of a field in "{at}". Only if the entries themselves '
                                 'are what is counted, set counts_list_entries to true.')
        notes.append(f"each entry of the list {at} is counted, not each document")
    path = str(args.get("date_field") or "").lstrip("$")
    used = set(filter(lambda n: isinstance(n, str), _nodes(pipeline)))
    if not path:
        if TOKEN in used or used & set(_BY_HAND):
            raise ConnectorError("NO_DATE_FIELD", f'Name the date field in date_field, and write "{TOKEN}" where the month belongs, for example {{"$group": {{"_id": "{TOKEN}", ...}}}}. The app reads the date.')
        return query, notes  # the month is stored as it is
    if TOKEN not in used:
        raise ConnectorError("NO_MONTH", f'Write "{TOKEN}" in the pipeline where the month belongs, for example {{"$group": {{"_id": "{TOKEN}", ...}}}}.')

    stored = str(args.get("date_stored_as") or path)
    place = {**({"database": query["database"]} if query.get("database") else {}), "collection": args.get("date_collection") or query.get("collection")}

    def first(i: int) -> dict:
        return {"$max": {"$cond": [_is(stored, _SLASH), {"$toInt": _found(stored, _SLASH, _part(i))}, None]}}

    look = [{"$group": {"_id": _kinds(stored), "n": {"$sum": 1}, "a": first(0), "b": first(1)}},
            {"$project": {"_id": 0, "kind": "$_id", "n": 1, "a": 1, "b": 1}}]
    try:
        found = run({**place, "pipeline": look})
        of = "documents"
    except ConnectorError as e:
        if e.code != "TOO_SLOW":
            raise
        found = run({**place, "pipeline": [{"$sample": {"size": SAMPLE}}, *look]})
        of = f"{SAMPLE:,} documents that were looked at"
    by = {r["kind"]: r for r in found}
    good = set(by) - {"missing", "list", "other"}
    name, total = f'"{stored}"', sum(r["n"] for r in found)
    if not good:
        raise ConnectorError("NO_DATES", f"{name} is inside a list, which cannot be used as the date. Use another date field." if "list" in by
                             else f"No document of {place['collection']} has a date in {name} that can be read. Use another field, or ask the user.")
    day_first = args.get("day_first")
    if "slash" in good:
        a, b = by["slash"]["a"] > 12, by["slash"]["b"] > 12
        if a and b:
            raise ConnectorError("MIXED_DATES", f"{name} has dates with the day first and dates with the month first, so they cannot be told apart. Use another date field, or tell the user.")
        if a or b:
            day_first = a
        elif not isinstance(day_first, bool):
            raise ConnectorError("UNCLEAR_DATES", f"The dates in {name} are written like 03/04/2026, and no document shows whether the day or the month is first. "
                                 "Do not guess: call ask_user. Set day_first only if the user, the instructions or a description says it.")
        else:
            notes.append(f"dates such as 03/04/2026 in {name} are read with the {'day' if day_first else 'month'} first; the data does not show which is right")
    for kind, says in (("missing", "no date"), ("other", "no readable date"), ("list", "a list instead of a date")):
        if kind in by:
            ids = []
            if kind != "missing":
                ids = run({**place, "pipeline": [{"$match": {"$expr": {"$eq": [_kinds(stored), kind]}}}, {"$limit": 3}, {"$project": {"_id": 1}}]}) if of == "documents" else []
            example = f" (for example _id {', '.join(str(r['_id']) for r in ids if r.get('_id') is not None)})" if ids else ""
            notes.append(f"{by[kind]['n']:,} of {total:,} {of} left out: {says} in {name}{example}")
    zone = str(args.get("timezone") or "")
    if good & {"date", "seconds", "millis"}:
        notes.append(f"months begin and end in the time zone {zone or 'UTC'}")
    return {**query, "pipeline": _put(pipeline, _expression(path, set(by) if of == "documents" else {*by, "other"}, bool(day_first), zone))}, notes
