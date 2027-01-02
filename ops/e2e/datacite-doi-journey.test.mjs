import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  bridgeRuntimeEnvironment,
  buildDataCiteMetadata,
  isDockerBridgeMode,
  stageBridgeJar,
  stageTrustStoreJvmFlags,
} from "./datacite-doi-journey.mjs";

/** The publication year the journey sends at an instant, on a machine in a time zone. */
function yearSent(t, zone, instant) {
  const before = process.env.TZ;
  t.after(() => {
    if (before === undefined) delete process.env.TZ;
    else process.env.TZ = before;
  });
  process.env.TZ = zone;
  t.mock.timers.enable({ apis: ["Date"], now: new Date(instant) });
  return buildDataCiteMetadata({ dataCiteTemplateId: "https://example.org/template", titleText: "Year", prefix: "10.1" })
    .publicationYear["@value"];
}

// The bridge server accepts only the current year of its own clock, which reads the machine's time zone.
for (const [when, zone, instant, year] of [
  ["west of Greenwich, in the last hours of the old year", "America/Los_Angeles", "2027-01-01T02:30:00Z", "2026-01-01"],
  ["west of Greenwich, once the year has turned there", "America/Los_Angeles", "2027-01-01T08:00:00Z", "2027-01-01"],
  ["east of Greenwich, in the first hours of the new year", "Asia/Tokyo", "2026-12-31T16:00:00Z", "2027-01-01"],
]) {
  test(`the DataCite journey sends the machine's own year: ${when}`, (t) => {
    assert.equal(yearSent(t, zone, instant), year);
  });
}

test("isDockerBridgeMode distinguishes full Docker deployments from native and hybrid modes", (t) => {
  const home = mkdtempSync(join(tmpdir(), "cedar-datacite-mode-"));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  mkdirSync(join(home, ".cedar"), { recursive: true });

  assert.equal(isDockerBridgeMode({}, home), false);
  assert.equal(isDockerBridgeMode({ CEDAR_DOCKER_MODE: "full" }, home), true);
  assert.equal(isDockerBridgeMode({ CEDAR_DOCKER_MODE: "hybrid" }, home), false);

  writeFileSync(join(home, ".cedar", "mode.json"), JSON.stringify({ mode: "native", profile: "develop" }));
  assert.equal(isDockerBridgeMode({}, home), false);

  writeFileSync(join(home, ".cedar", "mode.json"), JSON.stringify({ mode: "docker" }));
  assert.equal(isDockerBridgeMode({}, home), true);

  writeFileSync(join(home, ".cedar", "docker-deployment.json"), JSON.stringify({ mode: "hybrid" }));
  assert.equal(isDockerBridgeMode({}, home), false);

  writeFileSync(join(home, ".cedar", "docker-deployment.json"), JSON.stringify({ mode: "full" }));
  assert.equal(isDockerBridgeMode({}, home), true);
});

test("bridgeRuntimeEnvironment routes Docker bridge dependencies to published loopback ports", () => {
  const dockerProfile = {
    CEDAR_NEO4J_HOST: "192.168.17.205",
    CEDAR_NEO4J_BOLT_PORT: "7687",
    CEDAR_REDIS_PERSISTENT_HOST: "192.168.17.203",
    CEDAR_RESOURCE_SERVER_HOST: "192.168.17.107",
    CEDAR_USER_SERVER_HOST: "192.168.17.105",
    CEDAR_KEYCLOAK_HOST: "192.168.17.206",
  };
  assert.deepEqual(bridgeRuntimeEnvironment(dockerProfile, { dockerBridge: false }), dockerProfile);
  assert.deepEqual(bridgeRuntimeEnvironment(dockerProfile, { dockerBridge: true }), {
    CEDAR_NEO4J_HOST: "127.0.0.1",
    CEDAR_NEO4J_BOLT_PORT: "7687",
    CEDAR_REDIS_PERSISTENT_HOST: "127.0.0.1",
    CEDAR_RESOURCE_SERVER_HOST: "127.0.0.1",
    CEDAR_USER_SERVER_HOST: "127.0.0.1",
    CEDAR_KEYCLOAK_HOST: "127.0.0.1",
  });
});

