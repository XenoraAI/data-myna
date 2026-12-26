// Adding a data source goes through the same places, in the same order and with the same parts, as its settings.
import { useEffect, useRef } from "react";
import { cannotChange } from "@/editor/confirm-changes";
import type { Connector } from "@/lib/api";
import { leaveNow, leaving } from "@/lib/state";
import { Checkbox, Confirm, cx } from "@/ui/primitives";

export type Place = "connection" | "data" | "answers";
/** The tabs of the settings, and the steps when a source is added. Loaded files have no connection: there the first step is the files. */
export const placesOf = (kind: Connector, adding = false): [Place, string][] => [
  ...(kind !== "files" ? [["connection", "Connection"] as [Place, string]] : adding ? [["connection", "Files"] as [Place, string]] : []),
  ["data", kind === "mongodb" ? "Collections and context" : "Tables and context"], ["answers", "Answers"]];

/** Where one is while a source is added. The buttons below lead on and back. */
export function Steps({ kind, now }: { kind: Connector; now: Place }) {
  const row = useRef<HTMLOListElement>(null), places = placesOf(kind, true), at = places.findIndex(([p]) => p === now);
  useEffect(() => { row.current?.closest(".overflow-y-auto")?.scrollTo(0, 0); }, [now]);
  return (
    <ol ref={row} aria-label="Steps" className="mb-5 flex flex-wrap gap-x-5 border-b">
      {places.map(([p, label], i) => <li key={p} aria-current={p === now ? "step" : undefined} className={cx("-mb-px border-b-2 pb-2", p === now ? "border-accent font-medium" : "border-transparent", i > at ? "text-faint" : i < at && "text-muted")}>{i + 1}. {label}</li>)}
    </ol>
  );
}

/** Asks before a screen is left with something that is not saved. */
export function Leaving({ text }: { text: string }) {
  return leaving.use() && <Confirm title="Leave without saving?" text={text} action="Leave without saving" cancel="Stay here" onClose={() => leaving.set(null)} onConfirm={leaveNow} />;
}

/** The part of a connection that is for the SQL Editor. */
export function ReadOnlyBox({ kind, checked, onChange }: { kind: Connector; checked: boolean; onChange: (on: boolean) => void }) {
  const never = cannotChange(kind);
  return never ? <p className="text-muted">Read-only. {never}</p> : (
    <Checkbox checked={checked} onChange={onChange}>
      Read-only
      <span className="block text-xs text-muted">{kind === "files" ? "Turn it on to protect these tables. While it is off, you can add, edit and delete data" : "Turn it on for a database that must not change, such as a live one. While it is off, you can add, edit and delete data as far as the login may"}, and you confirm every change first. AI can only read, always.</span>
    </Checkbox>
  );
}
