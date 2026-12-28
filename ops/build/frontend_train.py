#!/usr/bin/env python3
"""Plan, publish, and verify the immutable npm portion of a CEDAR build train."""

from __future__ import annotations

import frontend_inventory
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import time
import base64
import datetime as dt
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

try:
    from subprocess_diagnostics import describe_return_code
except ModuleNotFoundError:  # Loaded directly by the unit-test harness.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from subprocess_diagnostics import describe_return_code


ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "frontend-train.json"
TRAIN_RE = re.compile(r"^\d+\.\d+\.\d+-dev\.\d{8}\.\d{4}$")
PACKAGE_VERSION_RE = re.compile(r"^(\d+\.\d+\.\d+)(?:[-+].*)?$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FRONTEND_PACKAGE_FORMAT = "p3"
WIRED_FRONTEND_PACKAGE_FORMAT = "p4"


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def canonical_bytes(value: dict) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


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


def package_base(version: str, identity: str) -> str:
    match = PACKAGE_VERSION_RE.fullmatch(version or "")
    if not match:
        raise RuntimeError(f"{identity} has invalid package version {version!r}")
    return match.group(1)


def train_package_version(source_version: str, train: str, revision: str,
                          package_format: str | None = None) -> str:
    validate_train(train)
    if not SHA_RE.fullmatch(revision or ""):
        raise RuntimeError(f"invalid package source revision {revision!r}")
    base = package_base(source_version, "source package")
    train_day, train_minute = train.split("-dev.", 1)[1].split(".", 1)
    # The day stays its own identifier, as it is in an ordinary dev version
    # (`1.0.8-dev.20260909.f1fbbbc`), so the two compare by date. Combining the day
    # and the minute into `202609090251` made that identifier twelve digits against
    # an ordinary version's eight, and SemVer compares numeric identifiers
    # numerically: a train package then outranked every later dev package of the
    # same base version, so a dev build asking for the newest of something kept
    # being handed the build a release happened to make. The minute follows the
    # revision and carries a `t`, because a four-digit UTC time can begin with zero
    # and a numeric identifier cannot.
    result = f"{base}-dev.{train_day}.g{revision[:12]}.t{train_minute}"
    if package_format:
        result += f".{package_format}"
    return result


def source_manifest(state: Path, version: str) -> tuple[dict, bytes]:
    path = state / "trains" / f"{validate_train(version)}.json"
    if not path.exists():
        raise RuntimeError(f"train {version} has no source manifest")
    content = path.read_bytes()
    return json.loads(content), content


def repository_root(workspace: Path, source: dict, repository: str) -> tuple[Path, str]:
    revision = source.get("repositories", {}).get(repository, "")
    if not SHA_RE.fullmatch(revision):
        raise RuntimeError(f"source manifest has no valid commit for {repository}")
    root = workspace / repository
    if not (root / ".git").exists():
        raise RuntimeError(f"train workspace has no checkout for {repository}")
    actual = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True, check=True
    ).stdout.strip()
    if actual != revision:
        raise RuntimeError(f"{repository} checkout is {actual}, expected {revision}")
    return root, revision


def require_exact_alias(manifest: Path, lock: Path, local_name: str,
                        published_name: str, version: str) -> None:
    expected = version if local_name == published_name else f"npm:{published_name}@{version}"
    package = load_json(manifest)
    sections = [section for section in ('dependencies', 'devDependencies', 'optionalDependencies')
                if local_name in package.get(section, {})]
    if len(sections) != 1:
        raise RuntimeError(f'{manifest} must declare {local_name} in exactly one dependency section')
    section = sections[0]
    declared = package[section][local_name]
    if declared != expected:
        raise RuntimeError(f"{manifest} must pin {local_name} exactly to {expected}; found {declared!r}")
    locked = load_json(lock)
    root = locked.get("packages", {}).get("", {})
    if root.get(section, {}).get(local_name) != expected:
        raise RuntimeError(f"{lock} root dependency does not match {expected}")
    installed = locked.get("packages", {}).get(f"node_modules/{local_name}", {})
    if installed.get("version") != version or not installed.get("integrity"):
        raise RuntimeError(f"{lock} does not lock {local_name}@{version} with integrity")


def frontend_version(repository: Path, manifest_version: str, revision: str) -> str:
    base = manifest_version.removesuffix("-SNAPSHOT").split("-", 1)[0]
    stamp = subprocess.run(
        ["git", "show", "-s", "--format=%cd", "--date=format:%Y%m%d.%H%M%S", revision],
        cwd=repository, text=True, capture_output=True, check=True,
    ).stdout.strip()
    # Shaped like train_package_version, and for the same reason: the day is its own
    # identifier so these compare by date against an ordinary dev version, and the
    # time follows the revision behind a `t` so a leading zero stays legal.
    day, time_of_day = stamp.split(".", 1)
    return f"{base}-dev.{day}.g{revision[:12]}.t{time_of_day}.{FRONTEND_PACKAGE_FORMAT}"


def wired_frontend_version(manifest_version: str, train: str, revision: str) -> str:
    return train_package_version(
        manifest_version, train, revision, WIRED_FRONTEND_PACKAGE_FORMAT,
    )


