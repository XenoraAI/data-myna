import { SquareTerminal } from "lucide-react";
import { toast, toastError } from "@/lib/state";
import { showTerminal } from "@/terminal/state";
import { IconButton } from "./primitives";

/** Opens the terminal panel. The query goes to the clipboard: the person pastes it, the app never types it. */
export function TerminalButton({ query }: { query: string }) {
  async function open() {
    try {
      await navigator.clipboard.writeText(query);
      toast("The query is copied. Paste it in the terminal.");
    } catch (e) { toastError(e); }
    showTerminal();
  }
  return <IconButton label="Open terminal" icon={SquareTerminal} onClick={open} />;
}
