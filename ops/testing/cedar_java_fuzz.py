#!/usr/bin/env python3
"""Coverage-guided Java parser fuzzing for CEDAR using Jazzer (zero checkout POM edits).

Generates a disposable scratch Maven project that depends on the locally installed CEDAR
library JARs and ``com.code-intelligence:jazzer-junit``, compiles the selected fuzz target,
and executes coverage-guided fuzzing via libFuzzer with corpus and crash-reproducer retention
under ``$CEDAR_HOME/.cedar/reports/java-fuzz/<target>/``.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Optional
import xml.etree.ElementTree as ET


JAZZER_VERSION = "0.30.0"
JUNIT_JUPITER_VERSION = "5.11.4"
SUREFIRE_VERSION = "3.5.4"
COMPILER_VERSION = "3.14.1"
_MVN_NS = {"m": "http://maven.apache.org/POM/4.0.0"}


@dataclass(frozen=True)
class FuzzTargetSpec:
    name: str
    description: str
    repo: str
    group_id: str
    artifact_id: str
    test_class_name: str
    source_template: str


YAML_READER_SOURCE = """package org.metadatacenter.fuzz;

import com.code_intelligence.jazzer.api.FuzzedDataProvider;
import com.code_intelligence.jazzer.junit.FuzzTest;
import java.io.IOException;
import java.util.LinkedHashMap;
import org.metadatacenter.artifacts.model.reader.ArtifactParseException;
import org.metadatacenter.artifacts.model.reader.ArtifactSourceParser;
import org.metadatacenter.artifacts.model.reader.YamlArtifactReader;

class YamlArtifactReaderFuzzTest {

  private static final YamlArtifactReader READER = new YamlArtifactReader();

  @FuzzTest(maxDuration = "__DURATION__")
  void fuzzYamlArtifactReader(FuzzedDataProvider data) {
    int kind = data.consumeInt(0, 3);
    String yaml = data.consumeRemainingAsString();
    LinkedHashMap<String, Object> parsed;
    try {
      parsed = ArtifactSourceParser.yaml(yaml);
    } catch (IOException | IllegalArgumentException expected) {
      return;
    }
    try {
      switch (kind) {
        case 0 -> READER.readTemplateSchemaArtifact(parsed);
        case 1 -> READER.readElementSchemaArtifact(parsed);
        case 2 -> READER.readFieldSchemaArtifact(parsed);
        default -> READER.readTemplateInstanceArtifact(parsed);
      }
    } catch (ArtifactParseException | IllegalArgumentException | UnsupportedOperationException expected) {
      // Expected refusal on malformed YAML artifact input.
    }
  }
}
"""

JSON_READER_SOURCE = """package org.metadatacenter.fuzz;

import com.code_intelligence.jazzer.api.FuzzedDataProvider;
import com.code_intelligence.jazzer.junit.FuzzTest;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.IOException;
import org.metadatacenter.artifacts.model.reader.ArtifactParseException;
import org.metadatacenter.artifacts.model.reader.ArtifactSourceParser;
import org.metadatacenter.artifacts.model.reader.JsonArtifactReader;

class JsonArtifactReaderFuzzTest {

  private static final JsonArtifactReader READER = new JsonArtifactReader();

  @FuzzTest(maxDuration = "__DURATION__")
  void fuzzJsonArtifactReader(FuzzedDataProvider data) {
    int kind = data.consumeInt(0, 3);
    String json = data.consumeRemainingAsString();
    ObjectNode parsed;
    try {
      parsed = ArtifactSourceParser.json(json);
    } catch (IOException | IllegalArgumentException expected) {
      return;
    }
    try {
      switch (kind) {
        case 0 -> READER.readTemplateSchemaArtifact(parsed);
        case 1 -> READER.readElementSchemaArtifact(parsed);
        case 2 -> READER.readFieldSchemaArtifact(parsed);
        default -> READER.readTemplateInstanceArtifact(parsed);
      }
    } catch (ArtifactParseException | IllegalArgumentException | UnsupportedOperationException expected) {
      // Expected refusal on malformed JSON artifact input.
    }
  }
}
"""

VALIDATOR_SOURCE = """package org.metadatacenter.fuzz;

import com.code_intelligence.jazzer.api.FuzzedDataProvider;
import com.code_intelligence.jazzer.junit.FuzzTest;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import org.metadatacenter.model.validation.CedarValidator;

class CedarValidatorFuzzTest {

  private static final ObjectMapper MAPPER = new ObjectMapper();
  private static final CedarValidator VALIDATOR = new CedarValidator();

