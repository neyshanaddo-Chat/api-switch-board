"""The workflow definition: node types, and the validator every saved definition passes.

Milestone 1 builds six node types. The rest of the design's component library is accepted in
drafts, so the canvas can show them, but a workflow that uses one can't be switched on yet.
"""

from __future__ import annotations

import re
from typing import Any

# type -> (canvas label, category, built in this milestone)
NODE_TYPES: dict[str, tuple[str, str, bool]] = {
    "trigger.schedule": ("Schedule", "trigger", True),
    "trigger.manual": ("Manual start", "trigger", True),
    "trigger.webhook": ("Webhook", "trigger", False),
    "api.aitos": ("API request", "api", True),
    "api.http": ("API request", "api", False),
    "agent.task": ("AI agent", "agent", False),
    "service.aitos": ("Python service", "service", False),
    "record.proposal": ("Proposal / record", "record", False),
    "read.aitos": ("Database read", "read", False),
    "flow.condition": ("Condition / branch", "condition", True),
    "flow.approval": ("Human approval", "approval", False),
    "notify.discord": ("Discord", "notify", True),
    "notify.email": ("Email", "notify", False),
    "flow.wait": ("Wait / delay", "wait", False),
    "flow.subworkflow": ("Sub-workflow", "subworkflow", False),
    "data.transform": ("Transform data", "transform", False),
    "source.research": ("Research source", "research", False),
    "flow.error": ("Error handler", "error", False),
    "flow.end": ("End", "end", True),
}

# AI-TOS actions an api.aitos node may call. A name, never a free URL. Changes by pull request only.
# Nothing here approves, executes a trade or changes a setting: AI-TOS stays the authority.
AITOS_ACTIONS: dict[str, tuple[str, str, int]] = {
    "checks.health": ("POST", "/v1/checks/health", 30),
    "checks.approvals": ("POST", "/v1/checks/approvals", 30),
    "reports.daily": ("POST", "/v1/reports/daily", 60),
    "market.prices.fetch": ("POST", "/v1/market/prices/fetch", 30),
}

CONDITION_OPS = {"not_empty", "empty", "truthy", "falsy", "equals", "not_equals", "gt", "lt"}
ORIENTATIONS = {0, 90, 180, 270}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")
PATH_RE = re.compile(r"^[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+)*$")
MAX_NODES = 200


def node_catalog() -> list[dict[str, Any]]:
    return [{"type": t, "label": label, "category": cat, "built": built}
            for t, (label, cat, built) in NODE_TYPES.items()]


def is_trigger(node_type: str) -> bool:
    return node_type.startswith("trigger.")


def validate(defn: Any, for_activation: bool = False) -> list[str]:
    """Problems with a definition, in plain words. Empty list = valid.

    for_activation=True also requires every node to be built and fully configured.
    """
    if not isinstance(defn, dict):
        return ["The definition must be a JSON object."]
    errors: list[str] = []
    wid = defn.get("id")
    if not isinstance(wid, str) or not ID_RE.match(wid):
        errors.append("id must be lowercase letters, digits, - or _ (up to 64).")
    for key in ("name", "project_id"):
        if not isinstance(defn.get(key), str) or not defn.get(key).strip():
            errors.append(f"{key} is required.")
    version = defn.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        errors.append("version must be a whole number from 1.")
    nodes, conns = defn.get("nodes"), defn.get("connections")
    if not isinstance(nodes, list) or not nodes:
        return errors + ["nodes must be a non-empty list."]
    if len(nodes) > MAX_NODES:
        return errors + [f"At most {MAX_NODES} nodes."]
    if not isinstance(conns, list):
        return errors + ["connections must be a list."]

    by_id: dict[str, dict] = {}
    for i, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"Node {i + 1} must be an object.")
            continue
        nid, ntype = node.get("id"), node.get("type")
        if not isinstance(nid, str) or not ID_RE.match(nid):
            errors.append(f"Node {i + 1} needs an id (lowercase letters, digits, - or _).")
            continue
        if nid in by_id:
            errors.append(f"Node id {nid} is used twice.")
            continue
        if ntype not in NODE_TYPES:
            errors.append(f"Node {nid} has an unknown type {ntype!r}.")
        if not isinstance(node.get("name"), str) or not node["name"].strip():
            errors.append(f"Node {nid} needs a name.")
        if "config" in node and not isinstance(node["config"], dict):
            errors.append(f"Node {nid}: config must be an object.")
        by_id[nid] = node

    triggers = [n for n in by_id.values() if is_trigger(str(n.get("type")))]
    if len(triggers) != 1:
        errors.append("A workflow needs exactly one trigger node.")

    outgoing: dict[str, list[dict]] = {nid: [] for nid in by_id}
    incoming: dict[str, int] = {nid: 0 for nid in by_id}
    for i, c in enumerate(conns):
        if not isinstance(c, dict) or c.get("from") not in by_id or c.get("to") not in by_id:
            errors.append(f"Connection {i + 1} must join two existing nodes.")
            continue
        if c["from"] == c["to"]:
            errors.append(f"Connection {i + 1} joins node {c['from']} to itself.")
            continue
        src = by_id[c["from"]]
        if src.get("type") == "flow.condition":
            if c.get("outcome") not in ("true", "false"):
                errors.append(f"Connection {i + 1} from condition {c['from']} needs outcome true or false.")
        elif "outcome" in c:
            errors.append(f"Connection {i + 1}: only a condition's connections have an outcome.")
        if src.get("type") == "flow.end":
            errors.append(f"Connection {i + 1} leaves an end node.")
        outgoing[c["from"]].append(c)
        incoming[c["to"]] += 1

    for t in triggers:
        if incoming.get(t["id"]):
            errors.append(f"Trigger {t['id']} can't have incoming connections.")

    for nid, outs in outgoing.items():
        ntype = by_id[nid].get("type")
        if ntype == "flow.condition":
            outcomes = [c.get("outcome") for c in outs]
            if len(set(outcomes)) != len(outcomes):
                errors.append(f"Condition {nid} has the same outcome twice.")
        elif len(outs) > 1 and for_activation:
            errors.append(f"Node {nid} has {len(outs)} next nodes: running branches side by side isn't built yet.")

    if len(triggers) == 1 and not errors:
        seen, stack = set(), [triggers[0]["id"]]
        while stack:
            nid = stack.pop()
            if nid in seen:
                continue
            seen.add(nid)
            stack.extend(c["to"] for c in outgoing[nid])
        unreachable = sorted(set(by_id) - seen)
        if unreachable:
            errors.append("Nodes not reachable from the trigger: " + ", ".join(unreachable) + ".")
        if _has_cycle(by_id, outgoing):
            errors.append("The workflow loops back on itself; loops (with limits) aren't built yet.")

    layout = defn.get("layout")
    if layout is not None:
        if not isinstance(layout, dict):
            errors.append("layout must be an object.")
        elif layout.get("orientation", 0) not in ORIENTATIONS:
            errors.append("layout.orientation must be 0, 90, 180 or 270.")
        else:
            positions = layout.get("positions", {})
            ok = isinstance(positions, dict) and all(
                isinstance(p, list) and len(p) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) and -1000 <= v <= 1000 for v in p)
                for p in positions.values())
            if not ok:
                errors.append("layout.positions must map node ids to [column, row] numbers.")

    settings = defn.get("settings", {})
    if not isinstance(settings, dict):
        errors.append("settings must be an object.")
    elif "timeout_s" in settings and not (isinstance(settings["timeout_s"], int) and 1 <= settings["timeout_s"] <= 3600):
        errors.append("settings.timeout_s must be 1 to 3600.")

    for node in by_id.values():
        errors.extend(_check_config(node, for_activation))
    if for_activation and not any(n.get("type") == "flow.end" for n in by_id.values()):
        errors.append("A workflow needs an end node before it can be switched on.")
    return errors


