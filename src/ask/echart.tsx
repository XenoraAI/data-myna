import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, HeatmapChart, LineChart, PieChart, ScatterChart } from "echarts/charts";
import { DataZoomComponent, GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, VisualMapComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { buildOption, readTheme, type ChartType, type DrillTarget } from "@/lib/nlsql/chart";
import type { Cell, Forecast } from "@/lib/nlsql/types";

echarts.use([
  BarChart, LineChart, PieChart, ScatterChart, HeatmapChart,
  GridComponent, TooltipComponent, LegendComponent, VisualMapComponent, MarkLineComponent, DataZoomComponent,
  CanvasRenderer,
]);

/** Renders one chart type; re-themes on light/dark switch; reports clicks as drill targets. */
export function EChart({
  type, columns, rows, measure, onDrill, onReady, forecast, currency, title, subtitle,
}: {
  type: ChartType; columns: string[]; rows: Cell[][]; measure?: number; forecast?: Forecast; currency?: string;
  /** Written above the chart in the exported picture; the page shows its own heading. */
  title: string; subtitle?: string;
  onDrill?: (t: DrillTarget) => void;
  onReady?: (exportPng: () => string) => void;
}) {
  const el = useRef<HTMLDivElement>(null);
  const drillRef = useRef(onDrill);
  useEffect(() => { drillRef.current = onDrill; }, [onDrill]);

  useEffect(() => {
    const node = el.current!;
    const chart = echarts.init(node);
    const draw = () => {
      const { option, drill } = buildOption(type, columns, rows, readTheme(node), measure, forecast, currency);
      chart.setOption(option, true);
      chart.off("click");
      chart.on("click", (p) => {
        const t = drill(p as Parameters<typeof drill>[0]);
        if (t) drillRef.current?.(t);
      });
    };
    draw();
    onReady?.(() => {
      const t = readTheme(node);
      const plot = chart.renderToCanvas({ pixelRatio: 2, backgroundColor: t.surface });
      const out = document.createElement("canvas");
      const head = subtitle ? 112 : 80; // at 2x
      out.width = plot.width;
      out.height = plot.height + head;
      const g = out.getContext("2d")!;
      g.fillStyle = t.surface;
      g.fillRect(0, 0, out.width, out.height);
      g.fillStyle = t.ink;
      g.font = `600 30px ${t.font}`;
      g.fillText(title, 24, 50, out.width - 48);
      if (subtitle) {
        g.fillStyle = t.muted;
        g.font = `24px ${t.font}`;
        g.fillText(subtitle, 24, 88, out.width - 48);
      }
      g.drawImage(plot, 0, head);
      return out.toDataURL("image/png");
    });
    const ro = new ResizeObserver(() => chart.resize());
    ro.observe(node);
    // The app switches theme with the "dark" class on <html>.
    const mo = new MutationObserver(draw);
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => {
      ro.disconnect();
      mo.disconnect();
      // A chart of thousands of points is drawn in parts, and dispose() does not stop the next part: it then fails on what is
      // gone. Drawing nothing takes the place of the parts that are left.
      chart.getZr().clear();
      chart.getZr().refreshImmediately();
      chart.dispose();
    };
  }, [type, columns, rows, measure, onReady, forecast, currency, title, subtitle]);

  const tall = type === "heatmap" ? 340
    : type === "bar" ? Math.max(160, Math.min(rows.length, 30) * 30 + 24)
    : 300;
  return <div ref={el} style={{ height: tall }} className="w-full" />;
}
