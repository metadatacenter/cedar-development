import {test} from 'node:test';
import assert from 'node:assert/strict';
import {ReviewCategories} from './category-fixtures.mjs';
import {ownedCategoryWrite} from './guards.mjs';

const ROOT='https://repo.metadatacenter.orgx/categories/root';
function setup({lost=false,inUse=false}={}){
  const objects=new Map(),events=[];let count=0;
  const reply=(status,body={})=>({status,body,headers:new Headers({etag:'"revision"'})});
  const node=id=>({'@id':id,'schema:name':objects.get(id)?.['schema:name']??'CEDAR',children:[...objects].filter(([,o])=>o.parentCategoryId===id).map(([child])=>node(child))});
  const request=async(method,path,body,options)=>{
    events.push({method,path,body,options});
    if(path==='/categories/tree')return reply(200,node(ROOT));
    if(path==='/categories'){
      assert.equal(categories.items.at(-1).id,null);assert(events.some(e=>e.method==='persist'),'Intent must precede POST');
      const id='https://repo.metadatacenter.orgx/categories/'+(++count);objects.set(id,body);
      if(lost)throw Error('Lost reply');return reply(201,{...body,'@id':id});
    }
    const [,,encoded,part]=path.split('/'),id=decodeURIComponent(encoded);
    if(part==='permissions')return reply(200,body);
    if(method==='GET')return objects.has(id)?reply(200,objects.get(id)):reply(404);
    assert.equal(method,'DELETE');assert.equal(options.headers['If-Match'],'"revision"');
    if(inUse||[...objects.values()].some(o=>o.parentCategoryId===id))return reply(409);
    objects.delete(id);return reply(204);
  };
  const categories=new ReviewCategories(request,async()=>events.push({method:'persist'}),'https://metadatacenter.org/users/reviewer');
  return {categories,objects,events};
}

test('a top-level category is handed to the review account, and one beneath it inherits that',async()=>{
  const f=setup(),top=await f.categories.create('Coastal surveys'),child=await f.categories.create('Sediment',{parent:top.id});
  assert.equal(f.objects.get(top.id).parentCategoryId,ROOT);assert.equal(f.objects.get(child.id).parentCategoryId,top.id);
  const handed=f.events.filter(e=>e.method==='PUT');assert.equal(handed.length,1);
  assert.deepEqual(handed[0].body.userPermissions,[{user:{'@id':'https://metadatacenter.org/users/reviewer'},role:'manager'}]);
  await f.categories.close();assert.equal(f.objects.size,0,'the one beneath goes first');assert.deepEqual(f.categories.cleanupErrors,[]);
});
test('a lost creation reply is reconciled by the persisted unique name',async()=>{
  const f=setup({lost:true});await assert.rejects(f.categories.create('Coastal surveys'),/Lost reply/);
  await f.categories.close();assert.equal(f.objects.size,0);assert.deepEqual(f.categories.cleanupErrors,[]);
});
test('a category still in use remains an explicit cleanup failure',async()=>{
  const f=setup({inUse:true});await f.categories.create('Coastal surveys');await f.categories.close();
  assert.equal(f.objects.size,1);assert.match(f.categories.cleanupErrors[0],/409/);
});
test('the browser may change only a category of the review, and tag only its own artifacts',()=>{
  const id='https://repo.metadatacenter.orgx/categories/1',artifact='https://repo.metadatacenter.orgx/templates/1';
  const owns=value=>value===id,fixtures=[{collection:'templates',id:artifact}];
  const may=(method,pathname,body)=>ownedCategoryWrite(method,pathname,body,{owns},fixtures);
  const at='/categories/'+encodeURIComponent(id);
  assert(may('PUT',at+'/permissions'));assert(may('DELETE',at));assert(may('PATCH',at));
  assert(!may('DELETE','/categories/'+encodeURIComponent(ROOT)));assert(!may('PUT',at+'/children'));
  assert(!may('POST','/categories',{parentCategoryId:id}),'an identity the server assigns cannot be journaled first');
  const attach=(artifactId,categoryIds)=>may('POST','/command/attach-categories',{artifactId,categoryIds});
  assert(attach(artifact,[id]));assert(attach('templates/1',[id]));
  assert(!attach('https://repo.metadatacenter.orgx/templates/2',[id]));assert(!attach(artifact,[id,ROOT]));assert(!attach(artifact,[]));
  assert(may('POST','/command/detach-categories',{artifactId:artifact,categoryIds:[id]}));
  assert(!ownedCategoryWrite('DELETE',at,undefined,undefined,fixtures),'an application without categories may change none');
});
