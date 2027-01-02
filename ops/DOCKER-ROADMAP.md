# CEDAR Docker Roadmap

Open work for making the complete CEDAR container estate a repeatable, registry-backed deployment.
The runtime is seven infrastructure, eleven Java microservice, and seven frontend containers (25
total). The build also produces two Java base images, for 27 core images; four optional
administration images bring `cedarcli docker build all` to 31. Current deployment and operating
procedures are in [DOCKER-RUNBOOK.md](./DOCKER-RUNBOOK.md).

1. **Activate live infrastructure for the Docker release, promotion, and rollback pipeline.**
   Provision an 8-vCPU Linux CI runner with 32 GB of RAM and 300 GB of SSD storage (or equivalent
   self-hosted capacity) to run the 18-container backend (`~7.4 GB` compressed transfer,
   `~19.1 GB` unpacked, `~11.3 GiB` idle RAM), the full REST suite inventory, and credential-free frontend
   checks in CI, and wire the authenticated navigation and long-request checks against a live
   staging environment. Provision the dedicated Nexus Docker release repository
   (`docker-cedar-releases`) with no age-based cleanup policy, and execute the first live
   `.github/workflows/docker-promote.yml` promotion (`development` -> `staging` -> `production`),
   rollback, and active-environment-safe bounded-retention pruning run against Nexus and live
   deployment hosts.

2. **Finish external activation for reproducible and verifiable image delivery.** Install and
   authorize the hosted Renovate GitHub App at the GitHub organization level so the configured
   Dependency Dashboard and custom base-version/digest managers in `cedar-docker-build/renovate.json`
   open reviewed update PRs automatically. Verify the first live `build-train.yml` run with
   `id-token: write` and `attestations: write` end-to-end against the CEDAR Nexus Docker registry
   (confirming keyless Sigstore `cosign sign`/`cosign verify` and `actions/attest-build-provenance`
   storage/verification), and review tightening the Trivy publication gate from fixable `CRITICAL`
   to `HIGH,CRITICAL` once live baseline scan findings across all 27 train images are triaged.

3. **Activate live stable CEDAR release publishing on Docker Hub.** Provision Docker Hub
   `metadatacenter` publishing credentials (`DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`) in GitHub
   Actions, create and apply the repository descriptions for the 25 public runtime repositories on
   Docker Hub, run the first live `.github/workflows/docker-hub-publish.yml` publication from a
   promoted Nexus release (preserving multi-arch manifests, exact digests, and Cosign artifacts
   with strict `:latest` gating), and execute the full-stack smoke against the live public
   `metadatacenter` prefix from a clean, credential-free environment.
