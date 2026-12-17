import com.fasterxml.jackson.databind.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import org.metadatacenter.terms.SqliteTerminologyService.SnapshotProvider;
import org.metadatacenter.terms.research.ConstraintEvaluator;
import org.metadatacenter.terms.store.SnapshotStore;

/** Evaluate converted rules against isolated, exact snapshot inputs. Never opens a writable catalog. */
class FhirMembers {
  static final ObjectMapper json = new ObjectMapper();

  static void evaluate(JsonNode request) throws Exception {
    Map<String,SnapshotStore> stores = new HashMap<>();
    Map<String,String> versions = new HashMap<>();
    try {
      for (var source : request.path("sources")) {
        String name = source.required("name").asText();
        versions.put(name, source.required("pin").asText());
        var store = source.has("path") ? SnapshotStore.openForRead(source.get("path").asText())
                                       : SnapshotStore.openInMemory();
        stores.put(name,store);
        if (!source.has("path")) {
          store.initSchema();
          for (var term : source.required("terms")) store.addConcept(term.asText(),term.asText());
        }
      }
      SnapshotProvider provider = new SnapshotProvider() {
        public boolean supportsVersionPins() { return true; }
        public Optional<SnapshotStore> forOntology(String name) { return Optional.empty(); }
        public Optional<SnapshotStore> forOntology(String name, String pin) {
          return pin.equals(versions.get(name)) ? Optional.ofNullable(stores.get(name)) : Optional.empty();
        }
      };
      var rules = request.required("rules");
      var evaluator = new ConstraintEvaluator(provider, 100000);
      var result = evaluator.evaluate(rules,versions,ConstraintEvaluator.RootPolicy.INCLUSIVE,List.of(),null);
      var report = json.createObjectNode().put("status",result.status());
      report.set("members",json.valueToTree(result.members().keySet()));
      report.set("diagnostics",json.valueToTree(result.diagnostics()));
      if (rules.has("branches")) {
        var browse = new TreeSet<String>();
        for (var branch : rules.get("branches")) {
          var store = stores.get(branch.get("acronym").asText());
          for (var term : store.searchByLabelUnderRoot(branch.get("uri").asText(),"",false,0,0))
            browse.add(term.iri());
        }
        report.set("browse",json.valueToTree(browse));
      }
      System.out.println(report);
    } finally {
      for (var store : stores.values()) store.close();
    }
  }

  public static void main(String[] args) throws Exception {
    var reader = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
    for (String line; (line = reader.readLine()) != null;) evaluate(json.readTree(line));
  }
}
