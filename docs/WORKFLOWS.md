# Workflow definitions (for the engine and the canvas)

One JSON definition per workflow version is the single source for both the engine and the app's canvas. The canvas draws it and, later, saves new versions of it; it never holds its own copy of the logic. `layout` is presentation only: the engine never reads it, so rotating the canvas can't change what runs.

## Shape

| Field | Meaning |
| --- | --- |
| `id` | Lowercase letters, digits, `-`, `_` |
| `name`, `description` | Shown on the canvas |
| `project_id` | Project in the picker (`ai-tos`) |
| `version` | Whole number from 1. A saved version never changes; a change is a new version |
| `replaces_job` | (Built-ins) the classic job this workflow can take over |
| `trigger` | Copy of the trigger node's settings, for lists |
| `nodes[]` | `{id, type, name, config}` |
| `connections[]` | `{from, to}`; from a condition also `outcome: "true" \| "false"` |
| `settings` | `timeout_s` for the whole run (default 300), `max_concurrent`, `on_error` |
| `layout` | `orientation` 0/90/180/270, `positions` {node id: [x, y]} |

## Node types

`GET /api/node-types` returns this list with `built` flags. Built in Milestone 1: schedule, manual start, AI-TOS API request, condition, Discord, end. The others can be drawn and saved as drafts, but a workflow using one can't run yet.

| Type | Canvas component | Built |
| --- | --- | --- |
| `trigger.schedule` | Schedule | yes |
| `trigger.manual` | Manual start | yes |
| `trigger.webhook` | Webhook | later |
| `api.aitos` | API request (AI-TOS, allow-listed actions only) | yes |
| `api.http` | API request (other allowed hosts) | later |
| `agent.task` | AI agent | later |
| `service.aitos` | Python service | later |
| `record.proposal` | Proposal / record | later |
| `read.aitos` | Database read (through AI-TOS read routes, never the database) | later |
| `flow.condition` | Condition / branch | yes |
| `flow.approval` | Human approval | later |
| `notify.discord` | Discord | yes |
| `notify.email` | Email | later |
| `flow.wait` | Wait / delay | later |
| `flow.subworkflow` | Sub-workflow | later |
| `data.transform` | Transform data | later |
| `source.research` | Research source | later |
| `flow.error` | Error handler | later |
| `flow.end` | End | yes |

## Node config (built types)

- `trigger.schedule`: `every_minutes` (1-1440) or `daily_at` `"HH:MM"` (Perth).
- `api.aitos`: `action` (one of `checks.health`, `checks.approvals`, `reports.daily`, `market.prices.fetch`), optional `retry` `{tries 1-5, backoff_s}` (waits double each try), `timeout_s`, `dry_output` (what a dry run pretends AI-TOS said).
- `flow.condition`: `if: {path, op, value?}`; `path` like `aitos.new_alerts`; `op` one of `not_empty`, `empty`, `truthy`, `falsy`, `equals`, `not_equals`, `gt`, `lt`.
- `notify.discord`: `text` with `{{path}}` placeholders; optional `each` (a list path) sends one message per item as `{{item...}}`.
- `flow.end`: optional `summary` text.

## Read APIs (GET, same Tailscale-only address as the app)

| Route | Returns |
| --- | --- |
| `/api/workflows?project=` | Workflows with latest version, the job each replaces, last execution |
| `/api/workflows/{id}?version=` | `definition`, `versions`, `runs_job`, `last_execution`, `node_status` per node (for colouring the canvas), `problems` |
| `/api/executions?workflow=&status=&limit=` | Newest first |
| `/api/executions/{id}` | One execution with every node run: attempt, status, inputs, outputs, error, duration |
| `/api/node-types` | The catalogue above |

Execution statuses: `QUEUED`, `RUNNING`, `WAITING`, `COMPLETED`, `FAILED`, `CANCELLED`. While a run is going, `current_node` names the node it is on. Stored inputs and outputs have secrets masked and are cut at 4,000 characters. Executions are kept 30 days.

## The app's canvas (View Mode, app version 6)

Inside a project, the **Workflows** tab lists the project's workflows and opens one as a diagram. Files: `app/workflows/graph.js` (layout and rotation, no drawing), `canvas.js` (SVG, zoom, pan, pinch, full screen), `inspector.js` (node panel), `screen.js` (list, detail, recent runs), `canvas.css`. They share one `window.SB` object, so no file declares globals that another can clash with.

- Positions are grid cells; the canvas snaps them to a 24-unit grid. Rotation is a per-device setting (Settings, Workflow direction, 0/90/180/270) and only turns the picture.
- Colours: triggers cyan, API and system blue, AI purple, Python services green, approval orange, errors red, proposals pink. `#39FF14` is kept for real money (L) and never used. A connection takes its source node's colour; nodes not built yet have a dashed outline.
- Colours on a run come from `node_status` (latest run) or from `/api/executions/{id}` when a run is picked. Nodes a run never reached are greyed.
- **Edit Mode** (app version 7, `editor.js`): tap Edit, then drag nodes (they snap to the grid), tap a node to rename it, change its settings (JSON), connect or disconnect it, or delete it, and add nodes from the palette (unbuilt types save as drafts). Changes stay on the device until **Save as version N**, which calls the save route below. Saving never switches a job on. Editing works best in full screen, where Add node, Discard and Save sit on the canvas.

## Saving an edited workflow (Edit Mode's only write)

`POST /api/workflows/{id}/versions` with `{"base_version": n, "definition": {...}}`. It needs the same app key as switches (`X-Switch-Key`, which only Caddy adds), so AI-TOS's Caddy has to pass this route on before the app can use it.

- The server sets the new version to latest + 1. `base_version` must be the latest, or the answer is 409 ("reload and make your change again"), so two edits can't overwrite each other. Saved versions never change.
- `id`, `project_id` and `replaces_job` can't change. New workflows can't be created from the app yet.
- The definition is validated (allow-listed AI-TOS actions only, known node types, connections between real nodes). Problems come back as a 400 with a `problems` list.
- Any key that looks like a credential (token, secret, password, API key, webhook URL, authorization, cookie) is refused: credentials stay in the server's environment.
- Saving never moves a job between classic and workflow. If a job already runs this workflow, the new version must be fully runnable (every node built and set up), because its next run uses it.
- Every save is logged with `saved_by: app` and announced on Discord. Up to 64 KB.
