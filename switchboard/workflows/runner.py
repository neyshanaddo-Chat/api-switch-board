"""Links the existing jobs to their workflows: each job runs as its classic function or as its
workflow, never both. Moving a job is one store row, changed only by the owner's command."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .engine import Engine
from .model import validate
from .store import VersionConflict, WorkflowStore

log = logging.getLogger(__name__)
MAX_DEFINITION_BYTES = 64 * 1024
# Credentials live only in the server's environment. A definition naming one is refused, so a key can't be
# typed into a workflow and end up stored, shown on the canvas or copied into execution logs.
SECRET_KEY_RE = re.compile(r"(token|secret|passw|api[_-]?key|webhook[_-]?url|authori[sz]ation|cookie)", re.I)
# Counts of tokens (an AI agent's limits) aren't credentials.
NOT_SECRET_KEYS = {"max_tokens", "max_output_tokens", "max_input_tokens", "tokens", "token_budget"}
# Values that look like a credential whatever the key is called.
SECRET_VALUE_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{16,}|sk-ant-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                             r"|xox[abprs]-[A-Za-z0-9\-]{10,}|discord(?:app)?\.com/api/webhooks/|Bearer\s+[A-Za-z0-9._\-]{16,}"
                             r"|-----BEGIN [A-Z ]*PRIVATE KEY-----)")

BUILTIN = Path(__file__).parent / "builtin"


class RunnerRefused(Exception):
    pass


class SaveRefused(Exception):
    """A new version was not saved. problems lists what to fix, in plain words."""

    def __init__(self, message: str, problems: list[str] | None = None, conflict: bool = False) -> None:
        super().__init__(message)
        self.problems = problems or []
        self.conflict = conflict


def _secret_keys(value: Any, path: str = "") -> list[str]:
    found = []
    if isinstance(value, dict):
        for k, v in value.items():
            here = f"{path}.{k}" if path else str(k)
            if SECRET_KEY_RE.search(str(k)) and str(k).lower() not in NOT_SECRET_KEYS:
                found.append(here)
            found += _secret_keys(v, here)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            found += _secret_keys(v, f"{path}[{i}]")
    elif isinstance(value, str) and SECRET_VALUE_RE.search(value):
        found.append(path or "a value")
    return found


class Workflows:
    def __init__(self, ctx, store: WorkflowStore, engine: Engine | None = None, builtin_dir: Path = BUILTIN) -> None:
        self.ctx = ctx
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
            try:
                if self.store.save_version(defn, "builtin"):
                    added.append(f"{defn['id']} v{defn['version']}")
            except VersionConflict:
                # The owner already saved an edited version with this number from the app. Theirs stays; a
                # new built-in must never overwrite it or stop the server from starting.
                log.warning("Built-in %s v%s not stored: version %s was already saved from the app.",
                            defn["id"], defn["version"], defn["version"])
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

    def save_version(self, workflow_id: str, defn: Any, base_version: Any, source: str = "app") -> dict[str, Any]:
        """Save an edited definition as the next version of an existing workflow (Edit Mode).

        The server sets the version number; base_version must be the latest, so two edits can't overwrite
        each other. Saving never moves a job between classic and workflow, and can't change which project
        or job the workflow belongs to. A workflow that already runs a job must stay fully runnable.
        """
        if not isinstance(defn, dict):
            raise SaveRefused("Send the definition as a JSON object.")
        current = self.store.get(workflow_id)
        if current is None:
            raise SaveRefused("No such workflow. New workflows can't be created from the app yet.")
        if not isinstance(base_version, int) or isinstance(base_version, bool):
            raise SaveRefused("base_version must be the version you edited.")
        if base_version != current["version"]:
            raise SaveRefused(f"Version {current['version']} was saved after the one you edited (version {base_version}). "
                              "Reload it, then make your change again.", conflict=True)
        if defn.get("id") != workflow_id:
            raise SaveRefused("The definition's id doesn't match this workflow.")
        for key in ("project_id", "replaces_job"):
            if defn.get(key) != current.get(key):
                raise SaveRefused(f"{key} can't be changed from the app.")
        secrets = _secret_keys(defn)
        if secrets:
            raise SaveRefused("Credentials stay on the server and can't go in a workflow.",
                              [f"Remove {p}." for p in secrets])
        if len(json.dumps(defn)) > MAX_DEFINITION_BYTES:
            raise SaveRefused("This workflow is too big to save.")
        new = dict(defn, version=current["version"] + 1)
        runs = [j for j, r in self.store.runners().items() if r["mode"] == "workflow" and r["workflow_id"] == workflow_id]
        problems = validate(new, for_activation=bool(runs))
        if problems:
            raise SaveRefused("Not saved: " + ("it runs " + ", ".join(runs) + " now, so every node must be built and set up. "
                                               if runs else "") + "fix these first.", problems)
        try:
            self.store.save_version(new, source)
        except VersionConflict as exc:
            raise SaveRefused(str(exc), conflict=True) from exc
        log.info("%s saved as version %s from the %s", workflow_id, new["version"], source)
        self._announce_save(new, source, runs)
        return {"id": workflow_id, "version": new["version"], "runs_jobs": runs}

    def _announce_save(self, defn: dict, source: str, runs: list[str]) -> None:
        discord = getattr(self.ctx, "discord", None)
        if discord is None or not getattr(discord, "configured", False):
            return
        text = f"**Switch Board: workflow {defn['name']} saved as version {defn['version']}** from the {source}."
        if runs:
            text += " It runs " + ", ".join(runs) + ", so its next run uses this version."
        try:
            discord.send(text)
        except Exception as exc:  # noqa: BLE001 - a note to Discord must never undo a save
            log.warning("Couldn't tell Discord about the save: %s", exc)

    def run_job(self, job: str, slot: datetime | None, reason: str | None = None) -> dict[str, Any]:
        wid = self.workflow_for(job)
        defn = self.store.get(wid) if wid else None
        if defn is None:
            raise RunnerRefused(f"{job} is set to run as a workflow, but its workflow is missing.")
        key = f"{wid}:{slot.isoformat()}" if slot else None
        trigger = f"schedule {slot.isoformat()}" if slot else ("event: " + reason if reason else "manual")
        return self.engine.run(defn, trigger, key)
