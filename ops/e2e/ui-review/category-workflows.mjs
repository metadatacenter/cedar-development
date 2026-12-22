import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {artifactBody,enc} from '../rest/lib.mjs';
import {definitionYaml,YAML} from '../value-constraint-fixtures.mjs';
import {CONSTRAINT_CATEGORY_STATES,DESIGNER_CATEGORY_STATES,PAIRED_WIDTHS} from './catalog.mjs';
import {folderPage,listingReady,pointer,selectWorkspaceRow,waitForPage} from './interactions.mjs';
import {captureJourney} from './journeys.mjs';

const coreSample=(kind,name)=>artifactBody(kind,name,{'schema:description':'Cores taken along the survey transects'});
const size=width=>({width,height:width===1440?1000:667});
const answered=(page,method,part)=>page.waitForResponse(r=>r.request().method()===method&&new URL(r.url()).pathname.includes(part));

/** A category with one beneath it, which the review account manages, and a folder of its own to tag in. */
async function given(session){
  const top=await session.categories.create('Coastal surveys',{description:'Field studies of the coast and its sediments'});
  const child=await session.categories.create('Sediment samples',{parent:top.id});
  const folder=await session.put('folders',{folderId:session.user.profile.homeFolderId,
    'schema:name':'UI review categories '+randomUUID().slice(0,8),'schema:description':'Temporary independent UI review'});
  return {top,child,folder,path:`${top.name} / ${child.name}`};
}

/** The Categories page and the Category panel in Workspace. */
export async function collectCategoryWorkflows(session,record){
  const {page}=session,tap=target=>pointer(session,target);
  const dismissToast=async()=>{const button=page.getByRole('button',{name:'Dismiss notification',exact:true});if(await button.isVisible())await tap(button);};
  const confirmation=page.locator('dialog.confirmation-dialog[open]');
  for(const width of PAIRED_WIDTHS)await captureJourney(session,record,`categories-${width}`,async()=>{
    const r=(state,fn,note)=>record(`${state}-${width}`,fn,note);
    const {top,child,folder,path}=await given(session);
    const other=await session.categories.create('Archived collections',{role:null,description:'Collections no longer added to'});
    const template=await session.put('templates',coreSample('template','Core sample description'),folder);
    const find=page.getByRole('textbox',{name:'Find a category',exact:true});
    const item=name=>page.getByRole('treeitem',{name,exact:true});
    const select=async name=>{
      await find.fill(name);await tap(item(name));
      await page.getByRole('heading',{level:2,name,exact:true}).waitFor();
      await page.getByRole('table',{name:'People and groups with a role on this category'}).waitFor();
    };
    await page.setViewportSize(size(width));
    await r('categories-page',async()=>{
      await page.goto(session.base+'/categories');await item('All categories').waitFor();
    },'The Categories page before a category is selected. The tree is the whole deployment\'s.');
    await r('category-selected',()=>select(top.name),'A category the review account manages, with one beneath it.');
    await r('category-everyone',async()=>{
      await page.getByRole('combobox',{name:'User or group',exact:true}).fill('Everyone');
      await tap(page.getByRole('option',{name:/^Everyone\b/}));
      const saved=answered(page,'PUT','/permissions');
      await tap(page.locator('cedar-category-access form').getByRole('button',{name:'Add',exact:true}));
      assert.equal((await saved).status(),200);
      const role=page.getByRole('combobox',{name:'Role for Everyone',exact:true});
      await role.waitFor();await dismissToast();await role.scrollIntoViewIfNeeded();
    },'Everyone holds the Classifier role, so any user may add this category to artifacts they can edit.');
    await r('category-delete-refused',async()=>{
      session.expectedNetworkFailures.add('Deletion of a category that holds another is refused');
      try{
        await tap(page.getByRole('button',{name:'Delete category',exact:true}));await confirmation.waitFor();
        const refused=answered(page,'DELETE','/categories/');
        await tap(confirmation.getByRole('button',{name:'Yes',exact:true}));assert.equal((await refused).status(),409);
        const alert=page.getByRole('alert').first();await alert.waitFor();await alert.scrollIntoViewIfNeeded();
      }finally{session.expectedNetworkFailures.clear();}
    },'The server\'s refusal to delete a category that holds another. Nothing was deleted.');
    await r('category-subcategory',async()=>{
      await page.goto(session.base+'/categories');await item('All categories').waitFor();
      await select(child.name);await find.scrollIntoViewIfNeeded();
    },'A category beneath another, found by search and shown under the one that holds it.');
    await r('category-read-only',async()=>{
      await select(other.name);
      assert.equal(await page.getByRole('button',{name:'Delete category',exact:true}).count(),0);
    },'A category the review account has no role on: its details are readable and offer no change.');

    const information=page.getByRole('complementary',{name:'Resource information'});
    const search=information.getByRole('combobox',{name:'Add a category',exact:true});
    await r('category-panel-search',async()=>{
      await folderPage(session,folder,[template]);
      await selectWorkspaceRow(session,page.locator(`[data-resource-id="${template}"]`));
      const control=page.locator('[aria-controls="workspace-information"]');
      if(await control.getAttribute('aria-expanded')!=='true')await tap(control);
      await tap(information.getByRole('tab',{name:'Categories',exact:true}));await search.waitFor();
      await search.fill(top.name);
      const match=information.getByRole('option',{name:path,exact:true});await match.waitFor();await match.scrollIntoViewIfNeeded();
    },'The Category panel of a template with no category, showing the two that match the search.');
    await r('category-panel',async()=>{
      const saved=answered(page,'POST','/command/attach-categories');
      await tap(information.getByRole('option',{name:path,exact:true}));assert.equal((await saved).status(),200);
      await information.getByRole('listitem').filter({hasText:path}).waitFor();await dismissToast();
    },'The template\'s category, named by its path, with the control that removes it.');

    const untagged=await session.put('templates',coreSample('template','Boat log entry'),folder);
    const inner=await session.put('folders',{folderId:folder,'schema:name':'Archived transects','schema:description':'Temporary independent UI review'});
    const popover=page.getByRole('dialog',{name:'Filter by category',exact:true});
    await r('category-filter',async()=>{
      await folderPage(session,folder,[inner,untagged,template]);
      await tap(page.getByRole('group',{name:'Resource filters'}).getByRole('button',{name:'Category',exact:true}));
      await popover.getByRole('textbox',{name:'Search categories',exact:true}).fill(top.name);
      await tap(popover.getByRole('treeitem',{name:top.name,exact:true}));
      await popover.getByRole('treeitem',{name:top.name,exact:true,selected:true}).waitFor();
    },'The Category filter with a category chosen and not yet applied. The listing behind it is still whole.');
    await r('category-filtered',async()=>{
      await tap(popover.getByRole('button',{name:'Apply',exact:true}));await popover.waitFor({state:'hidden'});
      await listingReady(page,[template]);
    },'The listing holds the one template beneath the chosen category. A folder has no category, so none is listed.');
  });
}

