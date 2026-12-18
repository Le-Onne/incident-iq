// Types and calls for the IncidentIQ HTTP API (backend/app/api).

export type Severity = "SEV1" | "SEV2" | "SEV3";
export type RunMode = "demo" | "live";
export type RunStatus = "queued" | "running" | "completed" | "failed";
export type IncidentStatus = "open" | "investigating" | "diagnosed" | "failed";
export type Conclusion = "root_cause_identified" | "probable_cause" | "insufficient_evidence";
export type HypothesisStatus = "open" | "supported" | "refuted" | "inconclusive";

export interface Health {
  status: "ok";
  default_mode: RunMode;
  live_available: boolean;
  model: string;
  metrics_backend: string;
  traces_backend: string;
}

export interface Scenario {
  id: string;
  incident_type: string;
  difficulty: string;
  title: string;
  description: string;
  severity: Severity;
  affected_service: string;
  default_seed: number;
}

export interface IncidentSummary {
  id: string;
  reference: string;
  scenario_id: string;
  title: string;
  severity: Severity;
  affected_service: string;
  detected_at: string;
  submitted_at: string;
  status: IncidentStatus;
  latest_investigation_id: string | null;
  investigation_status: RunStatus | null;
  mode: RunMode | null;
  conclusion: Conclusion | null;
  probable_cause: string | null;
}

export interface IncidentDetail extends IncidentSummary {
  description: string;
  symptoms: string[];
  notes: string;
  window_start: string;
  window_end: string;
  investigation_ids: string[];
}

export interface Evidence {
  id: string;
  source: string;
  service: string;
  observation: string;
  record_ids: string[];
  unverified_record_ids: string[];
  collected_by: string;
  iteration: number;
}

export interface Hypothesis {
  id: string;
  statement: string;
  category: string;
  service: string;
  component: string | null;
  rationale: string;
  tests: string[];
  status: HypothesisStatus;
  confidence: number;
  supporting_evidence: string[];
  contradicting_evidence: string[];
  reasoning: string;
  created_in_iteration: number;
}

export interface ToolCall {
  node: string;
  tool: string;
  arguments: Record<string, unknown>;
  ok: boolean;
  error: string | null;
  summary: string;
}

export interface Plan {
  summary: string;
  affected_service: string;
  questions: string[];
  checks: { tool: string; purpose: string }[];
}

export interface Report {
  incident_id: string;
  title: string;
  conclusion: Conclusion;
  summary: string;
  confirmed_evidence: { evidence_id: string; source: string; service: string; observation: string; record_ids: string[] }[];
  probable_cause: {
    hypothesis_id: string | null;
    category: string;
    service: string;
    component: string | null;
    summary: string;
    confidence: number;
    causal_chain: string[];
    evidence_ids: string[];
  } | null;
  unverified_hypotheses: { hypothesis_id: string; statement: string; status: HypothesisStatus; why_unverified: string }[];
  ruled_out: { hypothesis_id: string; statement: string; reason: string; evidence_ids: string[] }[];
  timeline: { time: string; event: string; evidence_ids: string[] }[];
  recommended_actions: { action: string; rationale: string; requires_human_approval: true }[];
  evidence_gaps: string[];
  warnings: string[];
  stats: {
    model: string;
    iterations: number;
    tool_calls: number;
    tool_errors: number;
    tool_budget: number;
    budget_exhausted: boolean;
    llm_calls: number;
    input_tokens: number;
    output_tokens: number;
    duration_seconds: number;
  };
}

export interface ApiEvent {
  seq: number;
  at: string;
  type: string;
  node: string | null;
  message: string;
  data: Record<string, unknown>;
}

export interface Investigation {
  id: string;
  incident_id: string;
  mode: RunMode;
  model: string;
  status: RunStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  current_step: string | null;
  error: string | null;
  plan: Plan | null;
  evidence: Evidence[];
  hypotheses: Hypothesis[];
  analysis: { conclusion: Conclusion; summary: string | null; confidence: number } | null;
  report: Report | null;
  tool_calls: ToolCall[];
  events: ApiEvent[];
}

export interface MetricPoint {
  timestamp: string;
  value: number;
}

export interface MetricSeries {
  id: string;
  service: string;
  name: string;
  unit: string;
  stats: { count: number; min: number; max: number; mean: number; first: number; last: number };
  points: MetricPoint[] | null;
}

export interface MetricsResponse {
  service: string;
  start: string;
  end: string;
  available_metrics: string[];
  series: MetricSeries[];
}

export interface SignalEvent {
  at: string;
  kind: "deployment" | "metric_shift" | "log_pattern" | "trace_errors";
  service: string;
  id: string;
  summary: string;
  count: number | null;
  recovered_at: string | null;
}

export interface SignalsResponse {
  start: string;
  end: string;
  first_anomaly_by_service: Record<string, string>;
  events: SignalEvent[];
}

export interface PastIncident {
  id: string;
  title: string;
  severity: Severity;
  service: string;
  related_services: string[];
  started_at: string;
  resolved_at: string;
  root_cause_category: string;
  root_cause_summary: string;
  resolution: string;
  tags: string[];
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* keep statusText */
    }
    throw new ApiError(resp.status, detail);
  }
  return (await resp.json()) as T;
}

export const api = {
  health: () => request<Health>("/api/health"),
  scenarios: () => request<Scenario[]>("/api/scenarios"),
  incidents: () => request<IncidentSummary[]>("/api/incidents"),
  incident: (id: string) => request<IncidentDetail>(`/api/incidents/${id}`),
  submit: (body: { scenario_id: string; notes: string; investigate: boolean; mode: RunMode | null }) =>
    request<IncidentDetail>("/api/incidents", { method: "POST", body: JSON.stringify(body) }),
  startInvestigation: (incidentId: string, mode: RunMode | null) =>
    request<Investigation>(`/api/incidents/${incidentId}/investigations`, {
      method: "POST",
      body: JSON.stringify({ mode }),
    }),
  investigation: (id: string) => request<Investigation>(`/api/investigations/${id}`),
  metrics: (incidentId: string, service?: string) =>
    request<MetricsResponse>(
      `/api/incidents/${incidentId}/metrics${service ? `?service=${encodeURIComponent(service)}` : ""}`,
    ),
  signals: (incidentId: string) => request<SignalsResponse>(`/api/incidents/${incidentId}/signals`),
  history: () => request<PastIncident[]>("/api/incident-history"),
};

/** Follow an investigation's live events. Returns a function that stops listening. */
export function followEvents(
  runId: string,
  after: number,
  onEvent: (event: ApiEvent) => void,
  onEnd: () => void,
): () => void {
  if (typeof EventSource === "undefined") {
    onEnd();
    return () => {};
  }
  const source = new EventSource(`/api/investigations/${runId}/events?after=${after}`);
  const handle = (msg: MessageEvent) => onEvent(JSON.parse(msg.data) as ApiEvent);
  const types = [
    "queued", "started", "step_started", "tool_call", "plan", "evidence", "hypothesis", "analysis",
    "step_finished", "report", "completed", "failed",
  ];
  types.forEach((t) => source.addEventListener(t, handle as EventListener));
  source.addEventListener("end", () => {
    source.close();
    onEnd();
  });
  return () => source.close();
}
