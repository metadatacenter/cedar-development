// Known visual conditions, not a claim to enumerate the application's full state space.
// Catalog variants stay separate from source-backed gaps and areas still needing discovery.
import {readFile, writeFile} from 'node:fs/promises';
import {join, resolve} from 'node:path';
import {APPS, PROFILES, scenarios, catalogSha256} from './catalog.mjs';
import {verifyFiles} from './run.mjs';
import {hash,acceptanceBlockers} from './contract.mjs';

const workspace = 'cedar-workspace/src/app/';
const designer = 'cedar-embeddable-designer/src/app/features/';
export const KNOWN_GAPS = [
  ['workspace','group-member-view','Group member without administration rights',workspace+'groups.html','membershipMessage','account-pages-smoke.mjs'],
  ['workspace','group-membership-refused','Refused group membership change',workspace+'groups.html','error()','account-pages-smoke.mjs'],
  ['workspace','ownership-transferred','Completed ownership transfer',workspace+'permissions-dialog.ts','newOwnerId','template-sharing-journey.mjs'],
  ['workspace','ownership-former-owner','Former owner after transfer',workspace+'permissions-dialog.ts','newOwnerId','template-sharing-journey.mjs'],
  ['workspace','api-key-regenerate-confirmation','API key regeneration confirmation',workspace+'profile.ts','async mutate','account-pages-smoke.mjs'],
  ['workspace','api-key-delete-confirmation','API key deletion confirmation',workspace+'profile.ts','async mutate','account-pages-smoke.mjs'],
  ['workspace','recursive-delete-refused','Recursive deletion refusal reasons',workspace+'folder-deletion-dialog.html','error()','recursive-folder-delete-smoke.mjs'],
  ['workspace','publication-refused','Publication refused without losing the requested version',workspace+'resource-dialog.ts','publication','publication-journey.mjs'],
  ['workspace','draft-creation-refused','Draft creation refused',workspace+'resource-dialog.ts','create-draft-artifact','publication-journey.mjs'],
  ['designer','default-term-chooser','Default controlled-term chooser',designer+'field-default-value/field-default-value.component.html','editTermButton','designer-editing-journey.mjs'],
  ['designer','import-load-failed','Selected import artifact fails to load',designer+'child-picker/child-picker.component.ts','error','reusable-source-failure-journey.mjs'],
].map(([app,id,title,file,anchor,journey])=>({app,id,title,source:{file,anchor},journey:'cedar-development/ops/e2e/'+journey,
  expected:[1440,375].map(width=>({id:`${id}-${width}`,width}))}));

export const EXCLUSIONS = [{app:'workspace',id:'api-key-create-confirmation',reason:'API key creation has no confirmation dialog; only regenerate and delete ask for confirmation.',source:'cedar-workspace/src/app/profile.ts'}];
export const DISCOVERY = [{app:'designer',id:'import-preview-failed',reason:'The import dialog exposes search and selected-artifact loading errors, but no separate preview. Establish a reachable preview failure surface before requiring a capture.'}];

