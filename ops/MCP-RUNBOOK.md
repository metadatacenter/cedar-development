# CEDAR MCP Servers Runbook

Build, configure, test and upgrade the four MCP servers under `$CEDAR_HOME/mcp`.
Open work is in [MCP-ROADMAP.md](./MCP-ROADMAP.md).

The [CEDAR MCPs Tutorial](https://metadatacenter.readthedocs.io/en/latest/tutorials/cedar_mcps_tutorial/)
covers conversational authoring, terminology lookup, form rendering and persistence end to end.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Choose a server and its credentials | [Server inventory](#the-four-servers) |
| Build and register a server | [Build](#build), [configuration](#configure), [client restart](#restart-after-rebuilds-or-configuration-changes) |
| Verify a change | [Tests](#test) |
| Update the rendered form or session styling | [CEE bundle](#upgrading-the-cee-bundle), [design tokens](#advancing-the-session-pages-design-tokens) |
| Diagnose startup failures or output | [Dependency conflicts](#dependency-conflicts), [written files](#what-the-servers-write) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

## The Four Servers

| Repository | Language | What it does | Credentials |
|---|---|---|---|
| `bioportal-term-mcp` | Python 3.14, `uv` | Resolves BioPortal ontologies, classes and value sets to canonical IRI tuples, by identifier or free-text search | `BIOPORTAL_API_KEY` |
| `cedar-artifact-mcp` | Java 21, Maven | Builds, edits, validates and renders templates, elements, fields and instances in memory | none |
| `cedar-cee-mcp` | Java 21, Maven | Renders a template or instance as a form in the browser, and collects what a person fills in | none |
| `cedar-artifact-rest-mcp` | Java 21, Maven | Creates, fetches, updates, deletes and validates artifacts on a live CEDAR server | `CEDAR_API_KEY`, `CEDAR_BASE_URL` |

## Build

The MCP repositories are outside `cedarcli build java`; build them directly. Run the Maven
commands with Java 21, as described in the [native environment setup](BACKEND-RUNBOOK.md#environment-select-the-native-mode-first).
`cedarcli git status`, `fetch`, `pull`, `branch` and `remote` include each of the four that is
cloned under `$CEDAR_HOME/mcp`, so a pull of the estate also brings them current. `cedarcli git
checkout` leaves them alone, because they track `main`. A pull does not rebuild them, so build any
server it moved.

```bash
cd $CEDAR_HOME/mcp/cedar-artifact-mcp && mvn package     # and the other two Maven servers
cd $CEDAR_HOME/mcp/bioportal-term-mcp && uv sync
```

`mvn package` writes a shaded, executable jar and then a
version-less copy beside it — `target/<artifactId>.jar` — so a client's configuration can name a
fixed path that survives a version bump.

`cedar-artifact-mcp` and `cedar-cee-mcp` pin released `cedar-artifact-library` versions in their
respective POMs and resolve them from anonymous-read BMIR Nexus; no sibling checkout is needed.
`cedarcli check versions` fails when either pins a `cedar-artifact-library` older than the newest
`release-<version>` tag in `cedar-parent`, and names each server and its pin.
`cedar-artifact-rest-mcp` does not use the library and resolves from Maven Central alone.

Tool descriptions ship inside the jar. Rebuild and restart the client after changing them so the
model receives descriptions matching the running implementation.

## Configure

Servers are launched by the MCP client over stdio; there is nothing to start by hand. Register them
once in the client's configuration (`~/.claude.json` for Claude Code), naming the stable jar path:

```json
{
  "mcpServers": {
    "bioportal-term": {
      "command": "/opt/homebrew/bin/uv",
      "args": ["--directory", "/Users/you/CEDAR/mcp/bioportal-term-mcp", "run", "bioportal-term-mcp"],
      "env": { "BIOPORTAL_API_KEY": "…" }
    },
    "cedar-artifact":      { "command": "/usr/bin/java", "args": ["-jar", "…/cedar-artifact-mcp/target/cedar-artifact-mcp.jar"] },
    "cedar-cee":           { "command": "/usr/bin/java", "args": ["-jar", "…/cedar-cee-mcp/target/cedar-cee-mcp.jar"] },
    "cedar-artifact-rest": {
      "command": "/usr/bin/java",
      "args": ["-jar", "…/cedar-artifact-rest-mcp/target/cedar-artifact-rest-mcp.jar"],
      "env": { "CEDAR_API_KEY": "…", "CEDAR_BASE_URL": "https://resource.metadatacenter.orgx" }
    }
  }
}
```

`CEDAR_BASE_URL` decides which CEDAR the writing server writes to, and defaults to **production**.
Point it at `https://resource.metadatacenter.orgx` for the local stack.

### Restart After Rebuilds or Configuration Changes

Restart the client, or stop the server and let the client respawn it, after changing its
configuration or rebuilding its jar. A build renames a new `target/<server>.jar` into place rather
than writing over the old file, so a running server keeps the jar it opened and goes on running the
earlier build until it restarts.

Before a write, call the **artifact REST MCP's** `ping` tool with a short message such as
`{"message":"check destination"}`. Compare the reported scheme, host and port with the intended
resource server. The local example above should show `https://resource.metadatacenter.orgx:443`.
An unset or blank `CEDAR_BASE_URL` selects **production** at
`https://resource.metadatacenter.org:443`. An explicit URL on that host is labeled
`production host`.

The reply describes the running process's startup settings. It needs no API key and makes
no request, so it cannot confirm reachability or permissions. If a base path is hidden,
check the full path privately in the client configuration. If the destination is wrong,
invalid or missing from the reply, stop before writing. Check the URL and jar path, rebuild
an outdated jar if necessary, restart the client and call `ping` again.

To check the **editor running in a client**, call the `cedar-cee-mcp` tool `ping` with
`{"message":"check editor"}` in that client. The version in parentheses identifies the MCP
server. Compare the separate CEE version and full SHA-256 of `cedar-embeddable-editor.js`
with the [intended bundle pins](#upgrading-the-cee-bundle). The first ping checks the
JavaScript in the running jar, and subsequent calls reuse that result. No browser opens,
no session server starts and no network access is needed.

If the reply shows only the MCP build or names a different bundle, check the jar path and
restart the client. A new process launched in a terminal can see a newer jar than the one
the client still has open. If the reply says `CEE identity unavailable`, the process could
not verify the bundle and its metadata. Rebuild with `./mvnw verify`, restart the client
and repeat the check.

## Test

```bash
mvn test              # unit tests: in-process, no browser, no network, no CEDAR server
mvn verify            # + the end-to-end IT: spawns the shaded jar and speaks real JSON-RPC over stdio
mvn -Pnullaway clean compile   # the three Java servers: compile-time null-safety
uv run pytest         # bioportal-term-mcp, against recorded BioPortal answers
```

The Java servers do not inherit `cedar-parent`, so each carries its own copy of the parent's
`nullaway` profile. The profile checks the packages its `nullaway.annotated.packages` property
lists, and CI runs it before `mvn verify`. A value that may be null and reaches code that requires
one fails the compile. Declare it with JSpecify's `@Nullable` where null can genuinely occur, and
otherwise guard it.

No suite needs a key or a server. `bioportal-term-mcp` replays answers recorded from BioPortal,
which `tests/record_bioportal_answers.py` records again when BioPortal's shapes are in question.
`cedar-artifact-rest-mcp` meets a real server in the whole-stack smoke instead: the REST tier's
`mcp` suite starts the packaged jar over stdio on the local stack. It checks validation and artifact
creation, reading, updates and deletion. Run `mvn package` in `mcp/cedar-artifact-rest-mcp` first
if the jar is missing or older than its sources.

For a focused check, run `npm run smoke:rest -- mcp` from `cedar-development/ops/e2e` with
the local profile loaded. Both test users need distinct enabled API keys. Separate MCP sessions
exercise `search_resources` against temporary value constraints with one, two and three answers.
The suite checks label and exact IRI queries, answer counts, page order and access before sharing,
while shared and after revocation. It compares MCP and direct REST results with the expected
fixture IDs. Index totals may take time to settle, but the first search after revocation must
already withhold the private results.

`cedar-cee-mcp` also has a production-browser gate. After `mvn verify`, run `npm ci` and
`npx playwright install chromium firefox webkit` in its `browser/` directory, then `npm test`.
Linux hosts need the browser system libraries (`npx playwright install-deps chromium firefox webkit`);
CI installs them explicitly. `CEDAR_TEST_WORKERS` bounds parallel browser cases, defaulting to twelve
on local hosts with at least sixteen logical cores, up to four on smaller hosts, and two in CI.
One packaged JVM serves all workers through real MCP JSON-RPC and its real
session HTTP server; every case owns its sessions and browser contexts. A stale jar is refused.

The gate covers read-only templates and instances, editing and exact JSON-LD collection, replacement
submissions, refused-submission retry, simultaneous-session isolation, and bundle/session-data
failure and reload recovery in all three engines. It uses local fixtures and blocks external browser
requests. Browser JSON results, server logs and failure traces remain in `browser/reports/`.
This does not certify the MCP client's own UI, native Safari, mobile browsers, assistive technology,
or live terminology/authority providers. The unit suite additionally checks the server's configuration
keys against those CEE accepts. For the whole client experience, also open a form through the MCP
client and check rendering, submission and the browser console.

On a 16-core workstation (2026-11-13), 12 workers cut the 21-case browser suite from 10.6 s (at 4) to
7.1 s without retries or swap growth; treat `CEDAR_TEST_WORKERS` as a throughput budget and keep CI at 2.

## Upgrading the CEE Bundle

`cedar-cee-mcp` serves the CEE web-component bundle out of its own jar. The build fetches the stable
public npm package and stages the bundle as a resource; a session then needs no network beyond the
terminology and bridge services the fields themselves call.

Read the intended editor version and bundle digest from the target checkout. From
`$CEDAR_HOME/mcp/cedar-cee-mcp`, run the following command.

```bash
grep -E '<cee[.](version|sha256)>' pom.xml
```

The hash is the bundle's own, from the package's `bundle-manifest.json`, and the build refuses a
bundle that does not match. The hash also gives the same deployed-identity check that
[FRONTEND-RUNBOOK.md](./FRONTEND-RUNBOOK.md#cee) uses when a frontend looks wrong.

To upgrade, use the version named by the public `latest` dist-tag and the hash from that
package's `bundle-manifest.json`. Update both pins, run the suite and
[restart the client](#restart-after-rebuilds-or-configuration-changes). Check the running
bundle with `ping` and open a form in a browser with the console visible.

```bash
curl -s https://registry.npmjs.org/cedar-embeddable-editor \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["dist-tags"])'
```

## Advancing the Session Page's Design Tokens

The session page that `cedar-cee-mcp` serves styles its bar, status line and Done button with the
shared CEDAR design tokens. The Maven build has no npm, and the token package exists only as
development builds on Nexus, which its cleanup removes. The compiled stylesheets the page links
are therefore vendored in `src/main/resources/web/vendor/cedar-design-tokens/`, beside a
`manifest.json` that names their version and each file's SHA-256 digest.

`cedarcli check design-tokens --repo mcp/cedar-cee-mcp --strict` treats the manifest as the pin. It
fails when a file no longer matches its digest, when the copy's `custom-properties.css` does not
declare the tokens held at the commit the version names, and when the page reads a token the pinned
version lacks. It also fails when the pin lags the token checkout and the package's `scss/` or
`css/` sources changed after the commit the version names, since the vendored stylesheets may then
differ from current ones. Advance the pin then, or when the page needs a newer token. To advance it, take the version the `dev`
dist-tag names, replace the vendored files from that tarball, and rewrite the manifest. The same
check fails when the page links the vendored stylesheets without `focus.css`, which draws the
shared focus ring.

```bash
cd $CEDAR_HOME/mcp/cedar-cee-mcp/src/main/resources/web/vendor/cedar-design-tokens
version=$(curl -s https://nexus.bmir.stanford.edu/repository/npm-cedar/@org.metadatacenter%2fcedar-design-tokens \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["dist-tags"]["dev"])')
curl -sf "https://nexus.bmir.stanford.edu/repository/npm-cedar/@org.metadatacenter/cedar-design-tokens/-/cedar-design-tokens-$version.tgz" \
  | tar -xzf - --strip-components=2 package/dist/custom-properties.css package/dist/focus.css \
      package/dist/secondary-action.css
python3 - "$version" <<'PY'
import hashlib, json, pathlib, sys
manifest = json.loads(pathlib.Path('manifest.json').read_text())
manifest['version'] = sys.argv[1]
manifest['files'] = {name: hashlib.sha256(pathlib.Path(name).read_bytes()).hexdigest() for name in manifest['files']}
pathlib.Path('manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
PY
```

Run the check and suite, [restart the server](#restart-after-rebuilds-or-configuration-changes),
and open a session with the console visible. A page that links another stylesheet must add it to the manifest, to
`CeeWebServer.TOKEN_STYLESHEETS` and to the page in one change; the unit suite fails while the three
disagree.

## Dependency Conflicts

The MCP SDK validates tool schemas with `json-schema-validator` 3.x, and loads it at startup. A 1.x
release has none of the classes the SDK wants. With one on the classpath instead, the server dies on
its first `build()` with `NoClassDefFoundError: com/networknt/schema/dialect/Dialects`.

`cedar-artifact-library` brought 1.5.9 through 3.0.4. From 3.0.5 it brings 3.0.9, the release
`CedarValidator` in `cedar-model-validation-library` is built on, so the SDK's default validator and
`CedarValidator` load on one classpath. All three Java servers leave validation to the SDK's default.
`cedar-artifact-rest-mcp` and `cedar-cee-mcp` also declare 3.0.9 themselves, which no transitive
release can displace. `cedar-artifact-mcp` takes the release its library brings, so a pin below 3.0.5
would bring the failure back.

The symptom to recognize: a jar that built cleanly and exits immediately on startup. Read the
server's stderr — the client hides it.

Jackson version conflicts can produce `NoClassDefFoundError: Could not initialize class
ObjectMapper`; inspect the first stack trace for the underlying `JacksonAnnotationIntrospector`
failure. Databind 2.22 needs `JsonSerializeAs`, absent from the annotations 3.0 release candidates.
Let `jackson-annotations` follow databind and match databind to `cedar-artifact-library`; do not
add an independent annotations pin. The SDK's Jackson 3 also accepts this line because
`JsonFormat.Shape.POJO` has existed since 2.20.

## What the Servers Write

`cedar-artifact-rest-mcp` is the only server that persists CEDAR artifacts. Its `delete_*` operations
are irreversible. Tool descriptions require human confirmation, but the server does not enforce it.

Identity belongs to CEDAR. Every identifier a stored artifact carries — its own, its children's, and
the property IRIs in its `@context` — is minted by the server on create, so nothing here invents one.
An artifact built in `cedar-artifact-mcp` names nothing until it is saved, which is why an instance
can only be built against a template that has been stored: `isBasedOn` has to name something real.
