import assert from 'node:assert/strict';
import {captureJourney} from './journeys.mjs';
import {PAIRED_WIDTHS} from './catalog.mjs';
import {pointer} from './interactions.mjs';

export async function collectKeyConfirmations(session,record){
 const {page}=session,tap=target=>pointer(session,target);
 for(const width of PAIRED_WIDTHS)await captureJourney(session,record,`key-confirmations-${width}`,async()=>{
  const key=await session.keys.create();
  await page.setViewportSize({width,height:width===1440?1000:667});
  await page.goto(session.base+'/profile');
  const article=page.getByRole('article',{name:key.description,exact:true});
  await article.waitFor();
  const confirmation=page.locator('dialog.confirmation-dialog[open]');
  for(const [state,label] of [['api-key-regenerate-confirmation','Regenerate'],['api-key-delete-confirmation','Delete']]){
   await record(`${state}-${width}`,async()=>{
    assert.match(await article.locator('code').innerText(),/^•+$/);
    await tap(article.getByRole('button',{name:label,exact:true}));await confirmation.waitFor();
   },'Confirmation for a masked temporary key. Cancelled without regenerating or deleting through the dialog; fixture cleanup removes only this key.');
   await tap(confirmation.getByRole('button',{name:'Cancel',exact:true}));await confirmation.waitFor({state:'hidden'});
  }
 });
}
