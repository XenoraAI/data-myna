import type { Connector } from "@/lib/api";

/** MongoDB has collections. A loaded file is a table. */
export const nounOf = (kind: Connector) => (kind === "mongodb" ? "collection" : "table");
/** Above this many tables the person is asked, or picks them: the AI reads a description of every selected one. */
export const MANY = 60;
export const MOST = 500;
/** What the choice is for. The engine holds the AI to it: its guard refuses a query on any other table. */
export const purpose = (noun: string) => ({
  title: `Select ${noun}s to ask questions about`,
  text: `The AI uses only the selected ${noun}s to answer your questions. The SQL Editor can still use every ${noun}.`,
});
