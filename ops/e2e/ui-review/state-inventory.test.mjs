import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,mkdir,writeFile,rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {fileURLToPath} from 'node:url';
import {inventory,validateSources,readEvidence} from './state-inventory.mjs';
import {APPS,PROFILES,requiredStates,catalogSha256} from './catalog.mjs';
import {hash} from './contract.mjs';

test('the inventory separates known missing conditions, variants and uninventoried applications',()=>{
 const r=inventory();
 assert.equal(r.summary.implementedVariants,APPS.reduce((n,app)=>n+Object.keys(PROFILES).reduce((sum,p)=>sum+requiredStates(app,p).length,0),0));
 assert.equal(r.families.filter(x=>x.status==='not-implemented').length,0);
 assert.equal(r.families.find(x=>x.id==='publication-refused').status,'not-captured');
 const future=inventory([],[{app:'workspace',id:'future-condition',title:'Future condition',expected:[{id:'future-condition-1440',width:1440}]}]);
 assert.equal(future.summary.familiesByStatus['not-implemented'],1);
 assert.equal(future.families.find(x=>x.id==='future-condition').variants.length,Object.keys(PROFILES).length);
 assert.equal(r.uninventoried.length,4);
 const editing=r.families.find(x=>x.app==='metadata-editor'&&x.id==='edited');
 assert.equal(editing.variants.length,6);
 assert.equal(editing.status,'not-captured');
 assert(!JSON.stringify(r).includes('coveragePercent'));
});
test('captured evidence never silently covers a different browser or an uncaptured application',()=>{
 const capture={app:'metadata-editor',profile:'chromium',states:requiredStates('metadata-editor').map(id=>({id}))};
 const report=inventory([{capture,directory:'/evidence',problems:[]}]);
 assert.equal(report.families.find(x=>x.app==='metadata-editor'&&x.id==='edited').status,'partially-captured');
 const failed=inventory([{capture,directory:'/failed',problems:['runtimeErrors']}]);
 assert.equal(failed.families.find(x=>x.app==='metadata-editor'&&x.id==='edited').status,'blocked');
 assert.equal(report.families.find(x=>x.id==='import-load-failed').status,'not-captured');
});
test('source-backed missing states retain reachable implementation and existing journey references',async()=>{
 await validateSources(fileURLToPath(new URL('../../../../',import.meta.url)));
});
test('evidence needs unchanged images, complete states and calibration, not merely a manifest',async t=>{
 const root=await mkdtemp(join(tmpdir(),'state-inventory-'));t.after(()=>rm(root,{recursive:true,force:true}));
 await mkdir(join(root,'calibration'));
 for(const name of ['screen.png','state.yml','state.json'])await writeFile(join(root,name),'evidence');
 await writeFile(join(root,'calibration/case.png'),'calibration');
 await writeFile(join(root,'calibration/packet.json'),JSON.stringify([{id:'case',images:['case.png'],imageSha256:{'case.png':hash('calibration')}}]));
 const capture={app:'workspace',profile:'chromium',catalogSha256:catalogSha256('workspace'),provenance:{current:true},servedVerified:true,
   states:requiredStates('workspace').map(id=>({id,screenshot:'screen.png',aria:'state.yml',metrics:'state.json'})),
   incomplete:[],runtimeErrors:[],cleanupErrors:[],files:Object.fromEntries(['screen.png','state.yml','state.json'].map(n=>[n,hash('evidence')]))};
 const save=()=>writeFile(join(root,'capture.json'),JSON.stringify(capture));await save();
 assert.deepEqual((await readEvidence(root)).problems,[]);
 await writeFile(join(root,'screen.png'),'changed');assert((await readEvidence(root)).problems.some(x=>x.includes('changed')));
 await writeFile(join(root,'screen.png'),'evidence');capture.states.pop();await save();assert((await readEvidence(root)).problems.length);
 capture.runtimeErrors.push('uncaught');await save();assert((await readEvidence(root)).problems.includes('runtimeErrors'));
 await rm(join(root,'calibration/case.png'));assert((await readEvidence(root)).problems.some(x=>x.includes('Calibration unavailable')));
});