export const UNINVENTORIED = [
  {app:'authentication',reason:'Credential entry/refusal, editor session recovery and same-tab account-switch draft isolation are catalogued with their host applications. Inventory remaining account-wide authentication routes, password reset, registration and cross-tab isolation before assigning a whole-area count.'},
  {app:'monitoring',reason:'Inventory report, query, trace, rebuild and unavailable/denied states.'},
  {app:'bridging',reason:'Inventory artifact conversion, input, result and error states.'},
  {app:'legacy-editors',reason:'Determine supported fallback entry points and reachable states before expanding capture.'},
];
const familyId = row => row.width ? row.id.replace(new RegExp('-'+row.width+'$'),'') : row.id;
export function inventory(captures=[], gaps=KNOWN_GAPS) {
  const families = new Map();
  const family = (app,id,title=id) => {
    const key=app+'/'+id;
    if(!families.has(key))families.set(key,{app,id,title,variants:[]});
    return families.get(key);
  };
  for(const app of APPS)for(const profile of Object.keys(PROFILES))for(const row of scenarios(app,profile)) {
    const entry=family(app,familyId(row),row.title??row.id);
    const matching=captures.filter(c=>c.capture.app===app&&c.capture.profile===profile);
    const valid=matching.find(c=>!c.problems.length&&c.capture.states.some(s=>s.id===row.id));
    entry.variants.push({profile,state:row.id,width:row.width,category:row.category,
      status:valid?'captured':matching.length?'blocked':'not-captured',
      ...(valid?{capture:valid.directory}:{}),
      ...(!valid&&matching.length?{problems:[...matching.flatMap(c=>c.problems),'No valid evidence for this state']}:{})});
  }
  for(const gap of gaps) {
    const entry=family(gap.app,gap.id,gap.title);
    Object.assign(entry,{title:gap.title,source:gap.source,journey:gap.journey});
    for(const profile of Object.keys(PROFILES))for(const expected of gap.expected)
      if(!entry.variants.some(v=>v.profile===profile&&v.state===expected.id))
        entry.variants.push({profile,state:expected.id,width:expected.width,status:'not-implemented'});
  }
  const rows=[...families.values()].map(row=>({...row,status:row.variants.some(v=>v.status==='not-implemented')?'not-implemented'
    :row.variants.every(v=>v.status==='captured')?'captured':row.variants.some(v=>v.status==='blocked')?'blocked':row.variants.some(v=>v.status==='captured')?'partially-captured':'not-captured'}));
  const counts={};
  for(const row of rows)counts[row.status]=(counts[row.status]??0)+1;
  return {schemaVersion:1,scope:'Known conditions only. Width/browser variants are not independent workflows. Captured does not mean reviewed; no overall application coverage percentage is claimed.',
    summary:{knownFamilies:rows.length,familiesByStatus:counts,implementedVariants:rows.flatMap(r=>r.variants).filter(v=>v.status!=='not-implemented').length},
    families:rows,exclusions:EXCLUSIONS,discovery:DISCOVERY,uninventoried:UNINVENTORIED,captures:captures.map(({directory,problems})=>({directory,problems}))};
}
export async function validateSources(home,gaps=KNOWN_GAPS) {
  for(const gap of gaps) {
    const source=await readFile(join(home,gap.source.file),'utf8');
    if(!source.includes(gap.source.anchor))throw new Error(`Inventory source anchor disappeared: ${gap.app}/${gap.id}`);
    await readFile(join(home,gap.journey),'utf8');
  }
}
export async function readEvidence(directory) {
  directory=resolve(directory);
  const capture=JSON.parse(await readFile(join(directory,'capture.json'),'utf8'));
  const problems=[];
  if(!APPS.includes(capture.app)||!Object.hasOwn(PROFILES,capture.profile))throw new Error('Unknown capture application/profile: '+directory);
  if(capture.catalogSha256!==catalogSha256(capture.app,capture.profile))problems.push('Capture predates the current catalog');
  if(!capture.provenance?.current||!capture.servedVerified)problems.push('Source/served evidence was not current at capture');
  for(const key of ['incomplete','runtimeErrors','cleanupErrors'])if(!Array.isArray(capture[key])||capture[key].length)problems.push(key);
  problems.push(...acceptanceBlockers(capture,[]));
  problems.push(...await verifyFiles(directory,capture.files??{}));
  for(const state of capture.states??[])if(!state.screenshot||!capture.files?.[state.screenshot])problems.push('Missing hashed screenshot: '+state.id);
  try {
    const packet=JSON.parse(await readFile(join(directory,'calibration/packet.json'),'utf8'));
    if(!packet.length)throw new Error('No calibration cases');
    for(const item of packet) {
      if(!Array.isArray(item.images)||!item.images.length)throw new Error('Calibration case has no images');
      for(const file of item.images) {
      if(file.includes('/')||file.includes('\\')||file==='..')throw new Error('Unsafe calibration image');
      if(hash(await readFile(join(directory,'calibration',file)))!==item.imageSha256?.[file])throw new Error('Calibration image changed');
      }
    }
  } catch(error) {problems.push('Calibration unavailable: '+error.message);}
  return {directory,capture,problems};
}
export async function main(args=process.argv.slice(2)) {
  const output=args.find(a=>a.startsWith('--out='))?.slice(6);
  const paths=args.filter(a=>a.startsWith('--capture=')).map(a=>a.slice(10));
  if(args.some(a=>!a.startsWith('--out=')&&!a.startsWith('--capture=')))throw new Error('Use --capture=PATH and --out=PATH');
  await validateSources(process.env.CEDAR_HOME);
  const report=inventory(await Promise.all(paths.map(readEvidence)));
  const raw=JSON.stringify(report,null,2)+'\n';
  if(output)await writeFile(output,raw);
  console.log(raw);
}
if(import.meta.url===`file://${process.argv[1]}`)await main();
