"""Runs one workflow definition from its trigger to an end, recording every node.

Milestone 1: sequential steps and condition branches; per-node retry with exponential backoff
and timeout; a time limit for the whole run; dry runs that call nothing outside. The engine
only calls allow-listed AI-TOS actions and Discord. It never works out a financial figure.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any, Callable

from ..clients import CallFailed
from .model import AITOS_ACTIONS, validate
from .store import WorkflowStore, now_iso

MAX_STEPS = 500
TEMPLATE = re.compile(r"\{\{\s*([A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*)\s*\}\}")


class NodeError(Exception):
    pass


def lookup(scope: dict[str, Any], path: str) -> Any:
    value: Any = scope
    for part in path.split("."):
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value


def render(text: str, scope: dict[str, Any]) -> str:
    def sub(m: re.Match) -> str:
        v = lookup(scope, m.group(1))
        return "" if v is None else str(v)
    return TEMPLATE.sub(sub, text)


def check(cond: dict, scope: dict[str, Any]) -> bool:
    v, op = lookup(scope, cond["path"]), cond["op"]
    if op == "not_empty":
        return bool(v) and (not isinstance(v, (list, dict, str)) or len(v) > 0)
    if op == "empty":
        return not v
    if op == "truthy":
        return bool(v)
    if op == "falsy":
        return not v
    if op == "equals":
        return v == cond["value"]
    if op == "not_equals":
        return v != cond["value"]
    try:
        return (float(v) > float(cond["value"])) if op == "gt" else (float(v) < float(cond["value"]))
    except (TypeError, ValueError):
        return False


class Engine:
    def __init__(self, ctx, store: WorkflowStore, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ctx = ctx
        self.store = store
        self._sleep = sleep
        self._clock = clock

    def run(self, defn: dict, trigger: str, key: str | None = None, inputs: Any = None, dry: bool = False) -> dict:
        """Run it now. Returns the execution record (status COMPLETED or FAILED), or
        {"status": "DUPLICATE"} when this idempotency key already ran. Never raises for a node failure."""
        problems = validate(defn, for_activation=True)
        exec_id = uuid.uuid4().hex
        key = key or f"{defn.get('id')}:manual:{exec_id}"
        if not self.store.start_execution(exec_id, defn.get("id", "?"), int(defn.get("version") or 0), trigger, key,
                                          inputs, dry):
            return {"status": "DUPLICATE", "idempotency_key": key}
        if problems:
            self.store.finish_execution(exec_id, "FAILED", error="Definition not valid: " + " ".join(problems))
            return self.store.execution(exec_id)

        nodes = {n["id"]: n for n in defn["nodes"]}
        outgoing: dict[str, list[dict]] = {nid: [] for nid in nodes}
        for c in defn["connections"]:
            outgoing[c["from"]].append(c)
        start = next(n for n in nodes.values() if n["type"].startswith("trigger."))
        limit = (defn.get("settings") or {}).get("timeout_s", 300)
        began = self._clock()
        scope: dict[str, Any] = {"input": inputs or {}}
        sent = 0
        current: str | None = start["id"]
        steps = 0
        try:
            while current is not None:
                steps += 1
                if steps > MAX_STEPS:
                    raise NodeError(f"Stopped after {MAX_STEPS} steps.")
                if self._clock() - began > limit:
                    raise NodeError(f"The workflow ran past its {limit} s limit.")
                node = nodes[current]
                self.store.set_current(exec_id, current)
                output = self._run_node(exec_id, node, scope, dry)
                scope[current] = output
                if node["type"] == "notify.discord":
                    sent += int(output.get("sent", 0))
                if node["type"] == "flow.end":
                    break
                nxt = outgoing[current]
                if node["type"] == "flow.condition":
                    outcome = "true" if output.get("result") else "false"
                    nxt = [c for c in nxt if c.get("outcome") == outcome]
                current = nxt[0]["to"] if nxt else None
        except NodeError as exc:
            failed = nodes.get(current or "", {})
            self.store.finish_execution(exec_id, "FAILED", error_node=current,
                                        error=f"{failed.get('name', current)}: {exc}")
            return self.store.execution(exec_id)
        end_cfg = (nodes[current].get("config") or {}) if current else {}
        summary = render(end_cfg["summary"], scope) if end_cfg.get("summary") else \
            (f"{sent} sent to Discord" if sent else "nothing new")
        if dry:
            summary = "dry run: " + summary
        self.store.finish_execution(exec_id, "COMPLETED", result={"summary": summary})
        return self.store.execution(exec_id)

    # ---- one node, with retries ----
    def _run_node(self, exec_id: str, node: dict, scope: dict, dry: bool) -> dict:
        cfg = node.get("config") or {}
        retry = cfg.get("retry") or {}
        tries, backoff = int(retry.get("tries", 1)), float(retry.get("backoff_s", 5))
        last = "no attempt"
        for attempt in range(1, tries + 1):
            started = now_iso()
            inputs = self._inputs(node, scope)
            try:
                output = self._execute(node, cfg, scope, dry)
                self.store.add_node_run(exec_id, node["id"], node["type"], attempt, "COMPLETED", inputs, output, None, started)
                return output
            except (CallFailed, NodeError) as exc:
                last = str(exc)
                self.store.add_node_run(exec_id, node["id"], node["type"], attempt, "FAILED", inputs, None, last, started)
                if attempt < tries:
                    self._sleep(backoff * (2 ** (attempt - 1)))
        raise NodeError(last + (f" (after {tries} tries)" if tries > 1 else ""))

    def _inputs(self, node: dict, scope: dict) -> Any:
        cfg = node.get("config") or {}
        if node["type"] == "flow.condition":
            return {"value": lookup(scope, cfg["if"]["path"])}
        if node["type"] == "notify.discord" and cfg.get("each"):
            return {"items": lookup(scope, cfg["each"])}
        if node["type"] == "api.aitos":
            return {"action": cfg.get("action")}
        return None

    def _execute(self, node: dict, cfg: dict, scope: dict, dry: bool) -> dict:
        ntype = node["type"]
        if ntype.startswith("trigger."):
            return {"at": now_iso(), "input": scope.get("input")}
        if ntype == "api.aitos":
            method, path, timeout = AITOS_ACTIONS[cfg["action"]]
            if dry:
                return dict(cfg.get("dry_output") or {})
            timeout = int(cfg.get("timeout_s", timeout))
            result = self.ctx.api.call(method, path, None, timeout=timeout)
            return result if isinstance(result, dict) else {"value": result}
        if ntype == "flow.condition":
            return {"result": check(cfg["if"], scope)}
        if ntype == "notify.discord":
            items = lookup(scope, cfg["each"]) if cfg.get("each") else [None]
            if not isinstance(items, list):
                items = []
            texts = [render(cfg["text"], scope | {"item": item}) for item in items]
            texts = [t[:1990] for t in texts if t.strip()]
            if not dry:
                for t in texts:
                    self.ctx.discord.send(t)
            return {"sent": 0 if dry else len(texts), "would_send": len(texts) if dry else 0}
        if ntype == "flow.end":
            return {}
        raise NodeError(f"{ntype} isn't built yet.")
