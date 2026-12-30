#!/usr/bin/env python3
"""Digest-preserving Docker release promotion, atomic environment switching, rollback, and retention.

Promotes completed immutable build-train image sets into a retained release repository without
rebuilding, switches environments (`development` -> `staging` -> `production`) atomically with full
digest verification, rolls back deterministically to any prior verified release + routing config,
and prunes old releases while unconditionally protecting every release pinned by an active
environment.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import docker_train  # noqa: E402
from oci_registry import DIGEST_RE, ImageReference, OciRegistryClient, parse_reference  # noqa: E402

DEFAULT_CONFIG = ROOT / "docker-train.json"
DEFAULT_POLICY = ROOT / "docker-release-policy.json"
RELEASE_RE = re.compile(r"^\d+\.\d+\.\d+(?:-(?!dev\.)[0-9A-Za-z.-]+)?$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
ENVIRONMENTS = ("development", "staging", "production")


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def validate_release(version: str) -> str:
    if not RELEASE_RE.fullmatch(version):
        raise ValueError(
            f"invalid release version {version!r}; expected immutable release tag like 3.0.15 "
            "(never a transient -dev. train tag)"
        )
    return version


def release_sort_key(version: str) -> tuple[int, int, int, int, str]:
    validate_release(version)
    if "-" in version:
        core, suffix = version.split("-", 1)
        is_final = 0
    else:
        core, suffix = version, ""
        is_final = 1
    major, minor, patch = (int(part) for part in core.split("."))
    return major, minor, patch, is_final, suffix


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def atomic_write_text(path: Path, content: str) -> None:
    """Write a file atomically via same-directory temp file, fsync, and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: dict) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")


def append_history(path: Path, entry: dict) -> None:
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    line = json.dumps(entry, sort_keys=True) + "\n"
    atomic_write_text(path, existing + line)