def _has_cycle(by_id: dict[str, dict], outgoing: dict[str, list[dict]]) -> bool:
    state: dict[str, int] = {}

    def visit(nid: str) -> bool:
        state[nid] = 1
        for c in outgoing[nid]:
            nxt = c["to"]
            if state.get(nxt) == 1 or (state.get(nxt) is None and visit(nxt)):
                return True
        state[nid] = 2
        return False

    return any(state.get(n) is None and visit(n) for n in by_id)


def _check_config(node: dict, for_activation: bool) -> list[str]:
    nid, ntype = node.get("id"), node.get("type")
    cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
    errors: list[str] = []
    if ntype not in NODE_TYPES:
        return errors
    if for_activation and not NODE_TYPES[ntype][2]:
        errors.append(f"Node {nid} is a {NODE_TYPES[ntype][0]}, which isn't built yet.")
    if ntype == "trigger.schedule" and for_activation:
        every, daily = cfg.get("every_minutes"), cfg.get("daily_at")
        if bool(every) == bool(daily):
            errors.append(f"Schedule {nid} needs every_minutes or daily_at (\"HH:MM\"), not both.")
        elif every and not (isinstance(every, int) and 1 <= every <= 1440):
            errors.append(f"Schedule {nid}: every_minutes must be 1 to 1440.")
        elif daily and not (isinstance(daily, str) and re.match(r"^([01]\d|2[0-3]):[0-5]\d$", daily)):
            errors.append(f"Schedule {nid}: daily_at must be HH:MM.")
    if ntype == "api.aitos" and (for_activation or "action" in cfg):
        if cfg.get("action") not in AITOS_ACTIONS:
            errors.append(f"API request {nid} must use an allowed AI-TOS action: " + ", ".join(sorted(AITOS_ACTIONS)) + ".")
    if ntype == "flow.condition" and (for_activation or "if" in cfg):
        cond = cfg.get("if")
        if not isinstance(cond, dict) or cond.get("op") not in CONDITION_OPS or not PATH_RE.match(str(cond.get("path", ""))):
            errors.append(f"Condition {nid} needs if: {{path, op}} with op one of " + ", ".join(sorted(CONDITION_OPS)) + ".")
        elif cond["op"] in ("equals", "not_equals", "gt", "lt") and "value" not in cond:
            errors.append(f"Condition {nid}: {cond['op']} needs a value.")
    if ntype == "notify.discord" and for_activation:
        if not isinstance(cfg.get("text"), str) or not cfg["text"].strip():
            errors.append(f"Discord {nid} needs text.")
        if "each" in cfg and not PATH_RE.match(str(cfg["each"])):
            errors.append(f"Discord {nid}: each must be a path like n2.new_alerts.")
    for key in ("retry",):
        r = cfg.get(key)
        if r is not None and not (isinstance(r, dict) and isinstance(r.get("tries", 1), int) and 1 <= r.get("tries", 1) <= 5
                                  and isinstance(r.get("backoff_s", 5), (int, float)) and 0 <= r.get("backoff_s", 5) <= 300):
            errors.append(f"Node {nid}: retry needs tries 1-5 and backoff_s 0-300.")
    t = cfg.get("timeout_s")
    if t is not None and not (isinstance(t, int) and 1 <= t <= 600):
        errors.append(f"Node {nid}: timeout_s must be 1 to 600.")
    return errors
