// Name the smallest meaningful subject of each checkpoint. These locators are resolved
// afresh on both sides of the screenshot. Never scroll or change focus here.
import {METADATA_INVALID, METADATA_TYPES} from './catalog.mjs';
import {RICH_FIELDS} from './rich-definitions.mjs';

const subject = (label, locator) => ({label, locator});
const control = (label, locator, expectedValue) => ({label, locator, expectedValue});
const one = (label, locator) => [subject(label, locator)];
const named = (root, role, name) => root.getByRole(role, {name, exact: true});
const selectedTab = (root, name) => one(name + ' tab', root.getByRole('tab', {name, exact: true, selected: true}));

export function recoveryTarget(page, app, state) {
  return /-(read-only|destination-denied)$/.test(state)
    ? named(page, 'button', 'Recheck access')
    : page.locator(app === 'metadata-editor' ? '.metadata-toolbar .metadata-save-status' : '#state');
}

function workspace(page, state) {
  const dialog = page.locator('dialog.action-dialog[open]');
  const panel = named(page, 'tabpanel', 'Version');
  switch (state) {
    case 'publish-dialog':
    case 'publication-version':
    case 'draft-version':
    case 'publication-refused':
    case 'draft-creation-refused': {
      const parts = state === 'publish-dialog' ? [] : state.startsWith('draft-') ? ['1','1','0'] : ['1','0','0'];
      const fields = ['Major', 'Minor', 'Patch'].map((name, i) => control(name + ' version', named(dialog, 'textbox', name), parts[i]));
      if (state.endsWith('-refused')) fields.push(subject('Owner-only refusal', dialog.getByRole('alert').filter({hasText: 'Only the owner'})));
      return fields;
    }
    case 'published-version':
      return [subject('Published version', panel.locator('article.version dd').filter({hasText: /^\s*1\.0\.0\s*$/})),
        subject('Published status', panel.locator('article.version dd').filter({hasText: 'Published'}))];
    case 'draft-version-chain':
      return one('Previous published version', panel.locator('.previous-versions').getByRole('link', {name: /·\s*1\.0\.0\s*·\s*Published$/}));
    case 'backend-unreachable': return one('Connection alert', page.locator('div.alert[role="alert"] > span').filter({hasText: /server could not be reached/i}));
    case 'rename-conflict': return one('Revision conflict', dialog.getByRole('alert').filter({hasText: /changed/i}));
    case 'write-unconfirmed': return one('Retry creation', named(dialog, 'button', 'Retry'));
    case 'write-rechecked': return one('Create after recheck', named(dialog, 'button', 'Create'));
    case 'discard-confirmation':
    case 'ownership-confirmation':
      return one('Confirmation', named(page.locator('dialog.confirmation-dialog[open]'), 'button', 'Yes'));
    case 'ownership-transferred': return one('Transfer notice', page.locator('cedar-toast .toast').filter({hasText: 'Ownership transferred to'}));
    case 'ownership-former-owner':
      return one('New owner', page.locator('cedar-permissions-dialog dialog[open]').getByRole('checkbox', {name: / is the owner$/, checked: true}));
    case 'recursive-delete-refused':
      return one('Outside instances', page.locator('cedar-folder-deletion-dialog dialog[open]').getByRole('alert').filter({hasText: 'Templates with outside instances:'}));
    case 'category-delete-refused': return one('Subcategory refusal', page.getByRole('alert').filter({hasText: 'Delete the subcategory first'}));
    case 'group-membership-refused': return one('Membership refusal', page.getByRole('alert').filter({hasText: /no longer an administrator/i}));
    default: return [];
  }
}

function invalidInput(page, editor, name, value) {
  const input = named(editor, 'textbox', name).and(page.locator('[aria-invalid=true]'));
  // Earlier invalid inputs still have warnings when the next field is checked.
  const feedback = editor.locator('app-cedar-input-' + name.toLowerCase() + ' mat-error').filter({hasText: /\S/});
  return [control(name + ' input', input, value), subject(name + ' feedback', feedback)];
}

