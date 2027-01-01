import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {enc} from '../rest/lib.mjs';
import {YAML} from '../value-constraint-fixtures.mjs';
import {PAIRED_WIDTHS} from './catalog.mjs';
import {FILTER_STATES} from './filter-definitions.mjs';
import {container,field,instance,makeOpen,textValue} from './fixtures.mjs';
import {folderPage,listingReady,pointer,setChecked} from './interactions.mjs';
import {captureJourney} from './journeys.mjs';

const FROZEN='Frozen before extraction';
const yesNo=name=>{
  const body=field(name);
  body._ui.inputType='boolean';body._valueConstraints={booleanType:'xsd:boolean',requiredValue:false};
  body.properties={'@type':{type:'string',format:'uri'},'@value':{type:['boolean','null']}};body.required=['@value','@type'];
  return body;
};
const terms=(acronym,labels)=>['type: value-constraint','description: Answers a survey form offers','datatype: iri','values:',
  ...labels.flatMap((label,index)=>['  - type: term',`    vocabulary: {acronym: ${acronym}, system: bioportal}`,
    `    termIri: https://example.org/ui-review/${acronym}/${index+1}`,`    termLabel: ${label}`]),''].join('\n');

/** A small study with something for each filter to find. Every name carries the run's tag, so a search finds the review's own. */
async function given(session){
  const tag=randomUUID().slice(0,8),vocabulary='SURVEY'+tag.toUpperCase();
  const put=async(collection,body,folder,name)=>({id:await session.put(collection,body,folder),name});
  const folder=(name,parent)=>put('folders',{folderId:parent,'schema:name':name,'schema:description':'Temporary independent UI review'},undefined,name);
  const root=await folder('UI review filters '+tag,session.user.profile.homeFolderId);
  const samples=await folder('Coastal samples '+tag,root.id);
  const study=await put('templates',container('Coastal study '+tag,{Disease:field('Disease'),[FROZEN]:yesNo(FROZEN)}),root.id,'Coastal study '+tag);
  const records=[];
  for(const [name,disease,frozen] of [['North shore','CRC',true],['South shore','Crohn disease',false]])
    records.push(await put('template-instances',instance(`${name} ${tag}`,study.id,{Disease:textValue(disease),[FROZEN]:{'@type':'xsd:boolean','@value':frozen}}),samples.id,name));
  const id=session.ledger.mint('value-constraints');
  await session.ledger.register('value-constraints',id);
  const constraint=await session.request('PUT',`/value-constraints/${enc(id)}?folder_id=${enc(root.id)}`,
    `name: Smoking status ${tag}\n${terms(vocabulary,['Current smoker','Former smoker','Never smoker'])}id: ${id}\nmodelVersion: 1.7.0\nstatus: draft\nversion: 0.0.1\n`,{contentType:YAML});
  assert.equal(constraint.status<300,true,'Creating the value constraint answered '+constraint.status);
  const top=await session.categories.create('Coastal surveys'),child=await session.categories.create('Sediment samples',{parent:top.id});
  const attached=await session.request('POST','/command/attach-categories',{artifactId:records[0].id,categoryIds:[child.id]});
  assert.equal(attached.status,200,'Categorizing a record answered '+attached.status);
  await makeOpen(session,'folders',samples.id);
  const own=[samples.id,study.id,id];
  // The worker fills the index after each write is answered. Each of these reads the last change to one artifact.
  for(const query of [{resource_types:'instance',is_open:'true',is_based_on:study.id,boolean_path:'/'+FROZEN,boolean_answer:'true',category_id:child.id},
    {term_source:vocabulary},{folder_id:samples.id,is_open:'true',q:'South'}]){
    for(const deadline=Date.now()+60000;;await new Promise(resolve=>setTimeout(resolve,500))){
      const reply=await session.request('GET','/search?'+new URLSearchParams({limit:'10',...query}));
      if(reply.status===200&&reply.body.totalCount!==0)break;
      if(Date.now()>deadline)throw new Error('The filters never found the review\'s own artifacts: '+JSON.stringify(query));
    }
  }
  return {tag,vocabulary,root,samples,study,records,constraint:{id},top,child,own};
}

