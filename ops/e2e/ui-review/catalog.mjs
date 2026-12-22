import {recoveryConditions} from './recovery-definitions.mjs';
import {createHash} from 'node:crypto';
import {richScenarios} from './rich-definitions.mjs';
import {describeScenario} from './state-descriptions.mjs';

// States collected at the widest and narrowest layouts only.
export const PAIRED_WIDTHS = [1440, 375];

export const DESIGNER_STATES = [
  ...[1440,375].flatMap(width=>['default-term-chooser','import-load-failed'].map(state=>`${state}-${width}`)),
  'empty', 'empty-panel-a', 'empty-panel-b', 'single', 'single-panel-a', 'single-panel-b',
  'single-preview-a', 'single-preview-b', 'configuration', 'presentation', 'constraints',
  'annotations', 'metadata', 'version', 'collapsed', 'expanded', 'multiple', 'long-name',
  'width-1440', 'width-1100', 'width-900', 'width-768', 'width-375', 'nested',
  'both-panels-1440', 'both-panels-1100', 'both-panels-1024', 'both-panels-900', 'both-panels-768',
  'phone-preview-375', 'phone-editor-375', 'phone-preview-short', 'phone-editor-short',
  'configuration-end-900', 'configuration-end-768', 'configuration-end-375',
  'multiple-1100-creation-page-break-reached', 'overview-selection-header-reached',
  'type-doi-configuration-end', 'type-section-break-configuration-end', 'type-page-break-configuration-end',
  'both-panels-multiple-1100', 'both-panels-multiple-768', 'phone-preview-multiple-375', 'phone-editor-multiple-375',
  'required-preview-1100', 'required-preview-768', 'required-preview-375',
  'required-configuration-1100', 'required-configuration-768', 'required-configuration-375',
  'required-overview-1440', 'required-overview-768',
  'saved', 'reopened', 'save-unconfirmed', 'save-status-checked',
  'keyboard', 'field-type-picker',
  'missing-template', 'disabled-move-checked', 'nested-hover-checked', 'nested-activation-checked',
  'type-checkboxes-configuration-end', 'type-email-configuration-end', 'attribute-value-readonly-checked',
  'type-controlled-terms-configuration-end', 'type-pfas-configuration-end',
  'attribute-name-keyboard-focus', 'attribute-value-keyboard-focus',
  'preview-top-checked', 'phone-scroll-restored', 'phone-editor-top-checked',
  ...PAIRED_WIDTHS.flatMap(width=>['categories-search','categories-tagged'].map(state=>`${state}-${width}`)),
  'preferences-modal', 'field-library-sidebar', 'preset-definitions-modal', 'child-picker',
  'element-settings', 'types-manual-iri', 'property-detail',
  ...[1440,375].flatMap(width=>['import-search-failed','import-search-recovered'].map(state=>`${state}-${width}`)),
  ...['single', 'nested', 'multiple-1100'].flatMap(prefix => ['idle', 'pointer', 'pointer-open', 'keyboard', 'keyboard-open']
    .map(state => `${prefix}-creation-${state}`)),
];
// Every type the Designer's field picker offers, by state slug and picker label. Rich Text renders
// nothing in Preview until given content, and Page Break shows only as the Preview's page selector,
// so those two have no Preview state of their own.
export const DESIGNER_TYPES = [
  ['text','Text'], ['paragraph','Paragraph'], ['multiple-choice','Multiple Choice'], ['checkboxes','Checkboxes'],
  ['list','List'], ['multi-select-list','Multi-select List'], ['temporal','Temporal'], ['email','Email'], ['link','Link'],
  ['phone','Phone'], ['number','Number'], ['controlled-terms','Controlled Terms'], ['attribute-value','Attribute Value'],
  ['orcid','ORCID'], ['ror','ROR'], ['pfas','PFAS'], ['rrid','RRID'], ['pubmed','PubMed'], ['nih-grant-id','NIH Grant ID'],
  ['doi','DOI'], ['image','Image'], ['rich-text','Rich Text'], ['youtube','YouTube'], ['section-break','Section Break'],
  ['page-break','Page Break'],
];
// Attribute Value and the two break types have no value-settings tab. The remaining types expose
// Constraint (state slug "constraints"), or Content for authored media; both widths must show that distinct editing surface.
export const FIELD_DESIGNER_VALUE_TABS = DESIGNER_TYPES
  .filter(([slug]) => !['attribute-value', 'section-break', 'page-break'].includes(slug))
  .map(([slug, label]) => {
    const isContent = ['image', 'rich-text', 'youtube'].includes(slug);
    return [slug, label, isContent ? 'Content' : 'Constraint', isContent ? 'content' : 'constraints'];
  });
