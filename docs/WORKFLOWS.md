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