def record_plan(args: argparse.Namespace) -> None:
    config = load_json(args.config)
    source, source_content = source_manifest(args.state, args.version)

    model_root, model_revision = repository_root(
        args.workspace, source, config["model"]["repository"]
    )
    model_source = load_json(model_root / config["model"]["sourceManifest"])
    model_package = load_json(model_root / config["model"]["publishedManifest"])
    model_name = model_package["name"]
    if not model_name.startswith("@org.metadatacenter/"):
        raise RuntimeError("TypeScript model development package must use the Nexus scope")
    model_source_version = model_source.get("version")
    if package_base(model_source_version, "TypeScript model source") != package_base(
        model_package.get("version"), "TypeScript model published manifest"
    ):
        raise RuntimeError("TypeScript model source and published manifests have different bases")
    model_version = train_package_version(
        model_source_version, args.version, model_revision,
    )

    cee_root, cee_revision = repository_root(args.workspace, source, config["cee"]["repository"])
    cee_source = load_json(cee_root / config["cee"]["sourceManifest"])
    cee_name = config["cee"]["publishedName"]
    if not cee_name.startswith("@org.metadatacenter/"):
        raise RuntimeError("CEE development package must use the Nexus scope")
    cee_source_version = cee_source.get("version")
    cee_version = train_package_version(
        cee_source_version, args.version, cee_revision,
    )
    packages = []
    additional_consumers = []
    cee_consumers = []
    docker_inputs = dict(source.get("frontendPackages", {}))
    for frontend in config["frontends"]:
        frontend_root, revision = repository_root(args.workspace, source, frontend["repository"])
        manifest = load_json(frontend_root / frontend["packagePath"] / "package.json")
        expected_version = (
            wired_frontend_version(manifest["version"], args.version, revision)
            if "ceeConsumer" in frontend or frontend.get('preparedBuild')
            else frontend_version(frontend_root, manifest["version"], revision)
        )
        if "ceeConsumer" in frontend:
            consumer = frontend["ceeConsumer"]
            cee_consumers.append({
                "label": frontend["id"],
                "repository": frontend["repository"],
                "revision": revision,
                "manifest": consumer["manifest"],
                "lock": consumer["lock"],
                "publishedFrontend": frontend["id"],
            })
        docker_inputs[frontend["npmVersionVariable"]] = expected_version
        packages.append({
            "id": frontend["id"],
            "image": frontend["image"],
            "name": manifest["name"],
            "version": expected_version,
            "repository": frontend["repository"],
            "revision": revision,
            "packagePath": frontend["packagePath"],
            "npmVersionVariable": frontend["npmVersionVariable"],
            "ceeVersion": cee_version if "ceeConsumer" in frontend else None,
            "requiresShrinkwrap": True,
            **(
                {"preparedBuild": frontend["preparedBuild"]}
                if frontend.get("preparedBuild") else {}
            ),
        })
    for consumer in config.get("additionalCeeConsumers", []):
        consumer_root, revision = repository_root(
            args.workspace, source, consumer["repository"]
        )
        record = {
            "label": consumer.get("label", consumer["manifest"]),
            "repository": consumer["repository"],
            "revision": revision,
            "manifest": consumer["manifest"],
            "lock": consumer["lock"],
            "ceeVersion": cee_version,
        }
        additional_consumers.append(record)
        cee_consumers.append(record)
    docker_inputs[config["dockerCeeVersionVariable"]] = cee_version
    runtime_packages = []
    for package in config.get("runtimePackages", []):
        version_variable = package["versionVariable"]
        version = docker_inputs.get(version_variable)
        if not version:
            raise RuntimeError(
                f"runtime package {package['name']} has no Docker input {version_variable}"
            )
        runtime_packages.append({
            "name": package["name"],
            "version": version,
            "registry": package["registry"],
        })

    components = []
    for component in config.get('components', []):
        if component.get('publishedBy'):
            continue
        root, revision = repository_root(args.workspace, source, component['repository'])
        manifest = load_json(root / component['sourceManifest'])
        components.append({
            'id': component['id'], 'name': component['publishedName'],
            'repository': component['repository'], 'revision': revision,
            'version': train_package_version(manifest['version'], args.version, revision),
            'stagedPackage': component['stagedPackage'],
            'distCommand': component['distCommand'], 'consumers': component['consumers'],
            'publication': 'train-owned',
            'verificationBuildsPackage': bool(component.get('verificationBuildsPackage', False)),
        })
    plan = {
        "schemaVersion": 2,
        "version": validate_train(args.version),
        "createdAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "sourceManifest": f"trains/{args.version}.json",
        "sourceManifestSha256": sha256_bytes(source_content),
        "registry": config["registry"],
        "retainedRegistry": config["retainedRegistry"],
        "model": {
            "name": model_name,
            "version": model_version,
            "sourceVersion": model_source_version,
            "repository": config["model"]["repository"],
            "revision": model_revision,
            "publication": "train-owned",
        },
        "cee": {
            "name": cee_name,
            "version": cee_version,
            "sourceVersion": cee_source_version,
            "repository": config["cee"]["repository"],
            "revision": cee_revision,
            "publication": "train-owned",
            "model": {"name": model_name, "version": model_version},
            "modelConsumers": [
                {
                    "manifest": config["cee"]["sourceManifest"],
                    "lock": config["cee"]["sourceLock"],
                },
                *config["cee"].get("additionalModelConsumers", []),
            ],
        },
        "frontends": packages,
        "components": components,
        "runtimePackages": runtime_packages,
        "additionalCeeConsumers": additional_consumers,
        "ceeConsumers": cee_consumers,
        "wiringPolicy": {
            "workspace": "isolated exact-commit checkouts",
            "sourceRepositoriesModified": False,
            "modelIntoCee": "exact Nexus alias and lock integrity",
            "ceeIntoFrontends": "exact Nexus alias and lock integrity",
        },
        # The exact package versions and their registry are one captured input. A builder's
        # compatibility defaults may point at retained releases instead of this train's registry.
        "dockerInputs": dict(sorted({**docker_inputs,
                                     "CEDAR_NPM_REGISTRY": config["registry"].rstrip("/")}.items())),
    }
    destination = args.state / "npm" / "trains" / f"{args.version}.json"
    if destination.exists():
        existing = load_json(destination)
        comparable_existing = {
            key: existing.get(key) for key in plan if key != "createdAt"
        }
        comparable_plan = {k: v for k, v in plan.items() if k != "createdAt"}
        if comparable_existing != comparable_plan:
            raise RuntimeError(f"recorded npm plan for {args.version} differs from current inputs")
        print(f"npm plan for {args.version} is already recorded.")
        return
    write_json(destination, plan)
    print(
        f"Recorded npm dependency graph with "
        f"{len(packages) + len(runtime_packages) + 2} immutable packages."
    )


def authorization_header() -> dict[str, str]:
    username = os.environ.get("BMIR_NEXUS_USERNAME")
    password = os.environ.get("BMIR_NEXUS_PASSWORD")
    if not username or not password:
        return {}
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


# A read that times out or loses its connection is tried again a few times, as the release does
# for Nexus transport failures. An HTTP answer is never retried. Nexus answers HTTP 500 once its
# daily request budget is spent, and asking again only spends more of it.
FETCH_ATTEMPTS = 3
FETCH_BACKOFF_SECONDS = (10, 30)
TRANSIENT_READ_ERRORS = (TimeoutError, ConnectionError, http.client.IncompleteRead)


def fetch(url: str, missing_ok: bool = False, *, sleeper=time.sleep) -> bytes | None:
    request = urllib.request.Request(url, headers=authorization_header())
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if missing_ok and error.code == 404:
                return None
            raise
        except (urllib.error.URLError, *TRANSIENT_READ_ERRORS) as error:
            # urllib reports a failure to connect as a URLError around the socket error. A
            # refused certificate or a malformed address is not transient.
            if isinstance(error, urllib.error.URLError) and not isinstance(
                error.reason, (*TRANSIENT_READ_ERRORS, socket.gaierror)
            ):
                raise
            if attempt == FETCH_ATTEMPTS:
                raise
            delay = FETCH_BACKOFF_SECONDS[min(attempt - 1, len(FETCH_BACKOFF_SECONDS) - 1)]
            print(f"Read of {url} failed ({error}); retrying in {delay}s "
                  f"(attempt {attempt + 1} of {FETCH_ATTEMPTS})", file=sys.stderr)
            sleeper(delay)
    raise AssertionError("unreachable")


