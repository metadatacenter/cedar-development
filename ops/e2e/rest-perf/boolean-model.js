// Also used by the offline checks. Strict comparisons reject false-like strings and zero.
export function exactNoMatch(body, id) {
  return body?.totalCount === 1 && Array.isArray(body.resources)
    && body.resources.length === 1 && body.resources[0]?.['@id'] === id;
}

export function resolvedBoolean(field, pin) {
  return field?.['@id']?.includes('/template-fields/') === true
    && field._ui?.inputType === 'boolean'
    && field._valueConstraintRef?.id === pin.id && field._valueConstraintRef?.version === pin.version
    && field._valueConstraints?.booleanType === 'xsd:boolean'
    && field._valueConstraints.defaultValue === false;
}

export function matchesSpecimen(body, fixture, middle) {
  const values = body?.Frozen;
  return body?.['@id'] === fixture.id && body['schema:isBasedOn'] === fixture.template
    && Array.isArray(values) && values.length === 3
    && [false, middle, false].every((value, index) =>
      values[index]?.['@type'] === 'xsd:boolean' && values[index]['@value'] === value);
}
