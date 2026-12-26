import { AlertCircle, Check, ChevronDown, Loader2, X } from "lucide-react";
import { Dialog as RxDialog, DropdownMenu, Tooltip } from "radix-ui";
import { useId, useState, type ButtonHTMLAttributes, type ComponentType, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes } from "react";
import { ApiError, toError } from "@/lib/api";
import { toasts } from "@/lib/state";

export const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(" ");
export type Icon = ComponentType<{ className?: string }>;

const VARIANT = {
  primary: "bg-accent text-on-accent hover:bg-accent-hover",
  secondary: "border border-strong bg-panel text-ink hover:bg-hover",
  ghost: "text-muted hover:bg-hover hover:text-ink",
  danger: "border border-strong bg-panel text-bad hover:bg-bad-soft",
};

export function Button({ variant = "secondary", busy, icon: I, small, className, children, disabled, ...p }: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: keyof typeof VARIANT; busy?: boolean; icon?: Icon; small?: boolean;
}) {
  return (
    <button type="button" {...p} disabled={disabled || busy}
      className={cx("inline-flex shrink-0 items-center justify-center gap-1.5 rounded-lg font-medium whitespace-nowrap transition-colors disabled:opacity-50",
        small ? "h-7 px-2.5 text-xs" : "h-8 px-3 text-sm", VARIANT[variant], className)}>
      {busy ? <Loader2 className="size-3.5 animate-spin" /> : I && <I className="size-3.5" />}
      {children}
    </button>
  );
}

/** A button that is only an icon. `label` is its tooltip and its name for screen readers. */
export function IconButton({ label, icon: I, className, active, side = "bottom", ...p }: ButtonHTMLAttributes<HTMLButtonElement> & {
  label: string; icon: Icon; active?: boolean; side?: "top" | "bottom" | "right";
}) {
  return (
    <Tooltip.Root>
      <Tooltip.Trigger asChild>
        <button type="button" aria-label={label} {...p}
          className={cx("grid size-7 shrink-0 place-items-center rounded-md text-muted transition-colors hover:bg-hover hover:text-ink disabled:opacity-40",
            active && "bg-active text-ink", className)}>
          <I className="size-4" />
        </button>
      </Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content side={side} sideOffset={6} className="z-50 rounded-md bg-ink px-2 py-1 text-xs text-bg">{label}</Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}

export function Field({ label, hint, error, children, className }: { label: string; hint?: ReactNode; error?: string; children: (id: string) => ReactNode; className?: string }) {
  const id = useId();
  return (
    <div className={cx("space-y-1.5", className)}>
      <label htmlFor={id} className="block text-sm font-medium">{label}</label>
      {children(id)}
      {error ? <p role="alert" className="text-xs text-bad">{error}</p> : hint && <p className="text-xs text-muted">{hint}</p>}
    </div>
  );
}

export const Input = ({ className, ...p }: InputHTMLAttributes<HTMLInputElement>) =>
  <input spellCheck={false} autoComplete="off" {...p} className={cx("field h-8", className)} />;

export const Select = ({ className, children, ...p }: SelectHTMLAttributes<HTMLSelectElement>) => (
  <span className={cx("relative block", className)}>
    <select {...p} className="field h-8 appearance-none pr-8">{children}</select>
    <ChevronDown className="pointer-events-none absolute top-2.5 right-2.5 size-3.5 text-muted" />
  </span>
);

export function Checkbox({ checked, onChange, children, label, some, disabled }: { checked: boolean; onChange: (v: boolean) => void; children?: ReactNode; label?: string; some?: boolean; disabled?: boolean }) {
  return (
    <label className="flex items-start gap-2.5">
      <span className="relative mt-0.5 grid size-4 shrink-0 place-items-center">
        <input type="checkbox" checked={checked} disabled={disabled} aria-label={label} onChange={(e) => onChange(e.target.checked)} ref={(el) => { if (el) el.indeterminate = !!some && !checked; }}
          className="peer size-4 appearance-none rounded border border-strong bg-panel transition-colors disabled:opacity-50 checked:border-accent checked:bg-accent indeterminate:border-accent indeterminate:bg-accent" />
        {checked ? <Check className="pointer-events-none absolute size-3 text-on-accent" strokeWidth={3} />
          : some && <span className="pointer-events-none absolute h-0.5 w-2 rounded bg-on-accent" />}
      </span>
      {children && <span className="min-w-0">{children}</span>}
    </label>
  );
}

export function Segmented<T extends string>({ label, value, onChange, options }: {
  label: string; value: T; onChange: (v: T) => void; options: { value: T; label: string; title?: string; icon?: Icon }[];
}) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex rounded-lg bg-active p-0.5">
      {options.map((o) => (
        <button key={o.value} type="button" role="radio" aria-checked={value === o.value} title={o.title} onClick={() => onChange(o.value)}
          className={cx("inline-flex h-6 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium transition-colors", value === o.value ? "bg-raised text-ink shadow-card" : "text-muted hover:text-ink")}>
          {o.icon && <o.icon className="size-3.5" />}{o.label}
        </button>
      ))}
    </div>
  );
}