def registry_record(registry: str, name: str, version: str) -> dict | None:
    metadata_url = registry.rstrip("/") + "/" + urllib.parse.quote(name, safe="")
    content = fetch(metadata_url, missing_ok=True)
    if content is None:
        return None
    metadata = json.loads(content)
    return metadata.get("versions", {}).get(version)


def verify_record(registry: str, expected: dict) -> dict:
    record = registry_record(registry, expected["name"], expected["version"])
    identity = f"{expected['name']}@{expected['version']}"
    if record is None:
        raise RuntimeError(f"npm registry is missing {identity}")
    revision = expected.get("revision")
    if revision and record.get("gitHead") != revision:
        raise RuntimeError(
            f"{identity} gitHead is {record.get('gitHead')!r}, expected {revision}"
        )
    distribution = record.get("dist", {})
    tarball_url = distribution.get("tarball")
    integrity = distribution.get("integrity")
    if not tarball_url or not integrity:
        raise RuntimeError(f"{identity} has no tarball and integrity metadata")
    tarball = fetch(tarball_url)
    algorithm, encoded = integrity.split("-", 1)
    if algorithm not in hashlib.algorithms_available:
        raise RuntimeError(f"{identity} uses unsupported integrity algorithm {algorithm}")
    actual_integrity = base64.b64encode(hashlib.new(algorithm, tarball).digest()).decode()
    if actual_integrity != encoded:
        raise RuntimeError(f"{identity} tarball does not match registry integrity")
    shrinkwrap_sha256 = None
    if expected.get("requiresShrinkwrap"):
        try:
            with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
                shrinkwrap = archive.extractfile("package/npm-shrinkwrap.json")
                if shrinkwrap is None:
                    raise KeyError("package/npm-shrinkwrap.json")
                shrinkwrap_sha256 = sha256_bytes(shrinkwrap.read())
        except (KeyError, tarfile.TarError) as error:
            raise RuntimeError(f"{identity} tarball has no readable npm-shrinkwrap.json") from error
    verified = {
        "name": expected["name"],
        "version": expected["version"],
        "integrity": integrity,
        "tarball": tarball_url,
        "tarballSha256": sha256_bytes(tarball),
    }
    for field in ("repository", "revision"):
        if expected.get(field):
            verified[field] = expected[field]
    if shrinkwrap_sha256:
        verified["shrinkwrapSha256"] = shrinkwrap_sha256
    return verified


def run_command(command: list[str], cwd: Path, environment: dict | None = None) -> None:
    effective_environment = dict(os.environ if environment is None else environment)
    effective_environment["CI"] = "true"
    effective_environment["NG_CLI_ANALYTICS"] = "false"
    result = subprocess.run(
        command, cwd=cwd, env=effective_environment, check=False,
    )
    if result.returncode:
        raise RuntimeError(
            f"command {describe_return_code(result.returncode)}: "
            f"{' '.join(command)}"
        )


def assert_clean_repository(root: Path, identity: str) -> None:
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=normal"],
        cwd=root, text=True, capture_output=True, check=True,
    ).stdout.strip()
    if status:
        raise RuntimeError(f"isolated {identity} checkout is dirty before preparation")


def write_pretty_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def stamp_package_version(root: Path, version: str, published_manifest: str | None = None) -> None:
    package_path = root / "package.json"
    lock_path = root / "package-lock.json"
    package = load_json(package_path)
    lock = load_json(lock_path)
    package["version"] = version
    lock["version"] = version
    lock_root = lock.get("packages", {}).get("")
    if not isinstance(lock_root, dict):
        raise RuntimeError(f"{lock_path} has no root package record")
    lock_root["version"] = version
    write_pretty_json(package_path, package)
    write_pretty_json(lock_path, lock)
    if published_manifest:
        published_path = root / published_manifest
        published = load_json(published_path)
        published["version"] = version
        write_pretty_json(published_path, published)


def install_exact_alias(root: Path, dependency: str, published_name: str, version: str) -> None:
    target = version if dependency == published_name else f"npm:{published_name}@{version}"
    spec = f"{dependency}@{target}"
    command = [
        "npm", "install", "--package-lock-only", "--ignore-scripts", "--save-exact", spec,
    ]
    run_command(command, root)


def existing_verified_package(registry: str, expected: dict) -> bool:
    if registry_record(registry, expected["name"], expected["version"]) is None:
        return False
    verify_record(registry, expected)
    print(f"Already published and verified: {expected['name']}@{expected['version']}")
    return True


def record_library_completion(state: Path, stage: str, plan: dict,
                              expected: dict, verified: dict) -> None:
    write_json(state / "npm" / stage / "completed" / f"{plan['version']}.json", {
        "schemaVersion": 1,
        "version": plan["version"],
        "stage": stage,
        "completedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "sourceManifestSha256": plan.get("sourceManifestSha256"),
        "package": verified,
        "expected": {
            "name": expected["name"],
            "version": expected["version"],
            "repository": expected["repository"],
            "revision": expected["revision"],
        },
    })


def is_playwright_install(command: list[str]) -> bool:
    return bool(command) and command[0].endswith("playwright") and "install" in command


def is_browser_package_install(command: list[str]) -> bool:
    return command in (
        ["npm", "--prefix", "browser", "ci"],
        ["npm", "--prefix", "../browser", "ci"],
    )


def _strip_env_prefix(command: list[str]) -> list[str]:
    if not command or command[0] != "env":
        return command
    index = 1
    while index < len(command) and "=" in command[index] and not command[index].startswith("-"):
        index += 1
    return command[index:]


_SKIPPED_BROWSER_TEST_COMMANDS = {
    ("npm", "test"),
    ("npm", "test", "--", "--watch=false"),
    ("npm", "run", "test"),
    ("npm", "run", "test:ember"),
    ("npm", "run", "test:visual"),
    ("npm", "run", "test:browser"),
    ("npm", "run", "test:ci"),
    ("npm", "run", "test:ci:prebuilt"),
    ("npm", "run", "test:ci:nonvisual:prebuilt"),
    ("npm", "--prefix", "browser", "test"),
    ("npm", "--prefix", "../browser", "test"),
}


