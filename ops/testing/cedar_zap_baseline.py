#!/usr/bin/env python3
"""OWASP ZAP baseline and NGINX security-header / path-normalization check for CEDAR.

Combines two complementary checks against CEDAR's NGINX edge and frontend routes:
  1. Deterministic HTTP checks verifying required security headers (HSTS, nosniff,
     X-Frame-Options, Referrer-Policy, Permissions-Policy, CSP with frame-ancestors,
     no NGINX version disclosure), blocked dotfiles (/.git/HEAD, /api/.git/HEAD),
     and path-normalization edge cases (/..;/, /%2e%2e/, /api../, closed artifact vhost).
  2. OWASP ZAP passive baseline scan (ghcr.io/zaproxy/zaproxy:stable zap-baseline.py)
     against the browser-facing frontends using ops/testing/zap-baseline-rules.tsv.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
from typing import Optional


DEFAULT_HOST = "metadatacenter.orgx"
DEFAULT_ZAP_IMAGE = "ghcr.io/zaproxy/zaproxy:stable"
DEFAULT_RULES = Path(__file__).resolve().parent / "zap-baseline-rules.tsv"

FRONTEND_VHOSTS: tuple[str, ...] = (
    "workspace",
    "designer",
    "openview",
    "cedar",
    "monitoring",
    "bridging",
    "content",
)

API_VHOSTS: tuple[str, ...] = (
    "resource",
    "user",
    "group",
    "messaging",
    "monitor",
    "bridge",
    "terminology",
    "repo",
    "open",
    "worker",
)

REQUIRED_COMMON_HEADERS: tuple[tuple[str, str], ...] = (
    ("strict-transport-security", "max-age="),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "sameorigin"),
    ("referrer-policy", "strict-origin-when-cross-origin"),
    ("permissions-policy", "camera=()"),
)

REQUIRED_CSP_DIRECTIVES: tuple[str, ...] = (
    "frame-ancestors",
    "object-src",
    "base-uri",
    "form-action",
)

SERVER_VERSION_RE = re.compile(r"nginx/\d", re.IGNORECASE)


@dataclass(frozen=True)
class EdgeCheck:
    id: str
    vhost: str
    path: str
    kind: str  # "frontend-headers", "api-headers", "auth-headers", "dotfile", "path-norm", "artifact-closed"


@dataclass
class EdgeCheckResult:
    id: str
    vhost: str
    path: str
    kind: str
    status: Optional[int]
    passed: bool
    detail: str = ""


def build_edge_checks(frontends: list[str], apis: list[str]) -> list[EdgeCheck]:
    checks: list[EdgeCheck] = []
    for v in frontends:
        checks.append(EdgeCheck(f"headers:frontend:{v}", v, "/", "frontend-headers"))
        checks.append(EdgeCheck(f"dotfile:frontend:{v}:git-head", v, "/.git/HEAD", "dotfile"))
        checks.append(EdgeCheck(f"dotfile:frontend:{v}:git-config", v, "/.git/config", "dotfile"))
        checks.append(EdgeCheck(f"path-norm:frontend:{v}:encoded-dotdot", v, "/%2e%2e/%2e%2e/etc/passwd", "path-norm"))
        checks.append(EdgeCheck(f"path-norm:frontend:{v}:semicolon-dotdot", v, "/..;/etc/passwd", "path-norm"))

    for v in apis:
        checks.append(EdgeCheck(f"headers:api:{v}", v, "/healthcheck", "api-headers"))
        checks.append(EdgeCheck(f"dotfile:api:{v}:swagger-git-head", v, "/api/.git/HEAD", "dotfile"))
        checks.append(EdgeCheck(f"dotfile:api:{v}:swagger-git-config", v, "/api/.git/config", "dotfile"))
        checks.append(EdgeCheck(f"path-norm:api:{v}:api-dotdot", v, "/api../README.md", "path-norm"))
        checks.append(EdgeCheck(f"path-norm:api:{v}:semicolon-dotdot", v, "/..;/healthcheck", "path-norm"))

    checks.append(EdgeCheck("headers:auth", "auth", "/realms/CEDAR/.well-known/openid-configuration", "auth-headers"))
    checks.append(EdgeCheck("artifact:closed:root", "artifact", "/", "artifact-closed"))
    checks.append(EdgeCheck("artifact:closed:healthcheck", "artifact", "/healthcheck", "artifact-closed"))
    checks.append(EdgeCheck("artifact:closed:semicolon-dotdot", "artifact", "/..;/healthcheck", "artifact-closed"))
    checks.append(EdgeCheck("artifact:closed:encoded-dotdot", "artifact", "/%2e%2e/healthcheck", "artifact-closed"))
    return checks


def evaluate_edge_response(check: EdgeCheck, status: int, headers: dict[str, str], body: str) -> EdgeCheckResult:
    problems: list[str] = []
    server_hdr = headers.get("server", "")
    if SERVER_VERSION_RE.search(server_hdr):
        problems.append(f"Server header leaks version: {server_hdr!r}")

    if check.kind in ("frontend-headers", "api-headers"):
        for hdr_name, expected_substr in REQUIRED_COMMON_HEADERS:
            actual = headers.get(hdr_name, "")
            if expected_substr not in actual.lower():
                problems.append(f"missing/weak {hdr_name}: got {actual!r}")
        if check.kind == "frontend-headers":
            csp = headers.get("content-security-policy", "").lower()
            for directive in REQUIRED_CSP_DIRECTIVES:
                if directive not in csp:
                    problems.append(f"CSP missing {directive}: got {csp!r}")
    elif check.kind == "auth-headers":
        for hdr_name in ("strict-transport-security", "x-content-type-options", "x-frame-options"):
            if not headers.get(hdr_name):
                problems.append(f"auth missing {hdr_name}")
    elif check.kind == "dotfile":
        if status == 200 and ("ref:" in body or "[core]" in body):
            problems.append(f"exposed git metadata (HTTP {status})")
        elif status not in (400, 403, 404):
            problems.append(f"dotfile path returned HTTP {status} instead of 400/403/404")
    elif check.kind == "path-norm":
        if status == 200:
            problems.append(f"path-normalization probe unexpectedly returned HTTP 200")
    elif check.kind == "artifact-closed":
        if status not in (400, 403, 404):
            problems.append(f"public artifact vhost returned HTTP {status} instead of 400/403/404")

    return EdgeCheckResult(
        id=check.id,
        vhost=check.vhost,
        path=check.path,
        kind=check.kind,
        status=status,
        passed=not problems,
        detail="; ".join(problems),
    )


def run_edge_checks(
    checks: list[EdgeCheck],
    *,
    host: str,
    connect_host: Optional[str],
    port: int,
    insecure_tls: bool,
    timeout: float = 15.0,
) -> list[EdgeCheckResult]:
    ctx = ssl.create_default_context()
    if insecure_tls:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    results: list[EdgeCheckResult] = []
    for chk in checks:
        fqdn = f"{chk.vhost}.{host}"
        target = connect_host or fqdn
        try:
            conn = http.client.HTTPSConnection(target, port, context=ctx, timeout=timeout)
            conn.request("GET", chk.path, headers={"Host": fqdn})
            resp = conn.getresponse()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            body = resp.read(512).decode("utf-8", errors="replace")
            status = resp.status
            conn.close()
        except Exception as exc:
            results.append(
                EdgeCheckResult(
                    id=chk.id,
                    vhost=chk.vhost,
                    path=chk.path,
                    kind=chk.kind,
                    status=None,
                    passed=False,
                    detail=f"connection error: {exc}",
                )
            )
            continue
        results.append(evaluate_edge_response(chk, status, hdrs, body))
    return results


def build_zap_command(
    *,
    vhost: str,
    host: str,
    port: int,
    report_dir: Path,
    rules_filename: str,
    zap_image: str,
    docker_network: Optional[str],
    add_host_ip: Optional[str],
    all_vhosts: list[str],
    minutes: int,
) -> list[str]:
    cmd = ["docker", "run", "--rm"]
    if docker_network:
        cmd.extend(["--network", docker_network])
    if add_host_ip:
        for v in all_vhosts:
            cmd.extend(["--add-host", f"{v}.{host}:{add_host_ip}"])
    port_suffix = "" if port == 443 else f":{port}"
    target_url = f"https://{vhost}.{host}{port_suffix}/"
    cmd.extend(
        [
            "-v",
            f"{report_dir}:/zap/wrk:rw",
            zap_image,
            "zap-baseline.py",
            "-t",
            target_url,
            "-c",
            rules_filename,
            "-m",
            str(minutes),
            "-I",  # Do not fail on WARN; fail only on FAIL alerts.
            "-J",
            f"zap-{vhost}.json",
            "-w",
            f"zap-{vhost}.md",
        ]
    )
    return cmd


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run OWASP ZAP baseline and NGINX header/path checks for CEDAR.")
    parser.add_argument("--cedar-home", type=Path, default=Path(os.environ.get("CEDAR_HOME", Path.home() / "CEDAR")))
    parser.add_argument("--host", default=os.environ.get("CEDAR_HOST", DEFAULT_HOST))
    parser.add_argument("--connect-host", help="Override TCP connection host for edge checks (SNI/Host stays <vhost>.<host>).")
    parser.add_argument("--port", type=int, default=443, help="HTTPS port (default 443).")
    parser.add_argument("--frontend", action="append", default=[], help="Frontend vhost to scan (repeatable; default all 7).")
    parser.add_argument("--api", action="append", default=[], help="API vhost for header/dotfile checks (repeatable; default all 10).")
    parser.add_argument("--skip-zap", action="store_true", help="Run only deterministic NGINX header/dotfile/path checks.")
    parser.add_argument("--skip-edge", action="store_true", help="Run only OWASP ZAP baseline.")
    parser.add_argument("--zap-image", default=DEFAULT_ZAP_IMAGE)
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    parser.add_argument("--minutes", type=int, default=1, help="Max spider duration in minutes per frontend (default 1).")
    parser.add_argument("--docker-network", help="Docker network for ZAP container (e.g., host or stack network).")
    parser.add_argument("--add-host-ip", default="host-gateway", help="IP/host-gateway for --add-host mappings (empty to disable).")
    parser.add_argument("--insecure-tls", action="store_true", help="Allow local .orgx self-signed certificates.")
    parser.add_argument("--output", type=Path, help="Report output directory.")
    parser.add_argument("--plan", action="store_true", help="Print checks and ZAP commands as JSON without running.")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    frontends = args.frontend or list(FRONTEND_VHOSTS)
    apis = args.api or list(API_VHOSTS)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = args.output or (args.cedar_home / ".cedar" / "reports" / "zap-baseline" / stamp)
    edge_checks = [] if args.skip_edge else build_edge_checks(frontends, apis)
    all_vhosts = sorted(set(frontends) | set(apis) | {"auth", "artifact", "shared"})
    zap_commands = (
        []
        if args.skip_zap
        else [
            {
                "vhost": v,
                "command": build_zap_command(
                    vhost=v,
                    host=args.host,
                    port=args.port,
                    report_dir=report_dir,
                    rules_filename=args.rules.name,
                    zap_image=args.zap_image,
                    docker_network=args.docker_network,
                    add_host_ip=args.add_host_ip or None,
                    all_vhosts=all_vhosts,
                    minutes=args.minutes,
                ),
            }
            for v in frontends
        ]
    )

    plan_doc = {
        "host": args.host,
        "port": args.port,
        "frontends": frontends,
        "apis": apis,
        "rules": str(args.rules),
        "reportDir": str(report_dir),
        "edgeCheckCount": len(edge_checks),
        "zapTargets": [z["vhost"] for z in zap_commands],
        "zapCommands": zap_commands,
    }
    if args.plan:
        print(json.dumps(plan_doc, indent=2))
        return 0

    report_dir.mkdir(parents=True, exist_ok=True)
    if args.rules.is_file():
        shutil.copy2(args.rules, report_dir / args.rules.name)

    edge_results = (
        []
        if args.skip_edge
        else run_edge_checks(
            edge_checks,
            host=args.host,
            connect_host=args.connect_host,
            port=args.port,
            insecure_tls=args.insecure_tls,
        )
    )
    edge_failures = [r for r in edge_results if not r.passed]

    zap_results = []
    for item in zap_commands:
        vhost = item["vhost"]
        cmd = item["command"]
        log_path = report_dir / f"zap-{vhost}.log"
        print(f"Running OWASP ZAP baseline against {vhost}.{args.host}...")
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = subprocess.run(cmd, stdout=log_file, stderr=subprocess.STDOUT, check=False)
        # ZAP returns 0 on clean pass, 2 on WARN (with -I it returns 0 on WARN), 1 on FAIL, 3 on error.
        zap_results.append(
            {
                "vhost": vhost,
                "exitCode": proc.returncode,
                "passed": proc.returncode == 0,
                "log": str(log_path),
                "jsonReport": str(report_dir / f"zap-{vhost}.json"),
                "markdownReport": str(report_dir / f"zap-{vhost}.md"),
            }
        )
        print(f"  {vhost}: exit={proc.returncode} (log: {log_path})")

    summary = {
        "timestamp": stamp,
        "host": args.host,
        "port": args.port,
        "edgeSummary": {
            "total": len(edge_results),
            "passed": len(edge_results) - len(edge_failures),
            "failed": len(edge_failures),
        },
        "edgeFailures": [asdict(r) for r in edge_failures],
        "edgeResults": [asdict(r) for r in edge_results],
        "zapResults": zap_results,
    }
    summary_path = report_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print(
        f"Edge checks: {summary['edgeSummary']['passed']}/{summary['edgeSummary']['total']} passed | "
        f"ZAP scans: {sum(1 for z in zap_results if z['passed'])}/{len(zap_results)} passed"
    )
    for f in edge_failures:
        print(f"  [EDGE FAIL] {f.id} ({f.vhost}{f.path}) status={f.status} :: {f.detail}")
    print(f"Summary saved to {summary_path}")

    all_passed = not edge_failures and all(z["passed"] for z in zap_results)
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
