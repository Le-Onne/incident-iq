import { useEffect, useRef, useState } from "react";
import {
  api,
  followEvents,
  type ApiEvent,
  type Health,
  type IncidentDetail,
  type Investigation,
  type MetricsResponse,
  type SignalsResponse,
} from "../api";
import {
  ApprovalBadge,
  ConclusionBadge,
  HypothesisBadge,
  ModeBadge,
  SeverityBadge,
  StatusPill,
} from "../components/Badges";
import { Brief } from "../components/Brief";
import { MetricChart } from "../components/MetricChart";
import { duration, pct, STEP_LABELS, STEPS, utcDateTime, utcTime, words } from "../format";

type Tab = "overview" | "evidence" | "hypotheses" | "report" | "tools";

const TABS: Tab[] = ["overview", "evidence", "hypotheses", "report", "tools"];

export function IncidentDetailPage({ incidentId, health, initialTab }: {
  incidentId: string; health: Health | null; initialTab?: string;
}) {
  const [incident, setIncident] = useState<IncidentDetail | null>(null);
  const [run, setRun] = useState<Investigation | null>(null);
  const [events, setEvents] = useState<ApiEvent[]>([]);
  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [signals, setSignals] = useState<SignalsResponse | null>(null);
  // #/incidents/<id>/<tab> opens a tab directly, so a tab can be linked to
  const [tab, setTab] = useState<Tab>(TABS.includes(initialTab as Tab) ? (initialTab as Tab) : "overview");
  const [error, setError] = useState<string | null>(null);
  const [restarting, setRestarting] = useState(false);
  const [, tick] = useState(0);

  const runId = incident?.latest_investigation_id ?? null;

  useEffect(() => {
    let alive = true;
    setIncident(null);
    setRun(null);
    setEvents([]);
    api.incident(incidentId).then((i) => alive && setIncident(i)).catch((e: Error) => alive && setError(e.message));
    api.metrics(incidentId).then((m) => alive && setMetrics(m)).catch(() => {});
    api.signals(incidentId).then((s) => alive && setSignals(s)).catch(() => {});
    return () => {
      alive = false;
    };
  }, [incidentId]);

  // Load the investigation, then follow its live events; refresh the snapshot as steps finish.
  useEffect(() => {
    if (!runId) return;
    let alive = true;
    let stop = () => {};
    const refresh = () =>
      api.investigation(runId).then((v) => {
        if (!alive) return;
        setRun(v);
        return v;
      });
    refresh().then((v) => {
      if (!alive || !v) return;
      setEvents(v.events);
      if (v.status === "completed" || v.status === "failed") return;
      const last = v.events.length ? v.events[v.events.length - 1].seq : 0;
      stop = followEvents(
        runId,
        last,
        (ev) => {
          setEvents((prev) => (prev.some((p) => p.seq === ev.seq) ? prev : [...prev, ev]));
          if (["step_finished", "completed", "failed", "report"].includes(ev.type)) refresh();
        },
        () => {
          refresh();
          api.incident(incidentId).then((i) => alive && setIncident(i));
        },
      );
    });
    return () => {
      alive = false;
      stop();
    };
  }, [runId, incidentId]);

  // Keep the elapsed timer moving while running.
  const running = run?.status === "running" || run?.status === "queued";
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [running]);

  async function rerun() {
    if (!incident) return;
    setRestarting(true);
    try {
      const view = await api.startInvestigation(incident.id, null);
      setIncident({ ...incident, latest_investigation_id: view.id, status: "investigating" });
      setTab("overview");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRestarting(false);
    }
  }

  if (error && !incident) return <div className="page"><div className="alert bad">{error}</div></div>;
  if (!incident) return <div className="page"><p className="muted">Loading incident...</p></div>;

  const report = run?.report ?? null;
  const counts = {
    evidence: run?.evidence.length ?? 0,
    hypotheses: run?.hypotheses.length ?? 0,
    tools: run?.tool_calls.length ?? 0,
  };

  return (
    <div className="page">
      <header className="incident-header">
        <div className="incident-title">
          <div className="crumbs">
            <a href="#/">Incidents</a> / <span className="mono">{incident.reference}</span>
          </div>
          <h1>
            <SeverityBadge severity={incident.severity} /> {incident.title}
          </h1>
          <div className="meta">
            <StatusPill status={incident.status} />
            {run && <ModeBadge mode={run.mode} />}
            <span className="mono">{incident.affected_service}</span>
            <span>detected {utcDateTime(incident.detected_at)}</span>
            {run && <span>investigation {run.id} · {duration(run.started_at, run.finished_at)}</span>}
          </div>
        </div>
        <div className="header-actions">
          <button className="btn" disabled={running || restarting} onClick={rerun}>
            {running ? "Investigating..." : "Re-run investigation"}
          </button>
        </div>
      </header>

      {error && <div className="alert bad">{error}</div>}
      {run?.mode === "demo" && (
        <div className="alert demo">
          Demo mode: tool calls and evidence are real, but the reasoning is scripted from the scenario's answer key
          {health?.live_available ? "." : ". Add ANTHROPIC_API_KEY to .env to investigate with Claude."}
        </div>
      )}
      {run?.status === "failed" && <div className="alert bad">Investigation failed: {run.error}</div>}

      <StepTracker run={run} />

      <nav className="tabs" role="tablist">
        {(
          [
            ["overview", "Overview"],
            ["evidence", `Evidence (${counts.evidence})`],
            ["hypotheses", `Hypotheses (${counts.hypotheses})`],
            ["report", "Report"],
            ["tools", `Tool calls (${counts.tools})`],
          ] as [Tab, string][]
        ).map(([key, label]) => (
          <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? "active" : ""}
            onClick={() => setTab(key)}>
            {label}
            {key === "report" && report && <span className="dot ok" />}
          </button>
        ))}
      </nav>

      {tab === "overview" && (
        <div className="grid-2">
          <div className="col">
            <section className="panel">
              <h2>Incident</h2>
              <p>{incident.description}</p>
              <ul className="symptoms">
                {incident.symptoms.map((s) => (
                  <li key={s}>{s}</li>
                ))}
              </ul>
              {incident.notes && <p className="notes">Notes: {incident.notes}</p>}
            </section>
            {report && <ConclusionCard run={run!} />}
            <section className="panel">
              <h2>
                {metrics ? <span className="mono">{metrics.service}</span> : "Metrics"}{" "}
                <span className="muted small">window {utcTime(incident.window_start, false)}-{utcTime(incident.window_end, false)} UTC</span>
              </h2>
              <div className="charts">
                {metrics?.series.map((s) => <MetricChart key={s.id} series={s} marker={incident.detected_at} />)}
              </div>
            </section>
            {signals && <SignalsPanel signals={signals} />}
          </div>
          <section className="panel live">
            <h2>
              Live investigation {running && <span className="pulse" aria-hidden />}
            </h2>
            <EventFeed events={events} />
          </section>
        </div>
      )}
      {tab === "evidence" && <EvidencePanel run={run} />}
      {tab === "hypotheses" && <HypothesesPanel run={run} />}
      {tab === "report" && <ReportPanel run={run} />}
      {tab === "tools" && <ToolsPanel run={run} />}
    </div>
  );
}