def assembly_commands(config: dict, repository: str, directory: str = ".") -> list[list[str]]:
    """Return clean-checkout install, build/package, and payload commands without browser suites."""
    row = next(
        (r for r in frontend_inventory.surfaces(config)
         if (r["repository"], r["directory"]) == (repository, directory)),
        None,
    )
    if row is None:
        raise ValueError(f"frontend verification coverage missing: {repository}/{directory}")
    setup = [
        cmd for cmd in row["setup"]
        if not is_playwright_install(cmd) and not is_browser_package_install(cmd)
    ]
    package = list(row.get("package", []))
    verify = [
        cmd for cmd in row["verify"]
        if tuple(_strip_env_prefix(cmd)) not in _SKIPPED_BROWSER_TEST_COMMANDS
    ]
    build = row.get("build") or []
    extra_build = [build] if build and build not in package and build not in verify else []
    return setup + package + verify + extra_build + frontend_inventory.payload_commands(row)


def publish_model(args: argparse.Namespace) -> None:
    plan = load_json(args.state / "npm" / "trains" / f"{validate_train(args.version)}.json")
    skip_browser = bool(getattr(args, "skip_browser_tests", False))
    tokens_flag = getattr(args, "skip_tokens_browser_tests", None)
    skip_tokens = skip_browser if tokens_flag is None else bool(tokens_flag)
    for component in plan.get('components', []):
        if component['id'] == 'tokens':
            publish_component(args, plan, component, skip_browser_tests=skip_tokens)
    expected = plan["model"]
    if existing_verified_package(plan["registry"], expected):
        verified = verify_record(plan["registry"], expected)
        record_library_completion(args.state, "model", plan, expected, verified)
        return
    source, _ = source_manifest(args.state, args.version)
    root, revision = repository_root(args.workspace, source, expected["repository"])
    if revision != expected["revision"]:
        raise RuntimeError("TypeScript model plan and source manifest disagree")
    assert_clean_repository(root, "TypeScript model")
    stamp_package_version(root, expected["version"], "package-dist.json")
    published = load_json(root / "package-dist.json")
    if published.get("name") != expected["name"]:
        raise RuntimeError("TypeScript model published manifest has the wrong scoped name")
    config = load_json(args.config)
    commands = (
        assembly_commands(config, expected["repository"])
        if skip_browser
        else frontend_inventory.commands(config, expected["repository"])
    )
    for command in commands:
        run_command(command, root)
    built = load_json(root / "dist" / "package.json")
    if built.get("name") != expected["name"] or built.get("version") != expected["version"]:
        raise RuntimeError("built TypeScript model package has the wrong identity")
    run_command([
        "npm", "publish", "./dist", "--tag", "dev",
        "--registry", plan["registry"], "--loglevel=notice",
    ], root)
    verified = verify_record(plan["registry"], expected)
    record_library_completion(args.state, "model", plan, expected, verified)
    print(f"Published train model: {expected['name']}@{expected['version']}")


def publish_cee(args: argparse.Namespace) -> None:
    plan = load_json(args.state / "npm" / "trains" / f"{validate_train(args.version)}.json")
    expected = plan["cee"]
    # CEE completion is evidence for the whole model -> CEE edge, including on resume.
    verify_record(plan["registry"], plan["model"])
    if existing_verified_package(plan["registry"], expected):
        verified = verify_record(plan["registry"], expected)
        record_library_completion(args.state, "cee", plan, expected, verified)
        return
    source, _ = source_manifest(args.state, args.version)
    root, revision = repository_root(args.workspace, source, expected["repository"])
    if revision != expected["revision"]:
        raise RuntimeError("CEE plan and source manifest disagree")
    assert_clean_repository(root, "CEE")
    stamp_package_version(root, expected["version"])
    config = load_json(args.config)
    wire_components(args, plan, expected['repository'])
    dependency = config["cee"]["modelDependency"]
    for consumer in expected["modelConsumers"]:
        consumer_root = (root / consumer["manifest"]).parent
        install_exact_alias(
            consumer_root, dependency, plan["model"]["name"], plan["model"]["version"],
        )
        require_exact_alias(
            root / consumer["manifest"], root / consumer["lock"], dependency,
            plan["model"]["name"], plan["model"]["version"],
        )
    environment = os.environ.copy()
    environment.update({variable: str(getattr(args, 'workers', 4)) for variable in
                        ('CEDAR_TEST_WORKERS', 'VITEST_MAX_WORKERS', 'NG_BUILD_MAX_WORKERS')})
    for command in frontend_inventory.commands(config, expected['repository']):
        run_command(command, root, environment)
    run_command(['npm', 'run', 'audit:prod'], root)
    staged = root / "dist-npm" / "cedar-embeddable-editor"
    built = load_json(staged / "package.json")
    if built.get("name") != expected["name"] or built.get("version") != expected["version"]:
        raise RuntimeError("built CEE package has the wrong train identity")
    run_command([
        "npm", "publish", str(staged), "--tag", "dev",
        "--registry", plan["registry"], "--loglevel=notice",
    ], root)
    verified = verify_record(plan["registry"], expected)
    record_library_completion(args.state, "cee", plan, expected, verified)
    print(f"Published train CEE: {expected['name']}@{expected['version']}")