// How each designer is reached: the artifact stored for it, the settings its tab sits in when they fold,
// and the names its two captures have in the catalog.
const DESIGNERS={
  template:{route:'templates',settings:'app-container-settings',panel:'app-category-panel',states:DESIGNER_CATEGORY_STATES,
    store:(session,folder)=>session.put('templates',coreSample('template','Core sample description'),folder)},
  field:{route:'fields',settings:'app-field-settings',panel:'app-category-panel',states:DESIGNER_CATEGORY_STATES,
    store:(session,folder)=>session.put('template-fields',coreSample('field','Core sample identifier'),folder)},
  'value-constraint':{route:'value-constraints',panel:'cevcd-category-panel',states:CONSTRAINT_CATEGORY_STATES,
    store:(session,folder)=>session.put('value-constraints',
      id=>definitionYaml('Core sample code')+`id: ${id}\nmodelVersion: 1.7.0\nstatus: draft\nversion: 0.0.1\n`,folder,{contentType:YAML})},
};

/** The Categories tab of a designer, on an artifact the review stored. */
export async function collectDesignerCategories(session,record,kind){
  const {page}=session,tap=target=>pointer(session,target),{route,settings,panel,states,store}=DESIGNERS[kind];
  for(const width of PAIRED_WIDTHS)await captureJourney(session,record,`${states.tagged}-${width}`,async()=>{
    const {top,folder,path}=await given(session),id=await store(session,folder);
    const editor=page.locator('#editor'),search=editor.getByRole('combobox',{name:'Add a category',exact:true});
    await page.setViewportSize(size(width));
    await record(`${states.search}-${width}`,async()=>{
      await page.goto(`${session.base}/${route}/edit/${enc(id)}`);
      await waitForPage(page,()=>document.getElementById('state')?.textContent==='Unmodified');
      if(settings){
        const toggle=editor.locator(settings).first().locator('.settings-toggle');
        if(await toggle.getAttribute('aria-expanded')!=='true')await tap(toggle);
      }
      await tap(editor.getByRole('tab',{name:'Categories',exact:true}));
      await search.fill(top.name);await editor.getByRole('option',{name:path,exact:true}).waitFor();
      await search.scrollIntoViewIfNeeded();
    },'The Categories tab of a stored artifact with no category, showing the two that match the search.');
    await record(`${states.tagged}-${width}`,async()=>{
      const saved=answered(page,'POST','/command/attach-categories');
      await tap(editor.getByRole('option',{name:path,exact:true}));assert.equal((await saved).status(),200);
      const row=editor.locator(panel).getByRole('listitem').filter({hasText:path});
      await row.waitFor();await row.scrollIntoViewIfNeeded();
      assert.equal(await page.locator('#state').textContent(),'Unmodified');
    },'The category was added at once, and the artifact still reads Unmodified.');
  });
}
