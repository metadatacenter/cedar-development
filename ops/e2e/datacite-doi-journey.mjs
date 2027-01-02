import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { chmodSync, copyFileSync, existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { actors, artifactBody, call, enc, mutate, permissions } from "./rest/lib.mjs";
import { journeyFolder } from "./journey-fixtures.mjs";
import { startDataCiteStandIn } from "./datacite-standin.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const CEDAR_HOME = process.env.CEDAR_HOME ?? resolve(HERE, "../../..");
const DATACITE_DOI_URI = "https://datacite.com/doi";
const DATACITE_PREFIX = "10.82658";
const DATACITE_REPOSITORY_ID = "CEDAR.E2E";

function readFixture(name) {
  return JSON.parse(readFileSync(join(HERE, "fixtures", name), "utf8"));
}

/** Reserves an unused IPv4 loopback port for a short-lived local test service. */
function ephemeralLoopbackPort() {
  return new Promise((resolvePort, reject) => {
    const probe = net.createServer();
    probe.unref();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      if (!address || typeof address === "string") {
        probe.close(() => reject(new Error("Could not allocate IPv4 loopback port")));
        return;
      }
      const { port } = address;
      probe.close(error => (error ? reject(error) : resolvePort(port)));
    });
  });
}

/**
 * Reports whether the active stack runs cedar-bridge-server inside Docker rather than natively.
 *
 * Full Docker deployments (including verify-docker-train and whole-stack-smoke) run the verified
 * `server-bridge` container without a locally built Maven target directory. Hybrid deployments
 * run the microservices natively while keeping infrastructure in Docker.
 */
export function isDockerBridgeMode(env = process.env, cedarHome = CEDAR_HOME) {
  if (env.CEDAR_DOCKER_MODE) return env.CEDAR_DOCKER_MODE !== "hybrid";
  if (!cedarHome) return false;
  const deploymentPath = resolve(cedarHome, ".cedar", "docker-deployment.json");
  if (existsSync(deploymentPath)) {
    try {
      return JSON.parse(readFileSync(deploymentPath, "utf8"))?.mode !== "hybrid";
    } catch {
      return true;
    }
  }
  const modePath = resolve(cedarHome, ".cedar", "mode.json");
  if (!existsSync(modePath)) return false;
  try {
    return JSON.parse(readFileSync(modePath, "utf8"))?.mode === "docker";
  } catch {
    return false;
  }
}

/**
 * Loads the CEDAR environment needed to boot an isolated cedar-bridge-server instance.
 *
 * Under `cedarcli test e2e` the active native or Docker profile is already in `process.env`. When
 * a developer runs `focused-journey-smoke.mjs datacite-doi` from an unsourced shell, sources the
 * matching profile in a subshell strictly in memory (never printing or writing secrets).
 */
function loadBridgeEnvironment() {
  const required = [
    "CEDAR_HOST",
    "CEDAR_NEO4J_HOST",
    "CEDAR_NEO4J_USER_NAME",
    "CEDAR_NEO4J_USER_PASSWORD",
    "CEDAR_REDIS_PERSISTENT_HOST",
    "CEDAR_RESOURCE_SERVER_HOST",
    "CEDAR_ADMIN_USER_API_KEY",
  ];
  const dockerBridge = isDockerBridgeMode(process.env, CEDAR_HOME);
  if (required.every(key => process.env[key])) {
    return { env: bridgeRuntimeEnvironment(process.env, { dockerBridge }), dockerBridge };
  }
  const profileName = dockerBridge ? "cedar-profile-docker.sh" : "cedar-profile-native.sh";
  const profile = join(CEDAR_HOME, "cedar-development", "bin", "templates", profileName);
  assert.ok(existsSync(profile), `CEDAR profile not found at ${profile}`);
  const raw = execFileSync(
    "bash",
    [
      "-c",
      'export CEDAR_HOME="$1" CEDAR_PROFILE="${CEDAR_PROFILE:-develop}"; source "$2" >/dev/null 2>&1 && env -0',
      "_",
      CEDAR_HOME,
      profile,
    ],
    { encoding: "utf8", maxBuffer: 4 * 1024 * 1024 },
  );
  const loaded = { ...process.env };
  for (const entry of raw.split("\0")) {
    if (!entry) continue;
    const eq = entry.indexOf("=");
    if (eq <= 0) continue;
    const key = entry.slice(0, eq);
    if (!(key in loaded)) loaded[key] = entry.slice(eq + 1);
  }
  return { env: bridgeRuntimeEnvironment(loaded, { dockerBridge }), dockerBridge };
}