function metadata(page, state) {
  const editor = page.locator('cedar-embeddable-editor');
  const warnings = named(page, 'group', 'Metadata warnings');
  const alert = page.locator('main p.alert[role="alert"] > span');
  const term = named(editor, 'combobox', 'Controlled term');
  const email = named(editor, 'textbox', 'Email');
  switch (state) {
    case 'save-warning': return one('Metadata warnings', warnings.locator('summary'));
    case 'warning-expanded': return one('Subject warning', warnings.getByRole('button', {name: /^Subject: /}));
    case 'warning-jump': return one('Focused Subject field', named(editor, 'textbox', 'Subject').and(page.locator(':focus')));
    case 'save-unreachable': return one('Failed save message', alert.filter({hasText: /could not confirm/i}));
    case 'save-conflict': return one('Revision conflict', alert.filter({hasText: /changed/i}));
    case 'leave-confirmation': return one('Discard changes', named(page.locator('dialog.confirmation-dialog[open]'), 'button', 'Yes'));
    case 'list-too-short': return one('Occurrence warning', editor.locator('app-cedar-field-problems mat-error').filter({hasText: /At least 2 entries/}));
    case 'rich-validation': return invalidInput(page, editor, 'Email', 'not an email');
    case 'rich-validation-corrected': return one('Corrected email', email.and(page.locator('input:not([aria-invalid=true])')));
    case 'rich-term-suggestions': return one('Melanoma suggestion', named(page, 'option', 'melanoma'));
    case 'rich-term-selected': return [control('Selected term', term, 'melanoma'), subject('Clear selected term', named(editor.locator('app-cedar-input-controlled'), 'button', 'Clear'))];
    case 'rich-term-cleared': return [control('Cleared term', term, '')];
    case 'rich-multiselect-open': return ['Alpha', 'Beta'].map(name => subject(name, page.getByRole('option', {name, exact: true, selected: true})));
    case 'rich-multiselect-changed': return one('Remaining selection', named(editor, 'combobox', 'Multi select list').filter({hasText: 'Beta'}));
    case 'rich-attribute-populated':
    case 'rich-attribute-readonly': return one('Attribute value', named(editor, 'textbox', 'Attribute Value'));
    case 'type-single-select-list-open': return one('Single select choices', named(page, 'listbox', 'Single select list'));
    case 'utc-offset-open': return one('Offset choices', page.getByRole('listbox'));
    case 'readonly-link': return one('Stored link', named(page.locator('dialog.artifact-preview[open]'), 'link', 'https://example.org/specimens/42'));
    case 'readonly-choices': return one('Read-only choices', named(page.locator('dialog.artifact-preview[open]'), 'radiogroup', 'Radio'));
    case 'type-date-open': return one('Calendar', page.locator('mat-calendar'));
  }
  const invalid = METADATA_INVALID.find(([slug]) => state === 'type-' + slug + '-invalid');
  if (invalid) return invalidInput(page, editor, invalid[1], invalid[2]);
  const field = METADATA_TYPES.find(([slug]) => state === 'type-' + slug);
  return field ? one(field[1], editor.getByText(field[1], {exact: true}).first()) : [];
}

