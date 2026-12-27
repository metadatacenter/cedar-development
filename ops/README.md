# Operational tooling

Use `cedarcli` for builds, checks, runtime control and releases. This directory holds its
implementation, the test harnesses, and separately invoked audit and repair tools. Runbooks and
roadmaps stay here; executable files and their inputs live with the workflow they support.

For authorized work on another Mac, the [remote agents runbook](REMOTE-AGENTS-RUNBOOK.md)
covers SSH, local sign-in, one-time jobs, result collection and integration.

| Directory | Purpose and callers |
| --- | --- |
| [build](build/) | Java, frontend and Docker train controllers, build inventories, packaging and publication helpers. Called by `cedarcli` and build/train CI. |
| [runtime](runtime/) | Native service control, frontend readiness and reactor selection, plus local nginx setup helpers. The controller is called by `cedarcli native` and local builds. |
| [checks](checks/) | Environment, dependency, configuration, version, Semgrep SAST (`semgrep/`) and secret-scanning (`gitleaks.toml`) checks; canonical CI environment block and local-CI registry. Called by CLI checks and repository CI; dependency-order analysis is a manual diagnostic. |
| [release](release/) | Public CEE release propagation, called by the CLI release workflow. |
| [testing](testing/) | Test reporters, performance-retention configuration, manual visual-baseline review, and the Schemathesis (`cedar_openapi_fuzz.py`) and Jazzer (`cedar_java_fuzz.py`) fuzzing harnesses, and the upgrade, outage and identity rehearsals (`cedar_stack_rehearsal.py`) with the disposable Docker host they run on. Used by CI and the test harnesses. |
| [tests](tests/) | Cross-cutting tooling and policy tests. Tests tightly coupled to an audit, check or helper also live beside it. |
| [e2e](e2e/) | REST, browser, search, performance and UI-review harnesses, fixtures and evidence handling. Called by `cedarcli test` and CI. |
| [artifacts](artifacts/) | Stored-artifact inventories, snapshots, validation, conversion and source-preservation audits. Corpus verdict generation is called by the CLI concordance check; the other audits are operator-invoked. |
| [artifacts/bridges](artifacts/bridges/) | Java and Node subprocess adapters used by the Python audits. These are implementation files, not separate operator commands. |
| [repairs](repairs/) | Guarded artifact repair transforms, planners and their safety tests. Manually invoked after an audit identifies the target population. |
| [terminology](terminology/) | Ingest/harvest drivers, searchable-release audits, isolated refresh/promotion bundles, reviewed source-identity repair and pin checks, label coverage, [FHIR corpus verification](TERMINOLOGY-RUNBOOK.md#fhir-valueset-corpus), differential testing and benchmarking. Most are manual tools; `terminology_fixture.py` supplies the train and whole-stack CI fixture. |
| [logging](logging/) | Manually run log-database profiling queries. |
| [cron](cron/) | The scheduled production caDSR update and instance-sharing jobs. |
| [rdf-comparison](rdf-comparison/) | Manual comparison of Java and CEE RDF exports. |

## Audit helpers

For a browser feature audit, follow the [UI review runbook](UI-REVIEW-RUNBOOK.md).
It covers exploration, evidence, approval and replay against the fixed build.

`artifacts/bridges/cedar_validation_bridge.java` keeps one JVM running while a Python audit sends
JSON requests over stdin and reads verdicts from stdout. It delegates validation to
`cedar-model-validation-library` and can also invoke the artifact-library reader. Keeping the JVM
alive avoids starting Java for each document in a deployment-wide audit. The conversion, snapshot
and policy bridges serve the same subprocess role for their respective callers.
The search smoke harness also calls the validation bridge to check its fixtures before a live run.

The [testing runbook](TESTING-RUNBOOK.md) identifies required gates. The
[backend runbook](BACKEND-RUNBOOK.md) describes manual artifact audits and repairs, and the
[terminology runbook](TERMINOLOGY-RUNBOOK.md) describes terminology maintenance, ranking refresh, and picker operations. A script being
documented or tested is evidence that its capability is retained, not evidence of recent execution.

## Moving tooling

Update callers, relative resource paths and temporary test-checkout layouts together. Consumers
include `cedar-cli`, sibling repositories' CI workflows, Docker packaging, and documentation.
Keep supporting files beside their workflow; do not leave forwarding scripts at the old location.