def path_sha256(path: Path) -> str:
    if path.is_file():
        return sha256_bytes(path.read_bytes())
    if not path.is_dir():
        raise RuntimeError(f"prepared package input is missing: {path}")
    digest = hashlib.sha256()
    for child in sorted(item for item in path.rglob("*") if item.is_file()):
        relative = child.relative_to(path).as_posix()
        if any(part in {".git", "node_modules"} for part in child.relative_to(path).parts):
            continue
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(child.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def replace_prepared_dist(source: Path, destination: Path) -> None:
    if not source.is_dir() or not destination.is_dir():
        raise RuntimeError(f"cannot stage frontend build from {source} to {destination}")
    preserved = {"package.json", "package-lock.json", "README.md", "license.txt"}
    for child in destination.iterdir():
        if child.name in preserved:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    for child in source.iterdir():
        target = destination / child.name
        if child.is_dir():
            shutil.copytree(child, target)
        else:
            shutil.copy2(child, target)


def wire_components(args, plan, repository):
    """Resolve shared components from this train, never from the checkout's old pins."""
    changes = []
    for component in plan.get('components', []):
        for consumer in component['consumers']:
            if consumer['repository'] != repository:
                continue
            verify_record(plan['registry'], component)
            root = args.workspace / repository
            install_exact_alias((root / consumer['manifest']).parent, consumer['dependency'],
                                component['name'], component['version'])
            require_exact_alias(root / consumer['manifest'], root / consumer['lock'],
                                consumer['dependency'], component['name'], component['version'])
            changes.extend([consumer['manifest'], consumer['lock']])
    return changes


def wire_model(args, plan, repository, config):
    """Resolve the model library from this train in a repository that follows it.

    Shared components and applications alike are verified against the model this train built,
    and the release pins that same model, from the retained registry, wherever this wired it.
    CEE is wired separately when it publishes, and the release pins the public CEE instead.
    """
    changes = []
    if repository == config.get('cee', {}).get('repository'):
        return changes
    for followed in config.get('components', []):
        if followed.get('repository') != plan['model']['repository']:
            continue
        for consumer in followed['consumers']:
            if consumer['repository'] != repository:
                continue
            verify_record(plan['registry'], plan['model'])
            root = args.workspace / repository
            install_exact_alias((root / consumer['manifest']).parent, consumer['dependency'],
                                plan['model']['name'], plan['model']['version'])
            require_exact_alias(root / consumer['manifest'], root / consumer['lock'],
                                consumer['dependency'], plan['model']['name'], plan['model']['version'])
            changes.extend([consumer['manifest'], consumer['lock']])
    return changes


def verification_environment(config, plan, repository, workspace, directory='.', *,
                             include_integration=True):
    row = next(r for r in frontend_inventory.surfaces(config) if (r['repository'],r['directory']) == (repository,directory))
    environment = dict(os.environ)
    for key, value in row.get('verificationDefaults', {}).items():
        environment.setdefault(key, value)
    environment['CEDAR_VERSION'] = plan['version']
    environment['CEDAR_VERSION_MODIFIER'] = ''
    if not include_integration:
        return environment
    packages = [plan.get('cee', {}), *plan.get('components', [])]
    for item in row.get('integrationInputs', []):
        package = next((p for p in packages if p.get('repository') == item['repository']), None)
        if package is None:
            raise RuntimeError(f"Missing integration package {item['repository']}")
        verified = verify_record(plan['registry'], package)
        content = fetch(verified['tarball'])
        if sha256_bytes(content) != verified['tarballSha256']:
            raise RuntimeError('Integration tarball changed after verification')
        target = workspace / '.frontend-checks' / verified['tarballSha256'] / item['bundle']
        target.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(content), mode='r:gz') as archive:
            member = archive.getmember('package/' + item['bundle'])
            if not member.isfile():
                raise RuntimeError('Integration bundle must be a regular file')
            # Independent consumers may stage the same content-addressed bundle. Readers
            # must see complete bytes even while another repository stages its copy.
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as staged:
                staged.write(archive.extractfile(member).read())
            Path(staged.name).replace(target)
        environment[item['variable']] = str(target.resolve())
    return environment


def publish_component(args, plan, component, *, skip_browser_tests=False):
    if existing_verified_package(plan['registry'], component):
        verify_record(plan['registry'], component)
        return
    source, _ = source_manifest(args.state, args.version)
    root, revision = repository_root(args.workspace, source, component['repository'])
    if revision != component['revision']:
        raise RuntimeError('Component revision differs from train plan')
    assert_clean_repository(root, component['repository'])
    stamp_package_version(root, component['version'])
    wire_components(args, plan, component['repository'])
    config = load_json(args.config)
    wire_model(args, plan, component['repository'], config)
    skip = skip_browser_tests or bool(getattr(args, 'skip_browser_tests', False))
    staged = verify_component_package(config, plan, component, root, args.workspace,
                                      getattr(args, 'workers', 4),
                                      skip_browser_tests=skip)
    run_command(['npm', 'publish', str(staged), '--tag', 'dev', '--registry', plan['registry']], root)
    verify_record(plan['registry'], component)


def publish_cevcd(args: argparse.Namespace) -> None:
    """Publish the token-dependent CEVCD package independently of the CEE gate."""
    plan = load_json(args.state / "npm" / "trains" / f"{validate_train(args.version)}.json")
    cevcd = next(component for component in plan['components'] if component['id'] == 'cevcd')
    if getattr(args, 'skip_browser_tests', False):
        publish_component(args, plan, cevcd, skip_browser_tests=True)
    else:
        publish_component(args, plan, cevcd)
    verified = verify_record(plan['registry'], cevcd)
    record_library_completion(args.state, 'cevcd', plan, cevcd, verified)


def verify_component_package(config, plan, component, root, workspace, workers=4, *,
                             skip_browser_tests=False):
    staged = root / component['stagedPackage']
    reuse = component.get('verificationBuildsPackage', False)
    if reuse:
        resolved = staged.resolve()
        if resolved == root.resolve() or not resolved.is_relative_to(root.resolve()):
            raise RuntimeError('Verification output must be a directory inside the component checkout')
        if staged.exists():
            shutil.rmtree(staged)
    environment = (
        verification_environment(config, plan, component['repository'], workspace, include_integration=False)
        if skip_browser_tests
        else verification_environment(config, plan, component['repository'], workspace)
    )
    for variable in ('CEDAR_TEST_WORKERS', 'VITEST_MAX_WORKERS', 'NG_BUILD_MAX_WORKERS'):
        environment[variable] = str(workers)
    if skip_browser_tests:
        assembly = assembly_commands(config, component['repository'])
        for command in assembly:
            run_command(command, root, environment)
        if component['distCommand'] not in assembly:
            run_command(component['distCommand'], root, environment)
    else:
        for command in frontend_inventory.commands(config, component['repository']):
            run_command(command, root, environment)
        if not reuse:
            run_command(component['distCommand'], root, environment)
    built = load_json(staged / 'package.json')
    if built.get('name') != component['name'] or built.get('version') != component['version']:
        raise RuntimeError('Built component does not have its train identity')
    return staged


def verify_surfaces(config, plan, workspace, jobs=2, workers=4, *, repositories=None,
                    skip_browser_tests=False):
    if not 1 <= jobs <= 4 or not 1 <= workers <= 16:
        raise ValueError("Frontend jobs must be 1–4 and workers 1–16")
    groups = {}
    # Resolve/stage integration tarballs before starting readers: distinct
    # consumers can name the same shared content-addressed bundle path.
    for surface in frontend_inventory.surfaces(config):
        if not surface.get('release') or (repositories is not None and surface['repository'] not in repositories):
            continue
        repository, directory = surface['repository'], surface['directory']
        environment = (
            verification_environment(config, plan, repository, workspace, directory, include_integration=False)
            if skip_browser_tests
            else verification_environment(config, plan, repository, workspace, directory)
        )
        for variable in ('CEDAR_TEST_WORKERS', 'VITEST_MAX_WORKERS', 'NG_BUILD_MAX_WORKERS'):
            environment[variable] = str(workers)
        groups.setdefault(repository, []).append((surface, environment))

    def verify_group(group):
        started = time.monotonic()
        for surface, environment in group:
            repository, directory = surface['repository'], surface['directory']
            commands = (
                assembly_commands(config, repository, directory)
                if skip_browser_tests
                else frontend_inventory.commands(config, repository, directory)
            )
            for command in commands:
                run_command(command, workspace / repository / directory, environment)
        print(f"Frontend {repository}: {time.monotonic() - started:.2f}s", flush=True)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(verify_group, group) for group in groups.values()]
        try:
            for future in futures:
                future.result()
        except BaseException:
            for future in futures:
                future.cancel()
            raise


