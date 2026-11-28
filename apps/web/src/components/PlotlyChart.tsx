import { useEffect, useRef } from "react";
import Plotly from "plotly.js-basic-dist-min";

interface PlotlyChartProps {
  data: Array<Record<string, unknown>>;
  layout: Record<string, unknown>;
  ariaLabel: string;
  height?: number;
}

export function PlotlyChart({ data, layout, ariaLabel, height = 280 }: PlotlyChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    void Plotly.react(
      el,
      data,
      {
        paper_bgcolor: "transparent",
        plot_bgcolor: "#ffffff",
        font: { family: "Inter, -apple-system, BlinkMacSystemFont, sans-serif", size: 12, color: "#1e293b" },
        margin: { l: 56, r: 20, t: 32, b: 44 },
        ...layout,
      },
      { displayModeBar: false, responsive: true },
    );

    const observer =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => {
            if (containerRef.current) {
              Plotly.Plots.resize(containerRef.current);
            }
          })
        : null;
    observer?.observe(el);

    return () => {
      observer?.disconnect();
      Plotly.purge(el);
    };
  }, [data, layout]);

  return (
    <div
      ref={containerRef}
      role="img"
      aria-label={ariaLabel}
      style={{ width: "100%", height: `${height}px` }}
    />
  );
}
