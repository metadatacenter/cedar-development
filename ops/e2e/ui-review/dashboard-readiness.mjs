// A listing can render before its template-action reports finish. Observe the transition itself:
// a lifecycle "networkidle" event from the preceding SPA route cannot establish this readiness.
export async function settledDashboard(page,resourceBase,transition,{timeout=15000}={}) {
 const completed=new Set(),pending=new Set(),errors=[];
 const origin=new URL(resourceBase).origin;
 const reportId=request=>{
  const url=new URL(request.url());
  return request.method()==='GET'&&url.origin===origin?url.pathname.match(/^\/templates\/([^/]+)\/report$/)?.[1]:undefined;
 };
 const response=reply=>{
  const id=reportId(reply.request());if(!id)return;
  const work=(async()=>{
   try {
    const failure=await reply.finished();if(failure)throw failure;
    if(!reply.ok())throw new Error(`Template report returned ${reply.status()}`);
    completed.add(decodeURIComponent(id).split('/').at(-1));
   }catch(error){errors.push(error);}finally{pending.delete(work);}
  })();
  pending.add(work);
 };
 const failed=request=>{if(reportId(request))errors.push(new Error('Template report failed: '+request.failure()?.errorText));};
 page.on('response',response);page.on('requestfailed',failed);
 try {
  await transition();
  await page.locator('.table-scroll[aria-busy="false"]').waitFor();
  const expected=await page.locator('[data-resource-id]').filter({has:page.locator('[data-type="template"]')})
   .evaluateAll(rows=>rows.map(row=>row.getAttribute('data-resource-id').split('/').at(-1)));
  const deadline=Date.now()+timeout;
  while(expected.some(id=>!completed.has(id))) {
   if(errors.length)throw errors[0];
   if(Date.now()>=deadline)throw new Error('Dashboard template reports did not settle: '+expected.filter(id=>!completed.has(id)).join(', '));
   await new Promise(resolve=>setTimeout(resolve,25));
  }
  if(errors.length)throw errors[0];
 } finally {
  page.off('response',response);page.off('requestfailed',failed);
  // Every handler catches its failure, including a response finishing after a timed-out transition.
 }
}
