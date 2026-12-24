"""Column types for uploaded data. A column gets the narrowest type that every value fits."""
import re
from datetime import date, datetime, timezone
from decimal import Decimal

_INT = re.compile(r"^-?(0|[1-9]\d{0,17})$")  # no leading zeros: "00123" (zip, id) stays text
_DEC = re.compile(r"^-?(?=\.?\d)(0|[1-9]\d*)?(\.\d+)?([eE][-+]?\d+)?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]([01]\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d{1,6})?)?(Z|[+-](0\d|1[0-5]):?[0-5]\d)?$")
_BOOL = {"true", "false", "yes", "no", "t", "f", "y", "n"}
# Thousands grouping, western (12,345) or Indian (1,23,456). Any other comma ("3,14") is not a separator.
_GROUPED = re.compile(r"^[-+]?\d{1,3}(,\d{2,3})*,\d{3}(\.\d+)?$")
_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,59}$")

ORDER = ("boolean", "integer", "decimal", "date", "timestamp")


def _clean_num(v: str) -> str:
    v = v.replace("₹", "").replace("$", "").replace("€", "").replace("£", "").strip()
    return v.replace(",", "") if _GROUPED.match(v) else v


def _real_date(v: str) -> bool:
    """False for 2024-02-30 or 0000-00-00, which no database stores."""
    try:
        return bool(date.fromisoformat(v[:10]))
    except ValueError:
        return False


def fits(v: str, t: str) -> bool:
    """True when a non-empty value can be stored as type t."""
    if t == "boolean":
        return v.lower() in _BOOL
    if t == "integer":
        return bool(_INT.match(_clean_num(v)))
    if t == "decimal":
        return bool(_DEC.match(_clean_num(v)))
    if t == "date":
        return bool(_DATE.match(v)) and _real_date(v)
    if t == "timestamp":
        return bool(_TS.match(v) or _DATE.match(v)) and _real_date(v)
    return True


class TypeGuess:
    """Streaming version of uploads.infer: a column is the first type in ORDER that every
    non-empty value fits, else text. Unlike infer, dates mixed with timestamps give timestamp."""

    def __init__(self, width: int):
        self.left = [set(ORDER) for _ in range(width)]
        self.seen = [False] * width

    def add(self, row: list) -> None:
        for i, v in enumerate(row):
            if v not in (None, ""):
                self.seen[i] = True
            if v not in (None, "") and self.left[i]:
                self.left[i] = {t for t in self.left[i] if fits(v, t)}

    def types(self) -> list[str]:
        # A column with no values at all is text, as in infer.
        return [next((t for t in ORDER if t in left), "text") if seen else "text"
                for left, seen in zip(self.left, self.seen)]


def convert(v, t: str):
    """Value for COPY. Raises ValueError when it does not fit the column type."""
    if v is None or v == "":
        return None
    if not fits(v, t):
        raise ValueError(f"{v!r} is not a valid {t}")
    if t == "boolean":
        return v.lower() in ("true", "yes", "t", "y")
    if t == "integer":
        return int(_clean_num(v))
    if t == "decimal":
        return Decimal(_clean_num(v))
    if t == "timestamp":
        d = datetime.fromisoformat(v)  # DuckDB timestamps have no zone: a value with an offset is stored in UTC
        return (d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d).isoformat(sep=" ")
    return v


def is_ident(name: str) -> bool:
    return bool(_IDENT.match(name or ""))
