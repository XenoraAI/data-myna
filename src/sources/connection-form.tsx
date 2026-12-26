import { APP_NAME } from "@/lib/name";
import { Check, CircleAlert, Minus, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, type Connection, type Connector, type TestResult } from "@/lib/api";
import { Button, cx, ErrorNote, Field, Input, Segmented, Select, Spinner, useAction } from "@/ui/primitives";
import { SecretInput } from "@/ui/secret-input";
import { ChooseDatabase, DatabaseDialog } from "./database-picker";
import { kindOf } from "./kinds";

const SSL = [["prefer", "Use it if the server offers it"], ["require", "Always"], ["verify-ca", "Always, and check the certificate"], ["verify-full", "Always, and check certificate and host name"], ["disable", "Never"]];

/** Password sign-in needs a user name. MongoDB can also go without sign-in, and a certificate names its own user. */
export const userMissing = (kind: Connector, c: Connection) =>
  c.mode === "fields" && c.authMechanism !== "X509" && !c.username.trim() && (kind !== "mongodb" || !!c.password);

/** The connection fields of one kind of database. With `saved` (the id of the source), blank secrets keep their saved
 * values. `tried`: the person pressed Connect, so say what is missing. */
export function ConnectionForm({ kind, value: c, onChange, saved, tried }: { kind: Connector; value: Connection; onChange: (c: Connection) => void; saved?: string; tried?: boolean }) {
  const set = (p: Partial<Connection>) => onChange({ ...c, ...p });
  const [more, setMore] = useState(!!c.caCert || c.authMechanism === "X509");
  const text = (label: string, key: "host" | "port" | "database" | "username" | "defaultSchema" | "authSource", p: { hint?: string; error?: string; className?: string; placeholder?: string } = {}) => (
    <Field label={label} hint={p.hint} error={p.error} className={p.className}>{(id) => <Input id={id} aria-invalid={!!p.error} value={c[key]} placeholder={p.placeholder} onChange={(e) => set({ [key]: e.target.value })} />}</Field>
  );
  const pem = (label: string, key: "caCert" | "clientCert", hint: string) => (
    <Field label={label} hint={hint}>{(id) => <textarea id={id} rows={3} spellCheck={false} value={c[key]} placeholder={saved && key === "clientCert" ? "Saved. Paste a new one to replace it." : "-----BEGIN CERTIFICATE-----"} onChange={(e) => set({ [key]: e.target.value })} className="field font-mono text-xs" />}</Field>
  );
  const mongo = kind === "mongodb";
  const keeps = !!saved && c.hasPassword && !c.uriDisplay; // of a saved connection string, the password is not known
  return (
    <div className="space-y-4">
      <Segmented label="How to connect" value={c.mode} onChange={(mode) => set({ mode })} options={[{ value: "fields", label: "Fields" }, { value: "uri", label: "Connection string" }]} />
      {c.mode === "uri" ? <>
        <Field label="Connection string" hint={`${saved && c.uriDisplay ? `Saved: ${c.uriDisplay}. Leave blank to keep it.` : "Encrypted on this computer."}${mongo ? " With a database name at its end, such as /shop, only that database is used. Without one, every database that this user may read. /admin is only where you sign in, so it counts as none." : ""}`}>
          {(id) => <SecretInput id={id} what="connection string" value={c.uri} onChange={(e) => set({ uri: e.target.value, chosenDatabase: "" })} className="font-mono"
            placeholder={saved && c.uriDisplay ? "Saved. Paste a new one to replace it." : mongo ? "mongodb+srv://user:password@cluster.example.net/" : `${kind === "postgres" ? "postgresql" : kind === "sqlserver" ? "mssql" : kind}://user:password@host:${kindOf(kind)!.port}/shop`} />}
        </Field>
        <div className="flex items-center gap-3">{c.chosenDatabase && <span>Database: <span className="font-medium">{c.chosenDatabase}</span></span>}<ChooseDatabase kind={kind} connection={c} source={saved} onChange={onChange} /></div>
      </> : <>
        <div className="grid grid-cols-[1fr_110px] gap-3">
          {text("Host", "host")}
          {mongo && c.srv ? <div /> : text("Port", "port")}
        </div>
        {mongo && <label className="flex items-center gap-2"><input type="checkbox" checked={c.srv} onChange={(e) => set({ srv: e.target.checked })} className="accent-(--accent)" />The host is an SRV name, as in MongoDB Atlas</label>}
        <div className="grid grid-cols-2 gap-3">
          {text("User name", "username", { placeholder: kindOf(kind)!.user && `for example ${kindOf(kind)!.user}`, error: tried && userMissing(kind, c) ? "Enter the user name." : undefined })}
          <Field label="Password" hint={keeps ? "Leave blank to keep the saved one." : undefined}>
            {(id) => <SecretInput id={id} what="password" value={c.password} placeholder={keeps ? "Saved. Type to replace it." : ""} onChange={(e) => set({ password: e.target.value })} />}
          </Field>
          {saved && !mongo ? text("Database", "database") : text("Database (optional)", "database", { hint: mongo ? "Leave blank for every database that this user may read." : "Leave blank to choose after connecting." })}
          {(kind === "postgres" || kind === "sqlserver") && (saved || c.database.trim()) && text("Schema", "defaultSchema")}
          {mongo && text("Sign-in database", "authSource")}
        </div>
        <div><ChooseDatabase kind={kind} connection={c} source={saved} onChange={onChange} /></div>
      </>}
      <button type="button" aria-expanded={more} onClick={() => setMore(!more)} className="block text-accent hover:underline">{more ? "Hide security options" : "Security options"}</button>
      {more && (
        <div className="space-y-4 rounded-xl border p-4">
          <Field label="Encrypted connection (TLS)">{(id) => <Select id={id} value={c.sslMode} onChange={(e) => set({ sslMode: e.target.value })}>{SSL.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</Select>}</Field>
          {pem("Server's CA certificate", "caCert", "Only for private or cloud certificates, such as AWS RDS.")}
          {kind !== "sqlserver" && <>
            <label className="flex items-center gap-2"><input type="checkbox" checked={c.authMechanism === "X509"} onChange={(e) => set({ authMechanism: e.target.checked ? "X509" : "DEFAULT" })} className="accent-(--accent)" />Sign in with a client certificate</label>
            {c.authMechanism === "X509" && pem("Client certificate and private key", "clientCert", "Both in one text, PEM format.")}
          </>}
        </div>
      )}
    </div>
  );
}

/** Goes on with the connection, or shows why it does not work. "choose": the server wants to know which database. */
export type Submit = (c: Connection, show: (t: TestResult) => void) => Promise<"choose" | void>;

/** The whole first place, when a source is added and in its settings. `children`: what belongs to the SQL Editor. */
export function ConnectionStep({ kind, value: c, onChange, saved, label, onSubmit, children }: { kind: Connector; value: Connection; onChange: (c: Connection) => void; saved?: string; label: string; onSubmit: Submit; children: ReactNode }) {
  const [test, setTest] = useState<TestResult>();
  const [tried, setTried] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const { busy, error, run: act } = useAction();
  const run = (fn: () => Promise<unknown>) => { setTried(true); setTest(undefined); if (!userMissing(kind, c)) void act(fn); };
  const submit = (now: Connection) => run(async () => { if (await onSubmit(now, setTest) === "choose") setChoosing(true); });
  return (
    <div className="max-w-[560px] space-y-6">
      <form className="space-y-5" onSubmit={(e) => { e.preventDefault(); submit(c); }}>
        <ConnectionForm kind={kind} value={c} onChange={(next) => { setTest(undefined); onChange(next); }} saved={saved} tried={tried} />
        {test && <TestSteps result={test} />}
        {error && <ErrorNote error={error} />}
        <div className="flex gap-2">
          <Button type="submit" variant="primary" busy={busy}>{label}</Button>
          <Button disabled={busy} onClick={() => run(async () => setTest(await api.testConnection(kind, c, saved)))}>Test</Button>
          {busy && <Spinner label="Connecting and reading the database" />}
        </div>
      </form>
      {choosing && <DatabaseDialog kind={kind} connection={c} source={saved} onClose={() => setChoosing(false)} onChange={(next) => { onChange(next); submit(next); }} />}
      <section className="space-y-3 border-t pt-5"><h2 className="font-medium">SQL Editor</h2>{children}</section>
    </div>
  );
}

export function TestSteps({ result }: { result: TestResult }) {
  const icon = { passed: Check, warning: CircleAlert, failed: X, skipped: Minus };
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { if (!result.ok) box.current?.scrollIntoView({ block: "nearest" }); }, [result]); // the reason is at its end
  return (
    <div ref={box} className="selectable scroll-my-4 space-y-2 rounded-xl border p-4" role="status">
      <ul className="space-y-1.5">
        {result.steps.map((s) => {
          const I = icon[s.state];
          return (
            <li key={s.id} className="flex items-start gap-2">
              <I className={cx("mt-0.5 size-4 shrink-0", s.state === "passed" ? "text-good" : s.state === "failed" ? "text-bad" : s.state === "warning" ? "text-warn" : "text-faint")} />
              <span className="min-w-0"><span className={s.state === "skipped" ? "text-faint" : ""}>{s.label}</span>{s.detail && s.detail !== result.error?.message && <span className="text-muted wrap-anywhere">, {s.detail.replace(/^\[Errno -?\d+\] /, "")}</span>}</span>
            </li>
          );
        })}
      </ul>
      {result.error && <div className="border-t pt-2"><p className="text-bad wrap-anywhere">{result.error.message}</p>{result.error.hint && <p className="text-muted">{result.error.hint}</p>}</div>}
      {result.writeAccessDetected && <p className="border-t pt-2 text-muted">This login can also change data. {APP_NAME} only sends read-only queries, but a read-only login is safer.</p>}
    </div>
  );
}
