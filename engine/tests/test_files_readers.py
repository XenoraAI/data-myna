"""File readers and type rules."""
import json
import os
import shutil
import tempfile
import unittest

from files.errors import FileError
from files.readers import open_table
from files.types import TypeGuess, convert


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def file(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, 'wb') as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path


class ReaderTest(_Tmp):
    def test_csv_bom_and_header(self):
        r = open_table(self.file('a.csv', '\ufeffOrder Date,Total\n2024-01-02,"1,200"\n\n2024-01-03,5\n'), 'a.csv')
        self.assertEqual(r.header, ['Order Date', 'Total'])
        self.assertEqual(list(r.rows()), [['2024-01-02', '1,200'], ['2024-01-03', '5']])
        self.assertEqual(list(r.rows()), [['2024-01-02', '1,200'], ['2024-01-03', '5']])  # second pass

    def test_csv_latin1_semicolon(self):
        r = open_table(self.file('b.csv', 'name;city\nJos\xe9;M\xfcnchen\n'.encode('latin-1')), 'b.csv')
        self.assertEqual(list(r.rows()), [['José', 'München']])

    def test_duplicate_blank_headers(self):
        r = open_table(self.file('c.csv', 'a,,a\n1,2,3\n'), 'c.csv')
        self.assertEqual(r.header, ['a', 'column_2', 'a_3'])

    def test_xlsx_sheet(self):
        import datetime
        import openpyxl
        wb = openpyxl.Workbook()
        wb.active.title = 'First'
        ws = wb.create_sheet('Sales')
        ws.append(['day', 'amount'])
        ws.append([datetime.date(2024, 1, 2), 10.0])
        ws.append([None, None])
        path = os.path.join(self.dir, 'w.xlsx')
        wb.save(path)
        r = open_table(path, 'w.xlsx', 'Sales')
        self.assertEqual(r.header, ['day', 'amount'])
        self.assertEqual(list(r.rows()), [['2024-01-02', '10']])
        with self.assertRaises(FileError):
            open_table(path, 'w.xlsx', 'Nope')

    def test_json_union_keys_nested_as_text(self):
        r = open_table(self.file('d.json', json.dumps({'data': [{'a': 1}, {'b': {'x': 1}, 'a': None}]})), 'd.json')
        self.assertEqual(r.header, ['a', 'b'])
        self.assertEqual(list(r.rows()), [['1', ''], ['', '{"x": 1}']])

    def test_jsonl(self):
        r = open_table(self.file('e.jsonl', '{"a": 1, "b": true}\n\n{"a": 2}\n'), 'e.jsonl')
        self.assertEqual(r.header, ['a', 'b'])
        self.assertEqual(list(r.rows()), [['1', 'True'], ['2', '']])

    def test_json_lines_in_json_file_and_null_records(self):
        r = open_table(self.file('f.json', '{"a": 1}\n{"a": 2}\n'), 'f.json')
        self.assertEqual(list(r.rows()), [['1'], ['2']])
        r = open_table(self.file('g.json', '[{"a": 1}, null]'), 'g.json')
        self.assertEqual(list(r.rows()), [['1']])

    def test_windows_1252_en_dash(self):
        path = os.path.join(self.dir, 'w.csv')
        with open(path, 'wb') as f:
            f.write('size,n\n6\u201319 employees,1\n'.encode('cp1252'))
        self.assertEqual(list(open_table(path, 'w.csv').rows()), [['6\u201319 employees', '1']])

    def test_encoding_from_preview(self):
        path = os.path.join(self.dir, 'u.csv')
        with open(path, 'wb') as f:
            f.write('a\n\u00e9t\u00e9\n'.encode('utf-16'))
        self.assertEqual(list(open_table(path, 'u.csv', encoding='utf-16').rows()), [['\u00e9t\u00e9']])
        with open(path, 'wb') as f:
            f.write('a\n\u00e9\n'.encode('cp1252'))
        with self.assertRaisesRegex(FileError, 'not valid UTF-8'):
            open_table(path, 'u.csv', encoding='utf-8')

    def test_delimiter_from_preview(self):
        r = open_table(self.file('h.csv', 'a|b\n"x,y"|2\n'), 'h.csv', delimiter='|')
        self.assertEqual(r.header, ['a', 'b'])
        self.assertEqual(list(r.rows()), [['x,y', '2']])

    def test_bad_extension(self):
        with self.assertRaises(FileError):
            open_table(self.file('x.pdf', 'x'), 'x.pdf')


class TypeTest(unittest.TestCase):
    def test_infer_convert(self):
        g = TypeGuess(6)
        for row in (['1', '1.5', 'yes', '2024-01-02', '2024-01-02', 'x'],
                    ['1,200', '', 'no', '2024-02-03', '2024-01-02T11:00:00Z', '3'],
                    ['', '', '', '', '', '']):
            g.add(row)
        self.assertEqual(g.types(), ['integer', 'decimal', 'boolean', 'date', 'timestamp', 'text'])
        self.assertEqual(TypeGuess(1).types(), ['text'])
        zips = TypeGuess(2)
        zips.add(['00123', '-']); zips.add(['04501', '1.5'])
        self.assertEqual(zips.types(), ['text', 'text'])
        self.assertEqual(convert('1,200', 'integer'), 1200)
        self.assertIsNone(convert('', 'integer'))
        self.assertTrue(convert('Yes', 'boolean'))
        with self.assertRaises(ValueError):
            convert('abc', 'decimal')