/**
 * Normalizes service hostnames for an isolated host-side bridge JVM.
 *
 * `cedar-profile-docker.sh` exports container-bridge IPs (192.168.17.x), while Docker Compose
 * publishes Neo4j, Redis, Resource, User, and Keycloak onto host loopback (`127.0.0.1`). Targeting
 * loopback works both inside the Linux `--network host` acceptance harness and on macOS Docker.
 */
export function bridgeRuntimeEnvironment(env, { dockerBridge }) {
  if (!dockerBridge) return { ...env };
  return {
    ...env,
    CEDAR_NEO4J_HOST: "127.0.0.1",
    CEDAR_REDIS_PERSISTENT_HOST: "127.0.0.1",
    CEDAR_RESOURCE_SERVER_HOST: "127.0.0.1",
    CEDAR_USER_SERVER_HOST: "127.0.0.1",
    CEDAR_KEYCLOAK_HOST: "127.0.0.1",
  };
}

/** Locates the built shaded cedar-bridge-server jar without modifying any shared runtime files. */
function findBridgeJar(env, cedarHome = CEDAR_HOME) {
  const targetDir = join(cedarHome, "cedar-bridge-server", "cedar-bridge-server-application", "target");
  if (env.CEDAR_VERSION) {
    const exact = join(targetDir, `cedar-bridge-server-application-${env.CEDAR_VERSION}.jar`);
    if (existsSync(exact)) return exact;
  }
  for (const dir of [targetDir, join(cedarHome, "log", "run", "jars")]) {
    if (!existsSync(dir)) continue;
    const match = readdirSync(dir)
      .filter(file => /^cedar-bridge-server-application-.*\.jar$/.test(file) && !file.startsWith("original-"))
      .sort()
      .at(-1);
    if (match) return join(dir, match);
  }
  throw new Error(`No built cedar-bridge-server-application jar found under ${targetDir}`);
}

/**
 * Stages the shaded cedar-bridge-server jar into the isolated scratch directory.
 *
 * Against a Docker stack, extracts `/cedar/app/cedar-server.jar` directly from the running verified
 * `server-bridge` container so clean-room train verification tests the exact published image bytes
 * without needing a Maven build on disk. Against a native stack, copies the locally built jar.
 */
export function stageBridgeJar(env, stagedJar, { dockerBridge, cedarHome = CEDAR_HOME, exec = execFileSync }) {
  if (dockerBridge) {
    const container = env.CEDAR_BRIDGE_CONTAINER || "server-bridge";
    exec("docker", ["cp", `${container}:/cedar/app/cedar-server.jar`, stagedJar], {
      stdio: ["ignore", "pipe", "pipe"],
      timeout: 30_000,
    });
    if (!existsSync(stagedJar) || statSync(stagedJar).size === 0) {
      throw new Error(`Copied empty or missing bridge jar from container ${container}:/cedar/app/cedar-server.jar`);
    }
    return stagedJar;
  }
  const builtJar = findBridgeJar(env, cedarHome);
  copyFileSync(builtJar, stagedJar);
  return stagedJar;
}

/**
 * Builds an isolated JVM truststore trusting the deployment's CEDAR CA when TLS verification is on.
 *
 * Docker profiles enforce `CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS=false`, and `server-bridge` trusts the
 * self-signed `.orgx` Keycloak leaf via `/cedar/ca/ca.crt` imported into its truststore. The host-side
 * isolated bridge JVM mirrors that exact truststore setup without relaxing TLS verification.
 */
