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
// Verify all Metadata Editor rich states and deliberate scroll-edge positions across Chromium and
// touch WebKit: controls clip cleanly at `.metadata-scroll` with zero axe target-size findings,
// and keyboard focus reveals the full enclosing field wrapper without obscuring its border.
const directory=resolve(process.argv.find(a=>a.startsWith('--output='))?.slice(9)??'reports/metadata-targets-'+Date.now());
await mkdir(dirname(directory),{recursive:true});await mkdir(directory);
const results=[],served={};
const sourceSha256=createHash('sha256').update(await readFile(new URL(import.meta.url))).digest('hex');
const report=status=>writeFile(directory+'/results.json',JSON.stringify({status,sourceSha256,served,results},null,2));
const geometry=node=>{
 const b=node.getBoundingClientRect(),s=getComputedStyle(node);
 const ff=node.closest?.('.mat-mdc-text-field-wrapper');
 const ffb=ff?ff.getBoundingClientRect():null;
 const pane=document.querySelector('.metadata-scroll');
 const pb=pane?pane.getBoundingClientRect():null;
 const x=b.x+b.width/2,y=b.y+b.height/2;
 let hit=document.elementFromPoint(x,y);
 while(hit?.shadowRoot){const next=hit.shadowRoot.elementFromPoint(x,y);if(!next||next===hit)break;hit=next;}
 let receives=false;
 for(let n=hit;n;n=n.parentElement||n.getRootNode()?.host)if(n===node)receives=true;
 return {x:b.x,y:b.y,bottom:b.bottom,width:b.width,height:b.height,
  wrapperTop:ffb?ffb.top:b.top,wrapperBottom:ffb?ffb.bottom:b.bottom,wrapperHeight:ffb?ffb.height:b.height,
  paneTop:pb?pb.top:0,paneBottom:pb?pb.bottom:innerHeight,paneScrollTop:pane?pane.scrollTop:0,
  padding:s.padding,lineHeight:s.lineHeight,receives,hit:hit?.outerHTML.slice(0,220),scrollY,
  focused:node===node.getRootNode().activeElement};
};
const STATES_BY_WIDTH={
 1440:[['phone','Phone'],['radio','Radio'],['orcid','ORCID'],['doi','DOI'],['number','Number'],['date','Date'],['controlled-term','Controlled term'],['rich-text','Before collecting a specimen'],['image','Image'],['term-cleared','Controlled term']],
 375:[['multi-select-list','Multi select list'],['doi','DOI'],['number','Number'],['term-cleared','Controlled term'],['number-edge','Number'],['doi-edge','DOI']],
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
   for(const [slug,label] of STATES_BY_WIDTH[width]){
    await showRichField(cee,slug==='term-cleared'?'controlled-term':slug.replace(/-edge$/,''),label);
    if(slug==='term-cleared'){
     await pointer(session,cee.locator('app-cedar-input-controlled').getByRole('button',{name:'Clear',exact:true}));
     await page.keyboard.press('Escape');
    }
    // Deliberately position the 36px control box 17px past the top of `.metadata-scroll` — the
    // exact scroll-edge band that previously overlapped `.metadata-issues`.
    const edgeTargets=[];
    if(slug==='number-edge'){
     const spinbutton=cee.getByRole('spinbutton',{name:'Number',exact:true});
     const clear=cee.locator('app-cedar-input-numeric').getByRole('button',{name:'Clear',exact:true});
     await spinbutton.evaluate(n=>{
      const pane=document.querySelector('.metadata-scroll');
      const box=n.closest('.mat-mdc-text-field-wrapper')??n;
      pane.scrollTop+=box.getBoundingClientRect().top-(pane.getBoundingClientRect().top-17);
     });
     edgeTargets.push(['spinbutton "Number"',spinbutton],['app-cedar-input-numeric Clear',clear]);
    }
    if(slug==='doi-edge'){
     const link=cee.getByRole('link',{name:'Open the DOI page',exact:true});
     await link.evaluate(n=>{
      const pane=document.querySelector('.metadata-scroll');
      pane.scrollTop+=n.getBoundingClientRect().top-(pane.getBoundingClientRect().top-17);
     });
     edgeTargets.push(['link "Open the DOI page"',link]);
    }
    const originalScroll=await page.evaluate(()=>document.querySelector('.metadata-scroll').scrollTop);
    const windowScrollY=await page.evaluate(()=>scrollY);
    assert.equal(windowScrollY,0,`Document window must not scroll in ${profile} ${width} ${slug}`);
    const checks=await automaticChecks(page);
    const targetViolations=checks.filter(c=>c.rule==='target-size');
    const row={profile,width,slug,checks,rechecks:[]};results.push(row);
    await page.screenshot({path:out+'/'+width+'-'+slug+'.png'});
    assert.deepEqual(targetViolations,[],`Unexpected target-size violations in ${profile} ${width} ${slug}`);
    for(const [name,locator] of edgeTargets){
     assert.equal(await locator.count(),1,name);
     const before=await locator.evaluate(geometry);
     await locator.focus();
     const focused=await locator.evaluate(geometry);
     const afterFocusChecks=(await automaticChecks(page)).filter(c=>c.rule==='target-size');
     await page.screenshot({path:out+'/'+width+'-'+slug+'-focused-'+row.rechecks.length+'.png'});
     await locator.evaluate(n=>n.blur());
     await locator.evaluate(n=>n.scrollIntoView({block:'center',inline:'nearest'}));
     const revealed=await locator.evaluate(geometry);
     const afterCenterChecks=(await automaticChecks(page)).filter(c=>c.rule==='target-size');
     let wrapperTopClickFocused=null;
     if(name==='spinbutton "Number"'){
      await page.mouse.click(revealed.x+20,revealed.wrapperTop+2);
      wrapperTopClickFocused=await locator.evaluate(n=>n===n.getRootNode().activeElement);
      await locator.evaluate(n=>n.blur());
     }
     row.rechecks.push({name,before,focused,revealed,afterFocusChecks,afterCenterChecks,wrapperTopClickFocused});
     await report('RUNNING');
     assert(focused.focused&&focused.receives,'Focus must reveal the target: '+name);
     assert(focused.wrapperTop>=focused.paneTop-1,'Focus must reveal the full control wrapper below the pane edge: '+name);
     assert.deepEqual(afterFocusChecks,[],'Focused target must pass axe size/spacing: '+name);
     assert(revealed.receives,'Centered control must receive pointer/touch: '+name);
     assert.deepEqual(afterCenterChecks,[],'Centered target must pass axe size/spacing: '+name);
     if(wrapperTopClickFocused!==null)assert.equal(wrapperTopClickFocused,true,'Clicking inside the 36px wrapper padding must focus Number');
     await page.evaluate(y=>{document.querySelector('.metadata-scroll').scrollTop=y;},originalScroll);
    }
    await report('RUNNING');
    console.log(profile,width,slug,'target-size=0');
   }
  }
 }finally{await session.close();}
 assert.deepEqual(session.cleanupErrors,[]);
 assert.deepEqual(session.runtimeErrors,[]);
}

assert.equal(results.length,32);
await report('PASS');
console.log('PASS: 32 states across Chromium and WebKit touch; 0 target-size findings.');
} catch(error) {await report('FAIL');throw error;}
