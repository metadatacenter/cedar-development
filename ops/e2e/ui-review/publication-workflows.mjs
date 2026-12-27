import assert from 'node:assert/strict';
import {captureJourney} from './journeys.mjs';
import {PAIRED_WIDTHS} from './catalog.mjs';
import {container,field} from './fixtures.mjs';
import {folderPage,pointer} from './interactions.mjs';
import {publicationJourney} from '../publication-journey.mjs';
import {enterVersion} from '../workspace-journey-fixtures.mjs';

export async function collectPublicationWorkflows(session,record){
 const {page}=session,tap=target=>pointer(session,target);
 for(const width of PAIRED_WIDTHS)await captureJourney(session,record,`publication-chain-${width}`,async()=>{
  const folder=await session.put('folders',{folderId:session.user.profile.homeFolderId,'schema:name':'UI review publication '+width,'schema:description':'Temporary review folder'});
  const name='UI review coastal study '+width;
  const id=await session.put('templates',container(name,{Specimen:field('Specimen')}),folder);
  const row=id=>page.locator(`[data-resource-id="${id}"]`);
  const menu=async(id,label)=>{await tap(row(id).getByRole('button',{name:/^Actions for/}));await tap(page.locator('#resource-menu').getByRole('button',{name:label,exact:true}));};
  const dialog=page.locator('dialog.action-dialog[open]');
  const r=(state,fn,note)=>record(`${state}-${width}`,fn,note);
  await page.setViewportSize({width,height:width===1440?1000:667});
  await folderPage(session,folder,[id]);
  await r('publication-version',async()=>{await menu(id,'Publish');await enterVersion(page,'1.0.0');});
  await r('published',async()=>{
   const response=page.waitForResponse(res=>res.request().method()==='PATCH'&&new URL(res.url()).pathname.endsWith('/publication'));
   await tap(dialog.getByRole('button',{name:'Publish',exact:true}));assert.ok([200,201].includes((await response).status()));
   await dialog.waitFor({state:'hidden'});await folderPage(session,folder,[id]);
   const stored=await session.request('GET','/templates/'+encodeURIComponent(id));assert.equal(stored.body['bibo:status'],'bibo:published');assert.equal(stored.body['pav:version'],'1.0.0');
  },'The temporary template published through Workspace and verified by backend readback.');
  const version=async artifact=>{
   await tap(row(artifact).locator('.resource-icon'));
   const toggle=page.locator('[aria-controls="workspace-information"]');
   if(await toggle.getAttribute('aria-expanded')!=='true')await tap(toggle);
   await tap(page.getByRole('tab',{name:'Version',exact:true}));await page.getByRole('tabpanel',{name:'Version',exact:true}).waitFor();
  };
  await r('published-version',()=>version(id));
  await r('draft-version',async()=>{await menu(id,'Create Draft');await enterVersion(page,'1.1.0');});
  let draft;
  await r('draft-created',async()=>{
   const response=page.waitForResponse(res=>res.request().method()==='POST'&&new URL(res.url()).pathname==='/command/create-draft-artifact');
   await tap(dialog.getByRole('button',{name:'Create Draft',exact:true}));const reply=await response;assert.equal(reply.status(),201);draft=(await reply.json())['@id'];
   await dialog.waitFor({state:'hidden'});await folderPage(session,folder,[id,draft]);
   const stored=await session.request('GET','/templates/'+encodeURIComponent(draft));assert.equal(stored.body['pav:version'],'1.1.0');assert.equal(stored.body['bibo:status'],'bibo:draft');
  },'A new draft created through Workspace from the published template, with its identity registered before the write and read back afterward.');
  await r('draft-version-chain',async()=>{
   await version(draft);const previous=page.getByRole('tabpanel',{name:'Version',exact:true}).locator('.previous-versions').filter({hasText:'1.0.0'});
   await previous.waitFor();await previous.scrollIntoViewIfNeeded();
  },'The draft’s Version panel shows its preceding published version.');
 });
}

// Reuse the behavioral journey: its assertions establish each checkpoint before capture.
// Fixture creation goes through the capture ledger so identities are recorded before any write.
export async function collectPublicationFailures(session,record,journey=publicationJourney){
 const {page}=session,tap=target=>pointer(session,target);
 for(const width of PAIRED_WIDTHS)await captureJourney(session,record,`publication-refusals-${width}`,async()=>{
  await page.setViewportSize({width,height:width===1440?1000:667});
  session.expectedNetworkFailures.add('Real owner-only publication and draft refusals');
  try {
   await journey({page,base:session.base,user:session.user,otherUser:session.otherUser,
    folderId:session.user.profile.homeFolderId,name:'UI review version refusal '+width,created:[],
    createFixture:session.put,activate:target=>pointer(session,target),
    pass:(id,detail)=>session.actions.push({label:id,detail,outcome:'verified',at:new Date().toISOString()}),
    write:async(p,method,path,gesture,status=200)=>{
     const [response]=await Promise.all([p.waitForResponse(r=>r.request().method()===method&&
      (path instanceof RegExp?path.test(new URL(r.url()).pathname):new URL(r.url()).pathname.startsWith(path))),gesture()]);
     const body=await response.json().catch(()=>undefined);
     assert.ok((Array.isArray(status)?status:[status]).includes(response.status()),`${method} ${path}: ${response.status()} ${JSON.stringify(body)}`);
     return body;
    },
    checkpoint:async(id,_page,artifact)=>{
     let restoreList=false;
     try{
      await record(`${id}-${width}`,async()=>{
       if(!id.endsWith('-recovered'))return;
       await page.locator('dialog.action-dialog[open]').waitFor({state:'hidden'});
       // The phone list hides the version column. Show the existing card for the
       // screenshot, then return to the same view the journey was using.
       const grid=page.getByRole('button',{name:'Grid view',exact:true});
       if(width===375&&await grid.getAttribute('aria-pressed')==='false'){
        restoreList=true;
        await tap(grid);
        await page.getByRole('button',{name:'Grid view',exact:true,pressed:true}).waitFor();
       }
       const row=page.locator(`[data-resource-id="${artifact.artifactId}"]`);
       const status=row.getByRole('gridcell',{name:artifact.version,exact:true}).or(row.locator('.explorer-release'));
       assert.equal((await status.textContent()).replace(/\s*·\s*/u,' ').trim(),artifact.version);
       await status.scrollIntoViewIfNeeded();
       const box=await status.boundingBox(),viewport=page.viewportSize();
       assert.ok(box&&box.x>=0&&box.y>=0&&box.x+box.width<=viewport.width&&box.y+box.height<=viewport.height,
        `${id}: the recovered artifact version must be fully in the screenshot`);
      },'A real owner-only refusal retains the requested version. Restoring ownership allows the same form to succeed.');
     }finally{
      if(restoreList){
       await tap(page.getByRole('button',{name:'List view',exact:true}));
       await page.getByRole('button',{name:'List view',exact:true,pressed:true}).waitFor();
      }
     }
    },
   });
  } finally {session.expectedNetworkFailures.clear();}
 });
}
