// Small display helpers. All incident times are UTC, as in the backend.

export function utcTime(iso: string | null | undefined, seconds = true): string {
  if (!iso) return "-";
  const d = new Date(iso);
  const s = d.toISOString();
  return seconds ? s.slice(11, 19) : s.slice(11, 16);
}

export function utcDateTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  const s = new Date(iso).toISOString();
  return `${s.slice(0, 10)} ${s.slice(11, 16)} UTC`;
}

export function words(snake: string | null | undefined): string {
  return (snake ?? "").replace(/_/g, " ");
}

export function duration(fromIso: string | null, toIso: string | null): string {
  if (!fromIso) return "-";
  const ms = (toIso ? new Date(toIso).getTime() : Date.now()) - new Date(fromIso).getTime();
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

export function pct(value: number): string {
  return `${Math.round(value * 100)}%`;
}

export const STEP_LABELS: Record<string, string> = {
  planner: "Plan",
  evidence_collector: "Collect evidence",
  hypothesis_generator: "Hypotheses",
  investigator: "Investigate",
  root_cause_analyzer: "Root cause",
  report_generator: "Report",
};

export const STEPS = Object.keys(STEP_LABELS);
