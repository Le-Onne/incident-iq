import { useEffect, useState } from "react";
import { api, type Health, type RunMode, type Scenario } from "../api";
import { SeverityBadge } from "../components/Badges";
import { words } from "../format";

export function NewIncidentPage({ navigate, health }: { navigate: (path: string) => void; health: Health | null }) {
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [notes, setNotes] = useState("");
  const [mode, setMode] = useState<RunMode | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.scenarios().then(setScenarios).catch((e: Error) => setError(e.message));
  }, []);

  const effectiveMode = mode ?? health?.default_mode ?? "demo";

  async function submit() {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      const incident = await api.submit({ scenario_id: selected, notes, investigate: true, mode: effectiveMode });
      navigate(`/incidents/${incident.id}`);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <div className="page narrow">
      <header className="page-header">
        <div>
          <h1>Report an incident</h1>
          <p className="muted">
            Pick what is being paged. Each option is a simulated outage with its own logs, metrics, traces and
            deploys, including misleading signals.
          </p>
        </div>
      </header>

      <section className="scenario-grid" role="radiogroup" aria-label="Incident">
        {scenarios.map((s) => (
          <button
            key={s.id}
            role="radio"
            aria-checked={selected === s.id}
            className={`scenario ${selected === s.id ? "selected" : ""}`}
            onClick={() => setSelected(s.id)}
          >
            <div className="scenario-top">
              <SeverityBadge severity={s.severity} />
              <span className="mono muted small">{s.affected_service}</span>
            </div>
            <div className="scenario-title">{s.title}</div>
            <p className="muted small">{s.description}</p>
            <div className="muted small">
              {words(s.incident_type)} · {s.difficulty}
            </div>
          </button>
        ))}
      </section>

      <section className="panel form">
        <label htmlFor="notes">Notes for the investigator (optional)</label>
        <textarea
          id="notes"
          rows={3}
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          placeholder="e.g. customers on mobile report it first"
        />

        <fieldset className="mode">
          <legend>Investigator</legend>
          <label>
            <input type="radio" checked={effectiveMode === "demo"} onChange={() => setMode("demo")} /> Demo mode
            <span className="muted small"> scripted reasoning, real tool calls, free</span>
          </label>
          <label className={health?.live_available ? "" : "disabled"}>
            <input
              type="radio"
              disabled={!health?.live_available}
              checked={effectiveMode === "live"}
              onChange={() => setMode("live")}
            />{" "}
            Claude ({health?.model ?? "claude"})
            <span className="muted small">
              {health?.live_available ? " billed to your API key" : " add ANTHROPIC_API_KEY to .env to enable"}
            </span>
          </label>
        </fieldset>

        {error && <div className="alert bad">{error}</div>}
        <div className="actions">
          <button className="btn" onClick={() => navigate("/")}>
            Cancel
          </button>
          <button className="btn primary" disabled={!selected || busy} onClick={submit}>
            {busy ? "Opening..." : "Open incident and investigate"}
          </button>
        </div>
      </section>
    </div>
  );
}
