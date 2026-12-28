#!/usr/bin/env python3
"""Publish and verify a complete immutable CEDAR Docker image train."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import time
import datetime as dt
import hashlib
import json
import os
import platform as std_platform
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

try:
    from subprocess_diagnostics import describe_return_code
except ModuleNotFoundError:  # Loaded directly by the unit-test harness.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from subprocess_diagnostics import describe_return_code


ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "docker-train.json"
STATE_BASE_URL = "https://raw.githubusercontent.com/metadatacenter/cedar-development/build-trains"
TRAIN_RE = re.compile(r"^\d+\.\d+\.\d+-dev\.\d{8}\.\d{4}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MANIFEST_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
CHECKOUT_REPOSITORIES = ("cedar-cli", "cedar-docker-build")
FRONTEND_IMAGES = (
    "cedar-frontend-main",
    "cedar-frontend-workspace",
    "cedar-frontend-template-designer",
    "cedar-frontend-openview",
    "cedar-frontend-content",
    "cedar-frontend-monitoring",
    "cedar-frontend-bridging",
)


def run(arguments: list[str], cwd: Path | None = None, capture: bool = False,
        check: bool = True, environment: dict[str, str] | None = None,
        timeout: float | None = None) -> subprocess.CompletedProcess:
    print("+", " ".join(arguments), f"(in {cwd})" if cwd else "", flush=True)
    result = subprocess.run(
        arguments,
        cwd=cwd,
        text=True,
        capture_output=capture,
        check=False,
        env=environment,
        timeout=timeout,
    )
    if check and result.returncode:
        if capture:
            sys.stderr.write(result.stderr)
        no_output = (
            "; the process produced no diagnostic output of its own"
            if capture and result.returncode < 0 and not (result.stdout or result.stderr) else ""
        )
        raise RuntimeError(
            f"command {describe_return_code(result.returncode)}{no_output}: "
            f"{' '.join(arguments)}"
        )
    return result


def docker_transfer(action: str, reference: str, *, attempts: int = 3,
                    timeout_seconds: float = 900, backoff_seconds: float = 5.0,
                    environment: dict[str, str] | None = None,
                    platform: str | None = None,
                    runner=None, sleeper=time.sleep) -> None:
    """Pull or push an OCI reference with bounded timeout and exponential backoff."""
    exec_run = runner or run
    command = ["docker", action]
    if action == "pull" and platform:
        command.extend(["--platform", platform])
    command.append(reference)
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            exec_run(command, environment=environment, timeout=timeout_seconds)
            return
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            last_error = error
            if action == "pull":
                exec_run(["docker", "image", "rm", "--force", reference], check=False, capture=True)
            if attempt >= attempts:
                break
            delay = backoff_seconds * (2 ** (attempt - 1))
            print(
                f"Retrying docker {action} {reference} in {delay:g}s "
                f"(attempt {attempt}/{attempts} failed: {error})",
                flush=True,
            )
            sleeper(delay)
    raise RuntimeError(f"docker {action} {reference} failed after {attempts} attempt(s): {last_error}")


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def fetch_json(relative_path: str) -> dict:
    url = f"{STATE_BASE_URL}/{relative_path}"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise RuntimeError(f"build-train state does not exist: {relative_path}") from error
        raise


def validate_train(version: str) -> str:
    if not TRAIN_RE.fullmatch(version):
        raise ValueError(f"invalid train {version!r}; expected 2.9.3-dev.YYYYMMDD.HHMM")
    return version


def train_key(version: str) -> tuple[int, int, int, str, str]:
    validate_train(version)
    base, timestamp = version.split("-dev.", 1)
    major, minor, patch = (int(part) for part in base.split("."))
    day, minute = timestamp.split(".", 1)
    return major, minor, patch, day, minute


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def source_manifest(version: str, state: Path | None = None) -> tuple[dict, bytes]:
    relative = f"trains/{validate_train(version)}.json"
    if state is None:
        payload = fetch_json(relative)
        content = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()
        return payload, content
    path = state / relative
    if not path.exists():
        raise RuntimeError(f"Java train {version} has no source manifest")
    content = path.read_bytes()
    return json.loads(content), content


def require_maven_completion(version: str, state: Path | None = None) -> dict:
    relative = f"completed/{validate_train(version)}.json"
    payload = fetch_json(relative) if state is None else load_json(state / relative)
    if payload.get("version") != version:
        raise RuntimeError(f"Maven completion record does not describe {version}")
    return payload


def require_npm_completion(version: str, state: Path | None = None) -> dict:
    relative = f"npm/completed/{validate_train(version)}.json"
    payload = fetch_json(relative) if state is None else load_json(state / relative)
    if payload.get("version") != version:
        raise RuntimeError(f"npm completion record does not describe {version}")
    plan_hash = payload.get("planSha256", "")
    if not MANIFEST_SHA_RE.fullmatch(plan_hash):
        raise RuntimeError(f"npm completion record for {version} has no valid plan digest")
    return payload


def runtime_manifest(version: str, source_hash: str, npm_completion: dict) -> dict:
    return {
        "schemaVersion": 1,
        "train": version,
        "sourceManifestSha256": source_hash,
        "npmPlanSha256": npm_completion["planSha256"],
        "dockerInputs": npm_completion["dockerInputs"],
        "packages": npm_completion["packages"],
    }


def core_images(config: dict) -> list[str]:
    ordered = []
    for group in ("javaBase", "microserviceBase", "infrastructure", "microservices", "frontends"):
        for image in config["groups"][group]:
            if image in ordered:
                raise RuntimeError(f"Docker train configuration repeats {image}")
            ordered.append(image)
    if len(ordered) != 27:
        raise RuntimeError(f"Docker train must contain 27 core images, found {len(ordered)}")
    return ordered


def prefix_for(config: dict, image: str) -> str:
    internal = set(config["groups"]["javaBase"] + config["groups"]["microserviceBase"])
    return config["internalPrefix"] if image in internal else config["publicPrefix"]


def reference_for(config: dict, image: str, version: str) -> str:
    return f"{prefix_for(config, image)}/{image}:{version}"


def configured_architectures(config: dict) -> list[str]:
    arches = config.get("architectures") or ["amd64"]
    valid = []
    for arch in arches:
        if arch not in ("amd64", "arm64") or arch in valid:
            raise RuntimeError(f"invalid Docker train architecture {arch!r}")
        valid.append(arch)
    return valid


def arch_reference_for(config: dict, image: str, version: str, arch: str) -> str:
    return f"{reference_for(config, image, version)}-{arch}"


def host_architecture() -> str:
    machine = std_platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "amd64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    raise RuntimeError(f"unsupported Docker host architecture {machine!r}")


def inspect_manifest_platforms(reference: str) -> dict[str, str]:
    """Return {os/arch: digest} for every concrete platform entry in a remote manifest list/index."""
    result = run(["docker", "buildx", "imagetools", "inspect", "--raw", reference], capture=True)
    payload = json.loads(result.stdout)
    manifests = payload.get("manifests")
    if not isinstance(manifests, list):
        raise RuntimeError(f"{reference} is not a multi-architecture manifest list or OCI image index")
    platforms: dict[str, str] = {}
    for entry in manifests:
        if not isinstance(entry, dict):
            continue
        plat = entry.get("platform") or {}
        os_name = plat.get("os")
        arch = plat.get("architecture")
        if not os_name or not arch or os_name == "unknown" or arch == "unknown":
            continue
        digest = entry.get("digest", "")
        if not DIGEST_RE.fullmatch(digest):
            raise RuntimeError(f"{reference} has invalid manifest digest {digest!r} for {os_name}/{arch}")
        platforms[f"{os_name}/{arch}"] = digest
    return platforms


def manifest_sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def matrix(args: argparse.Namespace) -> None:
    config = load_json(args.config)
    if args.group not in config["groups"]:
        raise RuntimeError(f"unknown Docker train group {args.group}")
    print(json.dumps(config["groups"][args.group], separators=(",", ":")))


def backend_plan(config, version, state):
    source, content = source_manifest(version, state)
    require_maven_completion(version, state)
    repositories = {name: source.get('repositories', {}).get(name, '') for name in CHECKOUT_REPOSITORIES}
    if any(not SHA_RE.fullmatch(revision) for revision in repositories.values()):
        raise RuntimeError('Backend plan requires exact builder and CLI revisions')
    return {'schemaVersion': 1, 'version': version,
            'sourceManifestSha256': manifest_sha(content), 'repositories': repositories,
            'images': [{'image': image, 'reference': reference_for(config, image, version)}
                       for image in core_images(config) if image not in FRONTEND_IMAGES]}


def record_backend_plan(args):
    plan = backend_plan(load_json(args.config), validate_train(args.version), args.state)
    path = args.state / 'docker/backend-trains' / f'{args.version}.json'
    if path.exists() and load_json(path) != plan:
        raise RuntimeError('Recorded backend Docker plan differs from captured inputs')
    if not path.exists():
        write_json(path, plan)
    print(f"Recorded independent backend plan for {len(plan['images'])} images.")


def backend_plan_hash(config, version, state):
    path = f'docker/backend-trains/{version}.json'
    actual = fetch_json(path) if state is None else load_json(state / path)
    if actual != backend_plan(config, version, state):
        raise RuntimeError('Backend Docker plan differs from captured inputs')
    return manifest_sha((json.dumps(actual, indent=2, sort_keys=True) + '\n').encode())


def record_plan(args: argparse.Namespace) -> None:
    config = load_json(args.config)
    version = validate_train(args.version)
    source, content = source_manifest(version, args.state)
    require_maven_completion(version, args.state)
    npm = require_npm_completion(version, args.state)
    if npm.get("sourceManifestSha256") != manifest_sha(content):
        raise RuntimeError("npm completion was verified against a different source manifest")
    repositories = source.get("repositories", {})
    for repository in CHECKOUT_REPOSITORIES:
        if not SHA_RE.fullmatch(repositories.get(repository, "")):
            raise RuntimeError(f"Java train manifest has no valid commit for {repository}")
    images = [
        {
            "image": image,
            "prefix": prefix_for(config, image),
            "reference": reference_for(config, image, version),
        }
        for image in core_images(config)
    ]
    plan = {
        "schemaVersion": 2,
        "version": version,
        "createdAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "javaManifest": f"trains/{version}.json",
        "javaCompletion": f"completed/{version}.json",
        "npmPlan": f"npm/trains/{version}.json",
        "npmCompletion": f"npm/completed/{version}.json",
        "npmPlanSha256": npm["planSha256"],
        "sourceManifestSha256": manifest_sha(content),
        "repositories": {name: repositories[name] for name in CHECKOUT_REPOSITORIES},
        "frontendPackages": npm["dockerInputs"],
        "images": images,
    }
    backend_path = args.state / 'docker/backend-trains' / f'{version}.json'
    if backend_path.exists():
        plan['schemaVersion'] = 3
        plan['backendManifestSha256'] = backend_plan_hash(config, version, args.state)
    destination = args.state / "docker" / "trains" / f"{version}.json"
    if destination.exists():
        existing = load_json(destination)
        comparable = dict(existing)
        comparable.pop("createdAt", None)
        proposed = dict(plan)
        proposed.pop("createdAt", None)
        if comparable != proposed:
            raise RuntimeError(f"recorded Docker plan for {version} differs from this source manifest")
        print(f"Docker plan for {version} is already recorded.")
        return
    write_json(destination, plan)
    print(f"Recorded Docker plan for {len(images)} core images at {version}.")


def checkout_one(repository: str, revision: str, workspace: Path) -> None:
    target = workspace / repository
    if target.exists():
        raise RuntimeError(f"checkout target already exists: {target}")
    target.mkdir(parents=True)
    run(["git", "init", "--quiet"], cwd=target)
    run(["git", "remote", "add", "origin", f"https://github.com/metadatacenter/{repository}.git"], cwd=target)
    run(["git", "fetch", "--quiet", "--depth", "1", "origin", revision], cwd=target)
    run(["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"], cwd=target)


def checkout(args: argparse.Namespace) -> None:
    version = validate_train(args.version)
    source, content = source_manifest(version, args.state)
    require_maven_completion(version, args.state)
    image = getattr(args, 'image', None)
    if image is not None and image not in core_images(load_json(args.config)):
        raise RuntimeError('Unknown Docker image')
    backend = bool(image and image not in FRONTEND_IMAGES)
    backend_hash = backend_plan_hash(load_json(args.config), version, args.state) if backend else None
    npm = None if backend else require_npm_completion(version, args.state)
    if npm is not None and npm.get('sourceManifestSha256') != manifest_sha(content):
        raise RuntimeError('npm completion was verified against a different source manifest')
    args.workspace.mkdir(parents=True, exist_ok=True)
    if any(args.workspace.iterdir()):
        raise RuntimeError(f"Docker workspace is not empty: {args.workspace}")
    for repository in CHECKOUT_REPOSITORIES:
        revision = source.get("repositories", {}).get(repository, "")
        if not SHA_RE.fullmatch(revision):
            raise RuntimeError(f"Java train manifest has no valid commit for {repository}")
        checkout_one(repository, revision, args.workspace)
    (args.workspace / ".cedar-train-manifest-sha256").write_text(
        manifest_sha(content) + "\n", encoding="utf-8"
    )
    if backend:
        (args.workspace / '.cedar-backend-manifest-sha256').write_text(backend_hash + '\n')
        write_json(args.workspace / '.cedar-frontend-inputs.json', {})
        print(f'Checked out backend Docker inputs for {version}; no npm completion required.')
        return
    embedded = runtime_manifest(version, manifest_sha(content), npm)
    embedded_content = (json.dumps(embedded, indent=2, sort_keys=True) + "\n").encode()
    embedded_hash = manifest_sha(embedded_content)
    (args.workspace / ".cedar-frontend-manifest-sha256").write_text(
        embedded_hash + "\n", encoding="utf-8"
    )
    (args.workspace / ".cedar-frontend-inputs.json").write_text(
        json.dumps(npm["dockerInputs"], sort_keys=True) + "\n", encoding="utf-8"
    )
    docker_build = args.workspace / "cedar-docker-build"
    for image in FRONTEND_IMAGES:
        (docker_build / image / "cedar-build-manifest.json").write_bytes(embedded_content)
    print(f"Checked out Docker builder inputs for {version}.")


def expected_labels(image: str, version: str, source_hash: str,
                    frontend_hash: str | None, backend_hash: str | None = None) -> dict[str, str]:
    if not MANIFEST_SHA_RE.fullmatch(source_hash):
        raise RuntimeError("source manifest digest is not a lowercase SHA-256")
    if backend_hash is not None:
        if image in FRONTEND_IMAGES or not MANIFEST_SHA_RE.fullmatch(backend_hash):
            raise RuntimeError('Invalid backend provenance for image')
        provenance = {'org.metadatacenter.cedar.backend-manifest-sha256': backend_hash}
    else:
        if not MANIFEST_SHA_RE.fullmatch(frontend_hash or ''):
            raise RuntimeError('frontend manifest digest is not a lowercase SHA-256')
        provenance = {'org.metadatacenter.cedar.frontend-manifest-sha256': frontend_hash}
    return {
        'org.metadatacenter.cedar.image': image,
        'org.metadatacenter.cedar.train': version,
        'org.metadatacenter.cedar.source-manifest-sha256': source_hash,
        **provenance,
    }


def inspect_image(reference: str) -> dict:
    result = run(["docker", "image", "inspect", reference], capture=True)
    payload = json.loads(result.stdout)
    if len(payload) != 1:
        raise RuntimeError(f"Docker returned an unexpected inspection result for {reference}")
    return payload[0]


def verify_labels(reference: str, inspected: dict, expected: dict[str, str]) -> None:
    labels = inspected.get("Config", {}).get("Labels") or {}
    wrong = [name for name, value in expected.items() if labels.get(name) != value]
    if wrong:
        raise RuntimeError(f"{reference} has incorrect provenance labels: {', '.join(wrong)}")


def verify_embedded_manifest(image: str, reference: str, expected_hash: str) -> None:
    if image not in FRONTEND_IMAGES:
        return
    result = run([
        "docker", "run", "--rm", "--entrypoint", "sha256sum", reference,
        "/usr/local/share/cedar-build-manifest.json",
    ], capture=True)
    actual = result.stdout.split()[0] if result.stdout.split() else ""
    if actual != expected_hash:
        raise RuntimeError(f"{reference} contains the wrong cedar-build-manifest.json")


def remote_exists(reference: str) -> bool:
    result = run(["docker", "manifest", "inspect", reference], capture=True, check=False)
    return result.returncode == 0


def verify_architecture(reference: str, inspected: dict, expected_arch: str | None) -> None:
    if not expected_arch:
        return
    actual = inspected.get("Architecture")
    if actual != expected_arch:
        raise RuntimeError(f"{reference} has architecture {actual!r}, expected {expected_arch!r}")


def publish_image(args: argparse.Namespace) -> None:
    config = load_json(args.config)
    version = validate_train(args.version)
    images = core_images(config)
    if args.image not in images:
        raise RuntimeError(f"{args.image} is not one of the 27 core images")
    arch = getattr(args, "arch", None)
    if arch is not None and arch not in configured_architectures(config):
        raise RuntimeError(f"unsupported Docker train architecture {arch!r}")
    source_hash_path = args.workspace / ".cedar-train-manifest-sha256"
    if not source_hash_path.exists():
        raise RuntimeError("Docker workspace has no source-manifest digest; run checkout first")
    source_hash = source_hash_path.read_text(encoding="utf-8").strip()
    backend_path = args.workspace / '.cedar-backend-manifest-sha256'
    backend_hash = backend_path.read_text().strip() if backend_path.exists() else None
    frontend_hash_path = args.workspace / '.cedar-frontend-manifest-sha256'
    frontend_hash = frontend_hash_path.read_text().strip() if frontend_hash_path.exists() else None
    expected = expected_labels(args.image, version, source_hash, frontend_hash, backend_hash)
    local_reference = reference_for(config, args.image, version)
    target_reference = arch_reference_for(config, args.image, version, arch) if arch else local_reference

    if remote_exists(target_reference):
        docker_transfer("pull", target_reference)
        inspected = inspect_image(target_reference)
        verify_architecture(target_reference, inspected, arch)
        verify_labels(target_reference, inspected, expected)
        verify_embedded_manifest(args.image, target_reference, frontend_hash)
        print(f"Verified already-published image {target_reference}.")
        return

    environment = os.environ.copy()
    environment.update({
        "CEDAR_HOME": str(args.workspace),
        "CEDAR_IMAGE_PREFIX": config["publicPrefix"],
        "CEDAR_BASE_IMAGE_PREFIX": config["internalPrefix"],
        "CEDAR_TRAIN_MANIFEST_SHA256": source_hash,
    })
    # Do not inherit an unrelated frontend/backend digest from a caller's environment.
    environment.pop('CEDAR_FRONTEND_MANIFEST_SHA256', None)
    environment.pop('CEDAR_BACKEND_MANIFEST_SHA256', None)
    if backend_hash:
        environment['CEDAR_BACKEND_MANIFEST_SHA256'] = backend_hash
    else:
        environment['CEDAR_FRONTEND_MANIFEST_SHA256'] = frontend_hash
    inputs = load_json(args.workspace / ".cedar-frontend-inputs.json")
    environment.update({name: str(value) for name, value in inputs.items()})
    cli = args.workspace / "cedar-cli" / "cedar.py"
    run([
        sys.executable,
        str(cli),
        "docker",
        "build",
        args.image,
        "--no-deps",
        "--train",
        version,
    ], environment=environment)
    inspected = inspect_image(local_reference)
    verify_architecture(local_reference, inspected, arch)
    verify_labels(local_reference, inspected, expected)
    verify_embedded_manifest(args.image, local_reference, frontend_hash)
    if target_reference != local_reference:
        run(["docker", "tag", local_reference, target_reference])
    docker_transfer("push", target_reference)
    docker_transfer("pull", target_reference)
    pulled = inspect_image(target_reference)
    verify_architecture(target_reference, pulled, arch)
    verify_labels(target_reference, pulled, expected)
    verify_embedded_manifest(args.image, target_reference, frontend_hash)
    print(f"Published and verified {target_reference}.")


def publish_manifest_for_image(config: dict, image: str, version: str, *,
                               attempts: int = 3, backoff_seconds: float = 5.0,
                               sleeper=time.sleep) -> dict[str, str]:
    """Assemble and push one multi-architecture OCI image index from its per-arch tags."""
    arches = configured_architectures(config)
    reference = reference_for(config, image, version)
    sources = [arch_reference_for(config, image, version, arch) for arch in arches]
    command = ["docker", "buildx", "imagetools", "create", "--tag", reference, *sources]
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            run(command, timeout=300)
            platforms = inspect_manifest_platforms(reference)
            missing = [f"linux/{arch}" for arch in arches if f"linux/{arch}" not in platforms]
            if missing:
                raise RuntimeError(f"{reference} manifest index is missing platforms: {', '.join(missing)}")
            return platforms
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            last_error = error
            if attempt >= attempts:
                break
            delay = backoff_seconds * (2 ** (attempt - 1))
            print(
                f"Retrying manifest index publish for {reference} in {delay:g}s "
                f"(attempt {attempt}/{attempts} failed: {error})",
                flush=True,
            )
            sleeper(delay)
    raise RuntimeError(f"manifest index publish failed for {reference} after {attempts} attempt(s): {last_error}")


def publish_manifest(args: argparse.Namespace) -> None:
    config = load_json(args.config)
    version = validate_train(args.version)
    images: list[str] = []
    for group in (args.group or []):
        if group not in config["groups"]:
            raise RuntimeError(f"unknown Docker train group {group}")
        images.extend(config["groups"][group])
    for image in (args.image or []):
        if image not in core_images(config):
            raise RuntimeError(f"{image} is not one of the 27 core images")
        images.append(image)
    # Preserve order while removing duplicates.
    ordered = list(dict.fromkeys(images))
    if not ordered:
        raise RuntimeError("publish-manifest requires at least one --group or --image")
    workers = getattr(args, "workers", 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(publish_manifest_for_image, config, image, version) for image in ordered]
        try:
            for image, future in zip(ordered, futures):
                platforms = future.result()
                print(f"Published multi-arch manifest {reference_for(config, image, version)} "
                      f"({', '.join(sorted(platforms))}).")
        except BaseException:
            for future in futures:
                future.cancel()
            raise


def repository_digest(reference: str, inspected: dict) -> str:
    repository = reference.rsplit(":", 1)[0]
    matches = [value for value in inspected.get("RepoDigests", []) if value.startswith(repository + "@")]
    if len(matches) != 1:
        raise RuntimeError(f"{reference} has no unique repository digest")
    digest = matches[0].split("@", 1)[1]
    if not DIGEST_RE.fullmatch(digest):
        raise RuntimeError(f"{reference} returned an invalid registry digest {digest}")
    return digest


def verify(args: argparse.Namespace) -> None:
    config = load_json(args.config)
    version = validate_train(args.version)
    plan_path = args.state / "docker" / "trains" / f"{version}.json"
    if not plan_path.exists():
        raise RuntimeError(f"Docker train {version} has no recorded plan")
    plan = load_json(plan_path)
    source_hash = plan.get("sourceManifestSha256", "")
    npm = require_npm_completion(version, args.state)
    if npm.get("sourceManifestSha256") != source_hash:
        raise RuntimeError("npm completion was verified against a different source manifest")
    embedded = runtime_manifest(version, source_hash, npm)
    frontend_hash = manifest_sha((json.dumps(embedded, indent=2, sort_keys=True) + "\n").encode())
    if plan.get("npmPlanSha256") != npm.get("planSha256"):
        raise RuntimeError("Docker plan and npm completion name different npm manifests")
    backend_hash = None
    if plan.get('schemaVersion') == 3:
        backend_hash = backend_plan_hash(config, version, args.state)
        if plan.get('backendManifestSha256') != backend_hash:
            raise RuntimeError('Docker plan and backend inputs disagree')
    expected_images = core_images(config)
    if [entry.get("image") for entry in plan.get("images", [])] != expected_images:
        raise RuntimeError("recorded Docker plan does not contain the configured 27 core images")

    workers = getattr(args, "workers", 4)
    if not 1 <= workers <= 8:
        raise ValueError("verification workers must be between 1 and 8")

    keep_runtime = bool(getattr(args, "keep_runtime_images", False))
    internal_bases = frozenset({"cedar-java", "cedar-microservice"})

    arches = configured_architectures(config)
    multi_arch = len(arches) > 1
    native_arch = host_architecture() if multi_arch else arches[0]
    expected_platforms = [f"linux/{arch}" for arch in arches]
    secondary_platforms = [p for p in expected_platforms if p != f"linux/{native_arch}"]

    def verify_one(image):
        started = time.monotonic()
        reference = reference_for(config, image, version)
        expected = expected_labels(image, version, source_hash, frontend_hash,
                                   backend_hash if image not in FRONTEND_IMAGES else None)
        run(["docker", "image", "rm", "--force", reference], check=False, capture=True)
        verified_ok = False
        try:
            manifests = None
            secondary_digests: list[str] = []
            if multi_arch:
                manifests = inspect_manifest_platforms(reference)
                missing = [plat for plat in expected_platforms if plat not in manifests]
                if missing:
                    raise RuntimeError(f"{reference} is missing required platform manifest(s): {', '.join(missing)}")
                for plat in secondary_platforms:
                    docker_transfer("pull", reference, platform=plat)
                    sec_inspected = inspect_image(reference)
                    sec_plat = f"{sec_inspected.get('Os')}/{sec_inspected.get('Architecture')}"
                    if sec_plat != plat:
                        raise RuntimeError(f"{reference} pulled {sec_plat} when {plat} was requested")
                    verify_labels(reference, sec_inspected, expected)
                    secondary_digests.append(repository_digest(reference, sec_inspected))
                    run(["docker", "image", "rm", "--force", reference], check=False, capture=True)

            docker_transfer("pull", reference)
            inspected = inspect_image(reference)
            if multi_arch:
                native_plat = f"{inspected.get('Os')}/{inspected.get('Architecture')}"
                if native_plat != f"linux/{native_arch}":
                    raise RuntimeError(f"{reference} pulled {native_plat} on a linux/{native_arch} host")
            verify_labels(reference, inspected, expected)
            verify_embedded_manifest(image, reference, frontend_hash)
            digest = repository_digest(reference, inspected)
            for sec_digest in secondary_digests:
                if sec_digest != digest:
                    raise RuntimeError(
                        f"{reference} resolved to different manifest list digests across architectures: "
                        f"{digest} vs {sec_digest}"
                    )
            verified_ok = True
            entry = {
                "image": image,
                "reference": reference,
                "digest": digest,
                "platform": f"{inspected.get('Os')}/{inspected.get('Architecture')}",
                "sourceRevision": (inspected.get("Config", {}).get("Labels") or {}).get(
                    "org.opencontainers.image.revision"),
                "seconds": round(time.monotonic() - started, 3),
            }
            if manifests is not None:
                entry["platforms"] = list(expected_platforms)
                entry["manifests"] = {plat: manifests[plat] for plat in expected_platforms}
            return entry
        finally:
            if not (keep_runtime and verified_ok and image not in internal_bases):
                run(["docker", "image", "rm", "--force", reference], check=False, capture=True)

    # Each worker owns a distinct image reference. Only the coordinator writes
    # completion/current after every verification succeeds, in plan order.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(verify_one, image) for image in expected_images]
        try:
            verified = [future.result() for future in futures]
        except BaseException:
            for future in futures:
                future.cancel()
            raise

    completed_at = dt.datetime.now(dt.timezone.utc).isoformat()
    completion = {
        "schemaVersion": 2,
        "version": version,
        "completedAt": completed_at,
        "plan": f"docker/trains/{version}.json",
        "sourceManifestSha256": source_hash,
        "npmPlanSha256": npm["planSha256"],
        "frontendManifestSha256": frontend_hash,
        "images": verified,
    }
    if backend_hash:
        completion['schemaVersion'] = 3
        completion['backendManifestSha256'] = backend_hash
    write_json(args.state / "docker" / "completed" / f"{version}.json", completion)
    current_path = args.state / "docker" / "current.json"
    current = load_json(current_path) if current_path.exists() else None
    if current is None or train_key(version) > train_key(current["version"]):
        write_json(current_path, {
            "schemaVersion": 1,
            "version": version,
            "completedAt": completed_at,
            "plan": f"docker/trains/{version}.json",
            "completion": f"docker/completed/{version}.json",
        })
    else:
        print(f"Verified {version}, but kept newer current Docker train {current['version']}.")
    print(f"Docker train {version} is complete with {len(verified)} immutable image digests.")


def pull_command(args: argparse.Namespace) -> None:
    docker_transfer(
        "pull",
        args.reference,
        attempts=args.attempts,
        timeout_seconds=args.timeout,
    )


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    commands = result.add_subparsers(dest="command", required=True)

    matrix_parser = commands.add_parser("matrix")
    matrix_parser.add_argument("--group", required=True)
    matrix_parser.set_defaults(handler=matrix)

    backend_parser = commands.add_parser('record-backend-plan')
    backend_parser.add_argument('--version', required=True)
    backend_parser.add_argument('--state', type=Path, required=True)
    backend_parser.set_defaults(handler=record_backend_plan)

    plan_parser = commands.add_parser("record-plan")
    plan_parser.add_argument("--version", required=True)
    plan_parser.add_argument("--state", type=Path, required=True)
    plan_parser.set_defaults(handler=record_plan)

    checkout_parser = commands.add_parser("checkout")
    checkout_parser.add_argument("--version", required=True)
    checkout_parser.add_argument("--workspace", type=Path, required=True)
    checkout_parser.add_argument("--state", type=Path)
    checkout_parser.add_argument('--image')
    checkout_parser.set_defaults(handler=checkout)

    publish_parser = commands.add_parser("publish-image")
    publish_parser.add_argument("--version", required=True)
    publish_parser.add_argument("--image", required=True)
    publish_parser.add_argument("--workspace", type=Path, required=True)
    publish_parser.add_argument("--arch", choices=("amd64", "arm64"))
    publish_parser.set_defaults(handler=publish_image)

    manifest_parser = commands.add_parser("publish-manifest")
    manifest_parser.add_argument("--version", required=True)
    manifest_parser.add_argument("--group", action="append", default=[])
    manifest_parser.add_argument("--image", action="append", default=[])
    manifest_parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    manifest_parser.set_defaults(handler=publish_manifest)

    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("--version", required=True)
    verify_parser.add_argument("--state", type=Path, required=True)
    verify_parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    verify_parser.add_argument(
        "--keep-runtime-images",
        action="store_true",
        help="Retain the 25 verified runtime images on the daemon for subsequent acceptance checks",
    )
    verify_parser.set_defaults(handler=verify)

    pull_parser = commands.add_parser("pull")
    pull_parser.add_argument("reference")
    pull_parser.add_argument("--attempts", type=int, default=3)
    pull_parser.add_argument("--timeout", type=float, default=900)
    pull_parser.set_defaults(handler=pull_command)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        args.handler(args)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