function designer(page, state) {
  const picker = named(page, 'dialog', 'Controlled-term constraints');
  const releases = picker.locator('#cetp-results .history .release');
  const imports = page.locator('app-child-picker dialog');
  switch (state) {
    case 'default-term-chooser': return one('Default term search', named(named(page, 'dialog', 'Choose default term'), 'searchbox', 'Find terms'));
    case 'term-picker-open':
    case 'term-picker-search-restored': return [control('Term search', named(picker, 'searchbox', 'Find terms, branches, or ontologies'),
      state === 'term-picker-open' ? '' : 'melanoma')];
    case 'term-picker-loading': return one('Search progress', picker.locator('.working:not(.idle)'));
    case 'term-picker-initial-feedback': return one('Search feedback', picker.locator('.working:not(.idle), #cetp-results .row, #cetp-results .empty, .notice').first());
    case 'term-picker-settled': return one('Search response', picker.locator('#cetp-results .row, #cetp-results .empty, .notice').first());
    case 'term-picker-results': return one('Melanoma result', picker.getByRole('button', {name: /^melanoma in \d+ ontolog(?:y|ies)$/i}));
    case 'term-picker-term': return one('Expanded term', picker.locator('#cetp-results .children.terms .child').first());
    case 'term-picker-branches': return one('Branches', picker.getByRole('tab', {name: /^Branches/, selected: true}));
    case 'term-picker-ontologies': return one('Ontologies', picker.getByRole('tab', {name: /^Ontologies/, selected: true}));
    case 'term-picker-term-scrolled':
    case 'term-picker-branches-scrolled':
    case 'term-picker-ontologies-scrolled': return one('Expanded release control', picker.locator('#cetp-results button.of[aria-expanded=true]').first());
    case 'term-picker-ontologies-release-first': return one('First release', releases.first());
    case 'term-picker-ontologies-release-last': return one('Last release', releases.last());
    case 'import-load-failed':
    case 'import-search-failed': return one('Import failure', imports.getByRole('alert'));
    case 'import-search-recovered': return one('Recovered result', imports.locator('.result-row .name-cell').first());
    case 'vc-invalid': return one('Invalid length rule', page.locator('cedar-embeddable-value-constraint-designer .vc-rule-grid [role=alert]').first());
    case 'vc-published': return one('Published constraint', page.locator('#create-version'));
    case 'root-element-empty':
    case 'root-element-populated':
    case 'root-element-saved':
    case 'root-element-reopened': return one('Element name', named(page.locator('cedar-embeddable-designer'), 'textbox', 'Element name'));
  }
  for (const name of ['Presentation', 'Annotations', 'Metadata', 'Version']) {
    if (state === 'root-element-' + name.toLowerCase()) return selectedTab(page.locator('app-container-settings').first(), name);
  }
  return [];
}

function fieldDesigner(page, state) {
  const root = page.locator('cedar-embeddable-field-designer');
  switch (state) {
    case 'chooser-open': return one('Text choice', named(named(root, 'dialog', 'Choose field type'), 'button', 'Text'));
    case 'chooser-dismissed': return one('Choose field type', named(root, 'button', 'Choose field type'));
    case 'name-invalid': return one('Validation summary', root.locator('.validation-summary summary'));
    case 'validation-expanded': return one('Required name warning', root.locator('.validation-summary').getByRole('button', {name: /Field name is required/}));
    case 'collapsed': return one('Expand field settings', named(root, 'button', 'Expand field settings'));
    case 'vc-version': return one('Use version', named(page, 'button', 'Use version'));
    case 'vc-detach': return one('Detach binding', named(page, 'button', 'Detach binding'));
    case 'vc-default-picker': return one('Default term search', page.locator('cedar-embeddable-term-picker input[type=search]'));
  }
  if (state === 'constraints' || state.endsWith('-constraints')) return selectedTab(root, 'Constraint');
  if (state.endsWith('-content')) return selectedTab(root, 'Content');
  for (const name of ['Presentation', 'Annotations', 'Metadata', 'Version']) {
    if (state === name.toLowerCase()) return selectedTab(root, name);
  }
  if (state.startsWith('type-') || ['name-empty', 'name-corrected', 'long-name', 'saved', 'reopened'].includes(state))
    return one('Field name', named(root, 'textbox', 'Enter field name'));
  return [];
}

