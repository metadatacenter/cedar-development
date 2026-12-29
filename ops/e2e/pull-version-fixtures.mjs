import {artifactBody} from './rest/lib.mjs';

// These scenarios place text fields and elements. Every placement needs an answer slot,
// even if the text is optional or a repeated child starts with no occurrences.
export function insert(parent, key, child, repeated = false) {
  parent.properties[key] = repeated ? {type: 'array', minItems: 0, items: child} : child;
  parent.required.push(key);
  const context = parent.properties['@context'];
  context.properties[key] = {enum: [`https://example.org/pull/${key}`]};
  (context.required ??= []).push(key);
  parent._ui.order.push(key);
  parent._ui.propertyLabels[key] = key;
  parent._ui.propertyDescriptions[key] = 'Placement help';
}

export function emptyRecord(template, id, name) {
  const record = artifactBody('instance', name, {'schema:isBasedOn': id});
  function fill(schema, node) {
    for (const key of schema._ui.order) {
      const child = schema.properties[key];
      node['@context'][key] = schema.properties['@context'].properties[key].enum[0];
      if (child.type === 'array') node[key] = [];
      else if (child._ui.inputType === 'textfield') node[key] = {'@value': null};
      else {
        node[key] = {'@context': {}, '@id': null};
        fill(child, node[key]);
      }
    }
  }
  fill(template, record);
  return record;
}
