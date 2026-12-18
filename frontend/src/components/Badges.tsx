import type { Conclusion, HypothesisStatus, IncidentStatus, RunMode, RunStatus, Severity } from "../api";
import { words } from "../format";

export function SeverityBadge({ severity }: { severity: Severity }) {
  return <span className={`badge sev sev-${severity.toLowerCase()}`}>{severity}</span>;
}

const STATUS_TONE: Record<string, string> = {
  open: "neutral",
  investigating: "info",
  queued: "neutral",
  running: "info",
  diagnosed: "ok",
  completed: "ok",
  failed: "bad",
};

export function StatusPill({ status }: { status: IncidentStatus | RunStatus }) {
  const tone = STATUS_TONE[status] ?? "neutral";
  return (
    <span className={`pill tone-${tone}`}>
      {(status === "investigating" || status === "running") && <span className="pulse" aria-hidden />}
      {status}
    </span>
  );
}

const CONCLUSION_TONE: Record<Conclusion, string> = {
  root_cause_identified: "ok",
  probable_cause: "warn",
  insufficient_evidence: "neutral",
};

export function ConclusionBadge({ conclusion }: { conclusion: Conclusion }) {
  return <span className={`pill tone-${CONCLUSION_TONE[conclusion]}`}>{words(conclusion)}</span>;
}

const HYP_TONE: Record<HypothesisStatus, string> = {
  open: "neutral",
  supported: "ok",
  refuted: "bad",
  inconclusive: "warn",
};

export function HypothesisBadge({ status }: { status: HypothesisStatus }) {
  return <span className={`pill tone-${HYP_TONE[status]}`}>{status}</span>;
}

export function ModeBadge({ mode }: { mode: RunMode }) {
  return mode === "demo" ? (
    <span className="pill tone-demo" title="Scripted investigator: real tool calls, no Claude calls">
      demo mode
    </span>
  ) : (
    <span className="pill tone-info" title="Investigated by Claude">
      Claude
    </span>
  );
}

export function ApprovalBadge() {
  return <span className="pill tone-warn approval">needs human approval</span>;
}