export function stageTrustStoreJvmFlags(env, scratch, { dockerBridge, cedarHome = CEDAR_HOME, exec = execFileSync }) {
  if (!dockerBridge || env.CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS === "true") {
    return [];
  }
  const container = env.CEDAR_BRIDGE_CONTAINER || "server-bridge";
  const trustStorePath = join(scratch, "cacerts");
  const baseCacerts = env.JAVA_HOME ? join(env.JAVA_HOME, "lib", "security", "cacerts") : null;
  if (baseCacerts && existsSync(baseCacerts)) {
    const caPath = join(scratch, "ca.crt");
    let copiedCa = false;
    try {
      exec("docker", ["cp", `${container}:/cedar/ca/ca.crt`, caPath], {
        stdio: ["ignore", "pipe", "pipe"],
        timeout: 30_000,
      });
      copiedCa = existsSync(caPath) && statSync(caPath).size > 0;
    } catch {}
    if (!copiedCa) {
      const localCa = join(env.CEDAR_CA_HOME || join(cedarHome, "CEDAR_CA"), "ca.crt");
      assert.ok(existsSync(localCa), `CEDAR CA certificate not found in ${container}:/cedar/ca/ca.crt or ${localCa}`);
      copyFileSync(localCa, caPath);
    }
    copyFileSync(baseCacerts, trustStorePath);
    chmodSync(trustStorePath, 0o600);
    const keytool = join(env.JAVA_HOME, "bin", "keytool");
    try {
      exec(keytool, ["-delete", "-alias", "cedar", "-keystore", trustStorePath, "-storepass", "changeit"], {
        stdio: ["ignore", "pipe", "pipe"],
        timeout: 30_000,
      });
    } catch {}
    exec(
      keytool,
      [
        "-importcert", "-noprompt", "-trustcacerts",
        "-file", caPath,
        "-alias", "cedar",
        "-keystore", trustStorePath,
        "-storepass", "changeit",
      ],
      { stdio: ["ignore", "pipe", "pipe"], timeout: 30_000 },
    );
  } else {
    exec("docker", ["cp", `${container}:/cedar/truststore/cacerts`, trustStorePath], {
      stdio: ["ignore", "pipe", "pipe"],
      timeout: 30_000,
    });
    if (!existsSync(trustStorePath) || statSync(trustStorePath).size === 0) {
      throw new Error(`Copied empty or missing truststore from container ${container}:/cedar/truststore/cacerts`);
    }
  }
  return [
    `-Djavax.net.ssl.trustStore=${trustStorePath}`,
    "-Djavax.net.ssl.trustStorePassword=changeit",
  ];
}

/** Queries Neo4j over its loopback HTTP transactional endpoint using the native environment. */
async function neo4jQuery(env, statement, parameters = {}) {
  const host = env.CEDAR_NEO4J_HOST ?? "127.0.0.1";
  const port = env.CEDAR_NEO4J_REST_PORT ?? "7474";
  const user = env.CEDAR_NEO4J_USER_NAME;
  const password = env.CEDAR_NEO4J_USER_PASSWORD;
  assert.ok(user && password, "Neo4j credentials are required to verify and clean up CedarDoiRegistration nodes");
  const response = await fetch(`http://${host}:${port}/db/neo4j/tx/commit`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: "Basic " + Buffer.from(`${user}:${password}`, "utf8").toString("base64"),
    },
    body: JSON.stringify({ statements: [{ statement, parameters }] }),
    signal: AbortSignal.timeout(15_000),
  });
  assert.equal(response.status, 200, `Neo4j query returned HTTP ${response.status}`);
  const body = await response.json();
  assert.deepEqual(body.errors ?? [], [], `Neo4j query errors: ${JSON.stringify(body.errors)}`);
  return body.results?.[0]?.data?.map(row => row.row) ?? [];
}