test("stageBridgeJar extracts the running container jar in Docker mode and copies target jar in native mode", (t) => {
  const root = mkdtempSync(join(tmpdir(), "cedar-datacite-jar-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));

  const dockerCalls = [];
  const dockerDest = join(root, "from-docker.jar");
  stageBridgeJar({}, dockerDest, {
    dockerBridge: true,
    cedarHome: root,
    exec: (cmd, args) => {
      dockerCalls.push([cmd, args]);
      writeFileSync(args[2], "container-jar-bytes");
    },
  });
  assert.deepEqual(dockerCalls, [["docker", ["cp", "server-bridge:/cedar/app/cedar-server.jar", dockerDest]]]);
  assert.equal(readFileSync(dockerDest, "utf8"), "container-jar-bytes");

  const targetDir = join(root, "cedar-bridge-server", "cedar-bridge-server-application", "target");
  mkdirSync(targetDir, { recursive: true });
  writeFileSync(join(targetDir, "cedar-bridge-server-application-3.0.16-SNAPSHOT.jar"), "native-jar-bytes");
  const nativeDest = join(root, "from-native.jar");
  stageBridgeJar({ CEDAR_VERSION: "3.0.16-SNAPSHOT" }, nativeDest, {
    dockerBridge: false,
    cedarHome: root,
    exec: () => assert.fail("native mode must not call docker"),
  });
  assert.equal(readFileSync(nativeDest, "utf8"), "native-jar-bytes");
});

test("stageTrustStoreJvmFlags mirrors container CA trust when Docker enforces TLS verification", (t) => {
  const root = mkdtempSync(join(tmpdir(), "cedar-datacite-tls-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));

  assert.deepEqual(
    stageTrustStoreJvmFlags({ CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS: "true" }, root, { dockerBridge: true }),
    [],
  );
  assert.deepEqual(
    stageTrustStoreJvmFlags({ CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS: "false" }, root, { dockerBridge: false }),
    [],
  );

  const javaHome = join(root, "jdk");
  mkdirSync(join(javaHome, "lib", "security"), { recursive: true });
  writeFileSync(join(javaHome, "lib", "security", "cacerts"), "base-cacerts");
  const scratchWithJdk = join(root, "scratch-jdk");
  mkdirSync(scratchWithJdk, { recursive: true });
  const jdkCalls = [];
  const flags = stageTrustStoreJvmFlags(
    { JAVA_HOME: javaHome, CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS: "false" },
    scratchWithJdk,
    {
      dockerBridge: true,
      cedarHome: root,
      exec: (cmd, args) => {
        jdkCalls.push([cmd, args]);
        if (cmd === "docker" && args[0] === "cp") writeFileSync(args[2], "pem-ca-cert");
      },
    },
  );
  assert.deepEqual(flags, [
    `-Djavax.net.ssl.trustStore=${join(scratchWithJdk, "cacerts")}`,
    "-Djavax.net.ssl.trustStorePassword=changeit",
  ]);
  assert.equal(jdkCalls[0][0], "docker");
  assert.deepEqual(jdkCalls[0][1], ["cp", "server-bridge:/cedar/ca/ca.crt", join(scratchWithJdk, "ca.crt")]);
  assert.equal(jdkCalls.at(-1)[0], join(javaHome, "bin", "keytool"));
  assert.ok(jdkCalls.at(-1)[1].includes("-importcert"));

  const scratchFallback = join(root, "scratch-fallback");
  mkdirSync(scratchFallback, { recursive: true });
  const fallbackCalls = [];
  const fallbackFlags = stageTrustStoreJvmFlags(
    { CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS: "false" },
    scratchFallback,
    {
      dockerBridge: true,
      cedarHome: root,
      exec: (cmd, args) => {
        fallbackCalls.push([cmd, args]);
        writeFileSync(args[2], "container-cacerts");
      },
    },
  );
  assert.deepEqual(fallbackCalls, [
    ["docker", ["cp", "server-bridge:/cedar/truststore/cacerts", join(scratchFallback, "cacerts")]],
  ]);
  assert.deepEqual(fallbackFlags, [
    `-Djavax.net.ssl.trustStore=${join(scratchFallback, "cacerts")}`,
    "-Djavax.net.ssl.trustStorePassword=changeit",
  ]);
});
