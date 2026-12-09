import assert from 'node:assert/strict';
import {mkdir,writeFile,readFile} from 'node:fs/promises';
import {resolve,dirname} from 'node:path';
import {createHash} from 'node:crypto';
import {openBrowserSession} from './ui-review/browser-session.mjs';
import {richFixture} from './ui-review/rich-fixtures.mjs';
import {showRichField} from './ui-review/rich-states.mjs';
import {automaticChecks} from './ui-review/automatic-checks.mjs';
import {settledDashboard} from './ui-review/dashboard-readiness.mjs';
import {RESOURCE} from './rest/lib.mjs';
import {pointer} from './ui-review/interactions.mjs';
// Diagnose scroll-edge warnings without changing the captured checks or exempting any control.
const directory=resolve(process.argv.find(a=>a.startsWith('--output='))?.slice(9)??'reports/metadata-targets-'+Date.now());
await mkdir(dirname(directory),{recursive:true});await mkdir(directory);
const results=[],served={};
const sourceSha256=createHash('sha256').update(await readFile(new URL(import.meta.url))).digest('hex');
const report=status=>writeFile(directory+'/results.json',JSON.stringify({status,sourceSha256,served,results},null,2));
const geometry=node=>{
 const b=node.getBoundingClientRect(),s=getComputedStyle(node);
 const x=b.x+b.width/2,y=b.y+b.height/2;
 let hit=document.elementFromPoint(x,y);
 while(hit?.shadowRoot){const next=hit.shadowRoot.elementFromPoint(x,y);if(!next||next===hit)break;hit=next;}
 let receives=false;
 for(let n=hit;n;n=n.parentElement||n.getRootNode()?.host)if(n===node)receives=true;
 return {x:b.x,y:b.y,width:b.width,height:b.height,padding:s.padding,lineHeight:s.lineHeight,receives,
  hit:hit?.outerHTML.slice(0,220),scrollY,scrollPadding:getComputedStyle(document.documentElement).scrollPaddingTop,
  focused:node===node.getRootNode().activeElement};
};
try {
for(const profile of ['chromium','webkit-touch']){
 const out=directory+'/'+profile;await mkdir(out,{recursive:true});
 const session=await openBrowserSession(out,'metadata-editor',{profile});
 try{
  const {page}=session;page.on('dialog',d=>d.accept());
  served[profile]=await session.servedEvidence();
  await settledDashboard(page,RESOURCE,()=>session.login());
  const folder=await session.put('folders',{folderId:session.user.profile.homeFolderId,'schema:name':'UI review clipping probe','schema:description':'Temporary clipping diagnosis'});
  const f=await richFixture(session,folder,'UI review clipping probe');
  for(const width of [1440,375]){
   await page.setViewportSize({width,height:width===1440?1000:667});
   await page.goto(session.base+'/instances/edit/'+encodeURIComponent(f.record)+'?'+new URLSearchParams({folderId:folder}));
   const cee=page.locator('cedar-embeddable-editor');await cee.locator('h1').waitFor();
   for(const [slug,label] of [['phone','Phone'],['radio','Radio'],['orcid','ORCID'],['date','Date'],['controlled-term','Controlled term'],['multi-select-list','Multi select list'],['term-cleared','Controlled term'],['number-edge','Number'],['doi-edge','DOI']]){
    if(slug.endsWith('-edge')&&width!==375)continue;
    await showRichField(cee,slug,label);
    if(slug==='term-cleared'){
     await pointer(session,cee.locator('app-cedar-input-controlled').getByRole('button',{name:'Clear',exact:true}));
     await page.keyboard.press('Escape');
    }
    // Reproduce the original number-input warning 9.5px beneath the sticky edge.
    if(slug==='number-edge')await cee.locator('app-cedar-input-numeric input').evaluate(n=>
     scrollBy(0,n.getBoundingClientRect().top-(parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop)-9.5)));
    if(slug==='doi-edge')await cee.locator('app-cedar-input-doi a').evaluate(n=>
     scrollBy(0,n.getBoundingClientRect().top-(parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop)-17)));
    const originalScroll=await page.evaluate(()=>scrollY);
    const checks=await automaticChecks(page);
    if(slug.endsWith('-edge'))assert(checks.some(c=>c.rule==='target-size'),'The scroll-edge reproduction must produce a target warning');
    const row={profile,width,slug,checks,rechecks:[]};results.push(row);
    await page.screenshot({path:out+'/'+width+'-'+slug+'.png'});
    for(const issue of checks.filter(c=>c.rule==='target-size')){
     const locator=page.locator(issue.target.replaceAll(' >>> ',' '));
     assert.equal(await locator.count(),1,issue.target);
     const before=await locator.evaluate(geometry);
     await locator.evaluate(n=>n.scrollIntoView({block:'center',inline:'nearest'}));
     const revealed=await locator.evaluate(geometry);
     const afterChecks=await automaticChecks(page);
     await locator.evaluate(n=>n.blur());
     await page.evaluate(y=>scrollTo(0,y),originalScroll);
     await locator.focus();
     const focused=await locator.evaluate(geometry);
     if(slug.endsWith('-edge'))await page.screenshot({path:out+'/'+width+'-'+slug+'-focused-'+row.rechecks.length+'.png'});
     const remaining=afterChecks.filter(c=>c.rule==='target-size'&&c.target===issue.target);
     row.rechecks.push({issue,before,revealed,focused,afterChecks});
     await report('RUNNING');
     assert(revealed.receives,'Revealed control must receive pointer/touch: '+issue.target);
     assert.deepEqual(remaining,[],'Revealed target must pass axe size/spacing: '+issue.target);
     assert(focused.focused&&focused.receives,'Focus must reveal the target: '+issue.target);
     assert(focused.y>=parseFloat(focused.scrollPadding)-1,'Focus must clear the sticky bars: '+issue.target);
     await page.evaluate(y=>scrollTo(0,y),originalScroll);
    }
    await report('RUNNING');
    console.log(profile,width,slug,checks.filter(c=>c.rule==='target-size').length);
   }
  }
 }finally{await session.close();}
 assert.deepEqual(session.cleanupErrors,[]);
 assert.deepEqual(session.runtimeErrors,[]);
}

assert.equal(results.length,32);
await report('PASS');
console.log('PASS: 32 states across Chromium and WebKit touch; raw findings retained.');
} catch(error) {await report('FAIL');throw error;}