function StepTracker({ run }: { run: Investigation | null }) {
  const finished = new Set((run?.events ?? []).filter((e) => e.type === "step_finished").map((e) => e.node));
  const done = run?.status === "completed";
  return (
    <ol className="steps" aria-label="Investigation steps">
      {STEPS.map((step) => {
        const state = done || finished.has(step) ? (run?.current_step === step ? "active" : "done")
          : run?.current_step === step ? "active" : "todo";
        return (
          <li key={step} className={`step ${state}`}>
            <span className="step-dot" />
            {STEP_LABELS[step]}
          </li>
        );
      })}
    </ol>
  );
}

const EVENT_ICON: Record<string, string> = {
  queued: "○", started: "▶", step_started: "›", tool_call: "⚙", plan: "≡", evidence: "◆", hypothesis: "?",
  analysis: "◎", step_finished: "✓", report: "▣", completed: "✓", failed: "✕",
};

export function EventFeed({ events }: { events: ApiEvent[] }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // Follow new events inside the feed only, without scrolling the page.
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [events.length]);
  if (!events.length) return <p className="muted">Waiting for the investigation to start...</p>;
  return (
    <div className="feed" aria-live="polite" ref={box}>
      {events.map((e) => (
        <div key={e.seq} className={`feed-row ev-${e.type}`}>
          <span className="feed-time mono">{utcTime(e.at)}</span>
          <span className="feed-icon">{EVENT_ICON[e.type] ?? "·"}</span>
          <span className="feed-msg">{e.message}</span>
        </div>
      ))}
    </div>
  );
}

