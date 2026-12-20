import org.metadatacenter.artifacts.model.reader.*;
import org.metadatacenter.artifacts.model.renderer.JsonValueConstraintRenderer;
import org.metadatacenter.artifacts.model.tools.YamlSerializer;
import org.metadatacenter.model.validation.CedarValidator;
import java.io.*;
import java.nio.charset.StandardCharsets;
import com.fasterxml.jackson.databind.ObjectMapper;

/** Probe the installed CEDAR readers, writers and validator. No FHIR interpretation here. */
class FhirCoverage {
  public static void main(String[] args) throws Exception {
    var in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
    var validator = new CedarValidator();
    var mapper = new ObjectMapper();
    var json = new JsonValueConstraintReader();
    var yaml = new YamlValueConstraintReader();
    var writer = new JsonValueConstraintRenderer();
    for (String line; (line = in.readLine()) != null;) {
      try {
        var original = ArtifactSourceParser.json(line);
        var artifact = json.readValueConstraintArtifact(original);
        var text = YamlSerializer.getYAML(artifact, false, false);
        var restored = yaml.readValueConstraintArtifact(ArtifactSourceParser.yaml(text));
        var output = writer.renderValueConstraintArtifact(restored);
        var report = validator.validateValueConstraint(output);
        if (!report.canSave()) throw new IllegalArgumentException(report.getFindings().toString());
        System.out.println(output);
      } catch (Exception error) {
        String message = error.toString();
        System.out.println(mapper.createObjectNode().put("error", message.substring(0, Math.min(500,message.length()))));
      }
    }
  }
}
