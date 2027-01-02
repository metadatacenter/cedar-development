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

// Axe cannot resolve the tutorial's image background. Hide just the ink for one
// screenshot and measure the painted background under every wrapped line.
async function tutorialContrast(page, touch) {
 const link=page.locator('.kc-video a');
 await link.waitFor();
 const normal=await link.evaluate(a=>getComputedStyle(a).color);
 const background=await page.screenshot({fullPage:true,scale:'css',style:'.kc-video a { visibility: hidden !important }'});
 const lines=await link.evaluate(async(a,encoded)=>{
  const bytes=Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
  const image=await createImageBitmap(new Blob([bytes],{type:'image/png'}));
  const canvas=document.createElement('canvas');
  canvas.width=image.width;canvas.height=image.height;
  const ctx=canvas.getContext('2d');
  ctx.drawImage(image,0,0);
  image.close();
  return [...a.getClientRects()].map(r=>{
   const x=Math.ceil(r.left+scrollX),y=Math.ceil(r.top+scrollY);
   const pixels=ctx.getImageData(x,y,Math.floor(r.right+scrollX)-x,Math.floor(r.bottom+scrollY)-y).data;
   const colors=new Set();
   for(let i=0;i<pixels.length;i+=4)colors.add(pixels[i]+','+pixels[i+1]+','+pixels[i+2]);
   return [...colors];
  });
 },background.toString('base64'));
 assert.ok(lines.length,'Expected visible tutorial link text');
 const colors={normal};
 await link.focus();
 colors.focus=await link.evaluate(a=>getComputedStyle(a).color);
 if(!touch){
  await link.evaluate(a=>a.blur());
  await link.hover();
  colors.hover=await link.evaluate(a=>getComputedStyle(a).color);
  await page.mouse.move(0,0);
 }
 return lines.map(backgrounds=>Object.fromEntries(Object.entries(colors).map(([state,color])=>{
  const ratios=backgrounds.map(bg=>contrast(color,bg));
  return [state,{color,ratio:Math.min(...ratios)}];
 })));
}

function contrast(first,second) {
 const luminance=color=>{
  const rgb=color.match(/[\d.]+/g).map(Number);
  assert.equal(rgb.length,3,'Expected opaque RGB: '+color);
  const channels=rgb.map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
  return channels.reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
 };
 const a=luminance(first),b=luminance(second);
 return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
}

// WCAG 3.3.8: a person can paste a name or password, as a password manager's copy button expects. A real
// keyboard paste reaches the page wherever the engine has one; the touch profile delivers the same event.
const pasteInto=(page,touch)=>async(selector,text)=>{
 const field=page.locator(selector);await field.fill('');await field.focus();
 const accepted=await field.evaluate((input,text)=>{
  const data=new DataTransfer();data.setData('text/plain',text);
  const allowed=input.dispatchEvent(new ClipboardEvent('paste',{clipboardData:data,bubbles:true,cancelable:true}));
  return allowed&&!input.readOnly&&!input.disabled;
 },text);
 assert.equal(accepted,true,'The page must not refuse a paste into '+selector);
 await page.keyboard.insertText(text);
 assert.equal(await field.evaluate((input,text)=>input.value===text,text),true,'The pasted text must arrive whole in '+selector);
};

