#!/usr/bin/env python3
"""Supply-chain verification, SBOM, provenance, Trivy gating, and digest signing for Docker trains.

Runs inside `build-train.yml` after `docker_train.py verify` has confirmed all 27 immutable image
digests and before `docker/current.json` advances:
  1. Validates `cedar-docker-build/security/trivy-exceptions.json` (named owner, justification,
     non-expired ISO date).
  2. Generates a CycloneDX JSON SBOM (`os,library`) for every one of the 27 published images.
  3. Runs a Trivy OS + application vulnerability scan gate against each image digest using the
     validated, image-scoped `.trivyignore`.
  4. Emits a SLSA v1.0 in-toto provenance statement mapping every published `image@digest` (and its
     per-arch platform digests) to the train source manifest, `cedar-docker-build` revision,
     resolved external base digests, and SBOM SHA-256s.
  5. Signs every published `repository@digest` with keyless Sigstore (`cosign sign --yes`) when
     GitHub Actions OIDC (`ACTIONS_ID_TOKEN_REQUEST_URL`) is available.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
IN_TOTO_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
SLSA_PROVENANCE_PREDICATE_TYPE = "https://slsa.dev/provenance/v1"


def run(
    arguments: list[str],
    *,
    capture: bool = False,
    check: bool = True,
    environment: dict[str, str] | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess:
    print("+", " ".join(arguments), flush=True)
    result = subprocess.run(
        arguments,
        text=True,
        capture_output=capture,
        check=False,
        env=environment,
        timeout=timeout,
    )
    if check and result.returncode != 0:
        if capture and result.stderr:
            sys.stderr.write(result.stderr)
        raise RuntimeError(
            f"command exited {result.returncode}: {' '.join(arguments)}"
        )
    return result


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def digest_reference(entry: dict) -> str:
    reference = entry["reference"]
    digest = entry["digest"]
    if not DIGEST_RE.fullmatch(digest):
        raise RuntimeError(f"Invalid digest for {entry.get('image')}: {digest!r}")
    repository = reference.rsplit(":", 1)[0]
    return f"{repository}@{digest}"


def _local_image_present(reference: str) -> bool:
    result = run(["docker", "image", "inspect", reference], capture=True, check=False)
    return result.returncode == 0


def _count_trivy_findings(report_path: Path) -> dict[str, int]:
    counts: dict[str, int] = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0, "UNKNOWN": 0}
    if not report_path.is_file():
        return counts
    payload = load_json(report_path)
    for result in payload.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            sev = str(vuln.get("Severity") or "UNKNOWN").upper()
            counts[sev] = counts.get(sev, 0) + 1
    return counts


def gate(args: argparse.Namespace) -> None:
    completion_path = args.state / "docker" / "completed" / f"{args.version}.json"
    if not completion_path.is_file():
        raise RuntimeError(f"Missing Docker completion manifest: {completion_path}")
    completion = load_json(completion_path)
    images = completion.get("images") or []
    if len(images) != 27:
        raise RuntimeError(f"Expected 27 verified train images, found {len(images)}")

    docker_build = args.docker_build
    exceptions_tool = docker_build / "bin" / "trivy_exceptions.py"
    exceptions_file = docker_build / "security" / "trivy-exceptions.json"
    digest_tool = docker_build / "bin" / "report_base_digests.py"

    # 1. Hard gate: validate Trivy vulnerability exception registry (owner, justification, expiry).
    run([sys.executable, str(exceptions_tool), "validate", "--file", str(exceptions_file)])

    output_dir: Path = args.output
    sbom_dir = output_dir / "sboms"
    scan_dir = output_dir / "trivy"
    ignore_dir = output_dir / "trivyignores"
    for directory in (sbom_dir, scan_dir, ignore_dir):
        directory.mkdir(parents=True, exist_ok=True)

    # 2. Capture base-image digest attribution from the exact captured cedar-docker-build tree.
    base_digests_json = output_dir / "base-digests.json"
    base_digests_md = output_dir / "base-digests.md"
    if digest_tool.is_file():
        digest_cmd = [
            sys.executable,
            str(digest_tool),
            "--repo-root",
            str(docker_build),
            "--json-out",
            str(base_digests_json),
            "--markdown-out",
            str(base_digests_md),
        ]
        if args.no_resolve_bases:
            digest_cmd.append("--no-resolve")
        run(digest_cmd)

    # 3. Generate CycloneDX SBOMs and run Trivy OS+application scan gate for all 27 images.
    gate_severities = {s.strip().upper() for s in args.gate_severity.split(",") if s.strip()}
    sbom_records: list[dict] = []
    scan_records: list[dict] = []
    failed_images: list[str] = []

    for entry in images:
        image = entry["image"]
        tag_ref = entry["reference"]
        pinned_ref = digest_reference(entry)
        scan_target = tag_ref if _local_image_present(tag_ref) else pinned_ref
        pulled_temporarily = False
        if not _local_image_present(scan_target):
            run(["docker", "pull", pinned_ref], timeout=600)
            scan_target = pinned_ref
            pulled_temporarily = True

        try:
            ignore_path = ignore_dir / f"{image}.trivyignore"
            run([
                sys.executable,
                str(exceptions_tool),
                "render",
                "--file",
                str(exceptions_file),
                "--image",
                image,
                "--output",
                str(ignore_path),
            ])

            sbom_path = sbom_dir / f"sbom-{image}.cdx.json"
            run([
                "trivy",
                "image",
                "--quiet",
                "--pkg-types",
                "os,library",
                "--format",
                "cyclonedx",
                "--output",
                str(sbom_path),
                scan_target,
            ], timeout=600)
            sbom_sha = sha256_file(sbom_path)

            scan_path = scan_dir / f"trivy-{image}.json"
            run([
                "trivy",
                "image",
                "--quiet",
                "--pkg-types",
                "os,library",
                "--format",
                "json",
                "--severity",
                "HIGH,CRITICAL",
                "--ignore-unfixed",
                "--ignorefile",
                str(ignore_path),
                "--output",
                str(scan_path),
                scan_target,
            ], timeout=600)

            counts = _count_trivy_findings(scan_path)
            blocking = sum(counts.get(sev, 0) for sev in gate_severities)
            passed = blocking == 0
            if not passed:
                failed_images.append(f"{image} ({blocking} fixable {'/'.join(sorted(gate_severities))})")

            sbom_records.append({
                "image": image,
                "reference": pinned_ref,
                "format": "CycloneDX-JSON",
                "path": f"sboms/{sbom_path.name}",
                "sha256": sbom_sha,
            })
            scan_records.append({
                "image": image,
                "reference": pinned_ref,
                "gateSeverity": sorted(gate_severities),
                "ignoreUnfixed": True,
                "counts": counts,
                "passed": passed,
                "report": f"trivy/{scan_path.name}",
            })
        finally:
            if pulled_temporarily:
                run(["docker", "image", "rm", "--force", pinned_ref], check=False, capture=True)

    # 4. Build SLSA v1.0 in-toto provenance statement mapping all 27 published image digests.
    subjects = [
        {
            "name": entry["reference"].rsplit(":", 1)[0],
            "digest": {"sha256": entry["digest"].split(":", 1)[1]},
            "annotations": {
                "cedar.image": entry["image"],
                "cedar.tag": entry["reference"],
                "cedar.platforms": entry.get("platforms") or [entry.get("platform", "linux/amd64")],
            },
        }
        for entry in images
    ]
    provenance = {
        "_type": IN_TOTO_STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": SLSA_PROVENANCE_PREDICATE_TYPE,
        "predicate": {
            "buildDefinition": {
                "buildType": "https://github.com/metadatacenter/cedar-development/build-train/v1",
                "externalParameters": {
                    "trainVersion": args.version,
                    "sourceManifestSha256": completion.get("sourceManifestSha256"),
                    "npmPlanSha256": completion.get("npmPlanSha256"),
                    "frontendManifestSha256": completion.get("frontendManifestSha256"),
                    "backendManifestSha256": completion.get("backendManifestSha256"),
                },
                "resolvedDependencies": [
                    {
                        "uri": "git+https://github.com/metadatacenter/cedar-docker-build",
                        "digest": {"gitCommit": images[0].get("sourceRevision") or ""},
                    }
                ],
            },
            "runDetails": {
                "builder": {
                    "id": os.environ.get(
                        "GITHUB_WORKFLOW_REF",
                        "https://github.com/metadatacenter/cedar-development/.github/workflows/build-train.yml",
                    ),
                },
                "metadata": {
                    "invocationId": (
                        f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
                        f"{os.environ.get('GITHUB_REPOSITORY', 'metadatacenter/cedar-development')}/"
                        f"actions/runs/{os.environ.get('GITHUB_RUN_ID', 'local')}"
                    ),
                    "finishedOn": dt.datetime.now(dt.timezone.utc).isoformat(),
                },
            },
            "cedarEvidence": {
                "exceptionsRegistrySha256": sha256_file(exceptions_file),
                "baseDigestsReport": "base-digests.json" if base_digests_json.is_file() else None,
                "sboms": sbom_records,
                "trivyScans": scan_records,
            },
        },
    }
    write_json(output_dir / "provenance.json", provenance)

    summary = {
        "schemaVersion": 1,
        "version": args.version,
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "imageCount": len(images),
        "gateSeverity": sorted(gate_severities),
        "passed": not failed_images,
        "failedImages": failed_images,
        "provenanceSha256": sha256_file(output_dir / "provenance.json"),
        "sboms": sbom_records,
        "trivyScans": scan_records,
    }
    write_json(output_dir / "supply-chain-summary.json", summary)

    if args.record_state:
        write_json(
            args.state / "docker" / "supply-chain" / f"{args.version}.json",
            summary,
        )

    if failed_images:
        raise RuntimeError(
            "Trivy publication gate failed for: " + ", ".join(failed_images)
        )
    print(
        f"Supply-chain gate passed for {len(images)} images "
        f"(CycloneDX SBOMs, Trivy OS+app scans, and SLSA v1.0 provenance generated)."
    )


def sign(args: argparse.Namespace) -> None:
    completion_path = args.state / "docker" / "completed" / f"{args.version}.json"
    if not completion_path.is_file():
        raise RuntimeError(f"Missing Docker completion manifest: {completion_path}")
    completion = load_json(completion_path)
    images = completion.get("images") or []
    if len(images) != 27:
        raise RuntimeError(f"Expected 27 verified train images, found {len(images)}")

    oidc_available = bool(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"))
    if not oidc_available and not args.dry_run:
        if args.require_oidc:
            raise RuntimeError(
                "Keyless Sigstore signing requires GitHub Actions OIDC (id-token: write)"
            )
        print(
            "Skipping keyless Sigstore signing: ACTIONS_ID_TOKEN_REQUEST_URL is not set.",
            flush=True,
        )
        write_json(
            args.output / "signing-manifest.json",
            {
                "schemaVersion": 1,
                "version": args.version,
                "signed": False,
                "reason": "GitHub Actions OIDC token endpoint unavailable",
                "subjects": [],
            },
        )
        return

    source_hash = completion.get("sourceManifestSha256") or ""
    signed_entries: list[dict] = []
    for entry in images:
        pinned_ref = digest_reference(entry)
        cmd = [
            "cosign",
            "sign",
            "--yes",
            "--annotations",
            f"org.metadatacenter.cedar.train={args.version}",
            "--annotations",
            f"org.metadatacenter.cedar.image={entry['image']}",
            "--annotations",
            f"org.metadatacenter.cedar.source-manifest-sha256={source_hash}",
            pinned_ref,
        ]
        if not args.dry_run:
            run(cmd, timeout=180)
        signed_entries.append({
            "image": entry["image"],
            "reference": pinned_ref,
            "digest": entry["digest"],
            "signed": not args.dry_run,
            "dryRun": bool(args.dry_run),
        })

    manifest = {
        "schemaVersion": 1,
        "version": args.version,
        "signedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "signed": not args.dry_run,
        "dryRun": bool(args.dry_run),
        "oidcIssuer": "https://token.actions.githubusercontent.com",
        "certificateIdentityRegexp": (
            "^https://github\\.com/metadatacenter/cedar-development/"
            "\\.github/workflows/build-train\\.yml@"
        ),
        "subjects": signed_entries,
    }
    write_json(args.output / "signing-manifest.json", manifest)
    if args.record_state:
        write_json(
            args.state / "docker" / "signatures" / f"{args.version}.json",
            manifest,
        )
    print(f"Recorded Sigstore digest signatures for {len(signed_entries)} images.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    gate_cmd = sub.add_parser("gate")
    gate_cmd.add_argument("--version", required=True)
    gate_cmd.add_argument("--state", type=Path, required=True)
    gate_cmd.add_argument("--docker-build", type=Path, required=True)
    gate_cmd.add_argument("--output", type=Path, required=True)
    gate_cmd.add_argument("--gate-severity", default="CRITICAL")
    gate_cmd.add_argument("--no-resolve-bases", action="store_true")
    gate_cmd.add_argument("--record-state", action="store_true")
    gate_cmd.set_defaults(handler=gate)

    sign_cmd = sub.add_parser("sign")
    sign_cmd.add_argument("--version", required=True)
    sign_cmd.add_argument("--state", type=Path, required=True)
    sign_cmd.add_argument("--output", type=Path, required=True)
    sign_cmd.add_argument("--dry-run", action="store_true")
    sign_cmd.add_argument("--require-oidc", action="store_true")
    sign_cmd.add_argument("--record-state", action="store_true")
    sign_cmd.set_defaults(handler=sign)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.handler(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