/** The More filters menu, the popover of each of its filters, and the chips and listings they leave. */
export async function collectFilterWorkflows(session,record){
  const {page}=session,tap=target=>pointer(session,target);
  const menu=page.getByRole('dialog',{name:'More filters',exact:true});
  const popover=name=>page.getByRole('dialog',{name:'Filter by '+name,exact:true});
  const chip=name=>page.locator('.filters').getByRole('button',{name});
  const open=async()=>{
    await tap(page.getByRole('button',{name:'More filters',exact:true}));
    await menu.getByRole('textbox',{name:'Find a filter',exact:true}).waitFor();
  };
  // On a phone the filter row stands low, which leaves a popover little room. A person scrolls to it.
  const toRow=async()=>{
    if(page.viewportSize().width===375)await page.locator('.filters').evaluate(row=>row.scrollIntoView({block:'start'}));
  };
  const choose=async name=>{
    await toRow();await open();await menu.getByRole('textbox',{name:'Find a filter',exact:true}).fill(name);
    await tap(menu.getByRole('button',{name,exact:true}));await popover(name).waitFor();
    return popover(name);
  };
  const cancel=async dialog=>{await tap(dialog.getByRole('button',{name:'Cancel',exact:true}));await dialog.waitFor({state:'hidden'});};
  const apply=async dialog=>{await tap(dialog.getByRole('button',{name:'Apply',exact:true}));await dialog.waitFor({state:'hidden'});await listingReady(page);};
  /** Types a name in a popover's find box and chooses the match. */
  const find=(box,name)=>async dialog=>{
    await dialog.getByRole('textbox',{name:box,exact:true}).fill(name);
    await setChecked(session,dialog.getByRole('radio',{name:new RegExp('^'+name)}),true);
  };
  const address=query=>session.base+'/dashboard?'+new URLSearchParams({view:'list',...query});
  const selector=id=>id.split('/').slice(-2).join('/');

  for(const width of PAIRED_WIDTHS){
    const r=(state,fn)=>record(`${state}-${width}`,fn,FILTER_STATES[state]);
    let f;
    const start=async()=>{
      f??=await given(session);
      await page.setViewportSize({width,height:width===1440?1000:667});
      await folderPage(session,f.root.id,f.own);
    };
    await captureJourney(session,record,`filter-menu-${width}`,async()=>{
      await start();
      await r('filters-menu',open);
      await r('filters-menu-all',async()=>{
        await tap(menu.getByRole('button',{name:'Show all 18 filters',exact:true}));
        await menu.getByRole('button',{name:'Show fewer',exact:true}).waitFor();
      });
      const find=menu.getByRole('textbox',{name:'Find a filter',exact:true});
      await r('filters-menu-found',async()=>{await find.fill('answer');await menu.getByRole('button',{name:'Yes/No answer'}).waitFor();});
      await r('filters-menu-none',async()=>{await find.fill('colour');await menu.getByText('No filter matches.',{exact:true}).last().waitFor();});
      await r('filters-menu-unavailable',async()=>{
        await page.goto(address({folderId:selector(f.root.id),is_based_on:selector(f.study.id)}));await listingReady(page,f.records.map(({id})=>id));
        await toRow();await open();await tap(menu.getByRole('button',{name:'Show all 18 filters',exact:true}));
        await menu.getByText('Not with Template',{exact:true}).first().waitFor();
      });
    });

    await captureJourney(session,record,`filter-popovers-${width}`,async()=>{
      await start();
      const checks=(...names)=>async dialog=>{for(const name of names)await setChecked(session,dialog.getByRole('checkbox',{name,exact:true}),true);};
      const radio=name=>dialog=>setChecked(session,dialog.getByRole('radio',{name,exact:true}),true);
      const write=rows=>async dialog=>{for(const [name,text] of rows)await dialog.getByRole('textbox',{name,exact:true}).fill(text);};
      const other=[session.otherUser.profile.firstName,session.otherUser.profile.lastName].filter(Boolean).join(' ');
      const filters=[
        ['filter-owner','Owner',async dialog=>{
          await setChecked(session,dialog.getByRole('checkbox',{name:'Me',exact:true}),true);
          await dialog.getByRole('combobox',{name:'Add a person by name',exact:true}).fill(other);
          await tap(dialog.getByRole('option',{name:other,exact:true}));
          await dialog.getByRole('checkbox',{name:other,exact:true,checked:true}).waitFor();
        }],
        ['filter-created','Created',dialog=>tap(dialog.getByRole('button',{name:'Last 30 days',exact:true}))],
        ['filter-category','Category',async dialog=>{
          for(const {name} of [f.top,f.child]){
            await dialog.getByRole('textbox',{name:'Find a category',exact:true}).fill(name);
            await tap(dialog.getByRole('treeitem',{name,exact:true}));
            await dialog.getByRole('treeitem',{name,exact:true,selected:true}).waitFor();
          }
          await radio('In all of these')(dialog);
        }],
        ['filter-status','Status',radio('Draft')],
        ['filter-folder','Folder',find('Find a folder',f.samples.name)],
        ['filter-created-by','Created by',checks('Me')],
        ['filter-version-range','Version range',write([['From','1.0'],['To','2']])],
        ['filter-openview','OpenView',radio('Enabled')],
        ['filter-search-in','Search in',checks('Name','Description')],
        ['filter-answer','Answer',async dialog=>{
          const box=dialog.getByRole('textbox');
          await box.fill('Former smoker');await box.press('Enter');await box.fill('Never smoker');
          await radio('Any of them')(dialog);
        }],
        ['filter-answer-count','Number of answers',write([['At least','2'],['At most','10']])],
        ['filter-vocabulary','Vocabulary',async dialog=>{
          await dialog.getByRole('textbox',{name:'Find a vocabulary',exact:true}).fill(f.vocabulary);
          await setChecked(session,dialog.getByRole('checkbox',{name:new RegExp('^'+f.vocabulary)}),true);
        }],
        ['filter-datatype','Datatype',checks('Controlled term','Text')],
        ['filter-source','Source',checks('BioPortal')],
        ['filter-rule-kind','Rule kind',checks('Listed terms','Branch')],
        ['filter-template','Template',find('Find a template',f.study.name)],
        ['filter-field-value','Field value',write([['Field name','Disease'],['Value','CRC']])],
      ];
      for(const [state,name,set] of filters){
        await r(state,async()=>set(await choose(name)));
        await cancel(popover(name));
      }
      await r('filter-version-invalid',async()=>{
        const dialog=await choose('Version range'),from=dialog.getByRole('textbox',{name:'From',exact:true});
        await from.fill('2.x');await from.press('Enter');
        await dialog.getByRole('alert').waitFor();
      });
      await r('filter-yes-no',async()=>{
        await page.goto(address({folderId:selector(f.root.id),is_based_on:selector(f.study.id)}));await listingReady(page,f.records.map(({id})=>id));
        await (await choose('Yes/No answer')).getByRole('combobox',{name:FROZEN,exact:true}).selectOption('Yes');
      });
    });

    await captureJourney(session,record,`filter-listings-${width}`,async()=>{
      await start();
      await r('filtered-folder',async()=>{
        const dialog=await choose('Template');
        await find('Find a template',f.study.name)(dialog);await apply(dialog);
        await listingReady(page,f.records.map(({id})=>id));await chip('Folder: '+f.root.name).waitFor();await toRow();
      });
      const many={folderId:selector(f.root.id),created_by:'me',category_id:f.child.id,is_open:'true',is_based_on:selector(f.study.id),field:'Disease|CRC'};
      await r('filtered-many',async()=>{
        await page.goto(address(many));await listingReady(page,[f.records[0].id]);
        await chip('Category: '+f.child.name).waitFor();await chip('Template: '+f.study.name).waitFor();await toRow();
      });
      if(width===PAIRED_WIDTHS[0])await record('filtered-many-768',async()=>{
        await page.setViewportSize({width:768,height:667});await listingReady(page,[f.records[0].id]);
      },FILTER_STATES['filtered-many']);
      await page.setViewportSize({width,height:width===1440?1000:667});
      await r('filtered-none',async()=>{
        await page.goto(address({...many,field:'Disease|Measles'}));await listingReady(page,[]);
        await page.getByText('No items match these filters.',{exact:true}).first().waitFor();await toRow();
      });
    });
  }
}
