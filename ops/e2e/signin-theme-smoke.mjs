// Real shared sign-in theme: no account creation, password change or artifact writes.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdir,writeFile,readFile} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import {chromium,webkit} from 'playwright';
import AxeBuilder from '@axe-core/playwright';
import {withBrowserAuthentication} from './auth-activity.mjs';
import {PROFILES} from './ui-review/catalog.mjs';
import {pointer,tabKey} from './ui-review/interactions.mjs';
import {requireLocal} from './ui-review/guards.mjs';

const output=resolve(process.argv.find(a=>a.startsWith('--output='))?.slice(9)??'reports/signin-theme');
const widths=(process.argv.find(a=>a.startsWith('--widths='))?.slice(9)??'1440,840,768,375,320').split(',').map(Number);
assert(widths.every(w=>Number.isInteger(w)&&w>=320&&w<=1920));
const base=process.env.CEDAR_WORKSPACE_BASE||`https://workspace.${process.env.CEDAR_HOST||'metadatacenter.orgx'}`;
requireLocal(base);await mkdir(output,{recursive:true});
const hash=bytes=>createHash('sha256').update(bytes).digest('hex');
const theme={};
for(const file of ['template.ftl','theme.properties','resources/css/login.css']) {
 const source=await readFile(new URL('../../os-mirror/development-macos/CEDAR_HOME/keycloak/themes/cedar-03/login/'+file,import.meta.url));
 const server=await readFile(new URL('../../os-mirror/virtualbox-ubuntu/CEDAR_HOME/keycloak/themes/cedar-03/login/'+file,import.meta.url));
 if(file!=='template.ftl')assert.deepEqual(source,server,'Both platform styles must agree: '+file);
 theme[file]=hash(source);
 if(file==='template.ftl')theme.serverTemplate=hash(server);
}
const results=[];
const report=async status=>writeFile(join(output,'results.json'),JSON.stringify({status,theme,expectedStates:widths.length*4,results},null,2));
for(const profile of ['chromium','webkit-touch']) {
 const browser=await ({chromium,webkit})[PROFILES[profile].engine].launch();
 try {for(const width of widths)await withBrowserAuthentication('Shared sign-in theme '+profile+' '+width,async()=>{
  const context=await browser.newContext({...PROFILES[profile].context,ignoreHTTPSErrors:true,viewport:{width,height:width<768?667:1000}});
  const page=await context.newPage();page.setDefaultTimeout(15000);
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  const session={page,touch:!!PROFILES[profile].context.hasTouch,actions:[],flush:async()=>{}};
  const inspect=async state=>{
   assert.equal(await page.locator('#password').evaluate(input=>input.value===''),true,'Never capture an entered password');
   await page.evaluate(()=>document.fonts.ready);
   const metrics=await page.evaluate(()=>({
    lang:document.documentElement.lang,viewport:innerWidth,scrollWidth:document.documentElement.scrollWidth,
    controls:[...document.querySelectorAll('a,input,button')].filter(n=>n.getClientRects().length).map(n=>{
     const r=n.getBoundingClientRect(),s=getComputedStyle(n);return {label:n.textContent.trim()||n.id,x:r.x,right:r.right,width:r.width,height:r.height,color:s.color,background:s.backgroundColor};
    }),
    videoWidth:document.querySelector('.kc-video').getBoundingClientRect().width,
   }));
   const axe=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']).analyze();
   const issues=[];
   if(!metrics.lang)issues.push('Document language is missing');
   if(metrics.scrollWidth>metrics.viewport)issues.push(`Horizontal overflow: ${metrics.scrollWidth}/${metrics.viewport}`);
   for(const c of metrics.controls)if(c.x<-.5||c.right>metrics.viewport+.5)issues.push('Control outside viewport: '+c.label);
   for(const v of axe.violations)issues.push(v.id+': '+v.nodes.map(n=>n.target.join(' ')).join(', '));
   if(width===1440&&metrics.videoWidth!==500)issues.push('Desktop video width changed');
   const id=`${profile}-${width}-${state}`;
   await page.screenshot({path:join(output,id+'.png'),fullPage:true});
   results.push({id,metrics,issues,violations:axe.violations});
   await report('RUNNING');
   console.log(id+': '+(issues.length?issues.join('; '):'PASS'));
  };
  try {
   const cssReply=page.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/css/login.css'));
   await page.goto(base+'/dashboard');await page.locator('#username').waitFor();
   assert.equal(hash(await (await cssReply).body()),theme['resources/css/login.css'],'Browser must receive the current theme CSS, not a stale compressed or browser cache');
   await inspect('initial');
   for(const link of await page.locator('#kc-content a:not(.zocial):not(.btn)').all()) {
    if(!await link.isVisible())continue;
    for(const interaction of session.touch?['focus']:['hover','focus']) {
     await link[interaction]();
     const color=await link.evaluate(n=>getComputedStyle(n).color);
     const channels=color.match(/[\d.]+/g).slice(0,3).map(Number).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
     const luminance=channels.reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
     assert.ok(1.05/(luminance+.05)>=4.5,`${interaction} link contrast against the white form: ${color}`);
    }
   }
   if(!session.touch)await page.mouse.move(0,0);
   // Keyboard can reach the existing sign-in fields; touch profiles still submit by a real tap.
   await page.locator('#username').focus();await page.keyboard.press(tabKey(page));
   assert.equal(await page.locator('#password').evaluate(n=>n===document.activeElement),true);
   await page.locator('#username').fill(process.env.CEDAR_FRONTEND_local_USER1_LOGIN||'test1@test.com');
   await page.locator('#password').fill('deliberately-invalid-theme-test');
   await pointer(session,page.locator('#kc-login'));
   await page.locator('.alert-error .kc-feedback-text').waitFor();
   assert.match(await page.locator('.alert-error').innerText(),/invalid.*(?:username|password)/i);
   await page.locator('#password').fill('');await inspect('invalid-password');
   await page.locator('#password').fill(process.env.CEDAR_FRONTEND_local_USER1_PASSWORD||'test1');
   await pointer(session,page.locator('#kc-login'));
   await page.getByRole('button',{name:'New',exact:true}).waitFor();
   assert.deepEqual(errors,[]);
  } finally {await context.close();}
  assert.deepEqual(errors,[]);
 });} finally {await browser.close();}
}
assert.equal(results.length,widths.length*4);
process.exitCode=results.some(r=>r.issues.length)?1:0;
await report(process.exitCode?'FAIL':'PASS');