/** Launches a temporary isolated cedar-bridge-server pointed strictly at the local stand-in DataCite API. */
async function startIsolatedBridge({ env, dockerBridge, standIn, dataCiteTemplateId, repositoryId, password, prefix }) {
  assert.match(
    standIn.endpoint,
    /^http:\/\/127\.0\.0\.1:\d+\/dois$/,
    `Refusing to launch bridge against non-loopback DataCite endpoint: ${standIn.endpoint}`,
  );
  const scratch = mkdtempSync(join(tmpdir(), "cedar-datacite-bridge-"));
  const stagedJar = join(scratch, "cedar-bridge-server.jar");
  const configPath = join(scratch, "config.yml");
  const logPath = join(scratch, "bridge.log");
  let trustStoreFlags;
  try {
    stageBridgeJar(env, stagedJar, { dockerBridge });
    trustStoreFlags = stageTrustStoreJvmFlags(env, scratch, { dockerBridge });
  } catch (error) {
    rmSync(scratch, { recursive: true, force: true });
    throw error;
  }

  const httpPort = await ephemeralLoopbackPort();
  let adminPort = await ephemeralLoopbackPort();
  if (adminPort === httpPort) adminPort = await ephemeralLoopbackPort();

  writeFileSync(
    configPath,
    [
      "server:",
      "  applicationConnectors:",
      "    - type: http",
      "      bindHost: 127.0.0.1",
      "      useForwardedHeaders: true",
      "  adminConnectors:",
      "    - type: http",
      "      bindHost: 127.0.0.1",
      "  requestLog:",
      "    appenders: []",
      "logging:",
      "  level: WARN",
      "  loggers:",
      "    org.metadatacenter: WARN",
      "  appenders:",
      "    - type: file",
      `      currentLogFilename: ${JSON.stringify(logPath)}`,
      "      archive: false",
      "",
    ].join("\n"),
    "utf8",
  );

  const childEnv = {
    ...env,
    CEDAR_BRIDGE_HTTP_PORT: String(httpPort),
    CEDAR_BRIDGE_ADMIN_PORT: String(adminPort),
    CEDAR_BRIDGE_SERVER_HOST: "127.0.0.1",
    CEDAR_DATACITE_ENABLED: "true",
    CEDAR_DATACITE_API_ENDPOINT_URL: standIn.endpoint,
    CEDAR_DATACITE_REPOSITORY_ID: repositoryId,
    CEDAR_DATACITE_REPOSITORY_PASSWORD: password,
    CEDAR_DATACITE_REPOSITORY_PREFIX: prefix,
    CEDAR_DATACITE_TEMPLATE_ID: dataCiteTemplateId,
    CEDAR_COMP_TOX_API_PREFIX: standIn.compToxPrefix,
  };
  delete childEnv.CEDAR_ARTIFACT_SERVICE_API_KEY;
  delete childEnv.CEDAR_ARTIFACT_SERVICE_PREVIOUS_API_KEY;

  const java = childEnv.JAVA_HOME ? join(childEnv.JAVA_HOME, "bin", "java") : "java";
  const jvmFlags = [
    ...(childEnv.CEDAR_JVM_MITIGATIONS ?? "").split(/\s+/).filter(Boolean),
    ...trustStoreFlags,
    ...(dockerBridge ? ["-Xms64m", "-Xmx512m"] : []),
  ];
  const child = spawn(java, [...jvmFlags, "-jar", stagedJar, "server", configPath], {
    env: childEnv,
    stdio: ["ignore", "pipe", "pipe"],
  });

  let stderr = "";
  child.stderr.on("data", chunk => { stderr = (stderr + chunk.toString("utf8")).slice(-3000); });
  child.stdout.on("data", chunk => { stderr = (stderr + chunk.toString("utf8")).slice(-3000); });

  let exited = false;
  let exitInfo = "";
  const killOnExit = () => {
    if (!exited && child.pid) {
      try { child.kill("SIGKILL"); } catch {}
    }
  };
  process.once("exit", killOnExit);
  const exitPromise = new Promise(resolveExit => {
    child.once("exit", (code, signal) => {
      exited = true;
      process.off("exit", killOnExit);
      exitInfo = `code=${code} signal=${signal}`;
      resolveExit();
    });
    child.once("error", error => {
      exited = true;
      process.off("exit", killOnExit);
      exitInfo = `error=${error.message}`;
      resolveExit();
    });
  });

  const stop = async () => {
    process.off("exit", killOnExit);
    try {
      if (!exited && child.pid) {
        try { child.kill("SIGTERM"); } catch {}
        await Promise.race([
          exitPromise,
          new Promise(resolveWait => setTimeout(resolveWait, 5_000)),
        ]);
        if (!exited) {
          try { child.kill("SIGKILL"); } catch {}
          await Promise.race([
            exitPromise,
            new Promise(resolveWait => setTimeout(resolveWait, 2_000)),
          ]);
        }
      }
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }
  };

  const deadline = Date.now() + 90_000;
  let healthy = false;
  while (Date.now() < deadline) {
    if (exited) break;
    try {
      const response = await fetch(`http://127.0.0.1:${adminPort}/healthcheck`, {
        signal: AbortSignal.timeout(2_000),
      });
      if (response.status === 200) {
        healthy = true;
        break;
      }
    } catch {}
    await new Promise(resolveWait => setTimeout(resolveWait, 300));
  }

  if (!healthy) {
    const fileLog = existsSync(logPath) ? readFileSync(logPath, "utf8").slice(-3000) : "";
    await stop();
    throw new Error(
      `Isolated cedar-bridge-server failed to become healthy on 127.0.0.1:${adminPort}`
      + ` (${exited ? exitInfo : "timed out"}): ${fileLog || stderr}`,
    );
  }

  return {
    baseUrl: `http://127.0.0.1:${httpPort}`,
    adminUrl: `http://127.0.0.1:${adminPort}`,
    stop,
  };
}

