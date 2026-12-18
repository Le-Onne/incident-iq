import type { MetricSeries } from "../api";

interface Props {
  series: MetricSeries;
  marker?: string | null; // ISO time to mark, e.g. when the incident was detected
  height?: number;
}

const WIDTH = 320;

/** A compact line chart for one 1-minute series over the incident window. */
export function MetricChart({ series, marker, height = 84 }: Props) {
  const pts = series.points ?? [];
  if (pts.length < 2) return <div className="chart empty">no data</div>;
  const t0 = new Date(pts[0].timestamp).getTime();
  const t1 = new Date(pts[pts.length - 1].timestamp).getTime();
  const values = pts.map((p) => p.value);
  const max = Math.max(...values);
  const min = Math.min(0, ...values);
  const span = max - min || 1;
  const pad = 4;
  const x = (iso: string) => ((new Date(iso).getTime() - t0) / (t1 - t0 || 1)) * WIDTH;
  const y = (v: number) => pad + (1 - (v - min) / span) * (height - 2 * pad);
  const line = pts.map((p, i) => `${i ? "L" : "M"}${x(p.timestamp).toFixed(1)},${y(p.value).toFixed(1)}`).join("");
  const area = `${line}L${WIDTH},${height}L0,${height}Z`;
  const markX = marker ? x(marker) : null;
  const fmt = (v: number) => (Math.abs(v) >= 100 ? Math.round(v).toLocaleString() : v.toFixed(2));
  return (
    <figure className="chart" aria-label={`${series.name} chart`}>
      <figcaption>
        <span className="chart-name">{series.name}</span>
        <span className="chart-value">
          {fmt(series.stats.last)} <small>{series.unit}</small>
        </span>
      </figcaption>
      <svg viewBox={`0 0 ${WIDTH} ${height}`} preserveAspectRatio="none" role="img">
        <path d={area} className="chart-area" />
        <path d={line} className="chart-line" />
        {markX !== null && markX >= 0 && markX <= WIDTH && (
          <line x1={markX} x2={markX} y1={0} y2={height} className="chart-marker" />
        )}
      </svg>
      <div className="chart-range">
        <span>min {fmt(series.stats.min)}</span>
        <span>max {fmt(series.stats.max)}</span>
      </div>
    </figure>
  );
}
