#!/usr/bin/env python3
"""Reconcile retained refresh decisions with a private, single-worker research queue."""
from __future__ import annotations

import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile

import cedar_large_branch_impact as large
import cedar_observations as observations
import cedar_research_replay as replay
import cedar_staged_impact as staged
from cedar_usage_index import digest, encoded, file_digest, open_index


def identity(value):
    return digest(encoded(value).encode())


def save(path, state):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        file = Path(tmp) / "next"
        file.touch(mode=0o600)
        file.write_text(encoded(state) + "\n")
        os.replace(file, path)


def generation(database, observed, scope):
    """Pin immutable files for use by the worker even if active.sqlite moves."""
    with closing(open_index(database)) as db:
        corpus, raw, summary = db.execute("SELECT id,manifest,summary FROM corpus").fetchone()
        inventory = json.loads(summary)["logicalDigest"]
        manifest = json.loads(raw)
        if (identity(manifest) != corpus or manifest["scope"] != scope or "template" not in manifest["kinds"]):
            raise ValueError("Inventory identity or selected scope differs")
    result = dict(scope=scope, corpus=corpus, logical=inventory, inventory=file_digest(database))
    if observed:
        with closing(open_index(observed)) as db:
            oid, parent, raw = db.execute("SELECT id,corpus,manifest FROM metadata").fetchone()
        meta = json.loads(raw)
        if (oid != identity(meta) or parent != corpus or meta["corpus"] != corpus or meta["scope"] != scope
                or meta["archive"] != manifest["archive"] or meta["inventory"] != inventory):
            raise ValueError("Observation generation differs from the selected inventory")
        result.update(observations=oid, observationBytes=file_digest(observed))
    return result


