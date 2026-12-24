import {randomUUID} from 'node:crypto';

// Categories live in one tree that every user sees, and only an administrator adds a top-level one. The
// review makes its own beneath the root as the administrator and hands them to the review account.
// Category identities are server-assigned, so a unique name, verified absent, is persisted before each
// POST. A lost reply can then be reconciled and cleaned up without touching any other category.
export class ReviewCategories {
  constructor(request,persist,manager){this.request=request;this.persist=persist;this.manager=manager;this.items=[];this.cleanupErrors=[];}
  async find(name){
    const tree=await this.request('GET','/categories/tree');
    if(tree.status!==200)throw Error('Cannot read the category tree');
    const found=[],walk=node=>{if(node['schema:name']===name)found.push(node['@id']);(node.children??[]).forEach(walk);};
    walk(tree.body);return {root:tree.body['@id'],found};
  }
  /** A category beneath `parent`, or top-level. The review account is its Manager unless `role` is null. */
  async create(label,{parent=null,description='',role='manager'}={}){
    const name=`${label} ${randomUUID().slice(0,8)}`,{root,found}=await this.find(name);
    if(found.length)throw Error('Cannot establish absent category fixture');
    const item={name,id:null};this.items.push(item);await this.persist();
    const created=await this.request('POST','/categories',{'schema:name':name,'schema:description':description,parentCategoryId:parent??root});
    if(created.status!==201||!created.body['@id'])throw Error('Category fixture creation failed');
    item.id=created.body['@id'];await this.persist();
    if(role&&!parent){
      const path='/categories/'+encodeURIComponent(item.id)+'/permissions',current=await this.request('GET',path);
      const handed=await this.request('PUT',path,{userPermissions:[{user:{'@id':this.manager},role}],groupPermissions:[]},
        {headers:{'If-Match':current.headers.get('etag')}});
      if(handed.status!==200)throw Error('Category fixture could not be handed over: '+handed.status);
    }
    return item;
  }
  owns(id){return this.items.some(item=>item.id===id);}
  // Runs after the artifacts are gone, since a category in use cannot be deleted, and newest first,
  // since one that holds another cannot be either.
  async close(){
    for(const item of [...this.items].reverse())try{
      if(!item.id){
        const {found}=await this.find(item.name);
        if(found.length>1)throw Error('Ambiguous pending category creation');
        item.id=found[0]??null;await this.persist();
      }
      if(!item.id){item.absent=true;continue;}
      const path='/categories/'+encodeURIComponent(item.id),current=await this.request('GET',path);
      if(current.status!==404){
        const etag=current.headers?.get('etag');
        if(current.status!==200||!etag)throw Error('Cannot conditionally remove category fixture');
        const deleted=await this.request('DELETE',path,undefined,{headers:{'If-Match':etag}});
        if(![204,404].includes(deleted.status))throw Error('Category fixture deletion refused: '+deleted.status);
      }
      if((await this.request('GET',path)).status!==404)throw Error('Category fixture remains readable');
      item.absent=true;await this.persist();
    }catch(error){item.error=error.message;this.cleanupErrors.push(error.message);await this.persist();}
  }
}