export const PREVIEWLESS_TYPES = ['rich-text', 'page-break'];
// The fields of the shared corpus template that holds one field per input type, by state slug and
// field label, in form order.
export const METADATA_TYPES = [
  ['text','Text'], ['paragraph','Paragraph'], ['email','Email'], ['phone','Phone'], ['radio','Radio'], ['checkbox','Checkbox'],
  ['single-select-list','Single select list'], ['multi-select-list','Multi select list'], ['link','Link'], ['orcid','ORCID'],
  ['ror','ROR'], ['pfas','PFAS'], ['rrid','RRID'], ['pubmed','PubMed'], ['nih-grant-identifier','NIH grant identifier'],
  ['doi','DOI'], ['number','Number'], ['date','Date'], ['controlled-term','Controlled term'],
];
// Input types given a value they refuse, by state slug, field label and the value entered.
export const METADATA_INVALID = [['email','Email','not an address'], ['phone','Phone','call me'], ['link','Link','example dot org']];
// The Designer's controlled-term picker, opened from a controlled-terms field's constraints.
export const TERM_PICKER_STATES = ['term-picker-initial-feedback', 'term-picker-open', 'term-picker-loading', 'term-picker-settled', 'term-picker-results', 'term-picker-term', 'term-picker-branches',
  'term-picker-ontologies', 'term-picker-done', 'term-picker-term-scrolled', 'term-picker-branches-scrolled', 'term-picker-ontologies-scrolled',
  'term-picker-ontologies-release-first', 'term-picker-ontologies-release-last', 'term-picker-search-restored'];
export const TERM_PICKER_WIDTHS = [1440, 375];
export const APPS = ['designer', 'field-designer', 'workspace', 'metadata-editor', 'openview'];
export const ROOT_ELEMENT_STATES = ['empty', 'populated', 'presentation', 'annotations', 'metadata', 'version', 'saved', 'reopened'];
export const FIELD_DESIGNER_STATES = [
  'chooser-open', 'chooser-dismissed', 'name-empty', 'name-invalid', 'validation-expanded',
  'name-corrected', 'collapsed', 'presentation', 'constraints', 'annotations', 'metadata', 'version',
  'saved', 'reopened', 'save-unconfirmed', 'save-status-checked', 'long-name',
];
// Browser profiles a capture can run under. The default drives Chromium with a mouse; the touch
// profile drives WebKit as a touch device, where nothing can hover and every activation is a tap.
// A profile with defaultFontSize can change the browser's default text size, as a user does in the
// browser's settings, so its catalog adds text-size states; Playwright reaches that setting only in
// Chromium.
export const PROFILES = {
  chromium: {engine: 'chromium', context: {}, defaultFontSize: true},
  'webkit-touch': {engine: 'webkit', context: {hasTouch: true, isMobile: true}, defaultFontSize: false},
};
// Text-size states are the last each collector records: a 32-pixel default, twice the usual 16.
export const TEXT_SIZE_WIDTHS = [1440, 375];
const textSizeStates = () => TEXT_SIZE_WIDTHS.map(width => ({id: `text-200-${width}`, scenario: 'text-200', category: 'text-size', width}));
export function profile(name = 'chromium') {
  if (!PROFILES[name]) throw new Error('Unknown UI review browser profile: ' + name);
  return PROFILES[name];
}
export const WIDTHS = [1440, 768, 375];
const paired = rows => PAIRED_WIDTHS.flatMap(width => rows.map(([scenario, category]) => ({id: `${scenario}-${width}`, scenario, category, width})));
// Conditions the harness causes in the review browser alone: slow loading, a backend the browser
// cannot reach and a save someone else's has overtaken. Workspace adds a write whose reply is lost.
const WORKSPACE_PAIRED = [
  ...['ownership-transferred','ownership-former-owner','recursive-delete-refused'].map(state=>[state,'sharing']),
  ...['api-key-regenerate-confirmation','api-key-delete-confirmation','group-member-view','group-membership-refused'].map(state=>[state,'account']),
  ...['selected','description-saved','member-search','member-added','administrator-confirmation','administrator-added','remove-confirmation','member-removed','delete-confirmation'].map(state=>['group-'+state,'group-administration']),
  ...['categories-page','category-selected','category-everyone','category-delete-refused','category-subcategory','category-read-only',
    'category-panel-search','category-panel','category-filter','category-filtered'].map(state=>[state,'categories']),
  ['ownership-confirmation','sharing'],
  ...['publication-version','published','published-version','draft-version','draft-created','draft-version-chain'].map(state=>[state,'publication']),
  ...['publication-refused','publication-recovered','draft-creation-refused','draft-creation-recovered'].map(state=>[state,'publication']),
  ['listing-loading', 'failures'], ['backend-unreachable', 'failures'], ['rename-conflict', 'failures'],
  ['description-editing', 'editing'], ['description-saved', 'editing'], ['selection-delete-dialog', 'dialogs'],
  ['share-search', 'sharing'], ['shared', 'sharing'], ['discard-confirmation', 'dialogs'],
  ['write-unconfirmed', 'failures'], ['write-rechecked', 'failures'],
  ['profile', 'account'], ['settings', 'account'], ['groups', 'account'], ['privacy', 'account'],
  ['user-menu', 'account'], ['actions-menu', 'account'], ['groups-create', 'account'],
  ['groups-name-entered', 'account'], ['groups-delete', 'account'],
];
const METADATA_PAIRED = [['loading', 'failures'], ['save-unreachable', 'failures'], ['save-conflict', 'failures'], ['leave-confirmation', 'editing'],
  ['utc-offset-open', 'field-types']];
