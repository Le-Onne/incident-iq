import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "./App";
import { detail, health, investigation, mockFetch, scenario, summary } from "./test/fixtures";

const routes = {
  "/api/health": health,
  "/api/incidents": [summary, { ...summary, id: "inc-0002", reference: "INC-2026-0819-02", status: "investigating",
    investigation_status: "running", conclusion: null, probable_cause: null, latest_investigation_id: "run-0002" }],
  "/api/incident-history": [{ id: "PM-1", title: "Old outage", severity: "SEV2", service: "auth-service",
    related_services: [], started_at: "2025-01-01T00:00:00Z", resolved_at: "2025-01-01T01:00:00Z",
    root_cause_category: "deployment_regression", root_cause_summary: "Bad deploy", resolution: "Rolled back", tags: [] }],
  "/api/scenarios": [scenario],
  "/api/incidents/inc-0001": detail,
  "/api/investigations/run-0001": investigation,
  "/api/incidents/inc-0001/metrics": { service: "order-service", start: detail.window_start, end: detail.window_end,
    available_metrics: ["error_rate"], series: [{ id: "m1", service: "order-service", name: "error_rate", unit: "%",
      stats: { count: 3, min: 0, max: 30, mean: 10, first: 0, last: 30 },
      points: [{ timestamp: "2026-08-19T02:00:00Z", value: 0 }, { timestamp: "2026-08-19T02:30:00Z", value: 1 },
        { timestamp: "2026-08-19T03:00:00Z", value: 30 }] }] },
  "/api/incidents/inc-0001/signals": { start: "", end: "", first_anomaly_by_service: {},
    events: [{ at: "2026-08-19T02:46:00Z", kind: "trace_errors", service: "order-service", id: "t1",
      summary: "ConnectTimeout x40", count: 40, recovered_at: null }] },
};

beforeEach(() => {
  window.location.hash = "";
});

describe("incidents list", () => {
  it("splits active and investigated incidents and shows history", async () => {
    mockFetch(routes);
    render(<App />);
    expect(await screen.findByText("INC-2026-0819-02")).toBeInTheDocument();
    const active = screen.getByRole("heading", { name: "Active" }).closest("section")!;
    expect(within(active).getByText("INC-2026-0819-02")).toBeInTheDocument();
    const done = screen.getByRole("heading", { name: "Investigated" }).closest("section")!;
    expect(within(done).getByText("INC-2026-0819-01")).toBeInTheDocument();
    expect(within(done).getByText("root cause identified")).toBeInTheDocument();
    expect(await screen.findByText("Old outage")).toBeInTheDocument();
    expect(screen.getAllByText("demo mode").length).toBeGreaterThan(0);
  });
});

describe("report an incident", () => {
  it("submits the chosen scenario in demo mode and opens it", async () => {
    window.location.hash = "#/new";
    const calls = mockFetch(routes, () => ({ ...detail }));
    render(<App />);
    const submit = await screen.findByRole("button", { name: /open incident and investigate/i });
    expect(submit).toBeDisabled();
    await userEvent.click(await screen.findByRole("radio", { name: /checkout failures in one zone/i }));
    await userEvent.type(screen.getByLabelText(/notes/i), "mobile first");
    expect(screen.getByRole("radio", { name: /claude/i })).toBeDisabled(); // no API key
    await userEvent.click(submit);
    await waitFor(() => expect(window.location.hash).toBe("#/incidents/inc-0001"));
    const post = calls.find((c) => c.method === "POST")!;
    expect(post.url).toBe("/api/incidents");
    expect(post.body).toEqual({ scenario_id: "network_failure_001", notes: "mobile first", investigate: true, mode: "demo" });
  });
});

describe("incident detail", () => {
  it("shows the finding, live feed, evidence, hypotheses and the report", async () => {
    window.location.hash = "#/incidents/inc-0001";
    mockFetch(routes);
    render(<App />);
    expect(await screen.findByText("Zone us-east-1b cannot reach payment-service.")).toBeInTheDocument();
    expect(screen.getByText(/Demo mode: tool calls and evidence are real/)).toBeInTheDocument();
    expect(screen.getByText("Investigation completed")).toBeInTheDocument();
    expect(screen.getByText("ConnectTimeout x40")).toBeInTheDocument();
    expect(screen.getByLabelText("error_rate chart")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: /evidence \(1\)/i }));
    expect(screen.getByText("ConnectTimeout from zone b")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: /hypotheses \(2\)/i }));
    expect(screen.getByText("supported")).toBeInTheDocument();
    expect(screen.getByText("refuted")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: /report/i }));
    expect(screen.getByText("Drain order-service pods in us-east-1b")).toBeInTheDocument();
    expect(screen.getByText("needs human approval")).toBeInTheDocument();
    expect(screen.getByText("Network fault in us-east-1b")).toBeInTheDocument();
    expect(screen.getByText("Connect timeouts begin")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: /tool calls \(1\)/i }));
    expect(screen.getByText("get_traces")).toBeInTheDocument();
  });

  it("re-runs the investigation", async () => {
    window.location.hash = "#/incidents/inc-0001";
    const calls = mockFetch(routes, () => ({ ...investigation, id: "run-0001" }));
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /re-run investigation/i }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url === "/api/incidents/inc-0001/investigations")).toBe(true));
  });

  it("shows an error when the incident does not exist", async () => {
    window.location.hash = "#/incidents/inc-9999";
    mockFetch(routes);
    render(<App />);
    expect(await screen.findByText("not found")).toBeInTheDocument();
  });
});
