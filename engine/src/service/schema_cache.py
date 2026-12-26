"""What the databases contain, cached for 10 minutes (introspection is the slow part of a question).
Keys: "tenant:source" for the source's own tables, and longer ones that start with it for the SQL Editor's tree."""
import time
from typing import Callable

from domain.models import Table
from domain.ports import DatabaseAdapter

_TTL = 600
_cache: dict[str, tuple[float, list]] = {}


def cached(key: str | None, load: Callable[[], list], fresh: bool = False) -> list:
    if key and not fresh:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
    found = load()
    if key:
        now = time.time()
        for k in [k for k, (until, _) in list(_cache.items()) if until < now]:
            _cache.pop(k, None)
        _cache[key] = (now + _TTL, found)
    return found


def live_schema(adapter: DatabaseAdapter, cache_key: str | None = None, fresh: bool = False) -> list[Table]:
    # with the place: a slow answer from the database before a change must not count for the one after it
    return cached(cache_key and f"{cache_key}:at {adapter.place()}", adapter.introspect, fresh)


_marks: dict[str, tuple[list, str, object]] = {}


def marked(cache_key: str | None, live: list[Table], text: str, load: Callable[[], object]):
    """What load() finds out about this schema and this business context. Asked again as soon as one of them is new."""
    hit = _marks.get(cache_key or "")
    if hit and hit[0] is live and hit[1] == text:
        return hit[2]
    found = load()
    if cache_key:
        _marks[cache_key] = (live, text, found)
    return found


def forget(cache_key: str) -> None:
    """This source, with everything read from its server."""
    for k in [k for k in list(_cache) if k == cache_key or k.startswith(f"{cache_key}:")]:
        _cache.pop(k, None)
