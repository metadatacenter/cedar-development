import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.metadatacenter.terms.store.CatalogStore;
import org.metadatacenter.terms.store.SnapshotStore;

import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;

/** Apply an explicit source-identity review to a new local catalog copy; never deploy it. */
public class RepairSourceIdentity {
  static String sha(Path path) throws Exception {
    var digest = MessageDigest.getInstance("SHA-256");
    try (var in = Files.newInputStream(path)) {
      byte[] buffer = new byte[1024 * 1024]; int n;
      while ((n = in.read(buffer)) != -1) digest.update(buffer, 0, n);
    }
    return HexFormat.of().formatHex(digest.digest());
  }

  static CatalogStore.SnapshotIdentity identity(JsonNode row) {
    return new CatalogStore.SnapshotIdentity(row.get("name").asText(), row.get("iri").asText(),
        row.get("rawNamespace").asText());
  }

  public static void main(String[] args) throws Exception {
    if (args.length < 2 || args.length > 3 || (args.length == 3 && !args[2].equals("--apply")))
      throw new IllegalArgumentException("RepairSourceIdentity <review.json> <new-candidate.sqlite> [--apply]");
    var mapper = new ObjectMapper(); var plan = mapper.readTree(Files.readString(Path.of(args[0])));
    Path baseline = Path.of(plan.get("baselineCatalog").asText()).toRealPath();
    Path candidate = Path.of(args[1]).toAbsolutePath().normalize();
    if (!candidate.getParent().toRealPath().equals(baseline.getParent()) || Files.exists(candidate)
        || candidate.getFileName().toString().equals("catalog.sqlite"))
      throw new IllegalArgumentException("Use a new, separately named candidate beside the baseline catalog");
    if (!sha(baseline).equals(plan.get("baselineSha256").asText()))
      throw new IllegalStateException("Baseline changed since review");
    if (!plan.path("evidence").isArray() || plan.get("evidence").isEmpty())
      throw new IllegalStateException("Retained review evidence is required");
    for (var evidence : plan.get("evidence"))
      if (!sha(Path.of(evidence.get("path").asText())).equals(evidence.get("sha256").asText()))
        throw new IllegalStateException("Review evidence changed");
    Set<String> seen = new HashSet<>();
    try (var catalog = CatalogStore.openForRead(baseline.toString())) {
      for (var source : plan.get("sources")) {
        String a = source.get("acronym").asText();
        if (!seen.add(a)) throw new IllegalStateException("Duplicate source review");
        if (!catalog.resolveLatest(a).orElseThrow().versionId().equals(source.get("expectedCurrent").asText()))
          throw new IllegalStateException("Current version changed: " + a);
        Set<String> held = new HashSet<>(); catalog.listSnapshots(a).forEach(s -> held.add(s.versionId()));
        Set<String> reviewed = new HashSet<>();
        for (var row : source.get("versions")) {
          String version = row.get("versionId").asText();
          if (!reviewed.add(version)) throw new IllegalStateException("Duplicate version review");
          var snapshot = catalog.resolveVersion(a, version).orElseThrow();
          if (!sha(Path.of(snapshot.filePath())).equals(row.get("fileSha256").asText()))
            throw new IllegalStateException("Snapshot changed: " + a + "@" + version);
          if (!catalog.snapshotProvenance(version, a).orElseThrow().backend().equals(row.get("backend").asText()))
            throw new IllegalStateException("Provider provenance changed");
          // Namespace evidence supplements the reviewed source files; acronym alone proves nothing.
          try (var store = SnapshotStore.openForRead(snapshot.filePath())) {
            if (store.allConceptIris().stream().noneMatch(iri -> iri.startsWith(identity(row).rawNamespace())))
              throw new IllegalStateException("Reviewed namespace absent from snapshot: " + a);
          }
        }
        if (!held.equals(reviewed) || !held.contains(source.get("targetVersion").asText()))
          throw new IllegalStateException("Review must cover every held version and its target");
      }
    }
    if (seen.isEmpty()) throw new IllegalStateException("No sources reviewed");
    if (args.length == 2) { System.out.println("IDENTITY_REVIEW_VALIDATED; no files changed"); return; }
    Files.copy(baseline, candidate);
    try (var catalog = CatalogStore.openFile(candidate.toString())) {
      catalog.initSchema();
      for (var source : plan.get("sources")) {
        Map<String, CatalogStore.SnapshotIdentity> identities = new HashMap<>();
        source.get("versions").forEach(row -> identities.put(row.get("versionId").asText(), identity(row)));
        catalog.promoteReviewedIdentity(source.get("acronym").asText(), source.get("expectedCurrent").asText(),
            source.get("targetVersion").asText(), identities);
      }
    }
    if (!sha(baseline).equals(plan.get("baselineSha256").asText()))
      throw new IllegalStateException("Baseline changed during repair; candidate is not approved");
    System.out.println("LOCAL_IDENTITY_CANDIDATE_CREATED " + candidate + "; deployment requires separate verification");
  }
}
