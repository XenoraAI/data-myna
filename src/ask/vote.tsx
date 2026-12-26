import { BadgeCheck, ThumbsDown, ThumbsUp } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import { REASONS, type Vote } from "@/lib/nlsql/types";
import { VerifyDialog } from "@/quality/dialogs";
import { Button, IconButton, Input, Segmented } from "@/ui/primitives";
import { breakSql } from "./sql";

export function Thumbs({ vote, onVote }: { vote?: Vote; onVote: (v?: Vote) => void }) {
  return ([[1, "Good answer", ThumbsUp], [-1, "Something is wrong", ThumbsDown]] as const).map(([value, label, icon]) => (
    <IconButton key={value} label={label} icon={icon} aria-pressed={vote?.value === value} active={vote?.value === value} onClick={() => onVote(vote?.value === value ? undefined : { value })} />
  ));
}

/** What a vote leads to: a verified question after a good one, the reason after a bad one. `source`: unset when its query can't be saved. */
export function AfterVote({ vote, onVote, question, sql, source, onTerm, chat, id }: { vote: Vote; onVote: (v?: Vote) => void; question: string; sql?: string; source?: string; /** Set when the answer calculated something. */ onTerm?: () => void; chat: string; id: string }) {
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState(vote.note ?? "");
  const good = vote.value === 1;
  const keepNote = () => { if (note.trim() !== (vote.note ?? "")) onVote({ ...vote, note: note.trim() }); };
  const dialog = saving && source && (
    <VerifyDialog source={source} title={good ? "Save as a verified question" : "Correct the query"} question={question} sql={breakSql(sql ?? "")} seen={good} onClose={() => setSaving(false)}
      onSaved={async () => { onVote({ ...vote, saved: true }); if (!good) await api.resolveAnswer(chat, id, true); }} />
  );
  const saved = <span className="flex items-center gap-1.5 text-muted"><BadgeCheck className="size-3.5 text-good" />Saved as a verified question</span>;
  if (good) {
    if (!source) return null;
    return <div className="flex flex-wrap items-center gap-2 text-xs text-muted">{vote.saved ? saved : <><Button small icon={BadgeCheck} onClick={() => setSaving(true)}>Save as a verified question</Button>Similar questions then follow its query.</>}{dialog}</div>;
  }
  return (
    <div className="max-w-[680px] space-y-2.5 rounded-xl border px-4 py-3">
      <p className="font-medium">What is wrong?</p>
      <Segmented label="What is wrong?" value={vote.reason ?? ""} onChange={(reason) => reason && onVote({ ...vote, note: note.trim(), reason })} options={(Object.keys(REASONS) as (keyof typeof REASONS)[]).map((value) => ({ value, label: REASONS[value] }))} />
      <Input aria-label="Note" placeholder="Add a note, if you like" maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} onBlur={keepNote} onKeyDown={(e) => { if (e.key === "Enter") keepNote(); }} />
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
        {source && (vote.saved ? saved : <Button small onClick={() => setSaving(true)}>Correct the query</Button>)}
        {onTerm && !vote.saved && <Button small onClick={onTerm}>Set the term</Button>}
        This stays on your computer. You find the answer again under Quality.
      </div>
      {dialog}
    </div>
  );
}
