import assert from 'node:assert/strict';
import {captureJourney} from './journeys.mjs';
import {PAIRED_WIDTHS} from './catalog.mjs';
import {container,corpusTemplate,field} from './fixtures.mjs';
import {pointer,refuseConnections} from './interactions.mjs';
import {RESOURCE} from '../rest/lib.mjs';

export async function collectDesignerGaps(session,record){
 const {page}=session,tap=target=>pointer(session,target);
 for(const width of PAIRED_WIDTHS){
  await captureJourney(session,record,`default-term-chooser-${width}`,async()=>{
   await page.setViewportSize({width,height:width===1440?1000:667});
   await record(`default-term-chooser-${width}`,async()=>{
    const source=await corpusTemplate('038','Default term source');
    const controlled=source.properties['Controlled term'];
    assert(controlled._valueConstraints.ontologies.length);
    const id=await session.put('templates',container('UI review default term '+width,{'Controlled term':controlled}),session.user.profile.homeFolderId);
    await session.openNew();
    await page.goto(session.base+'/templates/edit/'+encodeURIComponent(id));await session.ready();
    const preview=page.locator('cedar-embeddable-designer .app-header__actions > .panel-toggle');
    if(await preview.getAttribute('aria-expanded')==='true')await tap(preview);
    const card=page.locator('app-field-card').first();
    const expand=card.getByRole('button',{name:'Expand field settings',exact:true});
    if(await expand.isVisible())await tap(expand);
    await tap(card.getByRole('tab',{name:'Constraints',exact:true}));
    await tap(card.getByRole('button',{name:'Select default term',exact:true}));
    const dialog=page.getByRole('dialog',{name:'Choose default term',exact:true});await dialog.waitFor();
    await dialog.getByRole('searchbox',{name:'Find terms',exact:true}).waitFor();
    await page.waitForLoadState('networkidle');
    await dialog.locator('.working').waitFor({state:'hidden'});
    assert.equal(await dialog.getByRole('button',{name:'Cancel default selection',exact:true}).count(),1);
   },'The real default-term chooser for a corpus-backed disease ontology constraint, ready to search within that configured ontology. No default is selected or saved.');
   await tap(page.getByRole('button',{name:'Cancel default selection',exact:true}));
  });
  await captureJourney(session,record,`selected-import-failure-${width}`,async()=>{
   await page.setViewportSize({width,height:width===1440?1000:667});
   await record(`import-load-failed-${width}`,async()=>{
    const name='UI review reusable selection '+width;
    await session.put('template-fields',field(name),session.user.profile.homeFolderId);
    await session.openNew();
    if(await page.locator('#discard-draft').isVisible())await tap(page.locator('#discard-draft'));
    await tap(page.getByRole('button',{name:'Import fields and elements',exact:true}).last());
    const dialog=page.locator('app-child-picker dialog');await dialog.waitFor();
    const row=dialog.getByRole('row',{name:'Select '+name,exact:true});
    await dialog.locator('#child-search').fill(name);
    for(let attempt=0;attempt<15;attempt++){
     const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/search'&&r.request().method()==='GET');
     await tap(dialog.getByRole('button',{name:'Search',exact:true}));assert.equal((await response).status(),200);
     await dialog.locator('.table-scroll[aria-busy="false"]').waitFor();
     if(await row.count())break;
    }
    await tap(row);
    const before=await page.locator('app-field-card').count();
    const restore=await refuseConnections(session,[RESOURCE],'Selected reusable artifact load deliberately disconnected');
    try{
     await tap(dialog.getByRole('button',{name:'Done',exact:true}));
     const alert=dialog.getByRole('alert');await alert.waitFor();await alert.scrollIntoViewIfNeeded();
     assert.equal(await page.locator('app-field-card').count(),before);
     assert.equal(await dialog.getByRole('button',{name:'Remove '+name,exact:true}).count(),1);
     assert(await dialog.getByRole('button',{name:'Done',exact:true}).isEnabled());
    }finally{await restore();}
   },'A selected, real reusable field cannot be fetched after connectivity is refused. The dialog retains the selection and error; no child is imported.');
   await tap(page.locator('app-child-picker dialog').getByRole('button',{name:'Close',exact:true}));
  });
 }
}
