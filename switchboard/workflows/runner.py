"""Links the existing jobs to their workflows: each job runs as its classic function or as its
workflow, never both. Moving a job is one store row, changed only by the owner's command."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .engine import Engine
from .model import validate
from .store import WorkflowStore

BUILTIN = Path(__file__).parent / "builtin"


class RunnerRefused(Exception):
    pass


class Workflows:
    def __init__(self, ctx, store: WorkflowStore, engine: Engine | None = None, builtin_dir: Path = BUILTIN) -> None:
        self.store = store
        self.engine = engine or Engine(ctx, store)
        self._by_job: dict[str, str] = {}
        self._builtin_dir = builtin_dir

    def seed(self) -> list[str]:
        """Store the built-in definitions shipped with this release (new versions only)."""
        added = []
        for f in sorted(self._builtin_dir.glob("*.json")):
            defn = json.loads(f.read_text())
            problems = validate(defn)
            if problems:
                raise ValueError(f"{f.name}: " + " ".join(problems))
            if defn.get("replaces_job"):
                self._by_job[defn["replaces_job"]] = defn["id"]
            if self.store.save_version(defn, "builtin"):
                added.append(f"{defn['id']} v{defn['version']}")
        return added

    def workflow_for(self, job: str) -> str | None:
        return self._by_job.get(job)

    def mode(self, job: str) -> str:
        return self.store.runner(job)[0]

    def use(self, job: str, mode: str, source: str) -> str:
        """Switch a job between its classic function and its workflow."""
        if mode not in ("classic", "workflow"):
            raise RunnerRefused("Mode must be classic or workflow.")
        wid = self.workflow_for(job)
        if mode == "workflow":
            if not wid:
                raise RunnerRefused(f"{job} has no workflow yet.")
            defn = self.store.get(wid)
            problems = validate(defn, for_activation=True)
            if problems:
                raise RunnerRefused(f"{wid} can't run yet: " + " ".join(problems))
        return self.store.set_runner(job, mode, wid if mode == "workflow" else None, source)

    def run_job(self, job: str, slot: datetime | None, reason: str | None = None) -> dict[str, Any]:
        wid = self.workflow_for(job)
        defn = self.store.get(wid) if wid else None
        if defn is None:
            raise RunnerRefused(f"{job} is set to run as a workflow, but its workflow is missing.")
        key = f"{wid}:{slot.isoformat()}" if slot else None
        trigger = f"schedule {slot.isoformat()}" if slot else ("event: " + reason if reason else "manual")
        return self.engine.run(defn, trigger, key)
