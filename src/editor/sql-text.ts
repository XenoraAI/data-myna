import type { Schema, TableInfo } from "../lib/api";
import type { Cell } from "../lib/nlsql/types";

const RESERVED = /^(all|and|any|as|asc|between|by|case|check|column|constraint|create|cross|current_date|default|desc|distinct|else|end|except|exists|false|fetch|for|foreign|from|full|grant|group|having|in|index|inner|intersect|into|is|join|key|keys|leading|left|like|limit|natural|not|null|offset|on|option|or|order|outer|primary|rank|references|right|row|rows|select|set|some|table|then|to|true|union|unique|update|user|using|values|view|when|where|window|with)$/i;

/** A name as it must be written in this database: quoted only when needed. */
export function quoteName(name: string, dialect: Schema["dialect"]): string {
  // Postgres folds unquoted names to lower case, so capitals need quotes there.
  const plain = dialect === "postgres" ? /^[a-z_][a-z0-9_]*$/ : /^[a-z_][a-z0-9_]*$/i;
  if (plain.test(name) && !RESERVED.test(name)) return name;
  if (dialect === "mysql") return `\`${name.replaceAll("`", "``")}\``;
  if (dialect === "tsql") return `[${name.replaceAll("]", "]]")}]`;
  return `"${name.replaceAll('"', '""')}"`;
}

export function tableName(t: Pick<TableInfo, "schema" | "name">, s: Pick<Schema, "dialect" | "defaultSchema">): string {
  const name = quoteName(t.name, s.dialect);
  return !t.schema || t.schema === s.defaultSchema ? name : `${quoteName(t.schema, s.dialect)}.${name}`;
}

/** The query behind "Show rows". */
export function firstRows(t: Pick<TableInfo, "schema" | "name">, s: Pick<Schema, "dialect" | "defaultSchema">): string {
  if (s.dialect === "mongodb") return JSON.stringify({ collection: t.name, pipeline: [{ $limit: 100 }] }, null, 2);
  return s.dialect === "tsql" ? `select top 100 *\nfrom ${tableName(t, s)}` : `select *\nfrom ${tableName(t, s)}\nlimit 100`;
}

export const TEMPLATES = { select: "SELECT with all columns", insert: "INSERT", update: "UPDATE", delete: "DELETE", count: "COUNT" } as const;

/** A query to start from. Values to fill in are comments, so INSERT, UPDATE and DELETE cannot run as they are. */
export function template(kind: keyof typeof TEMPLATES, t: Pick<TableInfo, "schema" | "name" | "columns">, s: Pick<Schema, "dialect" | "defaultSchema">): string {
  const name = tableName(t, s);
  const cols = t.columns.map((c) => ({ name: quoteName(c.name, s.dialect), value: `/* ${c.nativeType.toLowerCase().replaceAll("*/", "")} */`, key: c.isPrimaryKey }));
  const keys = cols.some((c) => c.key) ? cols.filter((c) => c.key) : cols.slice(0, 1);
  const where = `where ${keys.map((c) => `${c.name} = ${c.value}`).join(" and ")}`;
  if (kind === "count") return `select count(*)\nfrom ${name}`;
  if (kind === "delete") return `delete from ${name}\n${where}`;
  if (kind === "update") return `update ${name}\nset ${(cols.some((c) => !c.key) ? cols.filter((c) => !c.key) : cols).map((c) => `${c.name} = ${c.value}`).join(",\n    ")}\n${where}`;
  if (kind === "insert") return `insert into ${name} (${cols.map((c) => c.name).join(", ")})\nvalues (${cols.map((c) => c.value).join(", ")})`;
  return `select ${cols.map((c) => c.name).join(",\n       ")}\nfrom ${name}`;
}

export type CopyAs = "text" | "headings" | "insert" | "json";

/** Rows for the clipboard. Text is tab-separated, as spreadsheets paste it. */
export function copyRows(as: CopyAs, columns: string[], rows: Cell[][], dialect: Schema["dialect"], table = "table_name"): string {
  if (as === "json") return JSON.stringify(rows.map((r) => Object.fromEntries(columns.map((c, i) => [columns.indexOf(c) === i ? c : `${c}_${i + 1}`, r[i]]))), null, 2);
  if (as === "insert") {
    const value = (v: Cell) => {
      if (v === null) return "NULL";
      if (typeof v === "number") return String(v);
      if (typeof v === "boolean") return dialect === "tsql" ? String(Number(v)) : String(v).toUpperCase();
      const text = typeof v === "string" ? v : JSON.stringify(v); // arrays and JSON columns
      return `'${(dialect === "mysql" ? text.replaceAll("\\", "\\\\") : text).replaceAll("'", "''")}'`;
    };
    const head = `INSERT INTO ${table} (${columns.map((c) => quoteName(c, dialect)).join(", ")}) VALUES`;
    return rows.map((r) => `${head} (${r.map(value).join(", ")});`).join("\n");
  }
  const cell = (v: Cell) => {
    const s = v === null ? "" : typeof v === "object" ? JSON.stringify(v) : String(v);
    return /[\t\n\r"]/.test(s) && (rows.length > 1 || columns.length > 1) ? `"${s.replaceAll('"', '""')}"` : s;
  };
  return [...(as === "headings" ? [columns] : []), ...rows].map((r) => r.map(cell).join("\t")).join("\n");
}
