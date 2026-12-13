import com.sun.net.httpserver.HttpServer;
import io.dropwizard.util.Duration;
import org.metadatacenter.config.TerminologyPolicy;
import org.metadatacenter.terms.ingest.BioPortalDownloader;
import org.metadatacenter.terms.ingest.IngestJob;
import org.metadatacenter.terms.ingest.SearchIndexJob;
import org.metadatacenter.terms.refresh.RefreshManager;
import org.metadatacenter.terms.store.CatalogStore;
import org.metadatacenter.terms.store.SearchIndexStore;

import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicInteger;

/** Runs real release checks, isolated candidate extraction and restart publication against loopback only. */
public final class RefreshLifecycleGate {
  private static final AtomicInteger revision = new AtomicInteger(1);
  private static final String KEY = "local-fixture";

  private static String answer(String path) {
    if (path.endsWith("/submissions")) return """
        [{"submissionId":%d,"version":"v%d","submissionStatus":["RDF","INDEXED"],"hasOntologyLanguage":"OWL"}]
        """.formatted(revision.get(),revision.get());
    if (path.endsWith("/download")) return """
        @prefix owl: <http://www.w3.org/2002/07/owl#> .
        @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
        <https://example.org/test> a owl:Ontology .
        <https://example.org/test/A> a owl:Class ; rdfs:label "First" .
        <https://example.org/test/B> a owl:Class ; rdfs:subClassOf <https://example.org/test/A> ; rdfs:label "Second %d" .
        """.formatted(revision.get());
    return "{\"viewingRestriction\":\"public\",\"name\":\"Test\"}";
  }

  public static void main(String[] args) throws Exception {
    Path root = Files.createTempDirectory(Path.of(args[0]),"refresh-fixture-");
    Path catalog = root.resolve("catalog.sqlite"), index = root.resolve("search-index.sqlite");
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
    server.createContext("/ontologies/EX", exchange -> {
      try (exchange) {
        if (!("apikey token=" + KEY).equals(exchange.getRequestHeaders().getFirst("Authorization"))) {
          exchange.sendResponseHeaders(401,-1);
          return;
        }
        String path = exchange.getRequestURI().getPath();
        var body = answer(path).getBytes(StandardCharsets.UTF_8);
        if (path.endsWith("/download")) exchange.getResponseHeaders().set("Content-Disposition","attachment; filename=test.ttl");
        exchange.sendResponseHeaders(200,body.length);
        exchange.getResponseBody().write(body);
      }
    });
    server.start();
    String base = "http://127.0.0.1:" + server.getAddress().getPort();
    try {
      String old;
      try (var c = CatalogStore.openFile(catalog.toString()); var i = SearchIndexStore.openFile(index.toString())) {
        c.initSchema();
        i.initSchema();
        old = new IngestJob(new BioPortalDownloader(KEY,base)).ingestLatest(c,"EX",root.resolve("snapshots")).versionId();
        new SearchIndexJob(c,i).indexOntology("EX",true,0);
      }
      revision.incrementAndGet();
      String approval = "", candidate = "";
      for (int run = 0; run < 3; run++) {
        var policy = new TerminologyPolicy(new TerminologyPolicy.Refresh(true,Duration.minutes(1),1,Duration.days(1)),
            new TerminologyPolicy.Ingestion(true,args[1],512,1,Set.of("EX"),512,1,7,run==0 ? Map.of() :
                Map.of("EX",run==1 ? "0".repeat(64) : approval)),Map.of(),Map.of());
        try (var manager = new RefreshManager(catalog,Set.of("EX"),policy,base,KEY,"",index)) {
          manager.start();
          for (int n=0; n<300; n++) {
            var row = manager.statuses().get("EX");
            if (row != null && !Set.of("Pending","Staging").contains(row.status())) break;
            Thread.sleep(100);
          }
          var row = manager.statuses().get("EX");
          if (row == null || !(run<2 ? "Ready" : "Current").equals(row.status())) throw new AssertionError(row);
          if (run == 0) { approval = row.approval(); candidate = row.candidate(); }
          if (run == 1 && !approval.equals(row.approval())) throw new AssertionError("Candidate changed");
          try (var c = CatalogStore.openForRead(catalog.toString()); var i = SearchIndexStore.openForRead(index.toString())) {
            String expected = run==2 ? candidate : old;
            if (!expected.equals(c.resolveLatest("EX").orElseThrow().versionId()) ||
                !expected.equals(i.indexedVersion("EX").orElseThrow()) || c.resolveVersion("EX",old).isEmpty())
              throw new AssertionError("Catalog, historical pin or index mismatch");
          }
        }
      }
      System.out.println("PASS staged, withheld on wrong approval, activated on restart with historical pin");
    } finally { server.stop(0); }
  }
}
