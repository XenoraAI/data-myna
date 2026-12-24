"""Readers: one per file format, each turning a local file into a header and rows of strings.
rows() can be called again for a second pass (type inference, then COPY)."""
import csv
import datetime
import json
import os
import zipfile
from decimal import Decimal
from typing import Iterator

from files.errors import FileError


def _number(text: str) -> Decimal | float:
    """JSON number with a fraction or exponent, exactly as written. Past the float range it stays
    a float (inf), as before: "1e999999999" as an integer would take gigabytes."""
    d = Decimal(text)
    return d if abs(d.adjusted()) < 308 else float(text)


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime.datetime):
        # Excel stores dates as midnight datetimes: keep them dates.
        return v.date().isoformat() if v.time() == datetime.time() and v.tzinfo is None else v.isoformat(sep=" ")
    if isinstance(v, datetime.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, Decimal):
        return str(int(v)) if v == int(v) else str(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=float)
    return str(v).strip()


def unique_header(raw: list) -> list[str]:
    """Blank headers become column_<n>, repeats get _<n> (n is the 1-based position).
    files/store.py matches columns by these names."""
    out: list[str] = []
    for i, h in enumerate(raw):
        name = _cell(h) or f"column_{i + 1}"
        while name in out:
            name = f"{name}_{i + 1}"
        out.append(name)
    return out


class CsvReader:
    def __init__(self, path: str, file_name: str, delimiter: str | None = None, encoding: str | None = None):
        self.path = path
        # The one the user saw in the preview; utf-8 still skips a BOM, latin-1 means Windows-1252.
        chosen = {"utf-8": "utf-8-sig", "latin-1": "cp1252", "utf-16": "utf-16"}.get(encoding)
        self.encoding = self._check(chosen, file_name) if chosen else self._encoding()
        with open(path, encoding=self.encoding, newline="") as f:
            sample = f.read(20000)
        if delimiter in (",", ";", "\t", "|"):  # the one the user saw in the preview
            self.delimiter = delimiter
        elif file_name.lower().endswith(".tsv"):
            self.delimiter = "\t"
        else:
            try:
                self.delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                self.delimiter = ","
        first = next(self._lines(), None)
        if first is None:
            raise FileError(f"{file_name} is empty")
        self.header = unique_header(first)

    def _check(self, enc: str, file_name: str) -> str:
        try:
            with open(self.path, encoding=enc) as f:
                for _ in f:
                    pass
            return enc
        except UnicodeError as e:
            if enc == "cp1252":  # bytes Windows-1252 leaves undefined: read them as Latin-1, as browsers do
                return "latin-1"
            raise FileError(f"{file_name} is not valid {enc.removesuffix('-sig').upper()} text. "
                                           "Pick another encoding in the preview.") from e

    def _encoding(self) -> str:
        """Same order as the preview: UTF-16 by its BOM, UTF-8, then Windows-1252 (Excel's CSV export,
        en dash 0x96), then Latin-1 for the five bytes Windows-1252 leaves undefined."""
        with open(self.path, "rb") as f:
            if f.read(2) in (b"\xff\xfe", b"\xfe\xff"):
                return "utf-16"
        for enc in ("utf-8-sig", "cp1252"):
            try:
                with open(self.path, encoding=enc) as f:
                    for _ in f:
                        pass
                return enc
            except UnicodeDecodeError:
                pass
        return "latin-1"

    def _lines(self) -> Iterator[list[str]]:
        with open(self.path, encoding=self.encoding, newline="") as f:
            for r in csv.reader(f, delimiter=self.delimiter):
                if any(c.strip() for c in r):
                    yield [c.strip() for c in r]

    def rows(self) -> Iterator[list[str]]:
        lines = self._lines()
        next(lines, None)
        return lines


# openpyxl streams the sheets but holds the rest (shared strings, styles) in memory.
_MAX_SHEETS_BYTES = 2 * 1024 ** 3
_MAX_OTHER_BYTES = 512 * 1024 ** 2


def _check_unpacked_size(path: str, file_name: str) -> None:
    """A small .xlsx can unpack to many gigabytes; the zip directory says how much."""
    with zipfile.ZipFile(path) as z:
        sizes = [(i.filename.startswith("xl/worksheets/"), i.file_size) for i in z.infolist()]
    if (sum(n for sheet, n in sizes if sheet) > _MAX_SHEETS_BYTES
            or sum(n for sheet, n in sizes if not sheet) > _MAX_OTHER_BYTES):
        raise FileError(f"{file_name} is too large when unpacked")


