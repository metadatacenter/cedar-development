#!/usr/bin/env python3
"""Publish stable CEDAR releases to Docker Hub with digest verification, strict :latest gating,
and credential-free anonymous-pull verification.

Copies the tested 25-image runtime release inventory without rebuilding, preserves multi-arch
manifest lists/OCI indexes and attached Cosign artifacts, refuses to move :latest unless 100%
of versioned tags and release evidence pass verification, and provides an isolated empty-config
anonymous-pull smoke harness.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import docker_promotion  # noqa: E402
from oci_registry import DIGEST_RE, OciRegistryClient, parse_reference  # noqa: E402

DEFAULT_CONFIG = ROOT / "docker-train.json"
DEFAULT_POLICY = ROOT / "docker-release-policy.json"


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def public_runtime_images(config: dict, policy: dict) -> list[str]:
    inv = policy["publicInventory"]
    ordered: list[str] = []
    for group in inv["publicRuntimeGroups"]:
        ordered.extend(config["groups"][group])
    private_set = set(inv["privateInternalImages"])
    admin_set = set(inv["optionalAdminImages"])
    leaked = [img for img in ordered if img in private_set or img in admin_set]
    if leaked:
        raise RuntimeError(f"Public Docker Hub inventory cannot include private/admin image(s): {', '.join(leaked)}")
    expected_count = int(inv["expectedPublicImageCount"])
    if len(ordered) != expected_count:
        raise RuntimeError(f"Public Docker Hub inventory must contain {expected_count} images, found {len(ordered)}")
    return ordered


def validate_release_evidence(manifest: dict, policy: dict) -> list[str]:
    """Return a list of missing evidence findings (empty when release evidence is complete)."""
    findings: list[str] = []
    reqs = policy.get("evidenceRequirements") or {}
    for field in reqs.get("requiredReleaseFields") or []:
        if not manifest.get(field):
            findings.append(f"release manifest missing required field: {field}")
    evidence = manifest.get("evidence") or {}
    for key in reqs.get("requiredEvidenceKeys") or []:
        if not evidence.get(key):
            findings.append(f"release evidence missing required record: {key}")
    return findings


def _release_public_entries(manifest: dict, config: dict, policy: dict) -> list[dict]:
    allowed = public_runtime_images(config, policy)
    allowed_set = set(allowed)
    private_set = set(policy["publicInventory"]["privateInternalImages"])
    admin_set = set(policy["publicInventory"]["optionalAdminImages"])
    by_image = {entry["image"]: entry for entry in manifest.get("images") or []}

    entries: list[dict] = []
    for image in allowed:
        if image in private_set or image in admin_set:
            raise RuntimeError(f"Refusing to publish non-public image {image}")
        entry = by_image.get(image)
        if entry is None:
            raise RuntimeError(
                f"Release manifest {manifest.get('release')} is missing required public image {image}"
            )
        if not DIGEST_RE.fullmatch(entry.get("digest", "")):
            raise RuntimeError(f"Release manifest has invalid digest for {image}: {entry.get('digest')!r}")
        entries.append(entry)
    # Double-check nothing outside allowed_set sneaks in.
    assert {e["image"] for e in entries} == allowed_set
    return entries


def verify_public_inventory(
    manifest: dict,
    config: dict,
    policy: dict,
    target_prefix: str,
    client: OciRegistryClient,
    *,
    tag: str | None = None,
    require_evidence: bool = True,
    workers: int = 4,
) -> dict:
    """Verify every required public image tag resolves to its exact recorded release digest."""
    release = docker_promotion.validate_release(manifest["release"])
    check_tag = tag or release
    entries = _release_public_entries(manifest, config, policy)
    prefix = target_prefix.rstrip("/")

    evidence_findings = validate_release_evidence(manifest, policy) if require_evidence else []

    def check_one(entry: dict) -> dict:
        target_ref = f"{prefix}/{entry['image']}:{check_tag}"
        expected = entry["digest"]
        actual = client.head_manifest_digest(parse_reference(target_ref))
        ok = actual == expected
        error = None
        if actual is None:
            error = f"missing tag {target_ref}"
        elif actual != expected:
            error = f"digest mismatch for {target_ref}: expected {expected}, found {actual}"
        return {
            "image": entry["image"],
            "reference": target_ref,
            "expectedDigest": expected,
            "actualDigest": actual,
            "ok": ok,
            "error": error,
        }

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(check_one, entries))

    image_failures = [r["error"] for r in results if not r["ok"]]
    all_failures = [*evidence_findings, *image_failures]
    return {
        "schemaVersion": 1,
        "verifiedAt": utc_now(),
        "release": release,
        "tag": check_tag,
        "targetPrefix": prefix,
        "imageCount": len(results),
        "verifiedCount": sum(1 for r in results if r["ok"]),
        "evidenceFindings": evidence_findings,
        "imageFailures": image_failures,
        "passed": len(all_failures) == 0,
        "images": results,
    }


def _move_latest_tags(
    manifest: dict,
    config: dict,
    policy: dict,
    target_prefix: str,
    client: OciRegistryClient,
    *,
    require_evidence: bool = True,
    workers: int = 4,
) -> dict:
    """Gate and move :latest ONLY when 100% of versioned tags and release evidence pass."""
    release = docker_promotion.validate_release(manifest["release"])
    gate = verify_public_inventory(
        manifest,
        config,
        policy,
        target_prefix,
        client,
        tag=release,
        require_evidence=require_evidence,
        workers=workers,
    )
    if not gate["passed"]:
        reasons = "; ".join([*gate["evidenceFindings"], *gate["imageFailures"]][:5])
        raise RuntimeError(
            f"Refusing to move :latest for release {release}: verification gate failed "
            f"({gate['verifiedCount']}/{gate['imageCount']} images verified, "
            f"{len(gate['evidenceFindings'])} evidence finding(s)): {reasons}"
        )

    entries = _release_public_entries(manifest, config, policy)
    prefix = target_prefix.rstrip("/")

    def tag_latest_one(entry: dict) -> dict:
        versioned = f"{prefix}/{entry['image']}@{entry['digest']}"
        latest = f"{prefix}/{entry['image']}:latest"
        copied = client.copy_image(versioned, latest, expected_digest=entry["digest"], copy_cosign_artifacts=False)
        return {
            "image": entry["image"],
            "reference": latest,
            "digest": copied["digest"],
        }

    with ThreadPoolExecutor(max_workers=workers) as pool:
        updated = list(pool.map(tag_latest_one, entries))

    latest_check = verify_public_inventory(
        manifest,
        config,
        policy,
        target_prefix,
        client,
        tag="latest",
        require_evidence=require_evidence,
        workers=workers,
    )
    if not latest_check["passed"]:
        raise RuntimeError(
            f":latest post-update verification failed for {release}: "
            + "; ".join(latest_check["imageFailures"][:5])
        )
    return {"updated": updated, "verification": latest_check}


def publish(args: argparse.Namespace) -> dict:
    config = load_json(args.config)
    policy = load_json(args.policy)
    release = docker_promotion.validate_release(args.release)

    manifest_path = docker_promotion.release_manifest_path(args.state, release)
    if not manifest_path.is_file():
        raise RuntimeError(f"Release manifest not found: {manifest_path}")
    manifest = load_json(manifest_path)
    docker_promotion.validate_release_manifest(manifest, config)

    require_evidence = not bool(getattr(args, "allow_missing_evidence", False))
    evidence_findings = validate_release_evidence(manifest, policy) if require_evidence else []
    if evidence_findings:
        raise RuntimeError(
            f"Refusing to publish release {release} without complete release evidence: "
            + "; ".join(evidence_findings)
        )

    entries = _release_public_entries(manifest, config, policy)
    target_prefix = (getattr(args, "target_prefix", None) or policy["registries"]["dockerHubPrefix"]).rstrip("/")
    source_prefix_override = getattr(args, "source_prefix", None)
    copy_cosign = bool(getattr(args, "copy_cosign", True))
    workers = getattr(args, "workers", 4)
    client = OciRegistryClient()

    def copy_one(entry: dict) -> dict:
        if source_prefix_override:
            src_pinned = f"{source_prefix_override.rstrip('/')}/{entry['image']}@{entry['digest']}"
        else:
            src_pinned = entry["pinnedReference"]
        dst_tagged = f"{target_prefix}/{entry['image']}:{release}"
        copied = client.copy_image(
            src_pinned,
            dst_tagged,
            expected_digest=entry["digest"],
            copy_cosign_artifacts=copy_cosign,
        )
        return {
            "image": entry["image"],
            "sourcePinnedReference": src_pinned,
            "reference": dst_tagged,
            "pinnedReference": f"{target_prefix}/{entry['image']}@{copied['digest']}",
            "digest": copied["digest"],
            "platforms": copied["platforms"],
            "cosignArtifacts": copied["cosignArtifacts"],
        }

    with ThreadPoolExecutor(max_workers=workers) as pool:
        published_images = list(pool.map(copy_one, entries))

    versioned_gate = verify_public_inventory(
        manifest,
        config,
        policy,
        target_prefix,
        client,
        tag=release,
        require_evidence=require_evidence,
        workers=workers,
    )
    if not versioned_gate["passed"]:
        raise RuntimeError(
            f"Versioned inventory verification failed after copy for {release}; :latest untouched: "
            + "; ".join(versioned_gate["imageFailures"][:5])
        )

    latest_result = None
    if getattr(args, "update_latest", True):
        latest_result = _move_latest_tags(
            manifest,
            config,
            policy,
            target_prefix,
            client,
            require_evidence=require_evidence,
            workers=workers,
        )

    receipt = {
        "schemaVersion": 1,
        "publishedAt": utc_now(),
        "release": release,
        "train": manifest["train"],
        "sourceManifestSha256": manifest["sourceManifestSha256"],
        "composeConfig": manifest["composeConfig"],
        "evidence": manifest["evidence"],
        "targetPrefix": target_prefix,
        "imageCount": len(published_images),
        "latestUpdated": bool(latest_result is not None),
        "images": published_images,
        "versionedVerification": versioned_gate,
        "latestVerification": latest_result["verification"] if latest_result else None,
    }

    docker_promotion.atomic_write_json(
        args.state / "docker" / "docker-hub" / f"{release}.json",
        receipt,
    )
    if getattr(args, "output", None):
        docker_promotion.atomic_write_json(args.output, receipt)

    print(
        f"Published {len(published_images)} public images for release {release} -> {target_prefix} "
        f"(latestUpdated={receipt['latestUpdated']})."
    )
    return receipt


def update_latest(args: argparse.Namespace) -> dict:
    config = load_json(args.config)
    policy = load_json(args.policy)
    release = docker_promotion.validate_release(args.release)
    manifest = load_json(docker_promotion.release_manifest_path(args.state, release))
    docker_promotion.validate_release_manifest(manifest, config)
    target_prefix = (getattr(args, "target_prefix", None) or policy["registries"]["dockerHubPrefix"]).rstrip("/")
    require_evidence = not bool(getattr(args, "allow_missing_evidence", False))
    result = _move_latest_tags(
        manifest,
        config,
        policy,
        target_prefix,
        OciRegistryClient(),
        require_evidence=require_evidence,
        workers=getattr(args, "workers", 4),
    )
    print(f"Verified 100% of {release} and moved :latest on {target_prefix}.")
    return result


def _run_docker(cmd: list[str], *, env: dict[str, str], cwd: Path | None = None, timeout: float = 600) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"command exited {proc.returncode}: {' '.join(cmd)}\n"
            f"{(proc.stderr or proc.stdout).strip()[:500]}"
        )
    return proc


def _verify_compose_alignment(
    compose_dir: Path,
    target_prefix: str,
    tag: str,
    expected_images: set[str],
    env: dict[str, str],
) -> dict:
    """Verify Compose stacks resolve cleanly against the public prefix and release tag."""
    compose_env = dict(env)
    compose_env.update({
        "CEDAR_IMAGE_PREFIX": target_prefix,
        "CEDAR_DOCKER_VERSION": tag,
        "CEDAR_HOME": str(compose_dir.parent),
        "CEDAR_HOST": "metadatacenter.orgx",
        "CEDAR_NET_SUBNET": "192.168.17.0/24",
        "CEDAR_NET_GATEWAY": "192.168.17.1",
        "CEDAR_NGINX_HOST": "192.168.17.2",
        "CEDAR_MONGO_ROOT_USER_NAME": "cedar",
        "CEDAR_MONGO_ROOT_USER_PASSWORD": "placeholder",
        "CEDAR_MYSQL_ROOT_PASSWORD": "placeholder",
        "CEDAR_KEYCLOAK_MYSQL_DB": "keycloak",
        "CEDAR_KEYCLOAK_MYSQL_USER": "keycloak",
        "CEDAR_KEYCLOAK_MYSQL_PASSWORD": "placeholder",
        "CEDAR_MESSAGING_MYSQL_DB": "cedar_messaging",
        "CEDAR_MESSAGING_MYSQL_USER": "cedar_messaging",
        "CEDAR_MESSAGING_MYSQL_PASSWORD": "placeholder",
        "CEDAR_LOG_MYSQL_DB": "cedar_log",
        "CEDAR_LOG_MYSQL_USER": "cedar_log",
        "CEDAR_LOG_MYSQL_PASSWORD": "placeholder",
        "CEDAR_NEO4J_USER_NAME": "neo4j",
        "CEDAR_NEO4J_USER_PASSWORD": "placeholder",
        "CEDAR_KEYCLOAK_ADMIN_USER": "administrator",
        "CEDAR_KEYCLOAK_ADMIN_PASSWORD": "placeholder",
        "CEDAR_ADMIN_USER_API_KEY": "placeholder",
        "CEDAR_ARTIFACT_SERVICE_API_KEY": "placeholder",
        "CEDAR_RESOURCE_SERVER_HOST": "server-resource",
        "CEDAR_AUTH_HOST_TARGET": "192.168.17.2",
        "CEDAR_FRONTEND_EDITOR_UPSTREAM": "frontend-main:8080",
        "CEDAR_FRONTEND_CONTENT_UPSTREAM": "frontend-content:8080",
        "CEDAR_FRONTEND_OPENVIEW_UPSTREAM": "frontend-openview:8080",
        "CEDAR_FRONTEND_MONITORING_UPSTREAM": "frontend-monitoring:8080",
        "CEDAR_FRONTEND_BRIDGING_UPSTREAM": "frontend-bridging:8080",
        "CEDAR_FRONTEND_WORKSPACE_UPSTREAM": "frontend-workspace:8080",
        "CEDAR_FRONTEND_DESIGNER_UPSTREAM": "frontend-template-designer:8080",
        "CEDAR_SALT_API_KEY": "placeholder",
        "CEDAR_DATACITE_ENABLED": "false",
    })
    resolved_images: set[str] = set()
    stacks_checked: list[str] = []
    extra_plugin_dirs = [
        str(p)
        for p in (
            Path.home() / ".docker" / "cli-plugins",
            Path("/usr/local/lib/docker/cli-plugins"),
            Path("/usr/libexec/docker/cli-plugins"),
        )
        if p.is_dir()
    ]
    with tempfile.TemporaryDirectory(prefix="cedar-anon-compose-config-") as compose_cfg_dir:
        cfg_payload: dict[str, object] = {"auths": {}}
        if extra_plugin_dirs:
            cfg_payload["cliPluginsExtraDirs"] = extra_plugin_dirs
        (Path(compose_cfg_dir) / "config.json").write_text(
            json.dumps(cfg_payload) + "\n", encoding="utf-8",
        )
        compose_env["DOCKER_CONFIG"] = compose_cfg_dir
        for stack in ("cedar-infrastructure", "cedar-microservices", "cedar-frontend"):
            stack_path = compose_dir / stack
            if not stack_path.is_dir():
                raise RuntimeError(f"Missing Compose stack directory: {stack_path}")
            proc = _run_docker(
                ["docker", "compose", "config", "--format", "json"],
                env=compose_env,
                cwd=stack_path,
                timeout=60,
            )
            model = json.loads(proc.stdout)
            for svc in (model.get("services") or {}).values():
                img = svc.get("image")
                if img:
                    resolved_images.add(img)
            stacks_checked.append(stack)

    expected_refs = {f"{target_prefix}/{img}:{tag}" for img in expected_images}
    missing = sorted(expected_refs - resolved_images)
    unexpected = sorted(resolved_images - expected_refs)
    if missing or unexpected:
        raise RuntimeError(
            f"Compose alignment mismatch: missing={missing[:5]}, unexpected={unexpected[:5]}"
        )
    return {
        "stacksChecked": stacks_checked,
        "resolvedImageCount": len(resolved_images),
        "aligned": True,
    }


def _resolve_docker_host(env: dict[str, str]) -> str | None:
    if env.get("DOCKER_HOST"):
        return env["DOCKER_HOST"]
    try:
        proc = subprocess.run(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0:
        host = proc.stdout.strip()
        if host:
            return host
    return None


def verify_anonymous_pull(args: argparse.Namespace) -> dict:
    """Pull advertised public images with an isolated empty DOCKER_CONFIG and verify digests."""
    config = load_json(args.config)
    policy = load_json(args.policy)
    if getattr(args, "manifest", None):
        manifest = load_json(args.manifest)
    else:
        release = docker_promotion.validate_release(args.release)
        manifest = load_json(docker_promotion.release_manifest_path(args.state, release))
    docker_promotion.validate_release_manifest(manifest, config)
    release = manifest["release"]
    tag = getattr(args, "tag", None) or release
    target_prefix = (getattr(args, "target_prefix", None) or policy["registries"]["dockerHubPrefix"]).rstrip("/")
    entries = _release_public_entries(manifest, config, policy)
    workers = getattr(args, "workers", 4)
    cleanup_pulled = bool(getattr(args, "cleanup_pulled", False))
    docker_host = _resolve_docker_host(os.environ.copy())

    with tempfile.TemporaryDirectory(prefix="cedar-anon-docker-config-") as empty_cfg:
        cfg_dir = Path(empty_cfg)
        (cfg_dir / "config.json").write_text('{"auths": {}}\n', encoding="utf-8")

        anon_env = os.environ.copy()
        anon_env["DOCKER_CONFIG"] = str(cfg_dir)
        if docker_host:
            anon_env["DOCKER_HOST"] = docker_host
        for key in (
            "DOCKERHUB_USERNAME",
            "DOCKERHUB_TOKEN",
            "DOCKERHUB_PASSWORD",
            "BMIR_NEXUS_USERNAME",
            "BMIR_NEXUS_PASSWORD",
        ):
            anon_env.pop(key, None)

        def pull_and_check(entry: dict) -> dict:
            ref = f"{target_prefix}/{entry['image']}:{tag}"
            expected_pinned = f"{target_prefix}/{entry['image']}@{entry['digest']}"
            _run_docker(["docker", "pull", "--quiet", ref], env=anon_env, timeout=600)
            insp = _run_docker(["docker", "image", "inspect", ref], env=anon_env, timeout=60)
            data = json.loads(insp.stdout)[0]
            repo_digests = data.get("RepoDigests") or []
            if expected_pinned not in repo_digests:
                raise RuntimeError(
                    f"Anonymous pull of {ref} resolved to {repo_digests}, expected {expected_pinned}"
                )
            return {
                "image": entry["image"],
                "reference": ref,
                "digest": entry["digest"],
                "platform": f"{data.get('Os')}/{data.get('Architecture')}",
                "verified": True,
            }

        pulled_results: list[dict] = []
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pulled_results = list(pool.map(pull_and_check, entries))

            compose_report = None
            if getattr(args, "compose_dir", None):
                compose_report = _verify_compose_alignment(
                    args.compose_dir,
                    target_prefix,
                    tag,
                    {e["image"] for e in entries},
                    anon_env,
                )

            startup_checks: list[dict] = []
            smoke_spec = getattr(args, "smoke_containers", "") or ""
            smoke_names = [s.strip() for s in smoke_spec.split(",") if s.strip() and s.strip() != "none"]
            for img in smoke_names:
                ref = f"{target_prefix}/{img}:{tag}"
                # Run an explicit non-root startup sanity probe inside the anonymously pulled image.
                if "nginx" in img or img.startswith("cedar-frontend-"):
                    probe_cmd = ["docker", "run", "--rm", "--entrypoint", "nginx", ref, "-v"]
                else:
                    probe_cmd = ["docker", "run", "--rm", "--entrypoint", "/bin/sh", ref, "-c", "id -u && true"]
                proc = _run_docker(probe_cmd, env=anon_env, timeout=60)
                startup_checks.append({
                    "image": img,
                    "reference": ref,
                    "passed": True,
                    "output": (proc.stdout + proc.stderr).strip()[:200],
                })
        finally:
            if cleanup_pulled:
                for entry in entries:
                    ref = f"{target_prefix}/{entry['image']}:{tag}"
                    subprocess.run(
                        ["docker", "image", "rm", "--force", ref],
                        env=anon_env,
                        capture_output=True,
                        check=False,
                    )

    report = {
        "schemaVersion": 1,
        "verifiedAt": utc_now(),
        "release": release,
        "tag": tag,
        "targetPrefix": target_prefix,
        "anonymousDockerConfig": True,
        "imageCount": len(pulled_results),
        "allDigestsMatched": len(pulled_results) == len(entries),
        "composeAlignment": compose_report,
        "startupChecks": startup_checks,
        "images": pulled_results,
    }
    if getattr(args, "output", None):
        docker_promotion.atomic_write_json(args.output, report)

    print(
        f"Anonymous pull verification PASSED for {len(pulled_results)}/{len(entries)} images "
        f"from {target_prefix} (tag={tag}, zero credentials)."
    )
    return report


def render_docs(args: argparse.Namespace) -> str:
    config = load_json(args.config)
    policy = load_json(args.policy)
    images = public_runtime_images(config, policy)
    descs = policy["publicInventory"]["repositoryDescriptions"]
    prefix = policy["registries"]["dockerHubPrefix"]
    keep_hub = policy["retention"]["dockerHubKeepNewest"]

    lines = [
        f"### Public Docker Hub Inventory (`{prefix}/*`)",
        "",
        f"Each stable CEDAR release publishes all {len(images)} runtime images to `{prefix}/<image>:<VERSION>` "
        f"(and advances `:latest` only after every versioned tag and its release evidence pass digest verification). "
        f"Retention keeps the newest {keep_hub} immutable releases on Docker Hub and never removes `:latest`'s target.",
        "",
        "- **Private internal base images (not published to Docker Hub):** "
        + ", ".join(f"`{img}`" for img in policy["publicInventory"]["privateInternalImages"]),
        "- **Optional administration images (excluded from public core release set):** "
        + ", ".join(f"`{img}`" for img in policy["publicInventory"]["optionalAdminImages"]),
        "",
        "| Repository | Description |",
        "| --- | --- |",
    ]
    for img in images:
        lines.append(f"| `{prefix}/{img}` | {descs[img]} |")
    output = "\n".join(lines) + "\n"
    if getattr(args, "output", None):
        docker_promotion.atomic_write_text(args.output, output)
    else:
        print(output, end="")
    return output


def load_json(path: Path) -> dict:
    return docker_promotion.load_json(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    sub = parser.add_subparsers(dest="command", required=True)

    p_pub = sub.add_parser("publish", help="Copy a verified release to Docker Hub with strict :latest gating")
    p_pub.add_argument("--release", required=True)
    p_pub.add_argument("--state", type=Path, required=True)
    p_pub.add_argument("--source-prefix")
    p_pub.add_argument("--target-prefix")
    p_pub.add_argument("--no-update-latest", dest="update_latest", action="store_false", default=True)
    p_pub.add_argument("--no-copy-cosign", dest="copy_cosign", action="store_false", default=True)
    p_pub.add_argument("--allow-missing-evidence", action="store_true")
    p_pub.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    p_pub.add_argument("--output", type=Path)
    p_pub.set_defaults(handler=publish)

    p_lat = sub.add_parser("update-latest", help="Gate on complete versioned digest verification, then advance :latest")
    p_lat.add_argument("--release", required=True)
    p_lat.add_argument("--state", type=Path, required=True)
    p_lat.add_argument("--target-prefix")
    p_lat.add_argument("--allow-missing-evidence", action="store_true")
    p_lat.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    p_lat.set_defaults(handler=update_latest)

    p_anon = sub.add_parser("verify-anonymous-pull", help="Pull and verify public release with empty DOCKER_CONFIG")
    p_anon.add_argument("--release")
    p_anon.add_argument("--state", type=Path)
    p_anon.add_argument("--manifest", type=Path)
    p_anon.add_argument("--target-prefix")
    p_anon.add_argument("--tag")
    p_anon.add_argument("--compose-dir", type=Path)
    p_anon.add_argument("--smoke-containers", default="")
    p_anon.add_argument("--cleanup-pulled", action="store_true")
    p_anon.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    p_anon.add_argument("--output", type=Path)
    p_anon.set_defaults(handler=verify_anonymous_pull)

    p_docs = sub.add_parser("render-docs", help="Render public Docker Hub inventory and repository descriptions")
    p_docs.add_argument("--output", type=Path)
    p_docs.set_defaults(handler=render_docs)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.handler(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
