// Documents and predicates for the value-constraints profile. They are pure, and import nothing
// from Node or k6, so setup and the load script agree on exactly what was written and what a read
// must return.
//
// The profile seeds one synthetic value constraint, publishes it, and binds one text field to the
// published version. Every value here is synthetic. Names carry the run's stamp so the cleanup
// residue audit can find anything a failed teardown leaves.

export const valueConstraintVersion = '1.0.0';

// The rules the definition declares and the bound field must carry as its materialized projection.
export const valueConstraintRules = Object.freeze({
  datatype: 'xsd:string',
  minLength: 6,
  maxLength: 16,
  regex: '^SP-[A-Z0-9]+$',
});

// A JSON string is a valid YAML double-quoted scalar, so names, identifiers and patterns need no
// further escaping.
const scalar = value => JSON.stringify(String(value));

export function valueConstraintYaml(name, description) {
  return [
    'type: value-constraint',
    `name: ${scalar(name)}`,
    `description: ${scalar(description)}`,
    `datatype: ${valueConstraintRules.datatype}`,
    `minLength: ${valueConstraintRules.minLength}`,
    `maxLength: ${valueConstraintRules.maxLength}`,
    `regex: ${scalar(valueConstraintRules.regex)}`,
    '',
  ].join('\n');
}

export function boundFieldYaml(name, description, constraintId, version = valueConstraintVersion) {
  return [
    'type: text-field',
    `name: ${scalar(name)}`,
    `description: ${scalar(description)}`,
    'constraint:',
    `  id: ${scalar(constraintId)}`,
    `  version: ${scalar(version)}`,
    '',
  ].join('\n');
}

/** Whether a definition body is the published fixture: same identifier, name, status and version. */
export function isPublishedDefinition(body, fixture) {
  return body?.['@id'] === fixture.id
    && body['schema:name'] === fixture.name
    && body['bibo:status'] === 'bibo:published'
    && body['pav:version'] === fixture.version;
}

/** Whether a field body pins the fixture's exact version and carries its rules materialized. */
export function isBoundField(body, field, constraint) {
  const reference = body?._valueConstraintRef;
  const rules = body?._valueConstraints;
  return body?.['@id'] === field.id
    && reference?.id === constraint.id
    && reference?.version === constraint.version
    && rules?.minLength === valueConstraintRules.minLength
    && rules?.maxLength === valueConstraintRules.maxLength
    && rules?.regex === valueConstraintRules.regex;
}

/**
 * Whether a refusal of `target` discloses anything the caller did not already supply: any fixture's
 * name, the definition's rule, or the identifier of a fixture other than the one requested. A
 * refusal may echo the requested identifier, since the caller sent it.
 */
export function refusalDiscloses(text, target, fixtures) {
  const body = String(text ?? '');
  return fixtures.some(fixture => (fixture.name && body.includes(fixture.name))
      || (fixture.id && fixture.id !== target.id && body.includes(fixture.id)))
    || body.includes(valueConstraintRules.regex);
}
