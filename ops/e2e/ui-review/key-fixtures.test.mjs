import {test} from 'node:test';
import assert from 'node:assert/strict';
import {ReviewKeys} from './key-fixtures.mjs';

test('key fixtures reconcile lost creation replies without persisting secrets or removing existing keys',async()=>{
 const existing={id:'existing',description:'Keep me',key:'existing-secret'};
 let keys=[existing],snapshots=[];
 const ledger=new ReviewKeys(async(method,path,body)=>{
  if(method==='POST'){keys.push({id:'temporary',description:body.description,key:'new-secret'});throw Error('Lost reply');}
  if(method==='DELETE'){assert(path.endsWith('/temporary'));keys=keys.filter(k=>k.id!=='temporary');return {status:204};}
  return {status:200,body:{apiKeys:structuredClone(keys)}};
 },async()=>snapshots.push(JSON.stringify(ledger.items)),'/users/test');
 await assert.rejects(ledger.create(),/Lost reply/);
 await ledger.close();assert.deepEqual(keys,[existing]);assert.deepEqual(ledger.cleanupErrors,[]);
 assert(snapshots.length);assert(snapshots.every(s=>!s.includes('secret')));
 await assert.rejects(async()=>ledger.create(),/closing/);
});
