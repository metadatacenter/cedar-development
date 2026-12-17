// Mirror the Java round trip through the strict CommonJS distribution.
const path = require('node:path');
const dist = path.resolve(process.argv[2]);
const lib = require(path.join(dist, 'index.js'));
const { SchemaArtifactValidator } = require(path.join(dist, 'schema.js'));
const json = lib.CedarReaders.json().getStrict().getValueConstraintReader();
const yaml = lib.CedarReaders.yaml().getStrict().getValueConstraintReader();
const writer = lib.CedarWriters.yaml().getStrict().getValueConstraintWriter();
const output = lib.CedarWriters.json().getStrict().getValueConstraintWriter();
const input = require('node:readline').createInterface({input: process.stdin});
input.on('line', line => {
  try {
    const model = json.readFromObject(JSON.parse(line)).valueConstraint;
    const restored = yaml.readFromString(writer.getAsYamlString(model)).valueConstraint;
    const result = JSON.parse(output.getAsJsonString(restored));
    const report = SchemaArtifactValidator.structure(result, 'value-constraint');
    if (!report.canSave) throw Error(JSON.stringify(report.findings));
    console.log(JSON.stringify(result));
  } catch (e) {
    console.log(JSON.stringify({error: String(e).slice(0,500)}));
  }
});