def read_history(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            entries.append(json.loads(line))
    return entries


def runtime_images(config: dict) -> list[str]:
    ordered: list[str] = []
    for group in ("infrastructure", "microservices", "frontends"):
        ordered.extend(config["groups"][group])
    if len(ordered) != 25:
        raise RuntimeError(f"Expected 25 runtime images in config, found {len(ordered)}")
    return ordered


def internal_base_images(config: dict) -> list[str]:
    return list(config["groups"]["javaBase"]) + list(config["groups"]["microserviceBase"])


def release_manifest_path(state: Path, release: str) -> Path:
    return state / "docker" / "releases" / f"{validate_release(release)}.json"


def _env_var_suffix(image: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", image.upper()).strip("_")


def render_release_env(manifest: dict, environment: str) -> str:
    compose = manifest.get("composeConfig") or {}
    lines = [
        f"# Atomically managed by docker_promotion.py for environment: {environment}",
        f"CEDAR_ENVIRONMENT={environment}",
        f"CEDAR_RELEASE_VERSION={manifest['release']}",
        f"CEDAR_DOCKER_VERSION={manifest['release']}",
        f"CEDAR_SOURCE_TRAIN={manifest['train']}",
        f"CEDAR_IMAGE_PREFIX={manifest['destPrefix']}",
        f"CEDAR_SOURCE_MANIFEST_SHA256={manifest['sourceManifestSha256']}",
        f"CEDAR_COMPOSE_COMMIT={compose.get('commit', '')}",
        f"CEDAR_ROUTING_REF={compose.get('routingRef', '')}",
    ]
    for entry in manifest["images"]:
        suffix = _env_var_suffix(entry["image"])
        lines.append(f"CEDAR_IMAGE_DIGEST_{suffix}={entry['digest']}")
        lines.append(f"CEDAR_IMAGE_PIN_{suffix}={entry['pinnedReference']}")
    return "\n".join(lines) + "\n"


def validate_release_manifest(manifest: dict, config: dict) -> None:
    validate_release(manifest.get("release", ""))
    docker_train.validate_train(manifest.get("train", ""))
    if not docker_train.MANIFEST_SHA_RE.fullmatch(manifest.get("sourceManifestSha256", "")):
        raise RuntimeError("Promotion manifest has invalid sourceManifestSha256")
    images = manifest.get("images") or []
    expected_runtime = set(runtime_images(config))
    present = {entry.get("image") for entry in images}
    missing = sorted(expected_runtime - present)
    if missing:
        raise RuntimeError(
            f"Promotion manifest for {manifest['release']} is missing runtime image(s): "
            f"{', '.join(missing)}"
        )
    for entry in images:
        digest = entry.get("digest", "")
        if not DIGEST_RE.fullmatch(digest):
            raise RuntimeError(f"Invalid digest for {entry.get('image')}: {digest!r}")
        if not entry.get("reference") or not entry.get("pinnedReference"):
            raise RuntimeError(f"Missing reference or pinnedReference for {entry.get('image')}")


def verify_manifest_digests(
    manifest: dict,
    client: OciRegistryClient,
    *,
    workers: int = 4,
) -> list[dict]:
    """Verify every image tag in a promotion manifest resolves to its exact recorded digest."""
    images = manifest["images"]

    def check_one(entry: dict) -> dict:
        ref = parse_reference(entry["reference"])
        expected = entry["digest"]
        actual = client.head_manifest_digest(ref)
        if actual is None:
            raise RuntimeError(f"Release image missing from registry: {entry['reference']}")
        if actual != expected:
            raise RuntimeError(
                f"Digest mismatch for {entry['reference']}: expected {expected}, found {actual}"
            )
        return {"image": entry["image"], "reference": entry["reference"], "digest": actual}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(check_one, images))


def _collect_evidence(state: Path, train: str, args: argparse.Namespace) -> dict:
    evidence: dict[str, object] = {
        "completion": f"docker/completed/{train}.json",
    }
    supply_chain_path = state / "docker" / "supply-chain" / f"{train}.json"
    if supply_chain_path.is_file():
        sc = load_json(supply_chain_path)
        evidence["supplyChain"] = f"docker/supply-chain/{train}.json"
        if sc.get("provenanceSha256"):
            evidence["provenanceSha256"] = sc["provenanceSha256"]
        evidence["sbomCount"] = len(sc.get("sboms") or [])
    elif getattr(args, "supply_chain_ref", None):
        evidence["supplyChain"] = args.supply_chain_ref

    sig_path = state / "docker" / "signatures" / f"{train}.json"
    if sig_path.is_file():
        sig = load_json(sig_path)
        evidence["signatures"] = f"docker/signatures/{train}.json"
        evidence["signed"] = bool(sig.get("signed"))

    acceptance_path = state / "docker" / "acceptance" / f"{train}.json"
    if acceptance_path.is_file():
        evidence["acceptance"] = f"docker/acceptance/{train}.json"
    elif getattr(args, "acceptance_ref", None):
        evidence["acceptance"] = args.acceptance_ref

    return evidence


def promote_release(args: argparse.Namespace) -> dict:
    config = load_json(args.config)
    policy = load_json(args.policy)
    train = docker_train.validate_train(args.train)
    release = validate_release(args.release)

    completion_path = args.state / "docker" / "completed" / f"{train}.json"
    if not completion_path.is_file():
        raise RuntimeError(f"Completed Docker train record not found: {completion_path}")
    completion = load_json(completion_path)
    if completion.get("version") != train:
        raise RuntimeError(f"Completion manifest version {completion.get('version')!r} != {train!r}")
    by_image = {entry["image"]: entry for entry in completion.get("images") or []}
    all_core = docker_train.core_images(config)
    missing_core = [img for img in all_core if img not in by_image]
    if missing_core:
        raise RuntimeError(f"Train completion {train} is missing core image(s): {', '.join(missing_core)}")

    source_commits: dict[str, str] = {}
    source_manifest_path = args.state / "trains" / f"{train}.json"
    if source_manifest_path.is_file():
        source_commits = dict(load_json(source_manifest_path).get("repositories") or {})

    compose_commit = getattr(args, "compose_commit", None) or source_commits.get("cedar-docker-deploy", "")
    if compose_commit and not SHA_RE.fullmatch(compose_commit):
        raise ValueError(f"compose commit must be a 40-hex SHA, got {compose_commit!r}")
    routing_ref = getattr(args, "routing_ref", None) or f"release/{release}"

    dest_prefix = (getattr(args, "dest_prefix", None) or policy["registries"]["releasePrefix"]).rstrip("/")
    dest_internal_prefix = (
        getattr(args, "dest_internal_prefix", None) or policy["registries"]["releaseInternalPrefix"]
    ).rstrip("/")
    source_prefix_override = getattr(args, "source_prefix", None)
    source_internal_override = getattr(args, "source_internal_prefix", None)

    selected = list(runtime_images(config))
    internal_set = set(internal_base_images(config))
    if getattr(args, "include_internal_bases", False):
        selected = internal_base_images(config) + selected

    client = OciRegistryClient()
    dry_run = bool(getattr(args, "dry_run", False))
    copy_cosign = bool(getattr(args, "copy_cosign", True))
    workers = getattr(args, "workers", 4)

    def copy_one(image: str) -> dict:
        record = by_image[image]
        digest = record["digest"]
        if not DIGEST_RE.fullmatch(digest):
            raise RuntimeError(f"Invalid digest in train completion for {image}: {digest!r}")
        if image in internal_set:
            src_repo = (
                f"{source_internal_override.rstrip('/')}/{image}"
                if source_internal_override
                else record["reference"].rsplit(":", 1)[0]
            )
            dst_repo = f"{dest_internal_prefix}/{image}"
        else:
            src_repo = (
                f"{source_prefix_override.rstrip('/')}/{image}"
                if source_prefix_override
                else record["reference"].rsplit(":", 1)[0]
            )
            dst_repo = f"{dest_prefix}/{image}"

        src_pinned = f"{src_repo}@{digest}"
        dst_tagged = f"{dst_repo}:{release}"
        dst_pinned = f"{dst_repo}@{digest}"

        cosign_artifacts: list[str] = []
        if not dry_run:
            result = client.copy_image(
                src_pinned,
                dst_tagged,
                expected_digest=digest,
                copy_cosign_artifacts=copy_cosign,
            )
            cosign_artifacts = result["cosignArtifacts"]

        entry = {
            "image": image,
            "visibility": "internal" if image in internal_set else "runtime",
            "sourceReference": record["reference"],
            "sourcePinnedReference": src_pinned,
            "reference": dst_tagged,
            "pinnedReference": dst_pinned,
            "digest": digest,
            "platform": record.get("platform", "linux/amd64"),
            "sourceRevision": record.get("sourceRevision"),
            "cosignArtifacts": cosign_artifacts,
        }
        if record.get("platforms"):
            entry["platforms"] = list(record["platforms"])
        if record.get("manifests"):
            entry["manifests"] = dict(record["manifests"])
        return entry

    with ThreadPoolExecutor(max_workers=workers) as pool:
        promoted_images = list(pool.map(copy_one, selected))

    manifest = {
        "schemaVersion": 1,
        "release": release,
        "train": train,
        "promotedAt": utc_now(),
        "sourceManifestSha256": completion["sourceManifestSha256"],
        "npmPlanSha256": completion.get("npmPlanSha256"),
        "frontendManifestSha256": completion.get("frontendManifestSha256"),
        "backendManifestSha256": completion.get("backendManifestSha256"),
        "sourceCommits": source_commits,
        "composeConfig": {
            "commit": compose_commit,
            "routingRef": routing_ref,
        },
        "evidence": _collect_evidence(args.state, train, args),
        "sourcePrefix": (source_prefix_override or policy["registries"]["sourceDevPrefix"]).rstrip("/"),
        "destPrefix": dest_prefix,
        "images": promoted_images,
    }
    validate_release_manifest(manifest, config)

    if not dry_run:
        verify_manifest_digests(manifest, client, workers=workers)
        out_path = release_manifest_path(args.state, release)
        if out_path.exists():
            existing = load_json(out_path)
            existing_digests = {i["image"]: i["digest"] for i in existing.get("images", [])}
            new_digests = {i["image"]: i["digest"] for i in promoted_images}
            if existing.get("train") != train or existing_digests != new_digests:
                raise RuntimeError(
                    f"Release {release} is already recorded with different train/digests; "
                    "releases are immutable"
                )
        atomic_write_json(out_path, manifest)

    if getattr(args, "output", None):
        atomic_write_json(args.output, manifest)

    print(
        f"{'[DRY-RUN] ' if dry_run else ''}Promoted release {release} from train {train} "
        f"({len(promoted_images)} digest-verified images -> {dest_prefix})."
    )
    return manifest


def _prior_stage_for(environment: str, stages: list[str]) -> str | None:
    idx = stages.index(environment)
    return stages[idx - 1] if idx > 0 else None


def _env_has_verified_release(env_dir: Path, environment: str, release: str) -> bool:
    active_path = env_dir / environment / "active-release.json"
    if active_path.is_file() and load_json(active_path).get("release") == release:
        return True
    for entry in read_history(env_dir / environment / "history.jsonl"):
        if entry.get("release") == release and entry.get("status") == "applied":
            return True
    return False


def deploy_env(args: argparse.Namespace) -> dict:
    config = load_json(args.config)
    policy = load_json(args.policy)
    stages = list(policy.get("environments") or ENVIRONMENTS)
    environment = args.env
    if environment not in stages:
        raise ValueError(f"Unknown environment {environment!r}; expected one of {', '.join(stages)}")
    release = validate_release(args.release)

    manifest_path = release_manifest_path(args.state, release)
    if not manifest_path.is_file():
        raise RuntimeError(f"Release manifest not found for {release}: {manifest_path}")
    manifest = load_json(manifest_path)
    validate_release_manifest(manifest, config)

    prior_stage = _prior_stage_for(environment, stages)
    if prior_stage and not getattr(args, "allow_skip_stage", False):
        if not _env_has_verified_release(args.env_dir, prior_stage, release):
            raise RuntimeError(
                f"Cannot promote {release} to {environment}: release has not been promoted "
                f"to {prior_stage} yet (pass --allow-skip-stage only for an authorized hotfix)"
            )

    if not getattr(args, "skip_registry_verify", False):
        verify_manifest_digests(manifest, OciRegistryClient(), workers=getattr(args, "workers", 4))

    target_dir = args.env_dir / environment
    active_path = target_dir / "active-release.json"
    previous = load_json(active_path) if active_path.is_file() else None
    previous_release = previous.get("release") if previous else None

    deployment = {
        "schemaVersion": 1,
        "environment": environment,
        "action": "promote",
        "updatedAt": utc_now(),
        "release": release,
        "previousRelease": previous_release,
        "train": manifest["train"],
        "sourceManifestSha256": manifest["sourceManifestSha256"],
        "composeConfig": manifest["composeConfig"],
        "evidence": manifest["evidence"],
        "destPrefix": manifest["destPrefix"],
        "images": manifest["images"],
    }

    # Write env file and active manifest atomically in the target directory.
    atomic_write_text(target_dir / "cedar-release.env", render_release_env(manifest, environment))
    atomic_write_json(active_path, deployment)
    append_history(
        target_dir / "history.jsonl",
        {
            "timestamp": deployment["updatedAt"],
            "environment": environment,
            "action": "promote",
            "status": "applied",
            "release": release,
            "previousRelease": previous_release,
            "train": manifest["train"],
            "composeCommit": (manifest.get("composeConfig") or {}).get("commit", ""),
            "routingRef": (manifest.get("composeConfig") or {}).get("routingRef", ""),
        },
    )

    print(
        f"Atomically promoted {environment} -> release {release} "
        f"(previous: {previous_release or 'none'}, {len(manifest['images'])} pinned digests)."
    )
    return deployment


def rollback_env(args: argparse.Namespace) -> dict:
    config = load_json(args.config)
    policy = load_json(args.policy)
    stages = list(policy.get("environments") or ENVIRONMENTS)
    environment = args.env
    if environment not in stages:
        raise ValueError(f"Unknown environment {environment!r}; expected one of {', '.join(stages)}")

    target_dir = args.env_dir / environment
    active_path = target_dir / "active-release.json"
    if not active_path.is_file():
        raise RuntimeError(f"Environment {environment} has no active deployment to roll back")
    current = load_json(active_path)
    current_release = current["release"]

    to_release = getattr(args, "to_release", None)
    if to_release:
        to_release = validate_release(to_release)
    else:
        history = read_history(target_dir / "history.jsonl")
        prior_releases = [
            entry["release"]
            for entry in reversed(history)
            if entry.get("status") == "applied" and entry.get("release") != current_release
        ]
        if not prior_releases:
            raise RuntimeError(
                f"No previous verified release found in {environment} history to roll back to"
            )
        to_release = prior_releases[0]

    if to_release == current_release:
        raise RuntimeError(f"Environment {environment} is already running release {current_release}")

    manifest_path = release_manifest_path(args.state, to_release)
    if not manifest_path.is_file():
        raise RuntimeError(f"Rollback target release manifest not found: {manifest_path}")
    manifest = load_json(manifest_path)
    validate_release_manifest(manifest, config)

    if not getattr(args, "skip_registry_verify", False):
        verify_manifest_digests(manifest, OciRegistryClient(), workers=getattr(args, "workers", 4))

    reason = getattr(args, "reason", None) or "operator-initiated rollback"
    deployment = {
        "schemaVersion": 1,
        "environment": environment,
        "action": "rollback",
        "updatedAt": utc_now(),
        "release": to_release,
        "previousRelease": current_release,
        "rollbackReason": reason,
        "train": manifest["train"],
        "sourceManifestSha256": manifest["sourceManifestSha256"],
        "composeConfig": manifest["composeConfig"],
        "evidence": manifest["evidence"],
        "destPrefix": manifest["destPrefix"],
        "images": manifest["images"],
    }

    atomic_write_text(target_dir / "cedar-release.env", render_release_env(manifest, environment))
    atomic_write_json(active_path, deployment)
    append_history(
        target_dir / "history.jsonl",
        {
            "timestamp": deployment["updatedAt"],
            "environment": environment,
            "action": "rollback",
            "status": "applied",
            "release": to_release,
            "previousRelease": current_release,
            "reason": reason,
            "train": manifest["train"],
            "composeCommit": (manifest.get("composeConfig") or {}).get("commit", ""),
            "routingRef": (manifest.get("composeConfig") or {}).get("routingRef", ""),
        },
    )

    print(
        f"Atomically rolled back {environment}: {current_release} -> {to_release} "
        f"(compose={manifest['composeConfig'].get('commit') or 'n/a'}, "
        f"routing={manifest['composeConfig'].get('routingRef')})."
    )
    return deployment


def evaluate_retention(
    state: Path,
    env_dir: Path,
    *,
    keep_newest: int,
    environments: tuple[str, ...] = ENVIRONMENTS,
) -> dict:
    """Compute bounded release retention while unconditionally protecting active environments."""
    if keep_newest < 1:
        raise ValueError("keep_newest must be at least 1")
    releases_dir = state / "docker" / "releases"
    manifests: dict[str, dict] = {}
    if releases_dir.is_dir():
        for path in sorted(releases_dir.glob("*.json")):
            data = load_json(path)
            rel = data.get("release") or path.stem
            manifests[rel] = data

    ordered_newest_first = sorted(
        manifests.keys(),
        key=lambda rel: (release_sort_key(rel), manifests[rel].get("promotedAt", "")),
        reverse=True,
    )

    protected_by_env: dict[str, list[str]] = {}
    for env_name in environments:
        active_path = env_dir / env_name / "active-release.json"
        if active_path.is_file():
            active_rel = load_json(active_path).get("release")
            if active_rel:
                protected_by_env.setdefault(active_rel, []).append(env_name)

    keep_by_recency = ordered_newest_first[:keep_newest]
    keep_set = set(keep_by_recency) | set(protected_by_env.keys())
    kept = [rel for rel in ordered_newest_first if rel in keep_set]
    pruned = [rel for rel in ordered_newest_first if rel not in keep_set]

    # Never delete a (repository, digest) pair still referenced by any kept or protected release.
    retained_digests: set[tuple[str, str]] = set()
    for rel in kept:
        if rel not in manifests:
            continue
        for entry in manifests[rel].get("images") or []:
            repo = entry["pinnedReference"].split("@", 1)[0]
            retained_digests.add((repo, entry["digest"]))

    delete_candidates: list[dict] = []
    skipped_shared: list[dict] = []
    seen_deletes: set[tuple[str, str]] = set()
    for rel in pruned:
        for entry in manifests[rel].get("images") or []:
            repo = entry["pinnedReference"].split("@", 1)[0]
            key = (repo, entry["digest"])
            if key in retained_digests:
                skipped_shared.append({
                    "release": rel,
                    "image": entry["image"],
                    "pinnedReference": entry["pinnedReference"],
                    "reason": "digest still referenced by a retained or active-environment release",
                })
                continue
            if key in seen_deletes:
                continue
            seen_deletes.add(key)
            delete_candidates.append({
                "release": rel,
                "image": entry["image"],
                "reference": entry["reference"],
                "pinnedReference": entry["pinnedReference"],
                "digest": entry["digest"],
            })

    return {
        "schemaVersion": 1,
        "evaluatedAt": utc_now(),
        "keepNewest": keep_newest,
        "totalReleases": len(ordered_newest_first),
        "protectedByEnvironment": protected_by_env,
        "keepByRecency": keep_by_recency,
        "keptReleases": kept,
        "prunedReleases": pruned,
        "deleteManifests": delete_candidates,
        "skippedSharedDigests": skipped_shared,
    }


def prune_retention(args: argparse.Namespace) -> dict:
    policy = load_json(args.policy)
    keep = args.keep if args.keep is not None else int(policy["retention"]["nexusReleaseKeepNewest"])
    envs = tuple(policy.get("environments") or ENVIRONMENTS)
    plan = evaluate_retention(args.state, args.env_dir, keep_newest=keep, environments=envs)
    plan["executed"] = bool(args.execute)

    deleted: list[dict] = []
    if args.execute:
        client = OciRegistryClient()
        for item in plan["deleteManifests"]:
            ref = parse_reference(item["pinnedReference"])
            was_deleted = client.delete_manifest(ref)
            deleted.append({**item, "deleted": was_deleted})
        archive_dir = args.state / "docker" / "releases" / "pruned"
        archive_dir.mkdir(parents=True, exist_ok=True)
        for rel in plan["prunedReleases"]:
            src = release_manifest_path(args.state, rel)
            if src.is_file():
                os.replace(src, archive_dir / src.name)
        plan["deletedManifests"] = deleted

    if getattr(args, "output", None):
        atomic_write_json(args.output, plan)

    print(
        f"Retention evaluation (keep={keep}, execute={args.execute}): "
        f"kept={plan['keptReleases']}, protected={plan['protectedByEnvironment']}, "
        f"pruned={plan['prunedReleases']}, manifestsToDelete={len(plan['deleteManifests'])}."
    )
    return plan


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    sub = parser.add_subparsers(dest="command", required=True)

    p_rel = sub.add_parser("promote-release", help="Copy a completed train to an immutable release tag")
    p_rel.add_argument("--train", required=True)
    p_rel.add_argument("--release", required=True)
    p_rel.add_argument("--state", type=Path, required=True)
    p_rel.add_argument("--source-prefix")
    p_rel.add_argument("--source-internal-prefix")
    p_rel.add_argument("--dest-prefix")
    p_rel.add_argument("--dest-internal-prefix")
    p_rel.add_argument("--compose-commit")
    p_rel.add_argument("--routing-ref")
    p_rel.add_argument("--acceptance-ref")
    p_rel.add_argument("--supply-chain-ref")
    p_rel.add_argument("--include-internal-bases", action="store_true")
    p_rel.add_argument("--no-copy-cosign", dest="copy_cosign", action="store_false", default=True)
    p_rel.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    p_rel.add_argument("--output", type=Path)
    p_rel.add_argument("--dry-run", action="store_true")
    p_rel.set_defaults(handler=promote_release)

    p_env = sub.add_parser("deploy-env", help="Atomically promote a verified release to an environment")
    p_env.add_argument("--env", required=True, choices=ENVIRONMENTS)
    p_env.add_argument("--release", required=True)
    p_env.add_argument("--state", type=Path, required=True)
    p_env.add_argument("--env-dir", type=Path, required=True)
    p_env.add_argument("--allow-skip-stage", action="store_true")
    p_env.add_argument("--skip-registry-verify", action="store_true")
    p_env.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    p_env.set_defaults(handler=deploy_env)

    p_rb = sub.add_parser("rollback-env", help="Atomically roll an environment back to a prior release")
    p_rb.add_argument("--env", required=True, choices=ENVIRONMENTS)
    p_rb.add_argument("--to-release")
    p_rb.add_argument("--state", type=Path, required=True)
    p_rb.add_argument("--env-dir", type=Path, required=True)
    p_rb.add_argument("--reason", default="operator-initiated rollback")
    p_rb.add_argument("--skip-registry-verify", action="store_true")
    p_rb.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    p_rb.set_defaults(handler=rollback_env)

    p_ret = sub.add_parser("prune-retention", help="Plan or execute bounded release retention")
    p_ret.add_argument("--state", type=Path, required=True)
    p_ret.add_argument("--env-dir", type=Path, required=True)
    p_ret.add_argument("--keep", type=int)
    p_ret.add_argument("--execute", action="store_true")
    p_ret.add_argument("--output", type=Path)
    p_ret.set_defaults(handler=prune_retention)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.handler(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
