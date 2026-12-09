package org.metadatacenter.terms;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.metadatacenter.terms.search.*;
import org.metadatacenter.terms.store.*;
import org.metadatacenter.cedar.terminology.validation.integratedsearch.ValueConstraints;
import java.nio.file.*;
import java.util.*;

/** Verify each reviewed historical identity through the packaged search and membership services. */
public class SourceIdentityGate {
  public static void main(String[] args) throws Exception {
    var json = new ObjectMapper(); var plan = json.readTree(Files.readString(Path.of(args[1])));
    Set<String> sources = new HashSet<>(); plan.get("sources").forEach(s -> sources.add(s.get("acronym").asText()));
    int checked = 0;
    try (var catalog = CatalogStore.openForRead(args[0]); var provider = new CatalogSnapshotProvider(catalog, sources)) {
      var legacy = new SqliteTerminologyService(provider);
      var search = new VersionAwareSearchService(provider, null);
      var descriptions = new ResourceDescriptionService(provider);
      for (var source : plan.get("sources")) {
        String a = source.get("acronym").asText();
        if (!catalog.resolveLatest(a).orElseThrow().versionId().equals(source.get("targetVersion").asText()))
          throw new IllegalStateException("Latest identity not promoted: " + a);
        for (var row : source.get("versions")) {
          String version = row.get("versionId").asText(), identity = row.get("iri").asText();
          var snapshot = provider.forOntology(a, version).orElseThrow();
          String term = snapshot.allConceptsDetailed().stream().filter(c -> !c.obsolete()
              && c.iri().startsWith(row.get("rawNamespace").asText())).findFirst().orElseThrow().iri();
          var vc = json.readValue("{\"ontologies\":[{\"acronym\":\"" + a + "\",\"iri\":\"" + identity
              + "\",\"version\":\"" + version + "\"}]}", ValueConstraints.class);
          if (!legacy.verifyTerm(term, vc, null).status().equals("passed"))
            throw new IllegalStateException("Pinned membership lost: " + a + "@" + version);
          if (legacy.integratedSearch(Optional.of(term), vc, 1, 10, null).getCollection().stream().noneMatch(t -> term.equals(t.getLdId())))
            throw new IllegalStateException("Pinned legacy search lost: " + a);
          var response = search.search(new SearchRequest(term, List.of("class"), List.of(
              new SearchRequest.SourceSelector(null, a, new SearchRequest.VersionSelector(version))), null));
          var block = response.sources().get(0);
          if (!identity.equals(block.sourceIri()) || !row.get("name").asText().equals(block.sourceName())
              || response.results().get("class").collection().isEmpty())
            throw new IllegalStateException("Versioned search reports wrong identity: " + a);
          var ref = new ResourceDescription.Reference("class", null, a, identity, term, null,
              new SearchResponse.VersionInfo(version, null, null));
          if (!descriptions.describe(ref).constraint().sourceIri().equals(identity))
            throw new IllegalStateException("Resource identity changed: " + a);
          checked++;
          System.out.println("PASS pinned search, description and membership: " + a + " " + version + " " + identity);
        }
        if (provider.forOntology(a, "missing-identity-pin").isPresent())
          throw new IllegalStateException("Missing pin silently resolved");
      }
    }
    System.out.println("PASS " + checked + " historical snapshot identities");
  }
}
