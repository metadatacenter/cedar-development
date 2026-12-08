import {randomUUID} from 'node:crypto';
import {USER_SERVER} from '../rest/lib.mjs';

// Never journal key values: a unique description identifies a pending creation after a lost reply.
export class ReviewKeys {
 constructor(request,persist,userPath){Object.assign(this,{request,persist,userPath});this.items=[];this.cleanupErrors=[];this.pending=new Set();this.closing=false;}
 call(method,path,body){return this.request(method,path,body,{base:USER_SERVER});}
 create(){
  if(this.closing)throw Error('Key fixture session is closing');
  const operation=this.createOwned();this.pending.add(operation);
  return operation.finally(()=>this.pending.delete(operation));
 }
 async createOwned(){
  const description='UI review confirmation '+randomUUID();
  const before=await this.call('GET',this.userPath);
  if(before.status!==200||before.body.apiKeys?.some(k=>k.description===description))throw Error('Cannot establish absent key fixture');
  const item={description};this.items.push(item);await this.persist();
  const created=await this.call('POST',this.userPath+'/api-keys',{description});
  if(created.status!==201)throw Error('Key fixture creation failed');
  const matches=created.body.apiKeys?.filter(k=>k.description===description)??[];
  if(matches.length!==1)throw Error('Key creation did not identify one fixture');
  item.id=matches[0].id;await this.persist();return item;
 }
 async close(){
  this.closing=true;await Promise.allSettled([...this.pending]);
  for(const item of this.items)try{
   const account=await this.call('GET',this.userPath);
   if(account.status!==200)throw Error('Cannot reconcile key fixture');
   const matches=(account.body.apiKeys??[]).filter(k=>k.description===item.description);
   if(matches.length>1||matches.some(k=>item.id&&k.id!==item.id))throw Error('Ambiguous key fixture');
   for(const key of matches){
    const deleted=await this.call('DELETE',this.userPath+'/api-keys/'+encodeURIComponent(key.id));
    if(deleted.status!==204)throw Error('Key fixture deletion failed');
   }
   const after=await this.call('GET',this.userPath);
   if(after.status!==200||after.body.apiKeys?.some(k=>k.description===item.description))throw Error('Key fixture remains');
   item.absent=true;await this.persist();
  }catch(error){this.cleanupErrors.push(error.message);await this.persist();}
 }
}