/** Prepares the DataCite V4.4 template fixture for creation in the journey's temporary folder. */
function buildDataCiteTemplateBody(templateName) {
  const doc = readFixture("datacite-template.json");
  doc["@id"] = null;
  doc["pav:createdOn"] = null;
  doc["pav:createdBy"] = null;
  doc["pav:lastUpdatedOn"] = null;
  doc["oslc:modifiedBy"] = null;
  delete doc["pav:derivedFrom"];
  doc["schema:name"] = templateName;
  doc["schema:description"] = "Temporary DataCite V4.4 template for stand-in DOI E2E journey";
  doc["bibo:status"] = "bibo:draft";
  doc["pav:version"] = "0.0.1";
  return doc;
}

/** Prepares a minimal valid DataCite metadata instance referencing the temporary DataCite template. */
export function buildDataCiteMetadata({ dataCiteTemplateId, titleText, prefix }) {
  const doc = readFixture("datacite-required-only.json");
  // The server takes the publication year from its own clock in its local time zone, which this process shares.
  const year = new Date().getFullYear();
  doc["schema:name"] = titleText;
  doc["schema:description"] = "Temporary DataCite metadata instance for stand-in DOI E2E journey";
  doc["schema:isBasedOn"] = dataCiteTemplateId;
  doc["pav:derivedFrom"] = dataCiteTemplateId;
  doc.prefix = { "@value": prefix };
  doc.publicationYear = { "@type": "xsd:date", "@value": `${year}-01-01` };
  doc.title[0].title = { "@value": titleText };
  return doc;
}

/**
 * End-to-end DataCite DOI journey against real native CEDAR services, an isolated temporary
 * cedar-bridge-server process, and a loopback-only stand-in DataCite REST API server.
 *
 * Proves:
 *   1. Draft DOI creation, Neo4j CedarDoiRegistration persistence, and authorized metadata read.
 *   2. Authorization gate refusal on GET /datacite/doi-metadata/{id} (403 noReadAccessToArtifact
 *      for unauthorized reader, 404 resourceNotFound for unowned DOI) with zero DataCite calls.
 *   3. Findable DOI minting, artifact annotation attachment, graph metadata projection, and
 *      completed ATTACHED registration record state.
 */