export function Dialog({ open, onClose, title, description, children, footer, wide }: {
  open: boolean; onClose: () => void; title: string; description?: ReactNode; children?: ReactNode; footer?: ReactNode; wide?: boolean;
}) {
  return (
    <RxDialog.Root open={open} onOpenChange={(o) => { if (!o) onClose(); }}>
      <RxDialog.Portal>
        <RxDialog.Overlay className="fixed inset-0 z-40 bg-black/30" />
        <RxDialog.Content {...(description ? {} : { "aria-describedby": undefined })}
          className={cx("appear fixed inset-x-0 top-[16vh] z-40 mx-auto flex max-h-[72vh] flex-col rounded-xl bg-panel shadow-pop outline-none", wide ? "w-[640px]" : "w-[440px]")}>
          <div className="flex items-start gap-3 px-5 pt-4">
            <div className="min-w-0 flex-1">
              <RxDialog.Title className="text-base font-semibold">{title}</RxDialog.Title>
              {description && <RxDialog.Description className="mt-1 text-sm text-muted">{description}</RxDialog.Description>}
            </div>
            <RxDialog.Close asChild><button type="button" aria-label="Close" className="grid size-7 place-items-center rounded-md text-muted hover:bg-hover hover:text-ink"><X className="size-4" /></button></RxDialog.Close>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
          {footer && <div className="flex justify-end gap-2 border-t px-5 py-3">{footer}</div>}
        </RxDialog.Content>
      </RxDialog.Portal>
    </RxDialog.Root>
  );
}

/** Asks before something that cannot be undone. */
export function Confirm({ title, text, action, cancel = "Cancel", onConfirm, onClose }: { title: string; text: string; action: string; cancel?: string; onConfirm: () => Promise<void> | void; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError>();
  return (
    <Dialog open onClose={onClose} title={title} description={text} footer={<>
      <Button onClick={onClose}>{cancel}</Button>
      <Button variant="danger" busy={busy} onClick={async () => {
        setBusy(true);
        try { await onConfirm(); onClose(); } catch (e) { setError(toError(e)); setBusy(false); }
      }}>{action}</Button>
    </>}>{error && <ErrorNote error={error} />}</Dialog>
  );
}

export interface MenuItem { label: string; icon?: Icon; onSelect: () => void; danger?: boolean; checked?: boolean; note?: string; disabled?: boolean }

/** `groups`: lists of items with a line between them; a group may have a heading. */
export function Menu({ trigger, groups, align = "start", side }: { trigger: ReactNode; groups: { heading?: string; items: MenuItem[] }[]; align?: "start" | "end"; side?: "top" | "bottom" }) {
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>{trigger}</DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align={align} side={side} sideOffset={6} collisionPadding={8}
          // The focus goes back to the button, but never away from where the person went on in the meantime.
          onCloseAutoFocus={(e) => { if (document.activeElement !== document.body) e.preventDefault(); }}
          className="appear z-50 max-h-[min(420px,var(--radix-dropdown-menu-content-available-height))] min-w-48 max-w-80 overflow-y-auto rounded-xl bg-panel p-1 shadow-pop">
          {groups.filter((g) => g.items.length).map((g, i) => (
            <DropdownMenu.Group key={i} className={cx(i > 0 && "mt-1 border-t pt-1")}>
              {g.heading && <DropdownMenu.Label className="px-2.5 pt-1.5 pb-1 text-xs text-faint">{g.heading}</DropdownMenu.Label>}
              {g.items.map((it, k) => (
                <DropdownMenu.Item key={k} onSelect={it.onSelect} disabled={it.disabled}
                  className={cx("flex items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-sm outline-none data-disabled:opacity-45 data-highlighted:bg-hover", it.danger && "text-bad")}>
                  {it.icon && <it.icon className={cx("size-4 shrink-0", !it.danger && "text-muted")} />}
                  <span className="min-w-0 flex-1 truncate">{it.label}</span>
                  {it.note && <span className="text-xs text-faint">{it.note}</span>}
                  {it.checked && <Check className="size-3.5 text-accent" />}
                </DropdownMenu.Item>
              ))}
            </DropdownMenu.Group>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

export function ErrorNote({ error, children }: { error: { message: string; hint?: string | null }; children?: ReactNode }) {
  return (
    <div role="alert" className="selectable flex items-start gap-2.5 rounded-lg bg-bad-soft px-3 py-2.5 text-sm">
      <AlertCircle className="mt-0.5 size-4 shrink-0 text-bad" />
      <div className="min-w-0 flex-1 space-y-0.5">
        <p className="wrap-anywhere">{error.message}</p>
        {error.hint && <p className="wrap-anywhere text-muted">{error.hint}</p>}
      </div>
      {children}
    </div>
  );
}

export const Spinner = ({ label }: { label: string }) => (
  <div role="status" className="flex items-center gap-2.5 text-sm text-muted"><Loader2 className="size-4 animate-spin text-accent" />{label}</div>
);

export function StatusDot({ status }: { status: string }) {
  return <span aria-hidden className={cx("size-1.5 shrink-0 rounded-full", status === "Connected" ? "bg-good" : status === "Error" ? "bg-bad" : "bg-warn")} />;
}

export function Toasts() {
  return (
    <div aria-live="polite" className="pointer-events-none fixed inset-x-0 top-1.5 z-50 flex flex-col items-center gap-2">
      {toasts.use().map((t) => (
        <div key={t.id} className="appear flex max-w-lg items-center gap-2 rounded-lg bg-ink px-3.5 py-2 text-sm text-bg shadow-pop">
          {t.bad ? <AlertCircle className="size-4 shrink-0" /> : <Check className="size-4 shrink-0" />}{t.text}
        </div>
      ))}
    </div>
  );
}

/** Runs an action and remembers whether it is busy and how it failed. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try { await fn(); return true; } catch (e) { setError(toError(e)); return false; } finally { setBusy(false); }
  };
  return { busy, error, run, setError };
}
