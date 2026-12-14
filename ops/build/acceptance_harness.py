#!/usr/bin/env python3
"""Manage and invoke the pre-baked Docker acceptance harness image.

Computes a deterministic content tag from the Dockerfile, cedar-cli requirements, the ops/e2e
lockfile and the Schemathesis lock beside the Dockerfile. Pulls from Nexus (docker-cedar-internal) when present, or self-bootstraps by building
from the pinned Playwright base image (optionally pushing back to Nexus on miss).
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
DEFAULT_DOCKERFILE = ROOT / "acceptance-harness.Dockerfile"
# Schemathesis and its dependencies, pinned with hashes. It sits beside the Dockerfile.
SCHEMATHESIS_LOCK = "schemathesis-requirements.txt"
DEFAULT_PREFIX = "ghcr.io/metadatacenter"
DEFAULT_NEXUS_PREFIX = "nexus.bmir.stanford.edu/docker-cedar-internal"
IMAGE_NAME = "cedar-acceptance-harness"

PASSTHROUGH_ENV = (
    "CEDAR_HOME",
    "CEDAR_TRAIN_VERSION",
    "TRAIN_VERSION",
    "CEDAR_IMAGE_PREFIX",
    "CEDAR_BASE_IMAGE_PREFIX",
    "CEDAR_KEYCLOAK_BASE",
    "CEDAR_DOCKER_REGISTRY_HOST",
    "CEDAR_PERF_MONITOR_LOGIN",
    "CEDAR_PERF_MONITOR_PASSWORD",
    "NPM_CONFIG_STRICT_ALLOW_SCRIPTS",
    "GITHUB_ACTIONS",
    "GITHUB_WORKSPACE",
    "GITHUB_REPOSITORY",
    "GITHUB_SHA",
    "GITHUB_RUN_ID",
    "GITHUB_RUN_ATTEMPT",
    "GITHUB_ENV",
    "GITHUB_OUTPUT",
    "GITHUB_STEP_SUMMARY",
    "GITHUB_REF",
    "GITHUB_REF_NAME",
    "GITHUB_EVENT_NAME",
    "GITHUB_SERVER_URL",
    "RUNNER_ENVIRONMENT",
    "RUNNER_OS",
    "RUNNER_ARCH",
    "RUNNER_TEMP",
    "CI",
    "NODE_TLS_REJECT_UNAUTHORIZED",
    "BMIR_NEXUS_USERNAME",
    "BMIR_NEXUS_PASSWORD",
)
HARNESS_CONTAINER_LABEL = "cedar.acceptance.harness=1"


def base_playwright_version(dockerfile: Path) -> str:
    text = dockerfile.read_text(encoding="utf-8")
    match = re.search(r"mcr\.microsoft\.com/playwright:(v[0-9]+\.[0-9]+\.[0-9]+)-", text)
    if not match:
        raise ValueError(f"cannot determine Playwright base tag from {dockerfile}")
    return match.group(1)


def compute_tag(
    dockerfile: Path,
    requirements: Path,
    e2e_package: Path,
    e2e_lock: Path,
    schemathesis_lock: Path,
) -> str:
    digest = hashlib.sha256()
    for label, path in (
        ("dockerfile", dockerfile),
        ("requirements.txt", requirements),
        ("package.json", e2e_package),
        ("package-lock.json", e2e_lock),
        (SCHEMATHESIS_LOCK, schemathesis_lock),
    ):
        digest.update(label.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return f"{base_playwright_version(dockerfile)}-{digest.hexdigest()[:12]}"


def input_paths(cedar_home: Path, dockerfile: Path) -> tuple[Path, Path, Path, Path, Path]:
    requirements = cedar_home / "cedar-cli" / "requirements.txt"
    e2e_root = cedar_home / "cedar-development" / "ops" / "e2e"
    return (
        dockerfile,
        requirements,
        e2e_root / "package.json",
        e2e_root / "package-lock.json",
        dockerfile.parent / SCHEMATHESIS_LOCK,
    )


def image_reference(prefix: str, tag: str) -> str:
    return f"{prefix.rstrip('/')}/{IMAGE_NAME}:{tag}"


def docker_exists(reference: str) -> bool:
    result = subprocess.run(
        ["docker", "image", "inspect", reference],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def remote_manifest_exists(reference: str, *, timeout: float = 30) -> bool:
    """Fast remote manifest probe (~1-2s) avoiding multi-GB pulls just to check existence."""
    try:
        result = subprocess.run(
            ["docker", "manifest", "inspect", reference],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=timeout,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _docker_transfer(action: str, reference: str, *, attempts: int = 3, timeout: float = 600) -> bool:
    import time
    for attempt in range(1, attempts + 1):
        try:
            result = subprocess.run(["docker", action, reference], check=False, timeout=timeout)
            if result.returncode == 0:
                return True
        except subprocess.TimeoutExpired:
            pass
        if action == "pull":
            subprocess.run(["docker", "image", "rm", "--force", reference], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if attempt < attempts:
            time.sleep(5 * (2 ** (attempt - 1)))
    return False


def build_image(
    reference: str,
    dockerfile: Path,
    requirements: Path,
    e2e_package: Path,
    e2e_lock: Path,
    schemathesis_lock: Path,
) -> None:
    with tempfile.TemporaryDirectory(prefix="cedar-harness-ctx-") as tmp:
        ctx = Path(tmp)
        shutil.copy2(dockerfile, ctx / "Dockerfile")
        shutil.copy2(requirements, ctx / "requirements.txt")
        shutil.copy2(e2e_package, ctx / "package.json")
        shutil.copy2(e2e_lock, ctx / "package-lock.json")
        shutil.copy2(schemathesis_lock, ctx / SCHEMATHESIS_LOCK)
        subprocess.run(["docker", "build", "-t", reference, str(ctx)], check=True)


def link_harness_envs(cedar_home: Path) -> None:
    """Point cedar-cli/.venv and ops/e2e/node_modules at the pre-baked container paths."""
    pairs = (
        (cedar_home / "cedar-cli" / ".venv", Path("/opt/cedar-harness/cli-venv")),
        (
            cedar_home / "cedar-development" / "ops" / "e2e" / "node_modules",
            Path("/opt/cedar-harness/e2e/node_modules"),
        ),
    )
    for link_path, target in pairs:
        if not link_path.parent.is_dir():
            continue
        if link_path.is_symlink() and os.readlink(link_path) == str(target):
            continue
        if link_path.is_symlink() or link_path.is_file():
            link_path.unlink()
        elif link_path.is_dir():
            shutil.rmtree(link_path)
        link_path.symlink_to(target)
    # The pre-baked harness image tag hashes ops/e2e/package-lock.json, so the baked
    # node_modules/.package-lock.json matches it exactly. Reset the freshly checked-out lockfile
    # mtime so cedarcli test e2e does not try to rewrite the read-only symlinked node_modules.
    e2e_lock = cedar_home / "cedar-development" / "ops" / "e2e" / "package-lock.json"
    if e2e_lock.is_file():
        os.utime(e2e_lock, (1, 1))


def cmd_tag(args: argparse.Namespace) -> int:
    files = input_paths(args.cedar_home, args.dockerfile)
    tag = compute_tag(*files)
    print(image_reference(args.prefix, tag) if args.full else tag)
    return 0


def cmd_ensure(args: argparse.Namespace) -> int:
    files = input_paths(args.cedar_home, args.dockerfile)
    tag = compute_tag(*files)
    ref = image_reference(args.prefix, tag)
    fallback_prefix = getattr(args, "fallback_prefix", "") or ""
    mirror_prefix = getattr(args, "mirror_prefix", "") or ""
    publish_only = bool(getattr(args, "publish_only", False)) or (
        bool(args.push) and not bool(args.link) and not args.output_env
    )
    if publish_only:
        if remote_manifest_exists(ref):
            print(f"Acceptance harness already published: {ref}", flush=True)
        else:
            print(f"Acceptance harness {ref} absent from registry; building.", flush=True)
            build_image(ref, *files)
            if _docker_transfer("push", ref):
                print(f"Pushed acceptance harness: {ref}", flush=True)
            else:
                print(
                    f"WARNING: could not push {ref}; continuing with local image.",
                    file=sys.stderr,
                    flush=True,
                )
        if mirror_prefix and mirror_prefix != args.prefix:
            mirror_ref = image_reference(mirror_prefix, tag)
            if not remote_manifest_exists(mirror_ref):
                if not docker_exists(ref):
                    if not (remote_manifest_exists(ref) and _docker_transfer("pull", ref)):
                        build_image(ref, *files)
                subprocess.run(["docker", "tag", ref, mirror_ref], check=True)
                _docker_transfer("push", mirror_ref)
    elif docker_exists(ref):
        print(f"Acceptance harness already present: {ref}", flush=True)
    else:
        pulled = remote_manifest_exists(ref) and _docker_transfer("pull", ref)
        if not pulled and fallback_prefix and fallback_prefix != args.prefix:
            fallback_ref = image_reference(fallback_prefix, tag)
            if remote_manifest_exists(fallback_ref) and _docker_transfer("pull", fallback_ref):
                subprocess.run(["docker", "tag", fallback_ref, ref], check=True)
                pulled = True
                print(f"Pulled pre-baked acceptance harness from fallback: {fallback_ref}", flush=True)
        elif pulled:
            print(f"Pulled pre-baked acceptance harness: {ref}", flush=True)
        if not pulled:
            print(f"Pre-baked acceptance harness {ref} unavailable; building locally.", flush=True)
            build_image(ref, *files)
            if args.push:
                if _docker_transfer("push", ref):
                    print(f"Pushed acceptance harness: {ref}", flush=True)
                else:
                    print(
                        f"WARNING: could not push {ref}; continuing with local image.",
                        file=sys.stderr,
                        flush=True,
                    )
    if args.link:
        link_harness_envs(args.cedar_home)
    if args.output_env:
        with args.output_env.open("a", encoding="utf-8") as handle:
            handle.write(f"CEDAR_ACCEPTANCE_HARNESS_IMAGE={ref}\n")
    print(ref)
    return 0


def docker_run_command(
    *,
    image: str,
    cedar_home: Path,
    command: list[str],
    workdir: Path | None = None,
    mounts: list[Path] | None = None,
    env: dict[str, str] | None = None,
    socket_path: Path = Path("/var/run/docker.sock"),
    hosts_path: Path = Path("/etc/hosts"),
    docker_config_dir: Path | None = None,
    harness_home: Path | None = None,
    uid: int | None = None,
    gid: int | None = None,
    socket_gid: int | None = None,
    interactive: bool = False,
) -> list[str]:
    source_env = env if env is not None else os.environ
    mount_roots: list[Path] = []
    candidates = [cedar_home]
    for key in ("GITHUB_WORKSPACE", "RUNNER_TEMP"):
        value = source_env.get(key)
        if value:
            candidates.append(Path(value))
    for key in ("GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        value = source_env.get(key)
        if value:
            candidates.append(Path(value).parent)
    if mounts:
        candidates.extend(mounts)
    resolved = sorted({p.resolve() for p in candidates}, key=lambda p: len(p.parts))
    for path in resolved:
        if any(path == parent or path.is_relative_to(parent) for parent in mount_roots):
            continue
        mount_roots.append(path)

    run_cmd = ["docker", "run", "--rm", "--label", HARNESS_CONTAINER_LABEL]
    if interactive:
        run_cmd.append("-i")
    run_cmd.extend(["--network", "host", "--ipc=host"])
    if uid is not None and gid is not None:
        run_cmd.extend(["--user", f"{uid}:{gid}"])
    if socket_gid is not None:
        run_cmd.extend(["--group-add", str(socket_gid)])
    if socket_path.exists():
        run_cmd.extend(["-v", f"{socket_path}:{socket_path}"])
    if hosts_path.exists():
        run_cmd.extend(["-v", f"{hosts_path}:{hosts_path}:ro"])
    for path in mount_roots:
        run_cmd.extend(["-v", f"{path}:{path}"])
    if docker_config_dir is not None and docker_config_dir.is_dir():
        run_cmd.extend(["-v", f"{docker_config_dir}:/tmp/cedar-docker-config:ro"])
        run_cmd.extend(["-e", "DOCKER_CONFIG=/tmp/cedar-docker-config"])
    if harness_home is not None:
        run_cmd.extend(["-e", f"HOME={harness_home}"])
    for key in PASSTHROUGH_ENV:
        if key in source_env:
            run_cmd.extend(["-e", key])
    if workdir is not None:
        run_cmd.extend(["-w", str(workdir.resolve())])
    run_cmd.append(image)
    run_cmd.extend(command)
    return run_cmd


def cmd_run(args: argparse.Namespace) -> int:
    command = list(args.exec_command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise ValueError("no command passed to acceptance_harness.py run")
    image = args.image or os.environ.get("CEDAR_ACCEPTANCE_HARNESS_IMAGE", "")
    if not image:
        raise ValueError("--image or CEDAR_ACCEPTANCE_HARNESS_IMAGE is required")
    socket_path = Path("/var/run/docker.sock")
    socket_gid = None
    if socket_path.exists():
        socket_gid = socket_path.stat().st_gid
    runner_temp = os.environ.get("RUNNER_TEMP")
    harness_home = (
        Path(runner_temp).resolve() / "cedar-harness-home"
        if runner_temp
        else args.cedar_home.resolve() / ".cedar-harness-home"
    )
    harness_home.mkdir(parents=True, exist_ok=True)
    docker_cfg = Path.home() / ".docker"
    docker_cmd = docker_run_command(
        image=image,
        cedar_home=args.cedar_home,
        command=command,
        workdir=args.workdir or Path.cwd(),
        mounts=args.mount or [],
        docker_config_dir=docker_cfg if docker_cfg.is_dir() else None,
        harness_home=harness_home,
        uid=os.getuid(),
        gid=os.getgid(),
        socket_gid=socket_gid,
        interactive=not sys.stdin.isatty(),
    )
    return subprocess.run(docker_cmd, check=False).returncode


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="subcommand", required=True)

    for name in ("tag", "ensure"):
        sp = sub.add_parser(name)
        sp.add_argument("--cedar-home", type=Path, required=True)
        sp.add_argument("--dockerfile", type=Path, default=DEFAULT_DOCKERFILE)
        sp.add_argument(
            "--prefix",
            default=os.environ.get("CEDAR_ACCEPTANCE_HARNESS_PREFIX") or DEFAULT_PREFIX,
        )
        sp.add_argument(
            "--fallback-prefix",
            default=os.environ.get("CEDAR_ACCEPTANCE_HARNESS_FALLBACK_PREFIX")
            or os.environ.get("CEDAR_BASE_IMAGE_PREFIX")
            or DEFAULT_NEXUS_PREFIX,
        )
        if name == "tag":
            sp.add_argument("--full", action="store_true")
            sp.set_defaults(handler=cmd_tag)
        else:
            sp.add_argument("--push", action="store_true")
            sp.add_argument("--publish-only", action="store_true")
            sp.add_argument("--mirror-prefix", default="")
            sp.add_argument("--link", action="store_true")
            sp.add_argument("--output-env", type=Path)
            sp.set_defaults(handler=cmd_ensure)

    rp = sub.add_parser("run")
    rp.add_argument("--image", default="")
    rp.add_argument("--cedar-home", type=Path, required=True)
    rp.add_argument("--workdir", type=Path)
    rp.add_argument("--mount", type=Path, action="append")
    rp.add_argument("exec_command", nargs=argparse.REMAINDER)
    rp.set_defaults(handler=cmd_run)
    return p


def main() -> int:
    args = build_parser().parse_args()
    try:
        return args.handler(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