const output=resolve(process.argv.find(a=>a.startsWith('--output='))?.slice(9)??'reports/signin-theme');
const widths=(process.argv.find(a=>a.startsWith('--widths='))?.slice(9)??'1440,840,768,375,320').split(',').map(Number);
assert(widths.every(w=>Number.isInteger(w)&&w>=320&&w<=1920));
const base=process.env.CEDAR_WORKSPACE_BASE||`https://workspace.${process.env.CEDAR_HOST||'metadatacenter.orgx'}`;
requireLocal(base);await mkdir(output,{recursive:true});
const hash=bytes=>createHash('sha256').update(bytes).digest('hex');
const theme={};
const dockerTheme=new URL('../../../cedar-docker-build/cedar-infra-keycloak/config/themes/cedar-03/login/',import.meta.url);
const docker=await readFile(new URL('template.ftl',dockerTheme)).then(()=>true,()=>false);
for(const file of ['template.ftl','login.ftl','login-reset-password.ftl','register.ftl','theme.properties','resources/css/login.css',
 'resources/fonts/LICENSE.txt', ...['Light','Regular','Semibold','Bold'].map(weight=>'resources/fonts/OpenSans-'+weight+'.woff2')]) {
 const source=await readFile(new URL('../../os-mirror/development-macos/CEDAR_HOME/keycloak/themes/cedar-03/login/'+file,import.meta.url));
 // The Docker image carries its own copy of the theme, which must not fall behind the native one.
 if(docker)assert.deepEqual(source,await readFile(new URL(file,dockerTheme)),'The Docker image must carry the same theme: '+file);
 theme[file]=hash(source);
 // The virtualbox-ubuntu mirror has its own page templates, written for an older Keycloak, and no registration page.
 if(file.endsWith('.ftl')&&file!=='template.ftl')continue;
 const server=await readFile(new URL('../../os-mirror/virtualbox-ubuntu/CEDAR_HOME/keycloak/themes/cedar-03/login/'+file,import.meta.url));
 if(file!=='template.ftl')assert.deepEqual(source,server,'Both platform styles must agree: '+file);
 if(file==='template.ftl')theme.serverTemplate=hash(server);
}
// Every page a person can reach from sign-in, so a repair to one never leaves another behind.
const STATES=['initial','invalid-password','recovery','recovery-error','registration','registration-errors','client-error','expired-link','cookie-error'];
// WCAG 1.3.5 and 3.3.8: the purpose a browser or password manager reads from each field.
const PURPOSES={'username':'username','password':'current-password','firstName':'given-name','lastName':'family-name','email':'email'};
const results=[];
const report=async status=>writeFile(join(output,'results.json'),JSON.stringify({status,theme,expectedStates:widths.length*2*STATES.length,results},null,2));
for(const profile of ['chromium','webkit-touch']) {
 const browser=await ({chromium,webkit})[PROFILES[profile].engine].launch();
 try {for(const width of widths)await withBrowserAuthentication('Shared sign-in theme '+profile+' '+width,async()=>{
  const context=await browser.newContext({...PROFILES[profile].context,ignoreHTTPSErrors:true,viewport:{width,height:width<768?667:1000}});
  const page=await context.newPage();page.setDefaultTimeout(15000);
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  const session={page,touch:!!PROFILES[profile].context.hasTouch,actions:[],flush:async()=>{}};
  const inspect=async state=>{
   assert.equal(await page.locator('input[type=password]').evaluateAll(inputs=>inputs.every(input=>input.value==='')),true,'Never capture an entered password');
   await page.evaluate(()=>document.fonts.ready);
   const metrics=await page.evaluate(()=>({
    lang:document.documentElement.lang,viewport:innerWidth,scrollWidth:document.documentElement.scrollWidth,
    controls:[...document.querySelectorAll('a,input,button')].filter(n=>n.getClientRects().length).map(n=>{
     const r=n.getBoundingClientRect(),s=getComputedStyle(n);return {label:n.textContent.trim()||n.id,x:r.x,right:r.right,width:r.width,height:r.height,color:s.color,background:s.backgroundColor};
    }),
    purposes:Object.fromEntries([...document.querySelectorAll('input[id]')].map(n=>[n.id,n.autocomplete])),
    registration:!!document.querySelector('#kc-register-form'),
    videoWidth:document.querySelector('.kc-video').getBoundingClientRect().width,
   }));
   const axe=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']).analyze();
   const issues=[];
   if(!metrics.lang)issues.push('Document language is missing');
   if(metrics.scrollWidth>metrics.viewport)issues.push(`Horizontal overflow: ${metrics.scrollWidth}/${metrics.viewport}`);
   for(const c of metrics.controls)if(c.x<-.5||c.right>metrics.viewport+.5)issues.push('Control outside viewport: '+c.label);
   for(const [field,purpose] of Object.entries({...PURPOSES,...metrics.registration?{password:'new-password','password-confirm':'new-password'}:{}}))
    if(field in metrics.purposes&&metrics.purposes[field]!==purpose)issues.push(`${field} states the purpose "${metrics.purposes[field]}", not "${purpose}"`);
   for(const v of axe.violations)issues.push(v.id+': '+v.nodes.map(n=>n.target.join(' ')).join(', '));
   if(width===1440&&metrics.videoWidth!==500)issues.push('Desktop video width changed');
   const id=`${profile}-${width}-${state}`;
   await page.screenshot({path:join(output,id+'.png'),fullPage:true});
   metrics.tutorialContrast=await tutorialContrast(page,session.touch);
   for(const [line,states] of metrics.tutorialContrast.entries()) {
    for(const [interaction,{ratio}] of Object.entries(states)) {
     if(ratio<4.5)issues.push(`Tutorial line ${line+1} (${interaction}) contrast ${ratio.toFixed(2)}:1 below 4.5:1`);
    }
   }
   results.push({id,metrics,issues,violations:axe.violations});
   await report('RUNNING');
   console.log(id+': '+(issues.length?issues.join('; '):'PASS'));
  };
  try {
   const cssReply=page.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/css/login.css'));
   await page.goto(base+'/dashboard');await page.locator('#username').waitFor();
   const signIn=page.url();
   assert.equal(hash(await (await cssReply).body()),theme['resources/css/login.css'],'Browser must receive the current theme CSS, not a stale compressed or browser cache');
   await inspect('initial');
   for(const link of await page.locator('#kc-content a:not(.zocial):not(.btn)').all()) {
    if(!await link.isVisible())continue;
    for(const interaction of session.touch?['focus']:['hover','focus']) {
     await link[interaction]();
     const color=await link.evaluate(n=>getComputedStyle(n).color);
     assert.ok(contrast(color,'255,255,255')>=4.5,`${interaction} link contrast against the white form: ${color}`);
    }
   }
   if(!session.touch)await page.mouse.move(0,0);
   // Keyboard can reach the existing sign-in fields; touch profiles still submit by a real tap.
   await page.locator('#username').focus();await page.keyboard.press(tabKey(page));
   assert.equal(await page.locator('#password').evaluate(n=>n===document.activeElement),true);
   const paste=pasteInto(page,session.touch);
   await paste('#username',process.env.CEDAR_FRONTEND_local_USER1_LOGIN||'test1@test.com');
   await paste('#password','deliberately-invalid-theme-test');
   await pointer(session,page.locator('#kc-login'));
   await page.locator('.alert-error .kc-feedback-text').waitFor();
   assert.match(await page.locator('.alert-error').innerText(),/invalid.*(?:username|password)/i);
   await page.locator('#password').fill('');await inspect('invalid-password');
   // Recovery and registration are opened and submitted empty, which Keycloak refuses, so neither
   // sends mail nor creates an account.
   await page.getByRole('link',{name:/forgot/i}).click();await page.locator('#kc-reset-password-form').waitFor();
   await inspect('recovery');
   await page.locator('#username').fill('');
   await pointer(session,page.locator('#kc-reset-password-form input[type=submit]'));
   await page.locator('.alert-error,[id^=input-error]').first().waitFor();await inspect('recovery-error');
   await page.goto(signIn);await page.locator('#kc-registration a').click();await page.locator('#kc-register-form').waitFor();
   await inspect('registration');
   await pointer(session,page.locator('#kc-register-form input[type=submit]'));
   await page.locator('[id^=input-error]').first().waitFor();await inspect('registration-errors');
   const realm=new URL(signIn);realm.search='';realm.pathname=realm.pathname.replace(/\/protocol\/.*$/,'');
   const refused=async(path,state)=>{await page.goto(realm.href+path);await page.locator('#kc-error-message,.alert-error').first().waitFor();await inspect(state);};
   await refused('/protocol/openid-connect/auth?client_id=no-such-client&response_type=code','client-error');
   await refused('/login-actions/action-token?key=not-a-token','expired-link');
   await context.clearCookies();
   await refused('/login-actions/authenticate?session_code=x&execution=y&client_id=cedar-angular-app&tab_id=z','cookie-error');
   // The journey back from every error page is the ordinary sign-in, finished with a pasted password.
   await page.goto(base+'/dashboard');await page.locator('#username').waitFor();
   await paste('#username',process.env.CEDAR_FRONTEND_local_USER1_LOGIN||'test1@test.com');
   await paste('#password',process.env.CEDAR_FRONTEND_local_USER1_PASSWORD||'test1');
   await pointer(session,page.locator('#kc-login'));
   await page.getByRole('button',{name:'New',exact:true}).waitFor();
   assert.deepEqual(errors,[]);
  } finally {await context.close();}
  assert.deepEqual(errors,[]);
 });} finally {await browser.close();}
}
assert.equal(results.length,widths.length*2*STATES.length);
process.exitCode=results.some(r=>r.issues.length)?1:0;
await report(process.exitCode?'FAIL':'PASS');