def verified_output_paths(frontend, workspace):
    build = frontend['preparedBuild']
    root = (workspace / frontend['repository']).resolve()
    paths = [build['output']] if build.get('output') else build.get('overlayPaths', [])
    if not paths:
        raise ValueError('Verified production build has no output paths')
    outputs = []
    for relative in paths:
        target = root / relative
        if target.is_symlink() or target.resolve() == root or not target.resolve().is_relative_to(root):
            raise ValueError('Verified production output must be a directory inside its repository')
        outputs.append(target)
    return outputs


def clear_verified_outputs(frontends, workspace, config):
    """A passing check must produce fresh output; committed/stale dist is never evidence."""
    for frontend in frontends:
        build = frontend.get('preparedBuild', {})
        command = build.get('verifiedBuildCommand')
        if not command:
            continue
        recipe = frontend_inventory.commands(config, frontend['repository'], build['directory'])
        if build.get('commands') or command not in recipe:
            raise ValueError('Verified production build is missing from its verification recipe')
        for output in verified_output_paths(frontend, workspace):
            if output.exists():
                shutil.rmtree(output)


def build_prepared_frontends(frontends, workspace, jobs=2, workers=4):
    """Build independent repositories concurrently; leave evidence to the coordinator."""
    if not 1 <= jobs <= 4 or not 1 <= workers <= 16:
        raise ValueError("Frontend jobs must be 1–4 and workers 1–16")
    groups = {}
    for frontend in frontends:
        if frontend.get('preparedBuild'):
            groups.setdefault(frontend['repository'], []).append(frontend)
    environment = dict(os.environ)
    environment.update({key: str(workers) for key in
                        ('CEDAR_TEST_WORKERS', 'VITEST_MAX_WORKERS', 'NG_BUILD_MAX_WORKERS')})

    def build_group(group):
        started = time.monotonic()
        for frontend in group:
            build = frontend['preparedBuild']
            if build.get('verifiedBuildCommand'):
                for output in verified_output_paths(frontend, workspace):
                    if not output.is_dir() or not any(output.iterdir()):
                        raise RuntimeError(f'Verification did not produce production output: {output}')
                continue
            root = workspace / frontend['repository'] / build['directory']
            for command in build['commands']:
                run_command(command, root, environment)
        print(f"Prepared {group[0]['repository']}: {time.monotonic() - started:.2f}s", flush=True)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(build_group, group) for group in groups.values()]
        try:
            for future in futures:
                future.result()
        except BaseException:
            for future in futures:
                future.cancel()
            raise