function openview(page, state) {
  const preview = page.locator('dialog.artifact-preview[open]');
  switch (state) {
    case 'folder-preview':
    case 'folder-preview-return':
      return one('Read-only Subject', preview.locator('[cedarFieldPresentation]').filter({has: page.getByText('Subject', {exact: true})}).locator('app-cedar-spec-box'));
    case 'folder-preview-tryout': return [subject('Editable Subject', named(preview, 'textbox', 'Subject')), subject('Try out notice', preview.locator('.try-out-notice'))];
    case 'not-open': return one('Private template', named(page, 'heading', 'This template is not public'));
    case 'missing': return one('Missing template', named(page, 'heading', 'This template was not found'));
    case 'unknown-address': return one('Unknown address', named(page, 'heading', 'Page not found'));
    case 'folder-empty': return one('Empty folder', page.locator('section.folder .empty-title'));
    case 'loading': return one('Loading indicator', page.locator('app-spinner .loading-spinner'));
    case 'vc-download': return one('JSON download', named(page, 'menuitem', 'Download JSON'));
    case 'vc-keyboard': return one('Keyboard focus', page.locator('.vc-download-trigger:focus-visible'));
    default: return [];
  }
}

export function captureSubjects(page, app, id) {
  // Preserve diagnostics even when the intended subject could not be reached.
  if (id.endsWith('-unreached')) return [];
  const state = id.replace(/-(1440|768|375)$/, '');
  if (state.startsWith('permission-')) return one('Permission recovery', recoveryTarget(page, app, state));
  if (state === 'save-unconfirmed') return one('Check save', page.locator('#check-save'));
  if (state === 'save-status-checked') return one('Rechecked save status', page.locator('#state').filter({hasText: /^Modified$/}));
  const field = RICH_FIELDS.find(([slug]) => state === 'rich-readonly-' + slug || state === 'rich-populated-' + slug);
  if (field) return richField(page, app, state, field);
  return {workspace, designer, 'metadata-editor': metadata, 'field-designer': fieldDesigner, openview}[app](page, state);
}

function richField(page, app, state, field) {
  const [slug, label] = field;
  const reading = state.startsWith('rich-readonly-');
  const root = app === 'metadata-editor' && reading
    ? page.locator('dialog.artifact-preview') : page.locator('cedar-embeddable-editor');
  if (slug === 'controlled-term') return reading
    ? one('Stored term', named(root, 'group', label).getByText('melanoma', {exact: true}))
    : [control('Stored term', named(root, 'combobox', label), 'melanoma')];
  // The inputs are transparent and read-only options ignore pointer events.
  // Verify the painted group containing the actual checked options.
  if (slug === 'radio') return one(label, named(root, 'radiogroup', label)
    .filter({has: page.getByRole('radio', {name: 'Beta', exact: true, checked: true})}));
  if (slug === 'checkbox') return one(label, named(root, 'group', label)
    .filter({has: page.getByRole('checkbox', {name: 'Alpha', exact: true, checked: true})})
    .filter({has: page.getByRole('checkbox', {name: 'Beta', exact: true, checked: true})}));
  if (slug === 'number') return one(label, named(root, 'spinbutton', label));
  if (slug === 'date') return one(label, named(root, 'textbox', reading ? label : 'Date, select date'));
  if (slug.endsWith('-list')) return one(label, named(root, reading ? 'textbox' : 'combobox', label));
  if (['text', 'paragraph', 'email', 'phone'].includes(slug)) return one(label, named(root, 'textbox', label));
  if (slug === 'image') return one(label, root.locator('app-cedar-static-image img'));
  if (slug === 'rich-text') return one(label, named(root, 'heading', 'Before collecting a specimen'));
  if (reading) return one(label, named(root, 'group', label));
  if (slug === 'link') return one(label, named(root, 'textbox', label));
  // An authority presents the stored label and identifier over its transparent input.
  return one(label, root.locator('mat-form-field').filter({has: named(page, 'textbox', label)})
    .filter({has: page.locator('.cee-settled-term-label:visible')}));
}