  @FuzzTest(maxDuration = "__DURATION__")
  void fuzzCedarValidator(FuzzedDataProvider data) {
    int kind = data.consumeInt(0, 2);
    String json = data.consumeRemainingAsString();
    JsonNode node;
    try {
      node = MAPPER.readTree(json);
    } catch (IOException expected) {
      return;
    }
    if (node == null) {
      return;
    }
    try {
      switch (kind) {
        case 0 -> VALIDATOR.validateTemplate(node);
        case 1 -> VALIDATOR.validateTemplateElement(node);
        default -> VALIDATOR.validateTemplateField(node);
      }
    } catch (IOException | IllegalArgumentException expected) {
      // Expected refusal on malformed schema input.
    }
  }
}
"""

TARGETS: dict[str, FuzzTargetSpec] = {
    "yaml-reader": FuzzTargetSpec(
        name="yaml-reader",
        description="Fuzz ArtifactSourceParser.yaml + YamlArtifactReader across all four artifact kinds.",
        repo="cedar-artifact-library",
        group_id="org.metadatacenter",
        artifact_id="cedar-artifact-library",
        test_class_name="YamlArtifactReaderFuzzTest",
        source_template=YAML_READER_SOURCE,
    ),
    "json-reader": FuzzTargetSpec(
        name="json-reader",
        description="Fuzz ArtifactSourceParser.json + JsonArtifactReader across all four artifact kinds.",
        repo="cedar-artifact-library",
        group_id="org.metadatacenter",
        artifact_id="cedar-artifact-library",
        test_class_name="JsonArtifactReaderFuzzTest",
        source_template=JSON_READER_SOURCE,
    ),
    "validator": FuzzTargetSpec(
        name="validator",
        description="Fuzz CedarValidator template, element, and field validation entry points.",
        repo="cedar-model-validation-library",
        group_id="org.metadatacenter",
        artifact_id="cedar-model-validation-library",
        test_class_name="CedarValidatorFuzzTest",
        source_template=VALIDATOR_SOURCE,
    ),
}


def read_pom_version(pom_path: Path) -> str:
    root = ET.parse(pom_path).getroot()
    version = root.findtext("m:version", default="", namespaces=_MVN_NS).strip()
    if not version:
        version = root.findtext("m:parent/m:version", default="", namespaces=_MVN_NS).strip()
    if not version:
        raise ValueError(f"Could not determine Maven version from {pom_path}")
    return version


def render_scratch_pom(target: FuzzTargetSpec, version: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0"
         xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 http://maven.apache.org/xsd/maven-4.0.0.xsd">
  <modelVersion>4.0.0</modelVersion>
  <groupId>org.metadatacenter.scratch</groupId>
  <artifactId>cedar-fuzz-{target.name}</artifactId>
  <version>0.0.1-SNAPSHOT</version>

  <properties>
    <maven.compiler.release>17</maven.compiler.release>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
  </properties>

  <dependencyManagement>
    <dependencies>
      <dependency>
        <groupId>org.junit</groupId>
        <artifactId>junit-bom</artifactId>
        <version>{JUNIT_JUPITER_VERSION}</version>
        <type>pom</type>
        <scope>import</scope>
      </dependency>
    </dependencies>
  </dependencyManagement>

  <dependencies>
    <dependency>
      <groupId>{target.group_id}</groupId>
      <artifactId>{target.artifact_id}</artifactId>
      <version>{version}</version>
    </dependency>
    <dependency>
      <groupId>com.code-intelligence</groupId>
      <artifactId>jazzer-junit</artifactId>
      <version>{JAZZER_VERSION}</version>
      <scope>test</scope>
    </dependency>
    <dependency>
      <groupId>org.junit.jupiter</groupId>
      <artifactId>junit-jupiter</artifactId>
      <version>{JUNIT_JUPITER_VERSION}</version>
      <scope>test</scope>
    </dependency>
  </dependencies>

  <build>
    <plugins>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-compiler-plugin</artifactId>
        <version>{COMPILER_VERSION}</version>
      </plugin>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-surefire-plugin</artifactId>
        <version>{SUREFIRE_VERSION}</version>
      </plugin>
    </plugins>
  </build>
</project>
"""


def write_scratch_project(scratch: Path, target: FuzzTargetSpec, version: str, duration: str) -> Path:
    (scratch / "pom.xml").write_text(render_scratch_pom(target, version), encoding="utf-8")
    src_dir = scratch / "src" / "test" / "java" / "org" / "metadatacenter" / "fuzz"
    src_dir.mkdir(parents=True, exist_ok=True)
    test_file = src_dir / f"{target.test_class_name}.java"
    test_file.write_text(target.source_template.replace("__DURATION__", duration), encoding="utf-8")
    return test_file