// Dragging needs a pointer that can press and move: Playwright's touch screen can only tap.
const workspaceDrag = profileName => profile(profileName).context.hasTouch ? [] : [{id: 'drag-preview-1440', scenario: 'drag-preview', category: 'pointer', width: 1440}];
const workspace = [
  ['empty-list','empty'], ['empty-grid','empty'], ['populated-list','listing'], ['next-page','pagination'],
  ['previous-page','pagination'], ['row-actions','pointer'], ['details-open','navigation'], ['details-closed','navigation'],
  ['panels-details-only','composition'], ['panels-none','composition'], ['panels-navigation-only','composition'],
  ['populated-grid','listing'], ['new-menu','creation'], ['new-folder-dialog','creation'],
  ['type-menu','filters'], ['filters','filters'], ['date-menu','filters'], ['date-filtered','filters'], ['sort','filters'],
  ['keyboard','keyboard'], ['reloaded','navigation'], ['breadcrumb-return','navigation'],
  ['template-details','navigation'], ['search','search'], ['home','navigation'],
  ['mixed-list','listing'], ['mixed-grid','listing'], ['mixed-filtered','filters'],
  ['rename-dialog','dialogs'], ['copy-dialog','dialogs'], ['move-dialog','dialogs'], ['permissions-dialog','dialogs'],
  ['publish-dialog','dialogs'], ['delete-dialog','dialogs'], ['folder-delete-dialog','dialogs'],
  ['preview-short','preview'], ['preview-long','preview'], ['preview-nested','preview'], ['preview-tryout','preview'], ['preview-return','preview'],
];
// States collected at one width only, where an earlier review found the width mattered.
const workspaceOnce = [
  {id:'new-folder-dialog-keyboard-375',scenario:'new-folder-dialog-keyboard',category:'keyboard',width:375},
  {id:'new-folder-dialog-escaped-375',scenario:'new-folder-dialog-escaped',category:'keyboard',width:375},
  {id:'type-instance-checked-375',scenario:'type-instance-checked',category:'pointer',width:375},
  {id:'both-panels-768',scenario:'both-panels',category:'composition',width:768},
  {id:'paging-overlap-768',scenario:'paging-overlap',category:'pointer',width:768},
];
const openview = [
  ['template','artifact'], ['template-end','artifact'], ['instance','artifact'], ['instance-repeated','artifact'],
  ['element','artifact'], ['field','artifact'], ['folder','folder'], ['field-types','field-types'], ['field-types-end','field-types'],
  ['not-open','error'], ['missing','error'],
];
const metadata = [
  ...[0,1,2,5,6,12].map(n=>['occurrences-'+n,'occurrences']), ['last-page','pagination'], ['previous-page','pagination'],
  ['long-labels','composition'], ['nested','nesting'], ['nested-end','nesting'], ['keyboard','keyboard'],
  ['edited','editing'], ['saved','save'], ['reopened','save'],
  ['occurrence-added','occurrences'], ['occurrence-copied','occurrences'], ['occurrence-deleted','occurrences'],
  ['collapsed-all','navigation'], ['download-menu','navigation'], ['readonly-top','preview'], ['readonly-repeated','preview'],
  ['new-record','empty'], ['save-warning','validation'], ['warning-expanded','validation'], ['warning-jump','validation'],
  ['empty-name-saved','save'], ['empty-template','empty'],
];
// The Categories tab a designer shows for the artifact being edited, on one already stored.
export const DESIGNER_CATEGORY_STATES = {search: 'categories-search', tagged: 'categories-tagged'};
export const CONSTRAINT_CATEGORY_STATES = {search: 'vc-categories-search', tagged: 'vc-categories-tagged'};
const constraints = {
  designer: ['vc-empty','vc-draft','vc-invalid','vc-published','vc-expansion',...Object.values(CONSTRAINT_CATEGORY_STATES)],
  'field-designer': ['vc-picker','vc-bound','vc-version','vc-detach'],
  workspace: ['vc-usage'],
  openview: ['vc-download','vc-keyboard'],
};
export function scenarios(app, profileName = 'chromium') {
  if (!APPS.includes(app)) throw new Error('Unknown UI review application: '+app);
  return baseScenarios(app, profileName)
    .concat(paired((constraints[app] ?? []).map(id=>[id,'value-constraints'])))
    .concat(paired(recoveryConditions(app).map(id=>[id,'authentication-and-recovery']))).concat(profile(profileName).defaultFontSize ? textSizeStates() : [])
    .map(scenario => ({...describeScenario(app, scenario), ...scenario}));
}
function baseScenarios(app, profileName) {
  if (app === 'field-designer') return PAIRED_WIDTHS.flatMap(width => FIELD_DESIGNER_STATES.map(scenario => ({
    id: `${scenario}-${width}`, scenario,
    category: /saved|reopened|save-|draft-/.test(scenario) ? 'save-and-recovery'
      : /invalid|validation/.test(scenario) ? 'validation' : 'field-authoring', width,
  }))).concat(DESIGNER_TYPES.map(([slug]) => ({id: `type-${slug}-1440`, scenario: 'standalone-field-type', category: 'field-types', width: 1440})))
    .concat(PAIRED_WIDTHS.flatMap(width => FIELD_DESIGNER_VALUE_TABS.map(([slug, , , state]) => ({
      id: `type-${slug}-${state}-${width}`, scenario: 'standalone-field-values', category: 'field-types', width,
    }))))
    .concat(paired(Object.values(DESIGNER_CATEGORY_STATES).map(state => [state, 'categories'])));
  if (app === 'designer') return DESIGNER_STATES.map(id=>({id,scenario:id,category:'authoring',width:Number(id.match(/(?:^|-)(1440|1100|1024|900|768|375)$/)?.[1])||null}))
    .concat(DESIGNER_TYPES.map(([slug])=>({id:'type-'+slug,scenario:'field-type-settings',category:'field-types',width:1440})))
    .concat(DESIGNER_TYPES.filter(([slug])=>!PREVIEWLESS_TYPES.includes(slug))
      .map(([slug])=>({id:'type-'+slug+'-preview',scenario:'field-type-preview',category:'field-types',width:1440})))
    .concat(TERM_PICKER_WIDTHS.flatMap(width=>TERM_PICKER_STATES.map(scenario=>({id:`${scenario}-${width}`,scenario,category:'term-picker',width}))))
    .concat(PAIRED_WIDTHS.flatMap(width=>ROOT_ELEMENT_STATES.map(state=>({id:`root-element-${state}-${width}`,scenario:`root-element-${state}`,category:'element-authoring',width}))));
  if (app === 'openview') return WIDTHS.flatMap(width=>openview.map(([scenario,category])=>({id:`${scenario}-${width}`,scenario,category,width})))
    .concat(paired([['folder-preview', 'folder'], ['folder-preview-tryout', 'folder'], ['folder-preview-return', 'folder'],
      ['folder-empty', 'folder'], ['loading', 'loading']]))
    .concat(richScenarios(app,PAIRED_WIDTHS));
  const rows = app === 'workspace' ? workspace : metadata;
  return WIDTHS.flatMap(width=>rows.map(([scenario,category])=>({id:`${scenario}-${width}`,scenario,category,width})))
    .concat(paired(app === 'workspace' ? WORKSPACE_PAIRED : METADATA_PAIRED))
    .concat(app === 'workspace' ? workspaceOnce.concat(workspaceDrag(profileName)) : METADATA_TYPES.map(([slug])=>({id:`type-${slug}-1440`,scenario:'field-type',category:'field-types',width:1440}))
      .concat(METADATA_INVALID.map(([slug])=>({id:`type-${slug}-invalid-1440`,scenario:'field-type-invalid',category:'field-types',width:1440})))
      .concat([{id:'type-single-select-list-open-1440',scenario:'field-type-open',category:'field-types',width:1440},
        {id:'type-date-open-1440',scenario:'field-type-open',category:'field-types',width:1440}])
      .concat([{id:'static-fields-1440',scenario:'static-fields',category:'field-types',width:1440},
        {id:'static-fields-page-2-1440',scenario:'static-fields',category:'field-types',width:1440},
        {id:'attribute-value-1440',scenario:'attribute-value',category:'field-types',width:1440},
        {id:'type-temporal-1440',scenario:'field-type',category:'field-types',width:1440},
        {id:'list-too-short-1440',scenario:'list-too-short',category:'validation',width:1440},
        {id:'readonly-link-1440',scenario:'readonly-field-types',category:'preview',width:1440},
        {id:'readonly-choices-1440',scenario:'readonly-field-types',category:'preview',width:1440}]))
    .concat(app==='metadata-editor'?richScenarios(app,PAIRED_WIDTHS):[]);
}
export const requiredStates = (app, profileName = 'chromium') => scenarios(app, profileName).map(s=>s.id);
// Page regions whose geometry each capture records. Every selector must match in at least one
// state of the application's capture: a renamed product class would otherwise thin the evidence
// without any error.
const CEE_REGIONS = ['.field-type-icon', '.aligned-up', 'app-cedar-multi-pager', 'mat-expansion-panel-header'];
export const REGIONS = {
  'field-designer': ['cedar-embeddable-field-designer', '.field-editor', 'app-field-card',
    '.field-header', 'app-field-settings', 'app-field-type-picker', '.validation-summary', '#save',
    '.vc-bind-picker-dialog', '.vc-version-picker-dialog'],
  designer: ['.overview-panel', '.preview-panel', '.field-header', '.field-heading', '.field-header-details',
    '.field-type-icon', '.field-type-label', '.occurrence-range', '.required-mark',
    '.field-actions', '.container-type-label', '.template-field-label', '.version-group', 'app-field-card',
    'app-field-summary', '.vc-rule-grid', '.vc-term-table'],
  workspace: ['.explorer-toolbar', '.table-toolbar', '.breadcrumbs', '.paging', '#workspace-information', '.vc-references', ...CEE_REGIONS],
  'metadata-editor': ['.metadata-toolbar', '.pager-container', ...CEE_REGIONS],
  openview: ['.main__header', '.main__footer', '.instance__container', 'section.folder', 'app-artifact-error',
    '.field-type-icon', 'app-cedar-multi-pager', '.vc-download-trigger'],
};
export function regions(app) {
  if (!REGIONS[app]) throw new Error('Unknown UI review application: '+app);
  return REGIONS[app];
}
export const unmatchedRegions = (app, states) =>
  regions(app).filter(selector => !states.some(state => state.regionsMatched?.includes(selector)));
// Identifies the states and regions a capture was held to. Descriptive wording is sealed by the
// collector source and evidence hashes, but does not change the required coverage denominator. A packet validates only against the
// catalog it was captured with: a later catalog may require states the packet never collected, or
// no longer require states it did.
export const catalogSha256 = (app, profileName = 'chromium') =>
  createHash('sha256').update(JSON.stringify({scenarios: scenarios(app, profileName).map(({title,description,...scenario}) => scenario), regions: regions(app)})).digest('hex');
export function coverageFor(capture, review) {
  const inspected = new Set(review?.inspectedStates ?? []);
  return {app:capture.app??'designer',catalogSha256:capture.catalogSha256??null,scope:'Scenario coverage, not proof of exhaustive UI quality',
    scenarios:scenarios(capture.app??'designer',capture.profile??'chromium').map(s=>{
      const state=capture.states.find(x=>x.id===s.id);
      const failure=capture.incomplete.find(x=>x.state===s.id);
      return {...s,capture:state?'captured':failure?'blocked':'omitted',reason:failure?.error??null,
        inspected:review?inspected.has(s.id):null,evidence:state?[state.screenshot,state.aria,state.metrics,...(state.crops??[])]:[]};
    })};
}
