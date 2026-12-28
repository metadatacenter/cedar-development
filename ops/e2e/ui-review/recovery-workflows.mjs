import assert from 'node:assert/strict';
import {openingPermissionJourney} from '../opening-permission-journey.mjs';
import {withBrowserAuthentication} from '../auth-activity.mjs';
import {HOST,RESOURCE,poll} from '../rest/lib.mjs';
import {settledDashboard} from './dashboard-readiness.mjs';
import {requireLocal} from './guards.mjs';
import {captureJourney} from './journeys.mjs';
import {pointer} from './interactions.mjs';

export async function collectRecoveryWorkflows(session,record,app,{openingJourney=openingPermissionJourney,dashboardTransition}={}) {
 if(!['designer','metadata-editor'].includes(app))return;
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
   folderId:session.user.profile.homeFolderId,name:`UI review pilot ${app} recovery ${width}`,created:[],
   createFixture:session.put,activate,pass,write,dashboardTransition:settle,
   checkpoint:async(id,p)=>{
    assert.equal(p,page,'Review evidence must use the guarded, instrumented page');
    await record(`${id}-${width}`,async()=>{
     const metadata=app==='metadata-editor';
     const target=/-(read-only|destination-denied)$/.test(id)
      ?page.getByRole('button',{name:'Recheck access',exact:true})
      :page.locator(metadata?'.metadata-toolbar [role=status]':'#state').first();
     await target.scrollIntoViewIfNeeded();
     const box=await target.boundingBox(),viewport=page.viewportSize();
     assert.ok(box&&box.width>0&&box.height>0&&box.x>=0&&box.y>=0&&box.x+box.width<=viewport.width&&box.y+box.height<=viewport.height,
      `${id}: the intended recovery control/status must be visible in the screenshot`);
    },'Shared behavioral journey checkpoint; injected failures are confined to this browser and every artifact belongs to this capture.');
   }};
  await captureJourney(session,record,`permission-opening-${width}`,async()=>{
   await page.setViewportSize({width,height:width===1440?1000:667});
   const reason='Real reduced permissions on owned fixtures';
   session.expectedNetworkFailures.add(reason);
   try {
    // Reuse the instrumented page/context so touch, diagnostics and mutation guards apply.
    await page.context().clearCookies();
    await openingJourney({...args,readerPage:page,kinds:[app==='designer'?'template':'metadata']});
   } finally {
    session.expectedNetworkFailures.delete(reason);
    await ownerSignIn();
   }
  });
 }
 // Keep the transition sequence together when a review packet is partitioned.
 const groups=new Map();
 for(const state of session.states) {
  const match=/^(permission-(?:template|metadata))-.+-(1440|375)$/.exec(state.id);
  if(!match)continue;
  const key=match[1]+'-'+match[2];
  if(!groups.has(key))groups.set(key,[]);groups.get(key).push(state);
 }
 for(const group of groups.values())for(const state of group)
  state.relatedStates=group.filter(other=>other!==state).map(other=>other.id);
}
