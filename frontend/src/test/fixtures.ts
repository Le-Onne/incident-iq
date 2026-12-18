import type { Health, IncidentDetail, IncidentSummary, Investigation, Scenario } from "../api";

export const health: Health = {
  status: "ok", default_mode: "demo", live_available: false, model: "claude-opus-5-5",
  metrics_backend: "file", traces_backend: "file",
};

export const scenario: Scenario = {
  id: "network_failure_001", incident_type: "network_failure", difficulty: "hard",
  title: "Checkout failures in one zone", description: "Orders fail for some customers.", severity: "SEV1",
  affected_service: "order-service", default_seed: 6001,
};

export const summary: IncidentSummary = {
  id: "inc-0001", reference: "INC-2026-0819-01", scenario_id: "network_failure_001",
  title: "Checkout failures in one zone", severity: "SEV1", affected_service: "order-service",
  detected_at: "2026-08-19T02:52:00Z", submitted_at: "2026-12-18T10:00:00Z", status: "diagnosed",
  latest_investigation_id: "run-0001", investigation_status: "completed", mode: "demo",
  conclusion: "root_cause_identified", probable_cause: "Zone us-east-1b cannot reach payment-service.",
};

export const detail: IncidentDetail = {
  ...summary, description: "Orders fail for some customers.", symptoms: ["5xx on /checkout"], notes: "",
  window_start: "2026-08-19T02:00:00Z", window_end: "2026-08-19T03:30:00Z", investigation_ids: ["run-0001"],
};

export const investigation: Investigation = {
  id: "run-0001", incident_id: "inc-0001", mode: "demo", model: "demo", status: "completed",
  created_at: "2026-12-18T10:00:00Z", started_at: "2026-12-18T10:00:00Z", finished_at: "2026-12-18T10:00:09Z",
  current_step: null, error: null, plan: null,
  evidence: [{ id: "E1", source: "traces", service: "order-service", observation: "ConnectTimeout from zone b",
    record_ids: ["abc123"], unverified_record_ids: [], collected_by: "evidence_collector", iteration: 0 }],
  hypotheses: [
    { id: "H1", statement: "Network partition in us-east-1b.", category: "network_failure", service: "order-service",
      component: null, rationale: "", tests: [], status: "supported", confidence: 0.9, supporting_evidence: ["E1"],
      contradicting_evidence: [], reasoning: "Timing lines up.", created_in_iteration: 0 },
    { id: "H2", statement: "Bad payment deploy.", category: "deployment_regression", service: "payment-service",
      component: null, rationale: "", tests: [], status: "refuted", confidence: 0.05, supporting_evidence: [],
      contradicting_evidence: ["E1"], reasoning: "payment-service stayed healthy.", created_in_iteration: 0 },
  ],
  analysis: null,
  report: {
    incident_id: "INC-2026-0819-01", title: "Checkout failures in one zone", conclusion: "root_cause_identified",
    summary: "Pods in us-east-1b cannot connect to payment-service.",
    confirmed_evidence: [], probable_cause: {
      hypothesis_id: "H1", category: "network_failure", service: "order-service", component: null,
      summary: "Zone us-east-1b cannot reach payment-service.", confidence: 0.9,
      causal_chain: ["Network fault in us-east-1b", "Connects time out"], evidence_ids: ["E1"] },
    unverified_hypotheses: [], ruled_out: [{ hypothesis_id: "H2", statement: "Bad payment deploy.",
      reason: "payment-service stayed healthy.", evidence_ids: ["E1"] }],
    timeline: [{ time: "2026-08-19T02:46:00Z", event: "Connect timeouts begin", evidence_ids: ["E1"] }],
    recommended_actions: [{ action: "Drain order-service pods in us-east-1b", rationale: "Stops failures.",
      requires_human_approval: true }],
    evidence_gaps: [], warnings: [],
    stats: { model: "demo", iterations: 1, tool_calls: 9, tool_errors: 0, tool_budget: 40, budget_exhausted: false,
      llm_calls: 6, input_tokens: 0, output_tokens: 0, duration_seconds: 9.2 },
  },
  tool_calls: [{ node: "evidence_collector", tool: "get_traces", arguments: { status: "ERROR" }, ok: true, error: null,
    summary: "12 traces" }],
  events: [
    { seq: 1, at: "2026-12-18T10:00:00Z", type: "queued", node: null, message: "Investigation queued", data: {} },
    { seq: 2, at: "2026-12-18T10:00:01Z", type: "step_started", node: "planner", message: "Planning the investigation", data: {} },
    { seq: 3, at: "2026-12-18T10:00:09Z", type: "completed", node: null, message: "Investigation completed", data: {} },
  ],
};

/** Install a fetch mock that answers by URL. */
export function mockFetch(routes: Record<string, unknown>, onPost?: (url: string, body: unknown) => unknown) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    let payload: unknown;
    if (method === "POST" && onPost) payload = onPost(url, body);
    else {
      const key = Object.keys(routes).find((k) => url === k || url.startsWith(k + "?"));
      if (key === undefined) return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
      payload = routes[key];
    }
    return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;
  return calls;
}
