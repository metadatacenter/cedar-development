import {test} from 'node:test';
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import {collectPublicationFailures} from './publication-workflows.mjs';

test('a phone capture shows the recovered card and restores the list even when recording fails',async t=>{
  const browser=await chromium.launch();t.after(()=>browser.close());
  const page=await browser.newPage();
  page.setDefaultTimeout(3000);
  const session={page,user:{profile:{}},actions:[],flush:async()=>{},expectedNetworkFailures:new Set()};
  const artifact={artifactId:'target',version:'1.0.0 Published'};
  const record=async(id,prepare,note,subjects)=>{
    await prepare();
    assert.equal(subjects.length,1);
    assert.equal(await subjects[0].locator.evaluate(el=>el.closest('[data-resource-id]').dataset.resourceId),'target');
    if(id.endsWith('-375')){
      assert.ok(await page.locator('.explorer-release').isVisible());
      throw new Error('capture interrupted');
    }
  };
  await collectPublicationFailures(session,record,async({checkpoint})=>{
    const phone=page.viewportSize().width===375;
    await page.goto('about:blank');
    await page.setContent(`<button aria-pressed="true">List view</button>
      <button aria-pressed="false">Grid view</button>
      <div data-resource-id="other"><span role="gridcell">1.0.0 Published</span></div>
      <div data-resource-id="target"><span role="gridcell" ${phone?'hidden':''}>1.0.0 Published</span></div>
      <script>
        const [list,grid]=document.querySelectorAll('button');
        const row=document.querySelector('[data-resource-id="target"]');
        grid.onclick=()=>{
          list.setAttribute('aria-pressed','false');grid.setAttribute('aria-pressed','true');
          row.innerHTML='<span class="explorer-release">1.0.0 <span aria-hidden="true"> · </span>Published</span>';
        };
        list.onclick=()=>{
          list.setAttribute('aria-pressed','true');grid.setAttribute('aria-pressed','false');
          row.innerHTML='';
        };
      </script>`);
    const capture=()=>checkpoint('publication-recovered',page,artifact);
    if(phone)await assert.rejects(capture,/capture interrupted/);
    else await capture();
    assert.ok(await page.getByRole('button',{name:'List view',pressed:true}).isVisible());
  });
  assert.deepEqual(session.actions.map(action=>action.control),['Grid view','List view']);
});
