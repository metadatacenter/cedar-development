import {journeyFolder} from "./journey-fixtures.mjs";
import {editorStatus} from "./metadata-journey-fixtures.mjs";
import assert from 'node:assert/strict';
import {artifactBody, call, mutate, enc} from './rest/lib.mjs';

export async function metadataConflictJourney({page,base,user,folderId,name,created,write,pass}) {
  folderId=await journeyFolder({user,folderId,name,created},'metadata conflict');
  const template=artifactBody('template',name+' conflict');
  template.properties.Notes=artifactBody('field','Notes');template.properties['@context'].properties.Notes={enum:['https://example.org/draft/Notes']};
  template._ui.order.push('Notes');template._ui.propertyLabels.Notes='Notes';template.required.push('Notes');
  async function create(collection,body) {const r=await call(user.auth,'POST','/'+collection+'?folder_id='+enc(folderId),body);assert.equal(r.status,201,r.text);created.push({collection,id:r.body['@id']});return r.body['@id'];}
  const tid=await create('templates',template);
  const body=artifactBody('instance',name+' conflict record',{'schema:isBasedOn':tid,Notes:{'@value':'Opened'}});
  body['@context'].Notes='https://example.org/draft/Notes';body['@context']['pav:derivedFrom']={'@type':'@id'};
  const id=await create('template-instances',body),path='/template-instances/'+enc(id);
  await page.goto(base+'/instances/edit/'+enc(id));
  const notes=page.locator('cedar-embeddable-editor').getByLabel('Notes',{exact:true});
  const save=page.locator('#button-save-metadata');
  const noComparison=async()=>{
    assert.equal(await page.getByRole('button',{name:'Review latest saved version',exact:true}).count(),0);
    assert.equal(await page.getByRole('button',{name:'Apply reviewed changes',exact:true}).count(),0);
    assert.equal(await page.locator('main table').count(),0);
  };
  await editorStatus(page,/^Unmodified$/).waitFor();await noComparison();
  await notes.fill('My retained draft');await noComparison();
  const before=await call(user.auth,'GET',path);
  const changed=await mutate(user.auth,'PUT',path,{...before.body,Notes:{'@value':'Other author'}});assert.equal(changed.status,200,changed.text);
  const latest=await call(user.auth,'GET',path);assert.equal(latest.status,200,latest.text);
  let writes=0;
  const countWrites=request=>{if(request.method()==='PUT' && request.url().includes('/template-instances/'))writes++;};
  page.on('request',countWrites);
  try {
    await write(page,'PUT','/template-instances/',()=>save.click(),412,true);
    assert.equal(await save.isDisabled(),true);
    assert.equal(await notes.inputValue(),'My retained draft');await noComparison();
    await notes.fill('More work on the retained draft');
    assert.equal(await save.isDisabled(),true);await noComparison();
    const reload=page.getByRole('button',{name:'Reload metadata',exact:true});
    const confirmation=page.locator('dialog.confirmation-dialog');
    await reload.click();
    await confirmation.getByRole('button',{name:'Cancel',exact:true}).click();
    assert.equal(await notes.inputValue(),'More work on the retained draft');
    assert.equal(await save.isDisabled(),true);
    await reload.click();
    await confirmation.getByRole('button',{name:'Yes',exact:true}).click();
    await editorStatus(page,/^Unmodified$/).waitFor();
    assert.equal(await notes.inputValue(),'Other author');await noComparison();
    assert.equal(writes,1,'confirmed discard never replays a stale write');
    const stored=await call(user.auth,'GET',path);assert.equal(stored.status,200,stored.text);
    assert.deepEqual(stored.body,latest.body,'the complete newer record remains unchanged');
  } finally {page.off('request',countWrites);}
  pass("metadata-conflict", 'Metadata conflict: real 412 keeps edits blocked in-session, blocks stale writes, and requires confirmed discard to open the latest version');
}