def seed_corpus(cedar_home: Path, target: FuzzTargetSpec, corpus_dir: Path, max_seeds: int = 20) -> int:
    """Seed the corpus directory with a handful of real shared-corpus artifacts when present."""
    corpus_dir.mkdir(parents=True, exist_ok=True)
    artifacts_root = cedar_home / "cedar-test-artifacts" / "artifacts"
    if not artifacts_root.is_dir():
        return 0
    suffix = ".yaml" if target.name == "yaml-reader" else ".json"
    copied = 0
    for candidate in sorted(artifacts_root.rglob(f"*{suffix}")):
        if copied >= max_seeds:
            break
        if candidate.stat().st_size > 65536:
            continue
        dest = corpus_dir / f"seed-{copied:02d}-{candidate.name}"
        if not dest.exists():
            shutil.copy2(candidate, dest)
        copied += 1
    return copied


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run coverage-guided Jazzer fuzzing on CEDAR Java parsers.")
    parser.add_argument("target", choices=sorted(TARGETS.keys()), help="Parser fuzz target to execute.")
    parser.add_argument("--cedar-home", type=Path, default=Path(os.environ.get("CEDAR_HOME", Path.home() / "CEDAR")))
    parser.add_argument("--duration", default="60s", help="Jazzer maxDuration (e.g. 30s, 2m, 10m).")
    parser.add_argument("--output", type=Path, help="Report/corpus output directory.")
    parser.add_argument("--keep-scratch", action="store_true", help="Keep the temporary scratch Maven project.")
    parser.add_argument("--plan", action="store_true", help="Print resolved fuzz plan as JSON without running.")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    target = TARGETS[args.target]
    repo_dir = args.cedar_home / target.repo
    pom_path = repo_dir / "pom.xml"
    if not pom_path.is_file():
        print(f"Missing POM for {target.repo}: {pom_path}", file=sys.stderr)
        return 2

    version = read_pom_version(pom_path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = args.output or (args.cedar_home / ".cedar" / "reports" / "java-fuzz" / target.name / stamp)
    corpus_dir = report_dir / "corpus"
    mvnw = repo_dir / "mvnw"
    mvn_exe = str(mvnw) if mvnw.is_file() else (shutil.which("mvn") or "mvn")

    plan = {
        "target": target.name,
        "description": target.description,
        "repository": target.repo,
        "artifact": f"{target.group_id}:{target.artifact_id}:{version}",
        "jazzerVersion": JAZZER_VERSION,
        "duration": args.duration,
        "reportDir": str(report_dir),
        "corpusDir": str(corpus_dir),
        "mavenExecutable": mvn_exe,
    }
    if args.plan:
        print(json.dumps(plan, indent=2))
        return 0

    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    seeded = seed_corpus(args.cedar_home, target, corpus_dir)

    scratch = Path(tempfile.mkdtemp(prefix=f"cedar-jazzer-{target.name}-"))
    log_path = report_dir / "jazzer.log"
    try:
        write_scratch_project(scratch, target, version, args.duration)
        if mvnw.is_file():
            shutil.copy2(mvnw, scratch / "mvnw")
            if (repo_dir / ".mvn").is_dir():
                shutil.copytree(repo_dir / ".mvn", scratch / ".mvn")
            mvn_cmd = "./mvnw"
        else:
            mvn_cmd = mvn_exe

        env = dict(os.environ)
        env["JAZZER_FUZZ"] = "1"
        cmd = [
            mvn_cmd,
            "-B",
            "test",
            f"-Dtest={target.test_class_name}",
            f"-Djazzer.instrumentation_includes=org.metadatacenter.**",
            f"-Djazzer.reproducer_path={report_dir}",
            f"-Djazzer.corpus={corpus_dir}",
        ]
        print(f"Fuzzing {target.name} ({target.artifact_id}:{version}, duration={args.duration}, seeds={seeded})...")
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = subprocess.run(cmd, cwd=scratch, env=env, stdout=log_file, stderr=subprocess.STDOUT, check=False)

        for crash in sorted(scratch.glob("Crash_*.java")):
            shutil.copy2(crash, report_dir / crash.name)
        for repro in sorted(scratch.glob("crash-*")):
            shutil.copy2(repro, report_dir / repro.name)

        crashes = sorted(p.name for p in report_dir.glob("Crash_*.java"))
        print(f"Jazzer finished: exit={proc.returncode}, crashes={len(crashes)} (log: {log_path})")
        if crashes:
            print(f"Crash reproducers saved in {report_dir}: {', '.join(crashes)}")
        return proc.returncode
    finally:
        if not args.keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
        else:
            print(f"Kept scratch project at {scratch}")


if __name__ == "__main__":
    raise SystemExit(main())
