# Dashboard guide

IncidentIQ is a practice "on-call" desk. Each incident is a pretend outage on a small online shop. You open
one, an AI investigator digs through the shop's data, and the dashboard shows what it found and how it got
there.

## Starting it

```powershell
.venv\Scripts\python.exe -m backend.app.api
```

Then open http://localhost:8000. If you changed the frontend, build it first with `cd frontend; npm run build`.

## The left sidebar

- **Incidents**: the home page with every incident.
- **Report incident**: open a new incident and start an investigation.
- **API docs**: the technical interface behind the dashboard. You don't need it.
- **The badge at the bottom** shows how the investigator thinks:
  - **demo mode**: no AI. The reasoning is scripted from the answer key. Free, good for a tour.
  - **Claude live**: real AI, billed to your API key.
  - **API offline**: the server isn't running. Start it (see above).
- **metrics: file / traces: file**: where the data comes from. "file" means the built-in simulated data.

## Incidents page (home)

![Incidents page](images/incidents.png)

The four numbers at the top:

| Number | Meaning |
| --- | --- |
| Active | Incidents being investigated right now. |
| Unresolved SEV1 | The most serious incidents that don't have an answer yet. |
| Diagnosed | Incidents where the investigation finished. |
| Past incidents on record | Old write-ups the investigator can look up for ideas. |

Below them are three lists:

- **Active**: incidents still being worked on.
- **Investigated**: finished ones, with a short version of what was found. Click a row to open it.
- **Past incidents (postmortems)**: old incidents and their known causes. Hover a row for its full cause.

## Report incident

1. Pick an outage from the cards. Each card is a different simulated problem.
2. Optionally add **notes for the investigator**, like a tip from a colleague.
3. Choose **Demo mode** (free) or **Claude** (real AI, costs a little). Claude is greyed out until an API key
   is in `.env`.
4. Click **Open incident and investigate**. You go straight to the incident page and can watch it work.

## Incident page

### Header

- **SEV1 / SEV2 / SEV3**: how serious it is. SEV1 is the worst.
- **Status**: *open*, *investigating* (pulsing while it works), *diagnosed* (finished) or *failed*.
- **Claude** or **demo mode**: who investigated.
- The service that was affected, when the problem was spotted, and how long the investigation took.
- **Re-run investigation**: start again from scratch. With Claude this is another paid run.

### Step tracker

Six boxes that light up as the investigator moves through its steps:

1. **Plan**: decide what to look at first.
2. **Collect evidence**: pull logs, metrics, traces and recent deploys.
3. **Hypotheses**: write down possible causes.
4. **Investigate**: test each possible cause against more data. This can repeat a few times.
5. **Root cause**: pick the best-supported cause, or say there isn't enough evidence.
6. **Report**: write it up.

### Overview tab

- **Incident**: what users noticed, as it was reported.
- **Finding**: the answer, once it's ready. Its badge tells you how sure it is:
  - **root cause identified** (green): strong, checked evidence.
  - **probable cause** (yellow): the best explanation, but with gaps.
  - **insufficient evidence** (grey): the data doesn't point to one cause. That's an honest answer, not a
    failure.

  The bar shows the confidence. Long text has a **Show more** link.
- **The service window** (its title is the service's name, for example `api-gateway`, followed by
  "window 13:00-14:30 UTC"): health graphs for the service named in the incident report, the one where users
  felt the problem. The "window" is the 90 minutes of data the investigator can see. There are three graphs:
  - **request_rate**: how many requests per second the service gets. A flat line means normal traffic, so the
    problem isn't a sudden rush of users.
  - **error_rate**: the share of requests that fail (0.38 means 38%). A jump here is the outage.
  - **latency_p99_ms**: how slow the slowest 1% of requests are, in milliseconds (5000 = 5 seconds).

  The big number at the top right of each graph is the latest value. **min** and **max** are the lowest and
  highest values in the window. The **red dashed line** is when the problem was spotted.

  This service is where the pain shows up, not always where it starts. api-gateway is the front door every
  request goes through, so it shows errors whenever something behind it breaks, like payments or the database.
  The investigator's job is to follow the trail back to the real cause.
- **What changed first**: a timeline of the earliest unusual things: a *deployment*, a *metric shift* (a
  graph jumping), a *log pattern* (new kinds of messages) or *trace errors*. The cause is usually near the
  top, but not always.
- **Live investigation** (right side): a running feed of every step, as it happens.

### Evidence tab

Every fact the investigator found, numbered **E1, E2, ...**

- **Source**: what kind of data it came from (logs, metrics, traces, deployments...).
- **Observation**: what the data shows, with numbers and times.
- **Records**: the exact ids of the data it looked at. Hover to see them all. The dashboard checks these ids
  really exist. If any don't, they're marked **unverified ids** in orange.
- **By**: which step found it.

### Hypotheses tab

The possible causes, numbered **H1, H2, ...**, each with a status:

- **supported** (green): the evidence backs it up.
- **refuted** (red): the evidence rules it out.
- **inconclusive** (yellow): can't tell either way.
- **open** (grey): not tested yet.

Each card shows the cause in one sentence, a short reason, a confidence, and which evidence
**supports** or **contradicts** it (E-numbers you can look up in the Evidence tab).

### Report tab

The full write-up. The dot on the tab means it's ready.

- **Summary**: the short version, with the conclusion badge.
- **Causal chain**: the cause step by step, from what started it to what users saw.
- **Recommended actions**: what a person could do next. Each one says **needs human approval**: the tool never
  changes anything by itself.
- **Timeline**: key moments in order.
- **Ruled out**: causes that were checked and rejected, and why. (A recent deploy is often a red herring.)
- **Still unverified**: ideas that couldn't be confirmed or ruled out, plus **gaps**: data that was missing.
- **Guardrail warnings**: places where the system corrected the AI, for example when it claimed more
  certainty than its evidence allowed. Seeing some is normal; it means the safety checks worked.
- **The bottom strip**: the model used, the number of rounds, tool calls used out of the limit, tool errors,
  AI calls, tokens (roughly, how much text the AI read and wrote, which is what you pay for) and time taken.

### Tool calls tab

Every lookup the investigator made, in order: which **step** made it, the **tool** (for example
`search_logs`), the **arguments** (what it asked for, like which service and time range) and a short
**result** (for example how many matches it found).

## Glossary

| Term | Plain meaning |
| --- | --- |
| Incident | Something is broken or slow for users. |
| Service | One part of the shop, like payment-service or order-service. |
| Logs | Text messages programs write as they run ("connection timed out"). |
| Metrics | Numbers measured every minute, like error rate or memory use. They're the graphs. |
| Traces | The path of one user request through the services, with how long each part took. They show where a request failed. |
| Deployment | A new version of a service being released. A common cause, and a common red herring. |
| Hypothesis | A guess about the cause that can be tested. |
| Evidence | A fact taken from the data, with the ids of the records behind it. |
| Root cause | The thing that actually started the problem, as opposed to its symptoms. |
| Red herring | Something that looks guilty but isn't. |
| Confidence | How sure the investigator is, from 0% to 100%. |
| Postmortem | A write-up of a past incident: what happened and why. |
| SEV1/2/3 | Severity: how bad the incident is. 1 is the worst. |
| Tool call | One lookup in the data, like a search of the logs. |
| Tokens | Pieces of text the AI reads and writes. Cost is based on them. |
| Demo mode | A free, scripted walkthrough with no AI. |
