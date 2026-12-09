import assert from 'node:assert/strict';
import {accountSwitchJourney} from '../account-switch-journey.mjs';
import {draftRecoveryJourney} from '../draft-recovery-journey.mjs';
import {openingPermissionJourney,signInPermissionJourney} from '../opening-permission-journey.mjs';
import {withBrowserAuthentication} from '../auth-activity.mjs';
import {HOST,RESOURCE,poll} from '../rest/lib.mjs';
import {settledDashboard} from './dashboard-readiness.mjs';
import {requireLocal} from './guards.mjs';
import {captureJourney} from './journeys.mjs';
import {pointer} from './interactions.mjs';
import {RECOVERY_KINDS,RECOVERY_FAILURES} from './recovery-definitions.mjs';

export async function collectRecoveryWorkflows(session,record,app,{recoveryJourney=draftRecoveryJourney,
  openingJourney=openingPermissionJourney,permissionJourney=signInPermissionJourney,accountJourney=accountSwitchJourney,dashboardTransition}={}) {
 const {page}=session;
 // Match Playwright click's readiness semantics while driving the actual touch/mouse profile.
 const activate=async target=>{
  await target.waitFor({state:'visible'});
  const ready=await poll(async()=>({done:await target.isEnabled()}),{tries:60,delayMs:250});
  assert.ok(!ready.timedOut,'The recovery control did not become enabled');
  return pointer(session,target);
 };
 const base=process.env.CEDAR_WORKSPACE_BASE||`https://workspace.${HOST}`;
 const designer=process.env.CEDAR_DESIGNER_BASE||`https://designer.${HOST}`;
 for(const url of [base,designer])requireLocal(url);
 const settle=dashboardTransition??(action=>settledDashboard(page,RESOURCE,action));
 const pass=(id,detail)=>session.actions.push({label:id,detail,outcome:'verified',at:new Date().toISOString()});
 const write=async(p,method,path,gesture,status=200,conditional=false)=>{
  const [response]=await Promise.all([p.waitForResponse(r=>r.request().method()===method&&new URL(r.url()).pathname.startsWith(path)),gesture()]);
  const body=await response.json().catch(()=>undefined);
  assert.equal(response.status(),status,`${method} ${path}: ${response.status()} ${JSON.stringify(body)}`);
  if(conditional)assert.ok(response.request().headers()['if-match'],'Recovery must preserve conditional writes');
  return body;
 };
 const ownerSignIn=async()=>settle(()=>withBrowserAuthentication('UI review returns to fixture owner',async()=>{
  await page.context().clearCookies();await page.goto(base+'/dashboard');
  await page.locator('#username').fill(process.env.CEDAR_FRONTEND_local_USER1_LOGIN||'test1@test.com');
  await page.locator('#password').fill(process.env.CEDAR_FRONTEND_local_USER1_PASSWORD||'test1');
  await activate(page.locator('#kc-login'));await page.getByRole('button',{name:'New',exact:true}).waitFor();
  await page.locator('.table-scroll[aria-busy="false"]').waitFor();
 }));
 for(const width of [1440,375]) {
  const args={page,base,designer,user:session.user,otherUser:session.otherUser,
   folderId:session.user.profile.homeFolderId,'schema:name':'UI review pilot recovery '+width,created:[],
   createFixture:session.put,activate,pass,write,dashboardTransition:settle,
   checkpoint:async(id,p)=>{
    assert.equal(p,page,'Review evidence must use the guarded, instrumented page');
    await record(`${id}-${width}`,async()=>{
     if(id.endsWith('-credentials'))assert.equal(await page.locator('#password').inputValue(),'','Credential screenshots must never retain a password');
     const metadata=app==='metadata-editor';
     const target=id.endsWith('-credentials')?page.locator('#username')
      :id.endsWith('-offered')?page.getByRole('button',{name:metadata?'Restore draft':'Restore changes',exact:true})
      :id.endsWith('-signin-required')?page.getByRole('button',{name:'Sign in again',exact:true})
      :(/-(blocked|read-only|destination-denied)$/.test(id)||id.startsWith('recovery-')&&id.endsWith('-restored'))?page.getByRole('button',{name:
        id.includes('outage')||id.includes('lost-reply')?(metadata?'Check save status':'Check whether it saved'):'Recheck access',exact:true})
      :page.locator(metadata?'.metadata-toolbar [role=status]':'#state').first();
     await target.scrollIntoViewIfNeeded();
     const box=await target.boundingBox(),viewport=page.viewportSize();
     assert.ok(box&&box.width>0&&box.height>0&&box.x>=0&&box.y>=0&&box.x+box.width<=viewport.width&&box.y+box.height<=viewport.height,
      `${id}: the intended recovery control/status must be visible in the screenshot`);
    },'Shared behavioral journey checkpoint; injected failures are confined to this browser and every artifact belongs to this capture.');
    if(id==='recovery-template-expired-sso-credentials') {
     // One invalid attempt, followed by the journey's correct login. No real password is captured.
     await record(`recovery-template-expired-sso-credentials-refused-${width}`,async()=>{
      await page.locator('#username').fill(process.env.CEDAR_FRONTEND_local_USER1_LOGIN||'test1@test.com');
      await page.locator('#password').fill('ui-review-deliberately-invalid-password');
      await activate(page.locator('#kc-login'));
      const error=page.locator('.alert-error .kc-feedback-text');await error.waitFor();
      assert.match(await error.innerText(),/invalid.*(?:username|password)/i);
      await page.locator('#password').fill('');
      await error.scrollIntoViewIfNeeded();assert.ok(await error.isVisible());
     },'The real credential form rejects one deliberately incorrect password; the next step signs in correctly and restores the retained draft.');
    }
   }};
  for(const kind of RECOVERY_KINDS[app])for(const failure of RECOVERY_FAILURES) {
   const complete=await captureJourney(session,record,`recovery-${kind}-${failure}-${width}`,async()=>{
    await page.setViewportSize({width,height:width===1440?1000:667});
    const reason=`Deliberately injected ${failure} during owned ${kind} save`;
    session.expectedNetworkFailures.add(reason);
    try{await recoveryJourney({...args,name:`UI review pilot ${kind} ${failure} ${width}`,kinds:[kind],failures:[failure]});}
    finally{session.expectedNetworkFailures.delete(reason);}
   });
   if(!complete)await ownerSignIn();
  }
  if(!['designer','metadata-editor'].includes(app))continue;
  for(const [label,journey] of [['opening',openingJourney],['signin',permissionJourney],['account-switch',accountJourney]])
   await captureJourney(session,record,`permission-${label}-${width}`,async()=>{
    await page.setViewportSize({width,height:width===1440?1000:667});
    const reason='Real reduced permissions and injected expired save on owned fixtures';
    session.expectedNetworkFailures.add(reason);
    try {
     // Reuse the instrumented page/context so touch, diagnostics and mutation guards apply.
     await page.context().clearCookies();
     await journey({...args,readerPage:page,kinds:[app==='designer'?'template':'metadata']});
    } finally {
     session.expectedNetworkFailures.delete(reason);
     await ownerSignIn();
    }
   });
 }
 // Keep the transition sequence together when a review packet is partitioned.
 const groups=new Map();
 for(const state of session.states) {
  const match=/^(recovery-(?:template|element|field|metadata)-(?:outage|lost-reply|expired-sso)|permission-(?:template|metadata)|account-(?:template|metadata))-.+-(1440|375)$/.exec(state.id);
  if(!match)continue;
  const key=match[1]+'-'+match[2];
  if(!groups.has(key))groups.set(key,[]);groups.get(key).push(state);
 }
 for(const group of groups.values())for(const state of group)
  state.relatedStates=group.filter(other=>other!==state).map(other=>other.id);

}
