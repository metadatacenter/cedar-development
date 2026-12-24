#!/usr/bin/env python3
"""Property-based OpenAPI fuzzing against CEDAR's eleven microservices using Schemathesis.

Reads each service's committed OpenAPI specification
(``<service>/<service>-application/src/main/resources/assets/swagger-api/swagger.yaml``)
and exercises it against the running local or Docker stack.

Safety defaults:
- Read-only methods (GET, HEAD, OPTIONS) by default; mutating HTTP methods require
  ``--include-mutations`` explicitly so a routine fuzz pass cannot destroy developer state.
- Credentials come only from ``--api-key-file`` and ``--artifact-service-key-file`` (never CLI
  arguments or persisted reports).
- The artifact server answers its business routes only to an internal caller, which proves itself
  with the installation's artifact service key. Without ``--artifact-service-key-file`` those routes
  answer 401 and the pass reaches none of their logic.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Optional


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    repo: str
    app_module: str
    default_port: int
    env_base_var: str

    def spec_path(self, cedar_home: Path) -> Path:
        return (
            cedar_home
            / self.repo
            / self.app_module
            / "src"
            / "main"
            / "resources"
            / "assets"
            / "swagger-api"
            / "swagger.yaml"
        )

    def default_base_url(self, env: dict[str, str]) -> str:
        return env.get(self.env_base_var, f"http://127.0.0.1:{self.default_port}").rstrip("/")


SERVICES: tuple[ServiceSpec, ...] = (
    ServiceSpec("artifact", "cedar-artifact-server", "cedar-artifact-server-application", 9001, "CEDAR_ARTIFACT_BASE"),
    ServiceSpec("repo", "cedar-repo-server", "cedar-repo-server-application", 9002, "CEDAR_REPO_BASE"),
    ServiceSpec("terminology", "cedar-terminology-server", "cedar-terminology-server-application", 9004, "CEDAR_TERMINOLOGY_BASE"),
    ServiceSpec("user", "cedar-user-server", "cedar-user-server-application", 9005, "CEDAR_USER_BASE"),
    ServiceSpec("resource", "cedar-resource-server", "cedar-resource-server-application", 9007, "CEDAR_RESOURCE_BASE"),
    ServiceSpec("group", "cedar-group-server", "cedar-group-server-application", 9009, "CEDAR_GROUP_BASE"),
    ServiceSpec("worker", "cedar-worker-server", "cedar-worker-server-application", 9011, "CEDAR_WORKER_BASE"),
    ServiceSpec("messaging", "cedar-messaging-server", "cedar-messaging-server-application", 9012, "CEDAR_MESSAGING_BASE"),
    ServiceSpec("openview", "cedar-openview-server", "cedar-openview-server-application", 9013, "CEDAR_OPENVIEW_BASE"),
    ServiceSpec("monitor", "cedar-monitor-server", "cedar-monitor-server-application", 9014, "CEDAR_MONITOR_BASE"),
    ServiceSpec("bridge", "cedar-bridge-server", "cedar-bridge-server-application", 9015, "CEDAR_BRIDGE_BASE"),
)

SERVICE_BY_NAME: dict[str, ServiceSpec] = {s.name: s for s in SERVICES}
READ_ONLY_METHODS = ("GET", "HEAD", "OPTIONS")
ALL_METHODS = ("GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE")
DEFAULT_CHECKS = "not_a_server_error,response_schema_conformance"
DEFAULT_MUTATION_PHASES = "examples,coverage,fuzzing,stateful"
PINNED_SCHEMATHESIS_VERSION = "4.35.3"
BIOPORTAL_EXCLUDE_REGEX = r"^/bioportal(/|$)"
ARTIFACT_SERVICE_HEADER = "X-CEDAR-Artifact-Service-Key"
# The file `cedarcli env artifact-key init` writes, and the key form it accepts.
ARTIFACT_SERVICE_KEY_LINE = re.compile(r'export CEDAR_ARTIFACT_SERVICE_API_KEY="([A-Za-z0-9_-]{43})"')


def resolve_runner(preferred: str = "auto") -> list[str]:
    """Return the argv prefix to invoke Schemathesis without adding repo dependencies."""
    if preferred == "schemathesis":
        exe = shutil.which("schemathesis")
        if not exe:
            raise ValueError("schemathesis is not on PATH; install it or use --runner uvx.")
        return [exe]
    if preferred == "uvx":
        uvx = shutil.which("uvx")
        if not uvx:
            raise ValueError("uvx is not on PATH; install uv or schemathesis.")
        return [uvx, "--from", f"schemathesis=={PINNED_SCHEMATHESIS_VERSION}", "schemathesis"]
    if preferred == "auto":
        if exe := shutil.which("schemathesis"):
            return [exe]
        if uvx := shutil.which("uvx"):
            return [uvx, "--from", f"schemathesis=={PINNED_SCHEMATHESIS_VERSION}", "schemathesis"]
        return ["uvx", "--from", f"schemathesis=={PINNED_SCHEMATHESIS_VERSION}", "schemathesis"]
    raise ValueError(f"Unsupported runner {preferred!r}; choose auto, schemathesis, or uvx.")


def select_services(requested: list[str]) -> list[ServiceSpec]:
    if not requested or "all" in requested:
        return list(SERVICES)
    selected: list[ServiceSpec] = []
    for name in requested:
        if name not in SERVICE_BY_NAME:
            valid = ", ".join(SERVICE_BY_NAME)
            raise ValueError(f"Unknown service {name!r}; choose from: all, {valid}")
        spec = SERVICE_BY_NAME[name]
        if spec not in selected:
            selected.append(spec)
    return selected


def build_schemathesis_command(
    runner_prefix: list[str],
    spec_path: Path,
    base_url: str,
    *,
    methods: tuple[str, ...],
    checks: str,
    max_examples: int,
    seed: Optional[int],
    junit_path: Path,
    api_key: Optional[str] = None,
    artifact_service_key: Optional[str] = None,
    tls_verify: bool = True,
    phases: Optional[str] = None,
    exclude_path_regexes: tuple[str, ...] = (),
    mode: Optional[str] = None,
) -> list[str]:
    cmd = [
        *runner_prefix,
        "run",
        str(spec_path),
        "--url",
        base_url,
        "--checks",
        checks,
        "--max-examples",
        str(max_examples),
        "--report-junit-path",
        str(junit_path),
        "--wait-for-schema",
        "5",
    ]
    if phases:
        cmd.extend(["--phases", phases])
    if mode:
        cmd.extend(["--mode", mode])
    for pattern in exclude_path_regexes:
        cmd.extend(["--exclude-path-regex", pattern])
    for method in methods:
        cmd.extend(["--include-method", method])
    if seed is not None:
        cmd.extend(["--seed", str(seed)])
    if not tls_verify:
        cmd.extend(["--tls-verify", "false"])
    if api_key:
        cmd.extend(["-H", f"Authorization: apiKey {api_key}"])
    if artifact_service_key:
        cmd.extend(["-H", f"{ARTIFACT_SERVICE_HEADER}: {artifact_service_key}"])
    return cmd


def redact_command(cmd: list[str]) -> list[str]:
    """Strip every header value before printing or persisting a plan, since each one is a credential."""
    redacted: list[str] = []
    header_follows = False
    for token in cmd:
        if header_follows:
            name = token.split(":", 1)[0]
            redacted.append("Authorization: apiKey <REDACTED>" if name == "Authorization" else f"{name}: <REDACTED>")
            header_follows = False
            continue
        if token == "-H":
            header_follows = True
        redacted.append(token)
    return redacted


def read_api_key(path: Optional[Path]) -> Optional[str]:
    if path is None:
        return None
    key = path.read_text(encoding="utf-8").strip()
    if not key:
        raise ValueError(f"API key file is empty: {path}")
    return key


def read_artifact_service_key(path: Optional[Path]) -> Optional[str]:
    """The current key from the file `cedarcli env artifact-key` manages, never printed."""
    if path is None:
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        match = ARTIFACT_SERVICE_KEY_LINE.fullmatch(line.strip())
        if match:
            return match.group(1)
    raise ValueError(f"No current artifact service key in {path}")


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fuzz CEDAR microservices from their OpenAPI specs with Schemathesis.")
    parser.add_argument("--cedar-home", type=Path, default=Path(os.environ.get("CEDAR_HOME", Path.home() / "CEDAR")))
    parser.add_argument("--service", action="append", default=[], help="Service name (repeatable) or 'all'.")
    parser.add_argument("--base-url", help="Override base URL when targeting a single service.")
    parser.add_argument("--api-key-file", type=Path, help="File holding a CEDAR API key (never logged or printed).")
    parser.add_argument("--artifact-service-key-file", type=Path,
                        help="The installation's artifact service key file, as cedarcli env artifact-key writes it "
                             "under .cedar/secrets; sent only to the artifact server, never logged or printed.")
    parser.add_argument("--include-mutations", action="store_true", help="Also fuzz POST, PUT, PATCH, and DELETE endpoints.")
    parser.add_argument(
        "--phases",
        default=None,
        help="Comma-separated Schemathesis phases (e.g. examples,coverage,fuzzing,stateful). "
        "Defaults to all four phases including stateful when --include-mutations is set.",
    )
    parser.add_argument(
        "--mode",
        choices=("positive", "negative", "all"),
        default=None,
        help="Schemathesis data generation mode (default: Schemathesis default 'all').",
    )
    parser.add_argument("--checks", default=DEFAULT_CHECKS, help="Comma-separated Schemathesis checks (or 'all').")
    parser.add_argument(
        "--exclude-path-regex",
        action="append",
        default=[],
        help="Regex of OpenAPI paths to skip (repeatable; forwarded to Schemathesis --exclude-path-regex).",
    )
    parser.add_argument(
        "--exclude-bioportal",
        action="store_true",
        help="Exclude /bioportal/* proxy routes when fuzzing terminology so only the local store is exercised.",
    )
    parser.add_argument("--max-examples", type=int, default=25, help="Max generated examples per OpenAPI operation.")
    parser.add_argument("--seed", type=int, default=None, help="Reproducible Hypothesis seed.")
    parser.add_argument("--insecure-tls", action="store_true", help="Pass --tls-verify false for local .orgx self-signed certs.")
    parser.add_argument("--runner", choices=("auto", "schemathesis", "uvx"), default="auto")
    parser.add_argument("--output", type=Path, help="Report output directory.")
    parser.add_argument("--plan", action="store_true", help="Print resolved specs and commands as JSON without running.")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    services = select_services(args.service)
    if args.base_url and len(services) != 1:
        print("--base-url can only be used with a single --service.", file=sys.stderr)
        return 2

    methods = ALL_METHODS if args.include_mutations else READ_ONLY_METHODS
    phases = args.phases if args.phases is not None else (DEFAULT_MUTATION_PHASES if args.include_mutations else None)
    api_key = read_api_key(args.api_key_file)
    artifact_service_key = read_artifact_service_key(args.artifact_service_key_file)
    runner_prefix = resolve_runner(args.runner)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = args.output or (args.cedar_home / ".cedar" / "reports" / "openapi-fuzz" / stamp)

    entries = []
    for svc in services:
        spec_path = svc.spec_path(args.cedar_home)
        if not spec_path.is_file():
            print(f"Missing OpenAPI spec for {svc.name}: {spec_path}", file=sys.stderr)
            return 2
        base_url = args.base_url.rstrip("/") if args.base_url else svc.default_base_url(dict(os.environ))
        junit_path = report_dir / f"junit-{svc.name}.xml"
        svc_excludes = list(args.exclude_path_regex)
        if args.exclude_bioportal and svc.name == "terminology" and BIOPORTAL_EXCLUDE_REGEX not in svc_excludes:
            svc_excludes.append(BIOPORTAL_EXCLUDE_REGEX)
        cmd = build_schemathesis_command(
            runner_prefix,
            spec_path,
            base_url,
            methods=methods,
            checks=args.checks,
            max_examples=args.max_examples,
            seed=args.seed,
            junit_path=junit_path,
            api_key=api_key,
            artifact_service_key=artifact_service_key if svc.name == "artifact" else None,
            tls_verify=not args.insecure_tls,
            phases=phases,
            exclude_path_regexes=tuple(svc_excludes),
            mode=args.mode,
        )
        entries.append((svc, spec_path, base_url, junit_path, cmd))

    plan_doc = {
        "cedarHome": str(args.cedar_home),
        "methods": list(methods),
        "phases": phases,
        "checks": args.checks,
        "maxExamples": args.max_examples,
        "seed": args.seed,
        "authenticated": api_key is not None,
        "artifactServiceAuthenticated": artifact_service_key is not None,
        "reportDir": str(report_dir),
        "services": [
            {
                "service": svc.name,
                "spec": str(spec_path),
                "baseUrl": base_url,
                "junit": str(junit_path),
                "command": redact_command(cmd),
            }
            for svc, spec_path, base_url, junit_path, cmd in entries
        ],
    }

    if args.plan:
        print(json.dumps(plan_doc, indent=2))
        return 0

    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "plan.json").write_text(json.dumps(plan_doc, indent=2) + "\n", encoding="utf-8")

    results = []
    overall_rc = 0
    for svc, _spec_path, base_url, junit_path, cmd in entries:
        log_path = report_dir / f"{svc.name}.log"
        print(f"Fuzzing {svc.name} ({base_url}, methods={','.join(methods)})...")
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = subprocess.run(cmd, stdout=log_file, stderr=subprocess.STDOUT, check=False)
        results.append(
            {
                "service": svc.name,
                "baseUrl": base_url,
                "exitCode": proc.returncode,
                "junit": str(junit_path),
                "log": str(log_path),
            }
        )
        print(f"  {svc.name}: exit={proc.returncode} (log: {log_path})")
        if proc.returncode != 0:
            overall_rc = 1

    (report_dir / "summary.json").write_text(json.dumps({"results": results}, indent=2) + "\n", encoding="utf-8")
    print(f"Summary saved to {report_dir / 'summary.json'}")
    return overall_rc


if __name__ == "__main__":
    raise SystemExit(main())
