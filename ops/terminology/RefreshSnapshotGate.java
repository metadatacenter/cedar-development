import java.nio.file.*;
import java.util.*;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.annotation.JsonAutoDetect;
import org.metadatacenter.terms.*;
import org.metadatacenter.terms.store.*;
import org.metadatacenter.cedar.terminology.validation.integratedsearch.ValueConstraints;
/** Run against the packaged server, not a duplicate search implementation. */
public class RefreshSnapshotGate {
 public static void main(String[] args) throws Exception {
  var mapper=new ObjectMapper().setVisibility(new ObjectMapper().getVisibilityChecker().withFieldVisibility(JsonAutoDetect.Visibility.ANY));
  try(var store=SnapshotStore.openForRead(args[0])) {
   if(!store.normalizedContentHash(true).equals(args[1]))throw new IllegalStateException("Content identity mismatch");
   var service=new SqliteTerminologyService(a->a.equals(args[2])?Optional.of(store):Optional.empty());
   var constraints=mapper.readValue("{\"ontologies\":[{\"acronym\":\""+args[2]+"\"}]}",ValueConstraints.class);
   var probes=mapper.readTree(Files.readString(Path.of(args[3])));
   if(probes.isEmpty())throw new IllegalStateException("No active-term probes");
   for(var probe:probes){
    String iri=probe.get("iri").asText(),label=probe.get("pref_label").asText();
    if(service.findClass(iri,args[2],null,null)==null)throw new IllegalStateException("Missing lookup: "+iri);
    if(!service.verifyTerm(iri,constraints,null).status().equals("passed"))throw new IllegalStateException("Rejected membership: "+iri);
    var exact=service.integratedSearch(Optional.of(iri),constraints,1,10,null);
    if(exact.getCollection().stream().noneMatch(t->iri.equals(t.getLdId())))throw new IllegalStateException("Exact IRI absent: "+iri);
    var named=service.integratedSearch(Optional.of(label),constraints,1,10,null);
    if(named.getCollection().stream().noneMatch(t->label.equals(t.getPrefLabel())))throw new IllegalStateException("Preferred label absent: "+label);
    System.out.println("PASS lookup, membership, IRI and label: "+iri);
   }
   System.out.println("PASS content identity and "+probes.size()+" sampled service paths");
  }
 }
}
