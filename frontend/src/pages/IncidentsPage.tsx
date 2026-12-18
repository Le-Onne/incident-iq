import { useEffect, useState } from "react";
import { api, type IncidentSummary, type PastIncident } from "../api";
import { ConclusionBadge, ModeBadge, SeverityBadge, StatusPill } from "../components/Badges";
import { utcDateTime, words } from "../format";

export function IncidentsPage({ navigate }: { navigate: (path: string) => void }) {
  const [incidents, setIncidents] = useState<IncidentSummary[] | null>(null);
  const [history, setHistory] = useState<PastIncident[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .incidents()
        .then((list) => alive && (setIncidents(list), setError(null)))
        .catch((e: Error) => alive && setError(e.message));
    load();
    api.history().then((h) => alive && setHistory(h)).catch(() => {});
    const timer = setInterval(load, 3000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  const active = (incidents ?? []).filter((i) => i.status === "open" || i.status === "investigating");
  const done = (incidents ?? []).filter((i) => i.status === "diagnosed" || i.status === "failed");
  const sev1 = (incidents ?? []).filter((i) => i.severity === "SEV1" && i.status !== "diagnosed").length;

  return (
    <div className="page">
      <header className="page-header">
        <div>
          <h1>Incidents</h1>
          <p className="muted">Open an incident and IncidentIQ investigates it from logs, metrics, traces and deploys.</p>
        </div>
        <button className="btn primary" onClick={() => navigate("/new")}>
          + Report incident
        </button>
      </header>

      {error && <div className="alert bad">Cannot reach the API: {error}</div>}

      <section className="kpis">
        <Kpi label="Active" value={active.length} tone={active.length ? "info" : undefined} />
        <Kpi label="Unresolved SEV1" value={sev1} tone={sev1 ? "bad" : undefined} />
        <Kpi label="Diagnosed" value={done.filter((i) => i.status === "diagnosed").length} tone="ok" />
        <Kpi label="Past incidents on record" value={history.length} />
      </section>

      <section className="panel">
        <h2>Active</h2>
        {incidents === null ? (
          <p className="muted">Loading...</p>
        ) : active.length === 0 ? (
          <p className="muted empty-note">No active incidents.</p>
        ) : (
          <IncidentTable rows={active} navigate={navigate} />
        )}
      </section>

      <section className="panel">
        <h2>Investigated</h2>
        {done.length === 0 ? (
          <p className="muted empty-note">Nothing investigated yet.</p>
        ) : (
          <IncidentTable rows={done} navigate={navigate} />
        )}
      </section>

      <section className="panel">
        <h2>Past incidents (postmortems)</h2>
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>Sev</th>
              <th>Title</th>
              <th>Service</th>
              <th>Root cause</th>
              <th>Started</th>
            </tr>
          </thead>
          <tbody>
            {history.map((h) => (
              <tr key={h.id} title={h.root_cause_summary}>
                <td className="mono">{h.id}</td>
                <td>
                  <SeverityBadge severity={h.severity} />
                </td>
                <td>{h.title}</td>
                <td className="mono">{h.service}</td>
                <td>{words(h.root_cause_category)}</td>
                <td className="muted">{utcDateTime(h.started_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}

function Kpi({ label, value, tone }: { label: string; value: number; tone?: string }) {
  return (
    <div className={`kpi ${tone ? `tone-${tone}` : ""}`}>
      <div className="kpi-value">{value}</div>
      <div className="kpi-label">{label}</div>
    </div>
  );
}

function IncidentTable({ rows, navigate }: { rows: IncidentSummary[]; navigate: (p: string) => void }) {
  return (
    <table className="table clickable">
      <thead>
        <tr>
          <th>Incident</th>
          <th>Sev</th>
          <th>Title</th>
          <th>Service</th>
          <th>Status</th>
          <th>Finding</th>
          <th>Detected</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((i) => (
          <tr key={i.id} onClick={() => navigate(`/incidents/${i.id}`)}>
            <td className="mono">
              <a href={`#/incidents/${i.id}`} onClick={(e) => e.preventDefault()}>
                {i.reference}
              </a>
              <div className="muted small">{i.id}</div>
            </td>
            <td>
              <SeverityBadge severity={i.severity} />
            </td>
            <td>{i.title}</td>
            <td className="mono">{i.affected_service}</td>
            <td>
              <StatusPill status={i.status} /> {i.mode && <ModeBadge mode={i.mode} />}
            </td>
            <td className="finding">
              {i.conclusion ? <ConclusionBadge conclusion={i.conclusion} /> : <span className="muted">-</span>}
              {i.probable_cause && <div className="muted small clamp">{i.probable_cause}</div>}
            </td>
            <td className="muted">{utcDateTime(i.detected_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
