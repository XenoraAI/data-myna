import { APP_NAME } from "@/lib/name";
import { Check, ExternalLink, FolderOpen, Monitor, Moon, Server, Sun, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";
import anthropic from "@/assets/brands/claude-ai.svg";
import deepseek from "@/assets/brands/deepseek.svg";
import google from "@/assets/brands/google-gemini.svg";
import mistral from "@/assets/brands/mistral-ai.svg";
import openai from "@/assets/brands/openai.svg";
import { api, type Provider } from "@/lib/api";
import { ai, goneName, keys, modelGone, sources, theme, toast, toastError, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { LogoTile } from "@/ui/logo-tile";
import { Button, Confirm, cx, ErrorNote, Field, Input, Segmented, Select, useAction } from "@/ui/primitives";
import { SecretInput } from "@/ui/secret-input";

const LOGOS: Record<string, string> = { anthropic, openai, google, deepseek, mistral };

function ProviderRow({ p }: { p: Provider }) {
  const [open, setOpen] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [key, setKey] = useState("");
  const [url, setUrl] = useState(p.baseUrl || "http://localhost:11434/v1");
  const { busy, error, run, setError } = useAction();
  const custom = p.id === "custom";
  const off = !!keys.use()?.problem; // all of them, until the keychain is open
  const fallback = ai.use()?.defaultModel;
  const users = (sources.use() ?? []).filter((s) => (s.llmConfigId ?? fallback)?.startsWith(`${p.id}/`)).map((s) => s.name);
  // The server is not on this computer: the engine asks first, and nothing was sent yet.
  const elsewhere = error?.code === "ADDRESS_NETWORK" ? "network" : error?.code === "ADDRESS_INTERNET" ? "internet" : undefined;
  const save = (agreed?: "network" | "internet") => run(async () => {
    ai.set(await api.saveProvider(p.id, { apiKey: key, ...(custom ? { baseUrl: url, agreed } : {}) }));
    setKey("");
    setOpen(false);
    toast(`${p.name} is ready`);
  });
  return (
    <li className="px-4 py-3">
      <div className="flex min-h-8 items-center gap-3">
        <LogoTile logo={LOGOS[p.id]} icon={Server} />
        <div className="min-w-0 flex-1">
          <h3 className="font-medium">{p.name}</h3>
          <p className="truncate text-xs text-muted">{p.connected ? (custom ? p.baseUrl : p.models.map((m) => m.name).join(", ")) : custom ? "Ollama, LM Studio, or any server with the OpenAI chat API" : p.models.map((m) => m.name).join(", ")}</p>
        </div>
        {p.connected && (p.locked ? <span className="text-xs text-warn">{off ? "Off" : "Enter again"}</span> : <span className="flex items-center gap-1 text-xs text-good"><Check className="size-3.5" />Ready</span>)}
        {!open && <Button small onClick={() => setOpen(true)}>{p.connected ? "Change" : custom ? "Connect" : "Add key"}</Button>}
        {!open && p.connected && <Button small variant="ghost" onClick={() => setRemoving(true)}>Remove</Button>}
      </div>
      {open && (
        <form className="mt-3 space-y-3" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          {custom && <Field label="Server address">{(id) => <Input id={id} autoFocus value={url} onChange={(e) => { setUrl(e.target.value); setError(null); }} className="font-mono" />}</Field>}
          <Field label={custom ? "API key, if the server needs one" : "API key"} hint={p.keysUrl && <a href={p.keysUrl} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-accent hover:underline">Get a key from {p.name}<ExternalLink className="size-3" /></a>}>
            {(id) => <SecretInput id={id} what="API key" autoFocus={!custom} value={key} onChange={(e) => setKey(e.target.value)} className="font-mono" />}
          </Field>
          {error && <ErrorNote error={error}>{elsewhere && <Button small busy={busy} onClick={() => save(elsewhere)}>Use this address</Button>}</ErrorNote>}
          <div className="flex gap-2">
            <Button type="submit" variant="primary" busy={busy} disabled={!custom && !key.trim()}>{busy ? "Checking" : "Check and save"}</Button>
            <Button disabled={busy} onClick={() => { setOpen(false); setKey(""); setError(null); }}>Cancel</Button>
          </div>
        </form>
      )}
      {removing && <Confirm title={`Remove ${p.name}?`} action={custom ? "Remove" : "Remove key"}
        text={`${custom ? "The address and key are" : "The key is"} deleted from this computer. Your chats and data sources stay.${users.length ? ` ${users.length === 1 ? "This data source uses" : "These data sources use"} it: ${users.join(", ")}. You are asked before any of their questions go to another provider.` : ""}`} onClose={() => setRemoving(false)} onConfirm={async () => ai.set(await api.removeProvider(p.id))} />}
    </li>
  );
}

function Ai() {
  const settings = ai.use();
  const ready = settings?.providers.filter((p) => p.connected) ?? [];
  const [keychain, setKeychain] = useState(true);
  useEffect(() => { void window.desktop.about().then((a) => setKeychain(a.keychain)); }, []);
  return (
    <div className="space-y-7">
      {!keychain && (
        <p className="flex items-start gap-2.5 rounded-lg bg-warn-soft px-3 py-2.5"><TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" />This computer has no unlocked keychain, so keys and passwords are encrypted with a key that sits in the data folder. Set up a system keyring (GNOME Keyring or KWallet) for full protection.</p>
      )}
      {ready.length > 0 && (
        <Field label="Default model" hint="Used wherever no other model is chosen." className="max-w-80">{(id) => (
          <Select id={id} value={settings?.defaultModel ?? ""} onChange={(e) => api.setDefaultModel(e.target.value).then(ai.set, toastError)}>
            {modelGone(settings, settings?.defaultModel) && <option value={settings!.defaultModel!}>{goneName(settings!.defaultModel!)}</option>}
            {ready.map((p) => <optgroup key={p.id} label={p.name}>{p.models.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}</optgroup>)}
          </Select>
        )}</Field>
      )}
      {settings && (
        <Field label="Rows read from each source" hint="The most, for a question about several data sources. The rows stay on this computer. More rows need more memory." className="max-w-80">{(id) => (
          <Select id={id} value={settings.sourceRows} onChange={(e) => api.setSourceRows(Number(e.target.value)).then(ai.set, toastError)}>
            {[10_000, 50_000, 100_000, 250_000, 500_000].map((n) => <option key={n} value={n}>{n.toLocaleString()}</option>)}
          </Select>
        )}</Field>
      )}
      <section>
        <h2 className="mb-2 font-medium">Providers</h2>
        <ul className="divide-y rounded-xl border">{settings?.providers.map((p) => <ProviderRow key={p.id} p={p} />)}</ul>
        <p className="mt-3 text-muted">You pay the provider directly for what you use. It gets your questions, the names and descriptions of your tables and columns, some sample values, and the first rows of results, personal data included. With a server on this computer, nothing leaves it.</p>
      </section>
    </div>
  );
}

function General() {
  const now = theme.use();
  const [about, setAbout] = useState<{ version: string; dataDir: string }>();
  useEffect(() => { void window.desktop.about().then(setAbout); }, []);
  return (
    <dl className="divide-y rounded-xl border [&>div]:flex [&>div]:min-h-14 [&>div]:items-center [&>div]:gap-6 [&>div]:px-4 [&>div]:py-3 [&_dt]:flex-1">
      <div><dt className="font-medium">Appearance</dt><dd><Segmented label="Appearance" value={now} onChange={theme.set} options={[{ value: "system", label: "System", icon: Monitor }, { value: "light", label: "Light", icon: Sun }, { value: "dark", label: "Dark", icon: Moon }]} /></dd></div>
      <div><dt><span className="font-medium">Data folder</span><span className="selectable block text-xs wrap-anywhere text-muted">{about?.dataDir}</span></dt><dd><Button icon={FolderOpen} onClick={() => window.desktop.openDataFolder()}>Open</Button></dd></div>
      <div><dt><span className="font-medium">{APP_NAME}</span><span className="block text-xs text-muted">Version {about?.version}. Open source, Apache 2.0 license.</span></dt></div>
    </dl>
  );
}

export function SettingsScreen({ tab }: { tab: "ai" | "general" }) {
  return (
    <Page title="Settings">
      <div role="tablist" aria-label="Settings" className="tabs mb-6 flex gap-5 border-b">
        {([["ai", "AI models"], ["general", "General"]] as const).map(([k, label]) => (
          <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => view.set({ name: "settings", tab: k })} className={cx("-mb-px border-b-2 pb-2", tab === k ? "border-accent font-medium" : "border-transparent text-muted hover:text-ink")}>{label}</button>
        ))}
      </div>
      {tab === "ai" ? <Ai /> : <General />}
    </Page>
  );
}
