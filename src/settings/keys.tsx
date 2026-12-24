// Saved API keys and passwords, when the system's keychain does not open them.
import { TriangleAlert } from "lucide-react";
import { useState } from "react";
import { ApiError } from "@/lib/api";
import { APP_NAME } from "@/lib/name";
import { keys } from "@/lib/state";
import { Button, Confirm, Dialog, ErrorNote, useAction } from "@/ui/primitives";

const mac = window.desktop.platform === "darwin";
const LOGIN = "Type the password you use to log in to this Mac and choose Always Allow. Only macOS sees that password, never DataMyna.".replace("DataMyna", APP_NAME);

/** At the top of the window until the keys open. Everything that needs no saved key works meanwhile. */
export function KeysBar() {
  const problem = keys.use()?.problem;
  const [how, setHow] = useState(false);
  const [fresh, setFresh] = useState(false);
  const { busy, error, run } = useAction();
  if (!problem) return null;
  const damaged = problem === "damaged";
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b bg-warn-soft px-4 py-2.5">
      <TriangleAlert className="size-4 shrink-0 text-warn" />
      <p className="min-w-64 flex-1">{damaged ? `${APP_NAME} can't open its saved keys, because their file is damaged. AI answers and saved database passwords are off.`
        : `${APP_NAME} can't open its saved keys, because ${mac ? "macOS" : "your system's keychain"} refused access. AI answers and saved database passwords are off until you allow it.`}</p>
      {damaged ? <Button small onClick={() => setFresh(true)}>Start with new keys</Button> : <>
        <Button small variant="primary" busy={busy} onClick={() => run(() => window.desktop.retryKeys())}>Try again</Button>
        <Button small onClick={() => setHow(true)}>How to allow it</Button></>}
      {error && <ErrorNote error={error} />}
      <Dialog open={how} onClose={() => setHow(false)} title="How to allow it" footer={<Button onClick={() => setHow(false)}>Close</Button>}>
        <ol className="list-decimal space-y-2 pl-5">
          <li>Choose <b>Try again</b>. {APP_NAME} closes and opens again.</li>
          {mac ? <><li>macOS asks about “{APP_NAME} Safe Storage”. {LOGIN}</li><li>If macOS does not ask, lock and unlock your Mac, then try again.</li></>
            : <li>If your system asks to unlock the keychain or keyring, allow it.</li>}
        </ol>
        <p className="mt-3 text-muted">Nothing is lost: your saved keys and passwords stay encrypted on this computer.</p>
      </Dialog>
      {fresh && <Confirm title="Start with new keys?" action="Start with new keys" text="Your chats, files and data sources stay. You enter your API keys and database passwords again. The damaged file is kept."
        onClose={() => setFresh(false)} onConfirm={async () => { if (!await window.desktop.freshKeys()) throw new ApiError("New keys could not be saved.", "Close the app and open it again.", "KEYS"); }} />}
    </div>
  );
}
