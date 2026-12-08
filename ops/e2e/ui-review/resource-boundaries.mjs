import assert from 'node:assert/strict';
import {call,mutate,enc} from '../rest/lib.mjs';
import {captureJourney} from './journeys.mjs';
import {PAIRED_WIDTHS} from './catalog.mjs';
import {container,field,instance,textValue} from './fixtures.mjs';
import {folderPage,pointer} from './interactions.mjs';

export async function collectResourceBoundaries(session,record){
 const {page}=session,tap=target=>pointer(session,target);
 const other=session.otherUser,person=[other.profile.firstName,other.profile.lastName].filter(Boolean).join(' ');
 const openAction=async(id,label)=>{
  await tap(page.locator(`[data-resource-id="${id}"]`).getByRole('button',{name:/^Actions for/}));
  await tap(page.locator('#resource-menu').getByRole('button',{name:label,exact:true}));
 };
 for(const width of PAIRED_WIDTHS){
  await captureJourney(session,record,`ownership-result-${width}`,async()=>{
   await page.setViewportSize({width,height:width===1440?1000:667});
   const folder=await session.put('folders',{'schema:description':'Temporary review folder',folderId:session.user.profile.homeFolderId,'schema:name':'UI review ownership '+width});
   const id=await session.put('templates',container('UI review transferred study '+width,{Notes:field('Notes')}),folder);
   const path='/templates/'+enc(id)+'/permissions';let original;
   try {
    await record(`ownership-transferred-${width}`,async()=>{
     const before=await session.request('GET',path);assert.equal(before.status,200);original=before.body;
     assert.equal((await mutate(session.user.auth,'PUT',path,{owner:{'@id':session.user.profile['@id']},userPermissions:[{user:{'@id':other.profile['@id']},role:'editor'}],groupPermissions:[]})).status,200);
     await folderPage(session,folder,[id]);await openAction(id,'Permissions…');
     const dialog=page.locator('cedar-permissions-dialog dialog[open]');await dialog.waitFor();
     await tap(dialog.getByRole('checkbox',{name:`Make ${person} the owner`,exact:true}));
     const response=page.waitForResponse(r=>r.request().method()==='PATCH'&&new URL(r.url()).pathname.endsWith('/permissions'));
     await tap(page.locator('dialog.confirmation-dialog[open]').getByRole('button',{name:'Yes',exact:true}));
     const reply=await response;assert.equal(reply.status(),200);assert.equal((await reply.json()).owner['@id'],other.profile['@id']);
     await dialog.waitFor({state:'hidden'});
     await page.locator('cedar-toast .toast').filter({hasText:`Ownership transferred to ${person}.`}).waitFor();
    },'Ownership transferred through the real confirmation; the server acknowledges the new owner and Workspace shows its success notice.');
    await record(`ownership-former-owner-${width}`,async()=>{
     assert.equal((await mutate(other.auth,'PUT',path,{owner:{'@id':other.profile['@id']},userPermissions:[{user:{'@id':session.user.profile['@id']},role:'viewer'}],groupPermissions:[]})).status,200);
     await folderPage(session,folder,[id]);await openAction(id,'Permissions…');
     const dialog=page.locator('cedar-permissions-dialog dialog[open]');await dialog.waitFor();
     const owner=dialog.getByRole('checkbox',{name:`${person} is the owner`,exact:true});await owner.waitFor();await owner.scrollIntoViewIfNeeded();
     assert.equal(await owner.getAttribute('aria-checked'),'true');
     for(const control of await dialog.getByRole('checkbox',{name:/^Make .* the owner$/}).all())assert(await control.isDisabled());
     assert.equal((await session.request('GET',path)).body.owner['@id'],other.profile['@id']);
    },'The former owner reopens permissions with viewer access: the new owner is shown and ownership transfer is unavailable.');
   }finally{
    if(original){
     const current=await call(other.auth,'GET',path);
     if(current.status===200&&current.body.owner?.['@id']===other.profile['@id'])assert.equal((await mutate(other.auth,'PATCH',path,{newOwnerId:session.user.profile['@id']},{etagPath:path})).status,200);
     assert.equal((await mutate(session.user.auth,'PUT',path,{owner:{'@id':original.owner['@id']},userPermissions:original.userPermissions.map(g=>({user:{'@id':g.user['@id']},role:g.role})),groupPermissions:original.groupPermissions.map(g=>({group:{'@id':g.group['@id']},role:g.role}))})).status,200);
    }
   }
  });
  await captureJourney(session,record,`recursive-delete-refusal-${width}`,async()=>{
   await page.setViewportSize({width,height:width===1440?1000:667});
   const root=await session.put('folders',{'schema:description':'Temporary review folder',folderId:session.user.profile.homeFolderId,'schema:name':'UI review deletion boundary '+width});
   const folder=await session.put('folders',{'schema:description':'Temporary review folder',folderId:root,'schema:name':'UI review referenced templates'});
   const template=await session.put('templates',container('UI review referenced study',{Notes:field('Notes')}),folder);
   const outside=await session.put('template-instances',instance('UI review outside record',template,{Notes:textValue('Preserve this record')}),root);
   await record(`recursive-delete-refused-${width}`,async()=>{
    const plan=await session.request('GET','/folders/'+enc(folder)+'/deletion');
    assert.equal(plan.status,200);assert.equal(plan.body.allowed,false);assert.equal(plan.body.instancesOutside,1);
    await folderPage(session,root,[folder,outside]);await openAction(folder,'Delete');
    const dialog=page.locator('cedar-folder-deletion-dialog dialog[open]');await dialog.waitFor();
    const reason=dialog.getByRole('alert').filter({hasText:'Templates with outside instances:'});await reason.waitFor();await reason.scrollIntoViewIfNeeded();
    assert(await dialog.getByRole('button',{name:'Delete folder and contents',exact:true}).isDisabled());
   },'A real outside instance prevents recursive deletion; the backend inventory and disabled delete control agree. No delete request is submitted.');
  });
 }
}