function ConclusionCard({ run }: { run: Investigation }) {
  const report = run.report!;
  const cause = report.probable_cause;
  return (
    <section className="panel conclusion">
      <h2>
        Finding <ConclusionBadge conclusion={report.conclusion} />
      </h2>
      {cause ? (
        <>
          <Brief className="cause" text={cause.summary} />
          <div className="meta">
            <span>{words(cause.category)}</span>
            <span className="mono">{cause.service}{cause.component ? ` / ${cause.component}` : ""}</span>
            <span>confidence {pct(cause.confidence)}</span>
          </div>
          <div className="confidence"><div style={{ width: pct(cause.confidence) }} /></div>
        </>
      ) : (
        <Brief text={report.summary} />
      )}
    </section>
  );
}

function SignalsPanel({ signals }: { signals: SignalsResponse }) {
  const events = signals.events.slice(0, 14);
  return (
    <section className="panel">
      <h2>What changed first</h2>
      <table className="table compact">
        <tbody>
          {events.map((e) => (
            <tr key={`${e.kind}-${e.id}`}>
              <td className="mono muted">{utcTime(e.at, false)}</td>
              <td><span className={`kind kind-${e.kind}`}>{words(e.kind)}</span></td>
              <td className="mono">{e.service}</td>
              <td>{e.summary}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Empty({ run, what }: { run: Investigation | null; what: string }) {
  return (
    <section className="panel">
      <p className="muted">{run ? `No ${what} yet.` : "Not investigated yet."}</p>
    </section>
  );
}

export function EvidencePanel({ run }: { run: Investigation | null }) {
  if (!run?.evidence.length) return <Empty run={run} what="evidence" />;
  return (
    <section className="panel">
      <div className="table-wrap"><table className="table evidence">
        <thead>
          <tr><th>ID</th><th>Source</th><th>Service</th><th>Observation</th><th>Records</th><th>By</th></tr>
        </thead>
        <tbody>
          {run.evidence.map((e) => (
            <tr key={e.id}>
              <td className="mono">{e.id}</td>
              <td><span className={`source src-${e.source}`}>{e.source}</span></td>
              <td className="mono">{e.service}</td>
              <td>
                {e.observation}
                {e.unverified_record_ids.length > 0 && (
                  <div className="small warn-text">unverified ids: {e.unverified_record_ids.join(", ")}</div>
                )}
              </td>
              <td className="mono small records" title={e.record_ids.join(", ")}>
                {e.record_ids.slice(0, 4).join(", ")}
                {e.record_ids.length > 4 && ` +${e.record_ids.length - 4}`}
              </td>
              <td className="muted small">{STEP_LABELS[e.collected_by] ?? e.collected_by}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </section>
  );
}

export function HypothesesPanel({ run }: { run: Investigation | null }) {
  if (!run?.hypotheses.length) return <Empty run={run} what="hypotheses" />;
  return (
    <div className="hypotheses">
      {run.hypotheses.map((h) => (
        <section key={h.id} className={`panel hypothesis hyp-${h.status}`}>
          <header>
            <span className="mono">{h.id}</span>
            <HypothesisBadge status={h.status} />
            <span className="muted small">{words(h.category)} · <span className="mono">{h.service}</span></span>
            <span className="conf">confidence {pct(h.confidence)}</span>
          </header>
          <p className="statement">{h.statement}</p>
          {h.reasoning && <Brief className="muted" text={h.reasoning} sentences={1} />}
          <div className="refs small">
            {h.supporting_evidence.length > 0 && <span>supports: <span className="mono">{h.supporting_evidence.join(", ")}</span></span>}
            {h.contradicting_evidence.length > 0 && <span>contradicts: <span className="mono">{h.contradicting_evidence.join(", ")}</span></span>}
          </div>
        </section>
      ))}
    </div>
  );
}

export function ReportPanel({ run }: { run: Investigation | null }) {
  const report = run?.report;
  if (!report) {
    return (
      <section className="panel">
        <p className="muted">{run?.status === "failed" ? "No report: the investigation failed." : "The report appears when the investigation finishes."}</p>
      </section>
    );
  }
  return (
    <div className="report">
      <section className="panel">
        <h2>Summary <ConclusionBadge conclusion={report.conclusion} /></h2>
        <Brief text={report.summary} />
        {report.probable_cause && report.probable_cause.causal_chain.length > 0 && (
          <>
            <h3>Causal chain</h3>
            <ol className="chain">
              {report.probable_cause.causal_chain.map((c, i) => <li key={i}>{c}</li>)}
            </ol>
          </>
        )}
      </section>

      <section className="panel">
        <h2>Recommended actions</h2>
        <p className="muted small">Suggestions only. Nothing is executed; each step needs a person to approve it.</p>
        <ul className="actions-list">
          {report.recommended_actions.map((a, i) => (
            <li key={i}>
              <div className="action-head">
                <span className="action-text">{a.action}</span>
                {a.requires_human_approval && <ApprovalBadge />}
              </div>
              {a.rationale && <div className="muted small">{a.rationale}</div>}
            </li>
          ))}
        </ul>
      </section>

      <section className="panel">
        <h2>Timeline</h2>
        <ol className="timeline">
          {report.timeline.map((t, i) => (
            <li key={i}>
              <span className="mono muted">{utcTime(t.time)}</span>
              <span>{t.event}</span>
              {t.evidence_ids.length > 0 && <span className="mono small muted">{t.evidence_ids.join(", ")}</span>}
            </li>
          ))}
        </ol>
      </section>

      <div className="grid-2">
        <section className="panel">
          <h2>Ruled out</h2>
          {report.ruled_out.length === 0 ? <p className="muted">Nothing ruled out.</p> : (
            <ul className="plain">
              {report.ruled_out.map((r) => (
                <li key={r.hypothesis_id}><span className="mono">{r.hypothesis_id}</span> {r.statement}<div className="muted small">{r.reason}</div></li>
              ))}
            </ul>
          )}
        </section>
        <section className="panel">
          <h2>Still unverified</h2>
          {report.unverified_hypotheses.length === 0 && report.evidence_gaps.length === 0 ? (
            <p className="muted">No open questions.</p>
          ) : (
            <ul className="plain">
              {report.unverified_hypotheses.map((u) => (
                <li key={u.hypothesis_id}><span className="mono">{u.hypothesis_id}</span> {u.statement}<div className="muted small">{u.why_unverified}</div></li>
              ))}
              {report.evidence_gaps.map((g) => <li key={g}>Gap: {g}</li>)}
            </ul>
          )}
        </section>
      </div>

      {report.warnings.length > 0 && (
        <section className="panel">
          <h2>Guardrail warnings</h2>
          <ul className="plain">{report.warnings.map((w) => <li key={w} className="warn-text">{w}</li>)}</ul>
        </section>
      )}

      <section className="panel stats">
        <span>model <b>{report.stats.model}</b></span>
        <span>rounds <b>{report.stats.iterations}</b></span>
        <span>tool calls <b>{report.stats.tool_calls}/{report.stats.tool_budget}</b></span>
        <span>tool errors <b>{report.stats.tool_errors}</b></span>
        <span>LLM calls <b>{report.stats.llm_calls}</b></span>
        <span>tokens <b>{(report.stats.input_tokens + report.stats.output_tokens).toLocaleString()}</b></span>
        <span>time <b>{report.stats.duration_seconds.toFixed(1)}s</b></span>
      </section>
    </div>
  );
}

function ToolsPanel({ run }: { run: Investigation | null }) {
  if (!run?.tool_calls.length) return <Empty run={run} what="tool calls" />;
  return (
    <section className="panel">
      <div className="table-wrap"><table className="table tools">
        <thead><tr><th>#</th><th>Step</th><th>Tool</th><th>Arguments</th><th>Result</th></tr></thead>
        <tbody>
          {run.tool_calls.map((c, i) => (
            <tr key={i}>
              <td className="muted">{i + 1}</td>
              <td className="small">{STEP_LABELS[c.node] ?? c.node}</td>
              <td className="mono">{c.tool}</td>
              <td className="small args" title={JSON.stringify(c.arguments, null, 2)}>
                {Object.entries(c.arguments).map(([k, v]) => (
                  <div key={k} className="arg"><span className="arg-key">{k}</span>{" "}
                    <span className="mono">{typeof v === "string" ? v : JSON.stringify(v)}</span></div>
                ))}
              </td>
              <td className={c.ok ? "small" : "small warn-text"}>{c.ok ? c.summary : c.error}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </section>
  );
}