class Queue:
    """One explicitly selected cohort and vocabulary watch list per output directory."""

    def __init__(self, catalog, database, jar, output, scope, acronym, policy, fixed, observations=None, select=(),
                 *, large_branches=False, large_ontologies=False, companion_evidence=False):
        if (large_ontologies or companion_evidence) and not large_branches:
            raise ValueError("Whole-ontology and companion options require --large-branches")
        self.options = (dict(large_branches=True, large_ontologies=large_ontologies,
                             companion_evidence=companion_evidence) if large_branches else {})
        self.catalog, self.database, self.jar = catalog, database, jar
        self.output, self.scope, self.observations = output, scope, observations
        self.names, self.fixed, self.policy = sorted(set(acronym)), dict(fixed), policy
        self.selected = dict(select)
        if (len(self.selected) != len(select) or self.selected.keys() - set(self.names)
                or any(not staged.HASH.fullmatch(value) for value in self.selected.values())):
            raise ValueError("Specify one full candidate fingerprint per selected watched source")
        if not scope.strip() or not self.names or len(self.fixed) != len(fixed) or self.fixed.keys() & set(self.names):
            raise ValueError("Specify a scope, watched sources and distinct, unchanged companion releases")
        self.path = output / "queue.json"

    def inputs(self):
        usage = self.database.resolve(strict=True)
        obs = self.observations.resolve(strict=True) if self.observations else None
        jar = self.jar.resolve(strict=True)
        sources = [Path(__file__), *(Path(m.__file__) for m in (replay, staged, observations))]
        if self.options:
            sources.append(Path(large.__file__))
        data = dict(generation=generation(usage, obs, self.scope), policy=self.policy,
                    jar=file_digest(jar), code={p.name: file_digest(p) for p in sources},
                    companions=[replay.snapshot(self.catalog, k, v) for k, v in sorted(self.fixed.items())])
        if self.options:
            data["largeBranch"] = dict(mode=large.comparison_mode(self.options["large_ontologies"]),
                                       companionEvidence=self.options["companion_evidence"],
                                       limits=large.resolve_limits())
        return data, dict(database=usage, observations=obs, jar=jar, **self.options)

    def validate(self, receipt, binding, data):
        if not staged.HASH.fullmatch(receipt):
            raise ValueError("Invalid receipt ID")
        path = self.output / (receipt + ".json")
        stats = staged.check(self.catalog, path)
        obj = json.loads(path.read_text())
        run = json.loads((self.output / "runs" / stats["run"] / "manifest.json").read_text())["manifest"]
        cohort = data["generation"]
        name = binding["acronym"]
        if (obj["binding"] != binding or obj["analyzer"] != data["code"]["cedar_staged_impact.py"]
                or run["corpus"] != cohort["corpus"] or run["input"]["scope"] != self.scope
                or run["inventory"]["logicalDigest"] != cohort["logical"] or run["policy"] != self.policy
                or run["evaluator"] != data["jar"] or run["runner"] != data["code"]["cedar_research_replay.py"]
                or run["before"] != {**self.fixed, name: binding["baseline"]["version"]}
                or run["after"] != {**self.fixed, name: binding["candidate"]["version"]}
                or run.get("upgradePinsFor") or run["kind"] != "template" or run["acronym"] != name
                or any(s not in run["snapshots"] for s in data["companions"])):
            raise ValueError("Report does not match the selected queue inputs")
        if self.options:
            mode = run.get("largeBranch", {})
            if (mode.get("enabled") is not True or run.get("adapter") != data["code"][Path(large.__file__).name]
                    or mode.get("largeOntologies") is not self.options["large_ontologies"]
                    or any(mode.get(key) != val for key, val in data["largeBranch"].items())):
                raise ValueError("Report uses a different large-source comparison mode")
        elif "largeBranch" in run:
            raise ValueError("Expected an ordinary replay")
        for source in run["snapshots"]:
            if source["acronym"] == name and source["version"] == binding["candidate"]["version"]:
                if source["sqlite"] != binding["candidate"]["sqlite"]:
                    raise ValueError("Candidate bytes differ")
            elif source.get("unavailable"):
                try:
                    replay.snapshot(self.catalog, source["acronym"], source["version"])
                except (ValueError, FileNotFoundError):
                    continue
                raise ValueError("Previously unavailable pin is now available")
            elif replay.snapshot(self.catalog, source["acronym"], source["version"]) != source:
                raise ValueError("Participating release changed")
        attachment = stats["observations"]
        if isinstance(attachment, dict) != bool(self.observations):
            raise ValueError("Observation selection changed")
        if self.observations:
            file = self.output / "impacts" / (attachment["attachment"] + ".json")
            payload = json.loads(file.read_text())
            evidence = payload["inputs"]
            if evidence["run"] != stats["run"]:
                raise ValueError("Observation run differs")
            if self.options:
                detail = self.output / "runs" / stats["run"] / "observations_impact.json"
                if (run.get("observations") != {"sha256": cohort["observationBytes"]}
                        or file_digest(detail) != evidence["observationsImpactDigest"]
                        or json.loads(detail.read_text()) != payload["detail"]):
                    raise ValueError("Observation detail differs")
                evidence = payload["detail"]["inputs"]
            if evidence["database"] != cohort["observationBytes"] or evidence["observations"] != cohort["observations"]:
                raise ValueError("Observation evidence differs")
        return stats["run"]

    def reconcile(self, state, data):
        jobs = {}
        for name in self.names:
            try:
                binding = staged.resolve(self.catalog, name, self.selected.get(name))
            except (ValueError, OSError, sqlite3.Error, KeyError) as exc:
                reason = str(exc) if type(exc) is ValueError else "Cannot verify retained refresh"
                jobs[name] = dict(status="inactive" if reason == "No pending candidate" else "blocked", reason=reason)
                continue
            event = identity(dict(binding=binding, inputs=data))
            old = state.get(name, {})
            job = dict(event=event, status="pending", attempts=0)
            if old.get("event") == event:
                job["attempts"] = old["attempts"]
                if old["status"] == "current":
                    try:
                        run = self.validate(old["receipt"], binding, data)
                        job.update(status="current", run=run, receipt=old["receipt"])
                    except (ValueError, OSError, sqlite3.Error, KeyError):
                        job["reason"] = "Recheck failed"
            jobs[name] = job
        return jobs

    def step(self, command):
        observations.private(self.output)
        with (self.output / "worker.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            previous = json.loads(self.path.read_text()) if self.path.exists() else {}
            try:
                data, files = self.inputs()
            except Exception:
                save(self.path, {})
                raise
            jobs = self.reconcile(previous, data)
            if jobs != previous:
                save(self.path, jobs)
            pending = sorted((j["attempts"], k) for k, j in jobs.items() if j["status"] == "pending")
            if command == "work" and pending:
                _, name = pending[0]
                job = jobs[name]
                # Persist the claim as retryable. A process exit releases the lock even during a replay.
                job["attempts"] += 1
                save(self.path, jobs)
                try:
                    result = staged.analyze(self.catalog, **files, output=self.output, acronym=name,
                                            policy=self.policy, fixed=sorted(self.fixed.items()),
                                            fingerprint=self.selected.get(name))
                    fresh, _ = self.inputs()
                    binding = staged.resolve(self.catalog, name, self.selected.get(name))
                    if identity(dict(binding=binding, inputs=fresh)) != job["event"]:
                        raise ValueError("Candidate, cohort or policy changed during analysis")
                    run = self.validate(result["receipt"], binding, fresh)
                    job.pop("reason", None)
                    job.update(status="current", run=run, receipt=result["receipt"])
                except Exception:
                    job.update(status="failed", reason="Analysis or final verification failed")
                    save(self.path, jobs)
                    raise
                save(self.path, jobs)
            if command == "current" and any(j["status"] != "current" for j in jobs.values()):
                raise ValueError("No verified current report for every selected source. Inspect poll output")
            return jobs


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=["poll", "work", "current"])
    for arg in ("catalog", "database", "observations", "jar", "output"):
        cli.add_argument("--" + arg, type=Path, required=arg != "observations")
    cli.add_argument("--scope", required=True)
    cli.add_argument("--acronym", action="append", required=True)
    cli.add_argument("--policy", choices=["DESCENDANTS", "INCLUSIVE"], required=True)
    cli.add_argument("--fixed", nargs=2, action="append", default=[], metavar=("ACRONYM", "VERSION"))
    cli.add_argument("--select", nargs=2, action="append", default=[], metavar=("ACRONYM", "FINGERPRINT"))
    cli.add_argument("--large-branches", action="store_true")
    cli.add_argument("--large-ontologies", action="store_true")
    cli.add_argument("--companion-evidence", action="store_true")
    options = vars(cli.parse_args())
    action = options.pop("command")
    try:
        print(encoded(Queue(**options).step(action)))
    except BlockingIOError:
        cli.error("Another worker owns this queue")
    except (ValueError, sqlite3.Error, OSError) as error:
        cli.error(str(error))
