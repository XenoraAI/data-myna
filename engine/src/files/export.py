"""Writes a result to a CSV, JSON or Excel file, row by row."""
import csv
import datetime
import json
import math
import os
import re
import secrets
from decimal import Decimal
from pathlib import Path

from adapters.base import json_safe
from domain.errors import ConnectorError

MAX_ROWS = 2_000_000_000  # the read-only check wants a limit
EXCEL_ROWS = 1_048_575


def _exact(v):
    """A number as a number if it stays the same, else as text."""
    if isinstance(v, Decimal):
        f = float(v)
        return f if v.is_finite() and Decimal(repr(f)) == v else str(v)
    return json_safe(v)


_FORMULA = re.compile(r"^[=+\-@\t\r](?!\d*\.?\d+$)")


def _csv(f, columns, batches):
    def cell(v):
        if isinstance(v, Decimal) and v.is_finite():
            return format(v, "f")
        v = json_safe(v)
        if isinstance(v, (dict, list, bool)):
            return json.dumps(v, ensure_ascii=False)
        # Excel would run text such as =HYPERLINK(...) as a formula. A quote in front keeps it text.
        return f"'{v}" if isinstance(v, str) and _FORMULA.match(v) else v

    out = csv.writer(f)
    out.writerow([cell(c) for c in columns])
    for rows in batches:
        out.writerows([[cell(v) for v in r] for r in rows])
        yield len(rows)


def _json(f, columns, batches):
    names = [c if columns.index(c) == i else f"{c}_{i + 1}" for i, c in enumerate(columns)]
    f.write("[")
    first = True
    for rows in batches:
        for r in rows:
            f.write(("\n" if first else ",\n") + json.dumps(dict(zip(names, map(_exact, r))), ensure_ascii=False))
            first = False
        yield len(rows)
    f.write("\n]\n")


def _excel(path, columns, batches):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Result")

    def cell(v):
        v = _exact(v) if not isinstance(v, (datetime.date, datetime.time)) or getattr(v, "tzinfo", None) else v
        if isinstance(v, (int, float)) and not isinstance(v, bool) and (abs(v) >= 10**15 or not math.isfinite(v)):
            v = str(v)  # Excel keeps 15 digits
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        if not isinstance(v, str):
            return v
        c = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", v)[:32767])
        c.data_type = "s"  # text that starts with = is not a formula
        return c

    sheet.append([cell(c) for c in columns])
    n = 0
    for rows in batches:
        n += len(rows)
        if n > EXCEL_ROWS:
            raise ConnectorError("TOO_MANY_ROWS", f"An Excel sheet holds up to {EXCEL_ROWS:,} rows.", "Export to CSV instead.")
        for r in rows:
            sheet.append([cell(v) for v in r])
        yield len(rows)
    book.save(path)


def write(path: str, parts):
    """parts: the column names, then lists of rows. The file appears only when it is complete."""
    target = Path(path)
    kind = target.suffix.lower()
    if not target.is_absolute() or kind not in (".csv", ".json", ".xlsx"):
        raise ConnectorError("BAD_FILE", "Choose a file that ends in .csv, .json or .xlsx.")
    part = target.with_name(f".{target.name}.{secrets.token_hex(4)}.part")
    total = 0
    try:
        columns = next(parts)
        if kind == ".xlsx":
            steps = _excel(part, columns, parts)
            for n in steps:
                total += n
                yield {"rows": total}
        else:
            # The mark at the start makes Excel read a CSV file as UTF-8.
            with open(part, "x", encoding="utf-8-sig" if kind == ".csv" else "utf-8", newline="") as f:
                for n in (_csv if kind == ".csv" else _json)(f, columns, parts):
                    total += n
                    yield {"rows": total}
        os.replace(part, target)
    except OSError as e:
        raise ConnectorError("NOT_WRITTEN", f"The file could not be written: {e.strerror or e}") from e
    finally:
        if hasattr(parts, "close"):
            parts.close()
        part.unlink(missing_ok=True)
