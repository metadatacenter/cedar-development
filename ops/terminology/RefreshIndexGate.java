package org.metadatacenter.terms;
import java.nio.file.*;
import java.util.*;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.annotation.JsonAutoDetect;
import org.metadatacenter.terms.store.*;
import org.metadatacenter.cedar.terminology.validation.integratedsearch.ValueConstraints;
/** Verify catalog/index agreement and force the packaged service through its indexed search path. */
public class RefreshIndexGate {
 public static void main(String[] args) throws Exception {
  var mapper=new ObjectMapper().setVisibility(new ObjectMapper().getVisibilityChecker().withFieldVisibility(JsonAutoDetect.Visibility.ANY));
  var manifest=mapper.readTree(Files.readString(Path.of(args[2])));
  Set<String> sources=new HashSet<>();for(var snapshot:manifest.get("snapshots"))sources.add(snapshot.get("acronym").asText());
  int probes=0;
  try(var catalog=CatalogStore.openForRead(args[0]);var provider=new CatalogSnapshotProvider(catalog,sources);var index=SearchIndexStore.openForRead(args[1])){
   if(index.indexedOntologyCount()!=sources.size())throw new IllegalStateException("Index contains missing or extra sources");
   var service=new SqliteTerminologyService(provider,index,0);
   for(var snapshot:manifest.get("snapshots")){
    String a=snapshot.get("acronym").asText(),version=snapshot.get("version_id").asText();
    if(!provider.currentVersion(a).orElseThrow().id().equals(version)||!index.indexedVersion(a).orElseThrow().equals(version))throw new IllegalStateException("Catalog/index version mismatch: "+a);
    var constraints=mapper.readValue("{\"ontologies\":[{\"acronym\":\""+a+"\"}]}",ValueConstraints.class);
    for(var probe:manifest.get("validation").get(a).get("probes")){
     String iri=probe.get("iri").asText(),label=probe.get("pref_label").asText();
     if(service.integratedSearch(Optional.of(iri),constraints,1,10,null).getCollection().stream().noneMatch(t->iri.equals(t.getLdId())))throw new IllegalStateException("Indexed IRI missing: "+a+" "+iri);
     if(service.integratedSearch(Optional.of(label),constraints,1,10,null).getCollection().stream().noneMatch(t->label.equals(t.getPrefLabel())))throw new IllegalStateException("Indexed label missing: "+a+" "+label);
     probes++;
    }
    System.out.println("PASS indexed search: "+a);
   }
  }
  System.out.println("PASS "+sources.size()+" indexed sources and "+probes+" IRI/label pairs");
 }
}
