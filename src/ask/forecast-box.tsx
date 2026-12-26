import { TriangleAlert } from "lucide-react";
import { timeLabel } from "@/lib/nlsql/chart";
import { columnKinds, formatCell } from "@/lib/nlsql/format";
import type { Forecast } from "@/lib/nlsql/types";
import { cx } from "@/ui/primitives";

const GRADE = {
  good: "On past months it was usually close:",
  rough: "Take it as a rough estimate: on past months it was often well off,",
  poor: "Do not rely on it: on past months it was far off,",
};

/** The figures of a forecast as the engine calculated them, so nobody depends on how the AI words them. */
export function ForecastBox({ f, currency }: { f: Forecast; currency?: string }) {
  const past = (f.history ?? []).map((h) => [h.value]);
  const kind = f.kind === "percent" ? "percent" : columnKinds([f.column], past.length ? past : f.forecast.map((p) => [p.value]))[0];
  // Cents in an estimate of thousands would look exact.
  const whole = kind !== "percent" && ((f.kind === "total" && past.every(([v]) => Number.isInteger(v))) || f.forecast.some((p) => Math.abs(p.value) >= 1000));
  const show = (v: number) => formatCell(whole ? Math.round(v) : v, kind, currency, whole);
  const last = f.history?.at(-1)?.period, months = f.history_months ?? past.length;
  return (
    <section aria-label={`Forecast: ${f.measure}`} className="selectable max-w-[680px] space-y-2.5 rounded-xl border bg-panel px-4 py-3.5">
      <h3 className="font-medium">Forecast: {f.measure}</h3>
      <table className="w-full tabular-nums">
        <thead><tr className="text-left text-xs text-muted"><th className="pb-1 font-normal">Month</th><th className="pb-1 text-right font-normal">Estimate</th><th className="pb-1 text-right font-normal">Likely range</th></tr></thead>
        <tbody>{f.forecast.map((p) => (
          <tr key={p.period} className="border-t"><td className="py-1">{timeLabel(p.period)}</td><td className="py-1 text-right font-medium">{show(p.value)}</td><td className="py-1 text-right text-muted">{show(p.lo)} to {show(p.hi)}</td></tr>
        ))}</tbody>
      </table>
      {f.grade && f.backtest_mape_pct !== null && (
        <p className={cx("flex gap-2 text-sm", f.grade === "good" && "text-muted")}>{f.grade !== "good" && <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" />}
          {GRADE[f.grade]} {f.grade === "good" && "off "}by {f.backtest_mape_pct}% on average.</p>
      )}
      <p className="text-xs text-muted">An estimate, calculated on this computer and not by the AI, from {months} months{last && ` up to ${timeLabel(last)}`}. Method: {f.method}. About 8 of 10 months should fall into the likely range.</p>
      {!!f.notes.length && <ul className="list-disc space-y-0.5 pl-4 text-xs text-muted">{f.notes.map((n) => <li key={n}>{n.replace(/\b\d{4}-\d{2}\b/g, timeLabel).replace(/^\p{Ll}/u, (c) => c.toUpperCase())}.</li>)}</ul>}
    </section>
  );
}
