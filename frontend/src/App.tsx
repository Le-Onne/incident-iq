import { useEffect, useState } from "react";
import { api, type Health } from "./api";
import { IncidentDetailPage } from "./pages/IncidentDetailPage";
import { IncidentsPage } from "./pages/IncidentsPage";
import { NewIncidentPage } from "./pages/NewIncidentPage";

function currentPath(): string {
  return window.location.hash.replace(/^#/, "") || "/";
}

export function App() {
  const [path, setPath] = useState(currentPath());
  const [health, setHealth] = useState<Health | null>(null);
  const [apiDown, setApiDown] = useState(false);

  useEffect(() => {
    const onHash = () => setPath(currentPath());
    window.addEventListener("hashchange", onHash);
    api.health().then(setHealth).catch(() => setApiDown(true));
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const navigate = (to: string) => {
    window.location.hash = to;
    setPath(to);
  };

  const incidentMatch = path.match(/^\/incidents\/([\w-]+)(?:\/(\w+))?/);
  let page;
  if (path === "/new") page = <NewIncidentPage navigate={navigate} health={health} />;
  else if (incidentMatch) page = <IncidentDetailPage key={incidentMatch[1]} incidentId={incidentMatch[1]} health={health} initialTab={incidentMatch[2]} />;
  else page = <IncidentsPage navigate={navigate} />;

  return (
    <div className="app">
      <aside className="sidebar">
        <a className="brand" href="#/">
          <svg viewBox="0 0 32 32" width="22" height="22" aria-hidden>
            <path d="M3 18h6l3-8 4 14 3-6h10" stroke="currentColor" strokeWidth="2.5" fill="none"
              strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          IncidentIQ
        </a>
        <nav>
          <a href="#/" className={!incidentMatch && path !== "/new" ? "active" : ""}>Incidents</a>
          <a href="#/new" className={path === "/new" ? "active" : ""}>Report incident</a>
          <a href="/docs" target="_blank" rel="noreferrer">API docs</a>
        </nav>
        <div className="sidebar-foot">
          {apiDown ? (
            <span className="pill tone-bad">API offline</span>
          ) : health ? (
            <>
              <span className={`pill ${health.default_mode === "demo" ? "tone-demo" : "tone-info"}`}>
                {health.default_mode === "demo" ? "demo mode" : "Claude live"}
              </span>
              <div className="muted small">metrics: {health.metrics_backend}</div>
              <div className="muted small">traces: {health.traces_backend}</div>
            </>
          ) : null}
        </div>
      </aside>
      <main className="main">{page}</main>
    </div>
  );
}