export async function dataciteDoiJourney(args) {
  const { user, name, created, pass } = args;
  const { user2 } = await actors();
  const { env: nativeEnv, dockerBridge } = loadBridgeEnvironment();
  const folderId = await journeyFolder(args, "datacite-doi");
  const testPassword = randomBytes(16).toString("hex");
  const registeredSourceIds = [];

  // 1. Seed a temporary DataCite V4.4 template and an open, published source template inside our folder.
  const dataCiteTemplate = await call(
    user.auth,
    "POST",
    `/templates?folder_id=${enc(folderId)}`,
    buildDataCiteTemplateBody(`${name} DataCite V4.4`),
  );
  assert.equal(dataCiteTemplate.status, 201, `create DataCite template: ${dataCiteTemplate.text}`);
  const dataCiteTemplateId = dataCiteTemplate.body["@id"];
  created.push({ collection: "templates", id: dataCiteTemplateId });

  const sourceCreate = await call(
    user.auth,
    "POST",
    `/templates?folder_id=${enc(folderId)}`,
    artifactBody("template", `${name} DOI source template`),
  );
  assert.equal(sourceCreate.status, 201, `create source template: ${sourceCreate.text}`);
  const sourceId = sourceCreate.body["@id"];
  const sourcePath = `/templates/${enc(sourceId)}`;
  created.push({ collection: "templates", id: sourceId });
  registeredSourceIds.push(sourceId);

  // Publish the source template and mark it open so it satisfies DoiEligibility.
  const publishSource = await mutate(user.auth, "PATCH", `${sourcePath}/publication`, { newVersion: "1.0.0" }, {
    etagPath: sourcePath,
  });
  assert.equal(publishSource.status, 200, `publish source template: ${publishSource.text}`);

  const openSource = await mutate(user.auth, "PATCH", sourcePath, { isOpen: true }, {
    etagPath: `${sourcePath}/details`,
  });
  assert.equal(openSource.status, 200, `open source template: ${openSource.text}`);

  const standIn = await startDataCiteStandIn({
    repositoryId: DATACITE_REPOSITORY_ID,
    password: testPassword,
    prefix: DATACITE_PREFIX,
  });
  let bridge;
  try {
    bridge = await startIsolatedBridge({
      env: nativeEnv,
      dockerBridge,
      standIn,
      dataCiteTemplateId,
      repositoryId: DATACITE_REPOSITORY_ID,
      password: testPassword,
      prefix: DATACITE_PREFIX,
    });
    const bridgeOpts = { base: bridge.baseUrl };

    // ── Scenario 1: Draft DOI creation ──────────────────────────────────────────
    const formStart = await call(user.auth, "GET", `/datacite/doi-form?source_artifact_id=${enc(sourceId)}`, undefined, bridgeOpts);
    assert.equal(formStart.status, 200, `GET /datacite/doi-form: ${formStart.text}`);
    assert.equal(formStart.body?.draftDoi, null, "new artifact starts with no draft DOI");

    const draftMetadata = buildDataCiteMetadata({
      dataCiteTemplateId,
      titleText: `${name} Draft DOI Title`,
      prefix: DATACITE_PREFIX,
    });
    const draftCreate = await call(user.auth, "POST", "/datacite/dois", {
      sourceArtifactId: sourceId,
      state: "draft",
      metadata: draftMetadata,
    }, bridgeOpts);
    assert.equal(draftCreate.status, 201, `POST /datacite/dois (draft): ${draftCreate.text}`);

    const doiId = draftCreate.body?.doiId;
    const doiName = draftCreate.body?.doiName;
    assert.ok(doiId && doiId.startsWith(`${DATACITE_PREFIX}/`), `unexpected doiId: ${doiId}`);
    assert.equal(doiName, `https://doi.org/${doiId}`);
    assert.equal(draftCreate.headers.get("location"), doiName);

    // Stand-in DataCite server recorded the draft DOI with verified Basic Auth.
    assert.equal(standIn.state(doiId), "draft", "stand-in DataCite should hold DOI in draft state");
    assert.ok(
      standIn.requests().some(req => req.call === "CREATE" && req.authorized && req.status === 201 && req.doi === doiId),
      "stand-in DataCite should record authorized POST /dois",
    );

    // Neo4j holds the persisted CedarDoiRegistration node in DRAFT state.
    const draftRows = await neo4jQuery(
      nativeEnv,
      "MATCH (r:CedarDoiRegistration {sourceArtifactId: $id}) RETURN r.doi, r.state",
      { id: sourceId },
    );
    assert.deepEqual(draftRows, [[doiId, "DRAFT"]], "Neo4j CedarDoiRegistration must record DRAFT state");

    // Draft is not attached to the source artifact yet.
    const sourceAfterDraft = await call(user.auth, "GET", sourcePath);
    assert.equal(sourceAfterDraft.status, 200);
    assert.equal(sourceAfterDraft.body?._annotations?.[DATACITE_DOI_URI], undefined, "draft DOI must not attach to artifact");

    // Opening the DOI form now resumes the saved draft DOI.
    const formResume = await call(user.auth, "GET", `/datacite/doi-form?source_artifact_id=${enc(sourceId)}`, undefined, bridgeOpts);
    assert.equal(formResume.status, 200, `GET /datacite/doi-form (resume): ${formResume.text}`);
    assert.equal(formResume.body?.draftDoi, doiId);

    // Authorized reader (owner) reads draft metadata via GET /datacite/doi-metadata/{id}.
    const authorizedRead = await call(user.auth, "GET", `/datacite/doi-metadata/${enc(doiName)}`, undefined, bridgeOpts);
    assert.equal(authorizedRead.status, 200, `authorized GET /datacite/doi-metadata: ${authorizedRead.text}`);
    assert.equal(authorizedRead.body?.data?.id, doiId);
    assert.equal(authorizedRead.body?.data?.attributes?.state, "draft");

    pass(
      "draft-doi-creation",
      "Creating a draft DOI records it on the local stand-in DataCite API, persists the DRAFT registration record in Neo4j, and lets an authorized reader fetch its metadata",
    );

    // ── Scenario 2: Authorization gate refusal with zero DataCite calls ─────────
    const countBeforeRefusals = standIn.dataCiteRequestCount();

    const unauthorizedRead = await call(user2.auth, "GET", `/datacite/doi-metadata/${enc(doiName)}`, undefined, bridgeOpts);
    assert.equal(unauthorizedRead.status, 403, `unauthorized GET /datacite/doi-metadata: ${unauthorizedRead.text}`);
    assert.equal(unauthorizedRead.body?.errorKey, "noReadAccessToArtifact");
    assert.equal(
      standIn.dataCiteRequestCount(),
      countBeforeRefusals,
      "unauthorized GET /datacite/doi-metadata must make zero requests to DataCite",
    );

    const unownedDoi = `https://doi.org/${DATACITE_PREFIX}/unowned-${Date.now()}`;
    const unownedRead = await call(user.auth, "GET", `/datacite/doi-metadata/${enc(unownedDoi)}`, undefined, bridgeOpts);
    assert.equal(unownedRead.status, 404, `unowned GET /datacite/doi-metadata: ${unownedRead.text}`);
    assert.equal(unownedRead.body?.errorKey, "resourceNotFound");
    assert.equal(
      standIn.dataCiteRequestCount(),
      countBeforeRefusals,
      "unowned DOI GET /datacite/doi-metadata must make zero requests to DataCite",
    );

    // Granting user2 viewer permission allows reading metadata; revoking it restores the 403 gate with zero DataCite calls.
    const grantViewer = await mutate(
      user.auth,
      "PUT",
      `${sourcePath}/permissions`,
      permissions(user.profile["@id"], { users: [[user2.profile["@id"], "viewer"]] }),
    );
    assert.equal(grantViewer.status, 200, `grant viewer permission: ${grantViewer.text}`);

    const grantedRead = await call(user2.auth, "GET", `/datacite/doi-metadata/${enc(doiName)}`, undefined, bridgeOpts);
    assert.equal(grantedRead.status, 200, `viewer GET /datacite/doi-metadata: ${grantedRead.text}`);
    assert.equal(grantedRead.body?.data?.id, doiId);

    const revokeViewer = await mutate(
      user.auth,
      "PUT",
      `${sourcePath}/permissions`,
      permissions(user.profile["@id"]),
    );
    assert.equal(revokeViewer.status, 200, `revoke viewer permission: ${revokeViewer.text}`);

    const countAfterRevoke = standIn.dataCiteRequestCount();
    const revokedRead = await call(user2.auth, "GET", `/datacite/doi-metadata/${enc(doiName)}`, undefined, bridgeOpts);
    assert.equal(revokedRead.status, 403, `revoked GET /datacite/doi-metadata: ${revokedRead.text}`);
    assert.equal(revokedRead.body?.errorKey, "noReadAccessToArtifact");
    assert.equal(
      standIn.dataCiteRequestCount(),
      countAfterRevoke,
      "revoked reader GET /datacite/doi-metadata must make zero requests to DataCite",
    );

    pass(
      "metadata-auth-gate",
      "GET /datacite/doi-metadata refuses a signed-in user without read access (403 noReadAccessToArtifact) and an unowned DOI (404 resourceNotFound) with zero requests to DataCite",
    );

    // ── Scenario 3: Findable DOI minting ────────────────────────────────────────
    const publishMetadata = buildDataCiteMetadata({
      dataCiteTemplateId,
      titleText: `${name} Findable DOI Title`,
      prefix: DATACITE_PREFIX,
    });
    const published = await call(user.auth, "POST", "/datacite/dois", {
      sourceArtifactId: sourceId,
      state: "publish",
      metadata: publishMetadata,
    }, bridgeOpts);
    assert.equal(published.status, 201, `POST /datacite/dois (publish): ${published.text}`);
    assert.equal(published.body?.doiId, doiId, "publishing a draft promotes the same DOI");
    assert.equal(published.body?.doiName, doiName);
    assert.equal(published.headers.get("location"), doiName);

    // Stand-in DataCite server recorded the publish event and holds the DOI in findable state.
    assert.equal(standIn.state(doiId), "findable", "stand-in DataCite must hold published DOI in findable state");
    assert.ok(
      standIn.requests().some(req => req.call === "UPDATE" && req.event === "publish" && req.status === 200 && req.doi === doiId),
      "stand-in DataCite should record PUT /dois/{doi} with publish event",
    );

    // Artifact document carries the DOI annotation and graph details carry the projected DOI.
    const sourceAfterPublish = await call(user.auth, "GET", sourcePath);
    assert.equal(sourceAfterPublish.status, 200, `read published artifact: ${sourceAfterPublish.text}`);
    assert.equal(
      sourceAfterPublish.body?._annotations?.[DATACITE_DOI_URI]?.["@id"],
      doiName,
      "artifact document must carry the minted DOI in _annotations",
    );

    const details = await call(user.auth, "GET", `${sourcePath}/details`);
    assert.equal(details.status, 200, `read artifact details: ${details.text}`);
    const graphNode = details.body?.pathInfo?.find(entry => entry?.["@id"] === sourceId);
    assert.equal(graphNode?.doi, doiName, "graph details pathInfo must project the minted DOI");

    // Neo4j registration record reflects completed ATTACHED state, and re-opening the form answers 409.
    const attachedRows = await neo4jQuery(
      nativeEnv,
      "MATCH (r:CedarDoiRegistration {sourceArtifactId: $id}) RETURN r.doi, r.state",
      { id: sourceId },
    );
    assert.deepEqual(attachedRows, [[doiId, "ATTACHED"]], "Neo4j CedarDoiRegistration must reach ATTACHED state");

    const formAfterPublish = await call(user.auth, "GET", `/datacite/doi-form?source_artifact_id=${enc(sourceId)}`, undefined, bridgeOpts);
    assert.equal(formAfterPublish.status, 409, `GET /datacite/doi-form after publish: ${formAfterPublish.text}`);
    assert.equal(formAfterPublish.body?.errorKey, "doiAlreadyExists");
    assert.equal(formAfterPublish.body?.parameters?.doi, doiName);

    // Metadata read reflects findable state for owner and stays refused for user2 with zero DataCite calls.
    const ownerFindableRead = await call(user.auth, "GET", `/datacite/doi-metadata/${enc(doiName)}`, undefined, bridgeOpts);
    assert.equal(ownerFindableRead.status, 200);
    assert.equal(ownerFindableRead.body?.data?.attributes?.state, "findable");

    const countAfterFindable = standIn.dataCiteRequestCount();
    const user2FindableRefusal = await call(user2.auth, "GET", `/datacite/doi-metadata/${enc(doiName)}`, undefined, bridgeOpts);
    assert.equal(user2FindableRefusal.status, 403);
    assert.equal(user2FindableRefusal.body?.errorKey, "noReadAccessToArtifact");
    assert.equal(standIn.dataCiteRequestCount(), countAfterFindable);

    pass(
      "findable-doi-minting",
      "Publishing a DOI mints a findable DOI on the local stand-in DataCite API, attaches it to the artifact document and graph metadata, and advances the bridge registration record to ATTACHED",
    );
  } finally {
    const cleanupErrors = [];
    if (bridge) {
      try { await bridge.stop(); } catch (error) { cleanupErrors.push(`stop bridge: ${error.message}`); }
    }
    try { await standIn.close(); } catch (error) { cleanupErrors.push(`close stand-in: ${error.message}`); }
    if (registeredSourceIds.length) {
      try {
        await neo4jQuery(
          nativeEnv,
          "MATCH (r:CedarDoiRegistration) WHERE r.sourceArtifactId IN $ids DETACH DELETE r",
          { ids: registeredSourceIds },
        );
      } catch (error) {
        cleanupErrors.push(`clean CedarDoiRegistration: ${error.message}`);
      }
    }
    if (cleanupErrors.length) {
      throw new Error(`datacite-doi teardown failed: ${cleanupErrors.join("; ")}`);
    }
  }
}