def prepare_dependency_graph(dependencies, prepare, jobs):
    """Schedule independent repositories, stopping new work on failure before recording evidence."""
    # Reject a cycle before starting anything that can publish a package.
    remaining, reachable = set(dependencies), set()
    while remaining:
        ready = {name for name in remaining if dependencies[name] <= reachable}
        if not ready:
            raise ValueError('Frontend preparation dependencies contain a cycle or unknown producer')
        remaining -= ready
        reachable |= ready
    pending, results = dict(dependencies), {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        active = {}
        try:
            while pending or active:
                for name in list(pending):
                    if len(active) == jobs:
                        break
                    if pending[name] <= results.keys():
                        active[pool.submit(prepare, name)] = name
                        del pending[name]
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                # Observe every settled failure before scheduling another repository.
                completed = [(active[future], future.result()) for future in done]
                for future in done:
                    del active[future]
                results.update(completed)
        except BaseException:
            for future in active:
                future.cancel()
            raise
    return results


def prepare_repository(args, plan, config, repository):
    components = {c['repository']: c for c in plan.get('components', [])}
    source, _ = source_manifest(args.state, args.version)
    workers = getattr(args, 'workers', 4)
    if repository in components:
        publish_component(args, plan, components[repository])
        return {}, []
    frontends = [f for f in plan['frontends'] if f['repository'] == repository]
    changed = wire_components(args, plan, repository)
    changed += wire_model(args, plan, repository, config)
    overlays = {f['id']: list(changed) for f in frontends}
    wiring = []
    for consumer in plan['ceeConsumers']:
        if consumer['repository'] != repository:
            continue
        repository_root(args.workspace, source, repository)
        manifest_path = args.workspace / repository / consumer['manifest']
        lock_path = args.workspace / repository / consumer['lock']
        install_exact_alias(manifest_path.parent, 'cedar-embeddable-editor',
                            plan['cee']['name'], plan['cee']['version'])
        require_exact_alias(manifest_path, lock_path, 'cedar-embeddable-editor',
                            plan['cee']['name'], plan['cee']['version'])
        wiring.append({**consumer, 'manifestSha256': path_sha256(manifest_path),
                       'lockSha256': path_sha256(lock_path)})
        if consumer.get('publishedFrontend'):
            overlays.setdefault(consumer['publishedFrontend'], []).extend([
                consumer['manifest'], consumer['lock']])
    # Each repository has exclusive ownership of its installs and outputs. Only its own
    # producers block it; unrelated applications can run while the designer is tested.
    clear_verified_outputs(frontends, args.workspace, config)
    verify_surfaces(
        config, plan, args.workspace, 1, workers,
        repositories={repository},
        skip_browser_tests=bool(getattr(args, 'skip_browser_tests', False)),
    )
    build_prepared_frontends(frontends, args.workspace, 1, workers)
    return overlays, wiring


def prepare_frontends(args: argparse.Namespace) -> None:
    version = validate_train(args.version)
    plan_path = args.state / "npm" / "trains" / f"{version}.json"
    plan = load_json(plan_path)
    verify_record(plan["registry"], plan["cee"])
    source, _ = source_manifest(args.state, version)
    config = load_json(args.config)
    frontend_inventory.validate(config)
    jobs, workers = getattr(args, 'jobs', 2), getattr(args, 'workers', 4)
    if not 1 <= jobs <= 4 or not 1 <= workers <= 16:
        raise ValueError("Frontend jobs must be 1–4 and workers 1–16")
    components = {component['repository']: component for component in plan.get('components', [])}
    repositories = list(dict.fromkeys(
        [f['repository'] for f in plan['frontends']]
        + [c['repository'] for c in plan.get('additionalCeeConsumers', [])]
        + [c['repository'] for c in plan['ceeConsumers']]
        + [s['repository'] for s in frontend_inventory.surfaces(config) if s.get('release')]))
    if set(components) & set(repositories):
        raise ValueError('A train repository cannot be both a component and a frontend')
    dependencies = {repository: set() for repository in [*components, *repositories]}
    for producer, component in components.items():
        for consumer in component.get('consumers', []):
            repository = consumer['repository']
            if repository in dependencies and repository != producer:
                dependencies[repository].add(producer)
    for surface in frontend_inventory.surfaces(config):
        for item in surface.get('integrationInputs', []):
            if surface['repository'] in dependencies and item['repository'] in dependencies:
                dependencies[surface['repository']].add(item['repository'])

    verified = {}
    if getattr(args, 'verified_consumers', None):
        from frontend_train_shards import restore_consumers
        verified = restore_consumers(args, plan, config)
    if getattr(args, 'verified_host', None):
        from frontend_train_shards import HOST, restore_host
        verified[HOST] = restore_host(args, plan)

    def prepare_one(repository):
        if repository in verified:
            return verified[repository]
        if repository == 'cedar-workspace' and getattr(args, 'verified_workspace', None):
            from frontend_train_shards import restore_workspace
            return restore_workspace(args, plan)
        return prepare_repository(args, plan, config, repository)

    results = prepare_dependency_graph(dependencies, prepare_one, jobs)
    by_frontend = {}
    consumer_records = {}
    for overlays, records in results.values():
        by_frontend.update(overlays)
        consumer_records.update({(r['repository'], r['manifest']): r for r in records})
    wiring = [consumer_records[(c['repository'], c['manifest'])] for c in plan['ceeConsumers']]
    builds = []
    for frontend in plan["frontends"]:
        build = frontend.get("preparedBuild")
        if not build:
            continue
        root = args.workspace / frontend["repository"]
        if build.get("output"):
            output = root / build["output"]
            destination = root / frontend["packagePath"]
            replace_prepared_dist(output, destination)
            by_frontend[frontend["id"]] = [frontend["packagePath"]]
            builds.append({
                "frontend": frontend["id"],
                "repository": frontend["repository"],
                "output": frontend["packagePath"],
                "sha256": path_sha256(destination),
            })
            continue
        # The package is the repository, so the build adds directories to what the archive
        # already carries. Replacing the package path would delete the repository, and the
        # manifests this run just wired are among the paths that have to survive, so these
        # join the overlays rather than displacing them.
        for relative in build["overlayPaths"]:
            staged = root / relative
            if not staged.is_dir():
                raise RuntimeError(
                    f"prepared build for {frontend['id']} did not produce {relative}")
            by_frontend.setdefault(frontend["id"], []).append(relative)
            builds.append({
                "frontend": frontend["id"],
                "repository": frontend["repository"],
                "output": relative,
                "sha256": path_sha256(staged),
            })

    overlays = {
        frontend["id"]: sorted(set(by_frontend.get(frontend["id"], [])))
        for frontend in plan["frontends"]
    }
    evidence = {
        "preparedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "ceeVersion": plan["cee"]["version"],
        "consumers": wiring,
        "componentConsumers": [
            {**consumer, 'name': component['name'], 'version': component['version'],
             'manifestSha256': path_sha256(args.workspace / consumer['repository'] / consumer['manifest']),
             'lockSha256': path_sha256(args.workspace / consumer['repository'] / consumer['lock'])}
            for component in plan.get('components', []) for consumer in component['consumers']
            if consumer['repository'] in {f['repository'] for f in plan['frontends']}
        ],
        "builds": builds,
        "overlays": overlays,
    }
    existing = plan.get("frontendPreparation")
    if existing:
        comparable_existing = {k: v for k, v in existing.items() if k != "preparedAt"}
        comparable_evidence = {k: v for k, v in evidence.items() if k != "preparedAt"}
        if comparable_existing != comparable_evidence:
            raise RuntimeError("prepared frontend wiring differs from the recorded npm plan")
        print(f"Frontend wiring for {version} matches the recorded preparation.")
        return
    plan["frontendPreparation"] = evidence
    write_json(plan_path, plan)
    print(f"Prepared and recorded {len(wiring)} exact CEE consumer locks.")


def verify_frontend_preparation(plan: dict, workspace: Path) -> None:
    preparation = plan.get("frontendPreparation")
    if not isinstance(preparation, dict) or preparation.get("ceeVersion") != plan["cee"]["version"]:
        raise RuntimeError("frontends have not been prepared against the train CEE")
    for consumer in [*preparation.get("consumers", []), *preparation.get('componentConsumers', [])]:
        root = workspace / consumer["repository"]
        if path_sha256(root / consumer["manifest"]) != consumer["manifestSha256"]:
            raise RuntimeError(f"prepared manifest changed for {consumer['repository']}")
        if path_sha256(root / consumer["lock"]) != consumer["lockSha256"]:
            raise RuntimeError(f"prepared lock changed for {consumer['repository']}")
    for build in preparation.get("builds", []):
        if path_sha256(workspace / build["repository"] / build["output"]) != build["sha256"]:
            raise RuntimeError(f"prepared build changed for {build['repository']}")


def publish_frontends(args: argparse.Namespace) -> None:
    plan = load_json(args.state / "npm" / "trains" / f"{validate_train(args.version)}.json")
    registry = plan["registry"]
    verify_frontend_preparation(plan, args.workspace)
    for library in (plan["model"], plan["cee"]):
        verify_record(registry, library)
        print(f"Verified train-published library: {library['name']}@{library['version']}")
    helper = ROOT / "publish-frontend-package.sh"
    environment = os.environ.copy()
    environment["CEDAR_HOME"] = str(args.workspace)
    overlays = plan["frontendPreparation"]["overlays"]
    for frontend in plan["frontends"]:
        existing = registry_record(registry, frontend["name"], frontend["version"])
        if existing is not None:
            if existing.get("gitHead") != frontend["revision"]:
                raise RuntimeError(
                    f"{frontend['name']}@{frontend['version']} exists with a different gitHead"
                )
            print(f"Frontend already exists: {frontend['name']}@{frontend['version']}")
            continue
        package_environment = dict(environment)
        package_environment["CEDAR_TRAIN_PACKAGE_VERSION"] = frontend["version"]
        package_environment["CEDAR_TRAIN_OVERLAY_PATHS"] = ":".join(overlays[frontend["id"]])
        subprocess.run([str(helper), frontend["id"]], env=package_environment, check=True)


def retain_package(registry: str, verified: dict) -> dict:
    """Copy one verified train tarball, byte for byte, into the registry no cleanup touches.

    Nexus removes a prerelease from the train registry three days after upload, and a release
    pins the shared components its train built. The copy keeps the version and the bytes, so a
    release lockfile can name the integrity the train verified at an address that lasts.
    """
    identity = f"{verified['name']}@{verified['version']}"
    if registry_record(registry, verified["name"], verified["version"]) is None:
        content = fetch(verified["tarball"])
        if sha256_bytes(content) != verified["tarballSha256"]:
            raise RuntimeError(f"{identity} tarball changed after verification")
        with tempfile.TemporaryDirectory() as directory:
            tarball = Path(directory) / "package.tgz"
            tarball.write_bytes(content)
            # npm refuses a prerelease without an explicit tag. The tag is never resolved: every
            # consumer pins the exact version.
            command = [
                "npm", "publish", str(tarball), "--tag", "train",
                "--registry", registry, "--loglevel=notice",
            ]
            # npm publishes a scoped package to its scope's registry, which the train's npmrc
            # maps to the train registry, and ignores --registry. Only a scope override
            # reaches the retained one.
            if verified["name"].startswith("@"):
                scope = verified["name"].split("/", 1)[0]
                command.append(f"--{scope}:registry={registry}")
            run_command(command, Path(directory))
    retained = verify_record(registry, {"name": verified["name"], "version": verified["version"]})
    if (retained["integrity"], retained["tarballSha256"]) != (
        verified["integrity"], verified["tarballSha256"]
    ):
        raise RuntimeError(f"retained {identity} differs from the tarball the train verified")
    for field in ("repository", "revision"):
        if verified.get(field):
            retained[field] = verified[field]
    print(f"Retained {identity} in {registry}")
    return retained


def complete(args: argparse.Namespace) -> None:
    version = validate_train(args.version)
    plan_path = args.state / "npm" / "trains" / f"{version}.json"
    if not plan_path.exists():
        raise RuntimeError(f"npm train {version} has no recorded plan")
    plan_content = plan_path.read_bytes()
    plan = json.loads(plan_content)
    verified = []
    for expected in (plan["model"], plan["cee"], *plan.get('components', []), *plan["frontends"]):
        verified.append(verify_record(plan["registry"], expected))
    for expected in plan.get("runtimePackages", []):
        verified.append(verify_record(expected["registry"], expected))
    # Only the shared components, and the model this train built everything against, are retained:
    # a release pins them, while it pins the public CEE and publishes the frontends again under its
    # own version. The model is retained because every component and application that follows it
    # keeps this train's model in its lockfile.
    retained_registry = plan.get("retainedRegistry")
    components = {(item["name"], item["version"]) for item in plan.get("components", [])}
    components.add((plan["model"]["name"], plan["model"]["version"]))
    retained = [
        retain_package(retained_registry, record) for record in verified
        if retained_registry and (record["name"], record["version"]) in components
    ]
    completed_at = dt.datetime.now(dt.timezone.utc).isoformat()
    completion = {
        "schemaVersion": 1,
        "version": version,
        "completedAt": completed_at,
        "plan": f"npm/trains/{version}.json",
        "planSha256": sha256_bytes(plan_content),
        "sourceManifestSha256": plan["sourceManifestSha256"],
        "dockerInputs": plan["dockerInputs"],
        "packages": verified,
    }
    if retained_registry:
        completion["retainedRegistry"] = retained_registry
        completion["retainedPackages"] = retained
    write_json(args.state / "npm" / "completed" / f"{version}.json", completion)
    current_path = args.state / "npm" / "current.json"
    current = load_json(current_path) if current_path.exists() else None
    if current is None or train_key(version) > train_key(current["version"]):
        write_json(current_path, {
            "schemaVersion": 1, "version": version, "completedAt": completed_at,
            "plan": f"npm/trains/{version}.json",
            "completion": f"npm/completed/{version}.json",
            "planSha256": completion["planSha256"],
        })
    print(f"npm train {version} is complete with {len(verified)} verified tarballs.")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    commands = result.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("record-plan")
    plan.add_argument("--version", required=True)
    plan.add_argument("--workspace", type=Path, required=True)
    plan.add_argument("--state", type=Path, required=True)
    plan.set_defaults(handler=record_plan)
    model = commands.add_parser("publish-model")
    model.add_argument("--version", required=True)
    model.add_argument("--workspace", type=Path, required=True)
    model.add_argument("--state", type=Path, required=True)
    model.add_argument("--skip-browser-tests", action="store_true")
    model.add_argument("--skip-tokens-browser-tests", action=argparse.BooleanOptionalAction, default=None)
    model.set_defaults(handler=publish_model)
    cee = commands.add_parser("publish-cee")
    cee.add_argument("--version", required=True)
    cee.add_argument("--workspace", type=Path, required=True)
    cee.add_argument("--state", type=Path, required=True)
    cee.add_argument("--workers", type=int, choices=range(1, 17), default=4)
    cee.set_defaults(handler=publish_cee)
    cevcd = commands.add_parser("publish-cevcd")
    cevcd.add_argument("--version", required=True)
    cevcd.add_argument("--workspace", type=Path, required=True)
    cevcd.add_argument("--state", type=Path, required=True)
    cevcd.add_argument("--workers", type=int, choices=range(1, 17), default=4)
    cevcd.add_argument("--skip-browser-tests", action="store_true")
    cevcd.set_defaults(handler=publish_cevcd)
    prepare = commands.add_parser("prepare-frontends")
    prepare.add_argument("--version", required=True)
    prepare.add_argument("--workspace", type=Path, required=True)
    prepare.add_argument("--state", type=Path, required=True)
    prepare.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    prepare.add_argument("--workers", type=int, choices=range(1, 17), default=4)
    prepare.add_argument("--verified-workspace", type=Path)
    prepare.add_argument("--workspace-results", type=Path)
    prepare.add_argument("--verified-consumers", type=Path)
    prepare.add_argument("--verified-host", type=Path)
    prepare.add_argument("--host-results", type=Path)
    prepare.add_argument("--skip-browser-tests", action="store_true")
    prepare.add_argument("--skip-workspace-browser-tests", action=argparse.BooleanOptionalAction, default=None)
    prepare.add_argument("--skip-host-browser-tests", action=argparse.BooleanOptionalAction, default=None)
    prepare.set_defaults(handler=prepare_frontends)
    publish = commands.add_parser("publish-frontends")
    publish.add_argument("--version", required=True)
    publish.add_argument("--workspace", type=Path, required=True)
    publish.add_argument("--state", type=Path, required=True)
    publish.set_defaults(handler=publish_frontends)
    finish = commands.add_parser("complete")
    finish.add_argument("--version", required=True)
    finish.add_argument("--state", type=Path, required=True)
    finish.set_defaults(handler=complete)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        args.handler(args)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError,
            urllib.error.URLError, subprocess.CalledProcessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
