import assert from 'node:assert/strict';
import {artifactBody,call,enc,poll,RESOURCE} from './rest/lib.mjs';
import {journeyFolder} from './journey-fixtures.mjs';

// These are the statuses either host shows once it has loaded what it opened, edited or not.
const LOADED=/^(Unmodified|Modified|Saved|Read only|Reload required|Saving blocked|Save status unconfirmed)$/;

export async function recoveryFixture(args,kind,suffix,{pattern=false,open=true}={}) {
  const {page,base,designer,user,name,created}=args;
  const folderId=await journeyFolder(args,suffix+' '+kind);
  async function create(collection,body) {
    if(args.createFixture)return args.createFixture(collection,body,folderId);
    const r=await call(user.auth,'POST','/'+collection+'?folder_id='+enc(folderId),body);
    assert.equal(r.status,201,r.text);created.push({collection,id:r.body['@id']});return r.body['@id'];
  }
  const metadata=kind==='metadata',collection=metadata?'template-instances':{template:'templates',element:'template-elements',field:'template-fields'}[kind];
  let body,templateId;
  if(metadata) {
    const template=artifactBody('template',name+' '+suffix);
    template.properties.Notes=artifactBody('field','Notes');
    if(pattern)template.properties.Notes._valueConstraints.regex='^[A-Z]+$';
    template.properties['@context'].properties.Notes={enum:['https://example.org/recovery/Notes']};
    template._ui.order.push('Notes');template._ui.propertyLabels.Notes='Notes';template.required.push('Notes');
    templateId=await create('templates',template);
    body=artifactBody('instance',name+' '+suffix,{'schema:isBasedOn':templateId,Notes:{'@value':'OPENED'}});
    body['@context'].Notes='https://example.org/recovery/Notes';body['@context']['pav:derivedFrom']={'@type':'@id'};
  } else body=artifactBody(kind,name+' '+suffix);
  const id=await create(collection,body),path='/'+collection+'/'+enc(id);
  const url=(metadata?base+'/instances/edit/':designer+'/'+kind+'s/edit/')+enc(id);
  const input=p=>metadata?p.locator('cedar-embeddable-editor').getByLabel('Notes',{exact:true}):p.getByPlaceholder(kind==='field'?'Field description':'Add description...',{exact:true}).first();
  async function ready(p) {
    await p.locator(metadata?'.metadata-toolbar [role=status]':'#state').filter({hasText:LOADED}).waitFor();
    if(metadata)await p.getByLabel('Instance name',{exact:true}).waitFor();
    else {await p.locator('#editor > *').waitFor();if(kind==='field')await p.getByRole('tab',{name:'Presentation',exact:true}).click();}
    await input(p).waitFor();
  }
  const save=p=>p.locator(metadata?'#button-save-metadata':'#save');
  const matcher=url=>url.origin===new URL(RESOURCE).origin&&url.pathname.startsWith('/'+collection+'/')&&decodeURIComponent(url.pathname.split('/').at(-1)).split('/').at(-1)===id.split('/').at(-1);
  if(open){await page.goto(url);await ready(page);await assertNoRecoveryFiles(page);}
  return {id,path,url,input,ready,save,matcher,metadata,collection,folderId,templateId};
}

export async function settled(input,value) {
  const outcome=await poll(async()=>{const current=await input.inputValue();return {done:current===value,current};},{tries:100,delayMs:250});
  assert.ok(!outcome.timedOut,`Expected retained input ${value}, got ${outcome.current}`);
}

export async function assertNoRecoveryFiles(page) {
  assert.equal(await page.getByRole('button',{name:/^Download recovery (file|draft)$/}).count(),0);
  assert.equal(await page.getByText(/^Import recovery (file|draft)$/).count(),0);
  assert.equal(await page.locator('#notices input[type=file], .metadata-content > p input[type=file]').count(),0);
}