class XlsxReader:
    def __init__(self, path: str, file_name: str, sheet: str | None):
        import openpyxl
        self.path, self.file_name = path, file_name
        self.width = None
        _check_unpacked_size(path, file_name)
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            names = wb.sheetnames
            if sheet and sheet not in names:
                raise FileError(f"{file_name} has no sheet {sheet!r}")
            self.sheet = sheet or names[0]
            ws = wb[self.sheet]
            if ws.max_row == ws.max_column == 1:
                # Some exporters write the size "A1" for any sheet, and openpyxl stops there.
                ws.reset_dimensions()
                self.width = max((i for r in ws.iter_rows(values_only=True)
                                  for i, v in enumerate(r, 1) if v is not None), default=1)
        finally:
            wb.close()
        first = next(self._lines(), None)
        if first is None:
            raise FileError(f"{file_name} sheet {self.sheet!r} is empty")
        self.header = unique_header(first)

    def _lines(self) -> Iterator[list[str]]:
        import openpyxl
        wb = openpyxl.load_workbook(self.path, read_only=True, data_only=True)
        try:
            ws = wb[self.sheet]
            if self.width:
                ws.reset_dimensions()
            for r in ws.iter_rows(max_col=self.width, values_only=True):
                cells = [_cell(v) for v in r]
                if any(cells):
                    yield cells
        finally:
            wb.close()

    def rows(self) -> Iterator[list[str]]:
        lines = self._lines()
        next(lines, None)
        return lines


class _RecordsReader:
    """Header is the union of keys in first-seen order; nested values become JSON text."""
    first_row = 1  # records have no header row

    def __init__(self, file_name: str):
        keys: dict[str, None] = {}
        for rec in self._records():
            if not isinstance(rec, dict):
                raise FileError(f"{file_name}: every record must be a JSON object")
            keys.update(dict.fromkeys(rec))
        if not keys:
            raise FileError(f"{file_name} has no records")
        self.keys = list(keys)
        self.header = unique_header(self.keys)

    def _records(self) -> Iterator:
        raise NotImplementedError

    def rows(self) -> Iterator[list[str]]:
        return ([_cell(rec.get(k)) for k in self.keys] for rec in self._records())


class JsonReader(_RecordsReader):
    """A top-level list, a dict's 'data' list, or one object; else JSON Lines (as the preview reads it)."""

    def __init__(self, path: str, file_name: str):
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
        except UnicodeDecodeError as e:
            raise FileError(f"{file_name} is not UTF-8 text") from e
        try:
            data = json.loads(text, parse_float=_number)
        except ValueError:
            try:
                data = [json.loads(line, parse_float=_number) for line in text.splitlines() if line.strip()]
            except ValueError as e:
                raise FileError(f"{file_name} is not valid JSON or JSON Lines: {e}") from e
        data = data if isinstance(data, list) else (
            data["data"] if isinstance(data, dict) and isinstance(data.get("data"), list) else [data])
        self.data = [r for r in data if r is not None]
        super().__init__(file_name)

    def _records(self) -> Iterator:
        return iter(self.data)


class JsonlReader(_RecordsReader):
    def __init__(self, path: str, file_name: str):
        self.path, self.file_name = path, file_name
        super().__init__(file_name)

    def _records(self) -> Iterator:
        with open(self.path, encoding="utf-8-sig") as f:
            for n, line in enumerate(f, 1):
                if line.strip():
                    try:
                        rec = json.loads(line, parse_float=_number)
                    except ValueError as e:
                        raise FileError(f"{self.file_name} line {n} is not valid JSON") from e
                    if rec is not None:
                        yield rec


def open_table(path: str, file_name: str, sheet: str | None = None, delimiter: str | None = None,
               encoding: str | None = None):
    """Reader for a file by its extension: has .header and .rows()."""
    ext = os.path.splitext(file_name)[1].lower()
    if ext in (".csv", ".tsv"):
        return CsvReader(path, file_name, delimiter, encoding)
    if ext == ".xlsx":
        return XlsxReader(path, file_name, sheet)
    if ext == ".json":
        return JsonReader(path, file_name)
    if ext in (".jsonl", ".ndjson"):
        return JsonlReader(path, file_name)
    raise FileError(f"{file_name}: use CSV, TSV, XLSX, JSON or JSON Lines")
