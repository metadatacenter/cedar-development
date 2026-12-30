# CEDAR Docker Roadmap

Open work for making the complete CEDAR container estate a repeatable, registry-backed deployment.
The runtime is seven infrastructure, eleven Java microservice, and seven frontend containers (25
total). The build also produces two Java base images, for 27 core images; four optional
administration images bring `cedarcli docker build all` to 31. Current deployment and operating
procedures are in [DOCKER-RUNBOOK.md](./DOCKER-RUNBOOK.md).

1. **Complete the Docker release, promotion, and rollback pipeline.** Run the 18-container backend
   and all 19 REST suites on an 8-vCPU Linux runner with 32 GB of RAM and 300 GB of SSD storage, or
   equivalent self-hosted capacity; the current backend requires about 7.4 GB of compressed
   transfer, 19.1 GB unpacked, and 11.3 GiB of RAM while idle. Run the credential-free frontend
   checks in CI and the authenticated navigation and long-request checks against staging. Promote
   the same completed digest manifest through development, staging, and production without
   rebuilding it, update each environment atomically, and make rollback select a previously tested
   manifest and routing configuration. Promotion also has to keep the images it promotes. Every
   image carries only its train's tag, and Nexus removes a `-dev.` tag from both Docker repositories
   seven days after upload, so a release's images must be copied, under the release version, into
   a repository with no cleanup policy. Bound how many releases that repository keeps, because
   Community Edition cleanup selects by age and cannot keep the newest few. A release can already
   rebuild its images from retained sources: Maven releases, `npm-cedar-releases` and npmjs.
   Retain test results, Compose and container diagnostics, and
   evidence mapping source commits to the promoted digests. Declare the supported architectures,
   minimum Docker and Compose versions, and measured deployment resource requirements.

2. **Finish external activation for reproducible and verifiable image delivery.** Install and
   authorize the hosted Renovate GitHub App at the GitHub organization level so the configured
   Dependency Dashboard and custom base-version/digest managers in `cedar-docker-build/renovate.json`
   open reviewed update PRs automatically. Verify the first live `build-train.yml` run with
   `id-token: write` and `attestations: write` end-to-end against the CEDAR Nexus Docker registry
   (confirming keyless Sigstore `cosign sign`/`cosign verify` and `actions/attest-build-provenance`
   storage/verification), and review tightening the Trivy publication gate from fixable `CRITICAL`
   to `HIGH,CRITICAL` once live baseline scan findings across all 27 train images are triaged.

3. **Publish stable CEDAR releases to Docker Hub.** Extend the train-backed release route so the
   tested runtime image manifests and layer bytes are copied to the public `metadatacenter`
   namespace without rebuilding them. Give every image an immutable CEDAR-version tag, verify the
   complete public inventory by digest, and move `latest` only after every versioned tag and its
   release evidence are present. Preserve the architecture manifests, signatures, SBOMs, provenance,
   and source-to-image mapping produced by the release pipeline rather than creating a second,
   weaker publication path.

   Define which internal base and optional administration images are public, the retention policy,
   and the repository descriptions and pull examples a user needs to select a coherent release.
   Exercise an anonymous pull into a clean environment and run the full-stack smoke against the
   Docker Hub prefix. A CEDAR release is not Docker-complete until its advertised image set can be
   pulled without CEDAR registry credentials, resolves to the recorded release digests, and starts
   with the matching Compose and configuration version.
