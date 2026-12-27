import { test } from 'node:test';
import assert from 'node:assert/strict';
import { approvalInbox, decideBrowserApproval } from '../src/lib/server/approvals.ts';
const ws='123e4567-e89b-12d3-a456-426614174000';
const id='1'.repeat(32), origin='http://127.0.0.1:3100';
const env={POTBOT_UI_COOKIE_SECRET:'s'.repeat(40),POTBOT_UI_PUBLIC_ORIGIN:origin,POTBOT_UI_WORKSPACE_ID:ws,POTBOT_UI_BACKEND_URL:'http://127.0.0.1:8765',POTBOT_UI_BACKEND_TOKEN:'backend-test-token',POTBOT_UI_XPRA_BRIDGE_URL:'http://127.0.0.1:8766',POTBOT_UI_XPRA_BRIDGE_TOKEN:'b'.repeat(40),POTBOT_UI_XPRA_PUBLIC_WS_URL:'ws://127.0.0.1:8766/v1/xpra/ws',POTBOT_UI_SETUP_TOKEN:'k'.repeat(40)};
const row={id,kind:'browser.readonly_https',host:'example.com',sessionId:'2'.repeat(32),expiresAt:123456,revision:0,state:'pending',approvedSessionId:null,browserTtlSeconds:600};
function withEnv(t){ const old={...process.env};Object.assign(process.env,env);const fetch=globalThis.fetch;t.after(()=>{globalThis.fetch=fetch;for(const k of Object.keys(env)){if(old[k]===undefined)delete process.env[k];else process.env[k]=old[k]}}); }
const get=()=>new Request(origin+'/api/ui/approval-notices',{headers:{'x-potbot-workspace':ws}});
const post=(body,location=origin)=>new Request(origin+'/api/ui/approvals/'+id,{method:'POST',headers:{'x-potbot-workspace':ws,origin:location,'content-type':'application/json'},body:JSON.stringify(body)});
test('tray notices aggregate pending counts and expose no host or token',async t=>{withEnv(t);globalThis.fetch=async url=>url.endsWith('browser-approvals')?Response.json({workspaceId:ws,items:[row]}):Response.json({schema:'potbot-tool-upgrades-s11/v1',items:[]});const r=await approvalInbox(get(),true);assert.equal(r.status,200);const d=await r.json();assert.equal(d.count,1);assert.equal(d.browserCount,1);assert.equal(d.complete,true);assert.match(d.fingerprint,/^[a-f0-9]{64}$/);assert.doesNotMatch(JSON.stringify(d),/example.com|backend-test-token/);});
test('host verifies setup before issuing an exact proof; WSL receives no setup token',async t=>{withEnv(t);let calls=0;globalThis.fetch=async(url,opt)=>{calls++;if(url.endsWith('/v1/ui/setup/browser-approval-proof')){assert.equal(opt.headers['X-Potbot-Setup-Token'],env.POTBOT_UI_SETUP_TOKEN);assert.deepEqual(JSON.parse(opt.body),{id,confirm:true,decision:'approve',revision:0});return Response.json({workspaceId:ws,issued:123456,proof:'a'.repeat(64)});}assert.equal(url,'http://127.0.0.1:8766/v1/xpra/browser-approvals/'+id);assert.equal(opt.headers['X-Potbot-Setup-Token'],undefined);assert.equal(opt.headers['X-Potbot-Approval-Proof'],'a'.repeat(64));assert.equal(opt.headers['X-Potbot-Approval-Time'],'123456');assert.deepEqual(JSON.parse(opt.body),{confirm:true,decision:'approve',revision:0});return Response.json({workspaceId:ws,result:{...row,revision:2,state:'approved',approvedSessionId:'3'.repeat(32)}})};assert.equal((await decideBrowserApproval(post({confirm:false,decision:'approve',revision:0}),id)).status,400);assert.equal((await decideBrowserApproval(post({confirm:true,decision:'approve',revision:0},'https://evil.example'),id)).status,403);assert.equal(calls,0);const r=await decideBrowserApproval(post({confirm:true,decision:'approve',revision:0}),id);assert.equal(r.status,200);assert.equal((await r.json()).approvedSessionId,'3'.repeat(32));assert.equal(calls,2);});
test('host authorization denial never dispatches the browser decision',async t=>{withEnv(t);let calls=0;globalThis.fetch=async url=>{calls++;assert.ok(url.endsWith('/v1/ui/setup/browser-approval-proof'));return new Response(null,{status:403})};const r=await decideBrowserApproval(post({confirm:true,decision:'approve',revision:0}),id);assert.equal(r.status,403);assert.match((await r.json()).error,/before the decision/);assert.equal(calls,1);});
test('wrong-workspace proof is not forwarded',async t=>{withEnv(t);let calls=0;globalThis.fetch=async()=>{calls++;return Response.json({workspaceId:'wrong',issued:123456,proof:'a'.repeat(64)})};assert.equal((await decideBrowserApproval(post({confirm:true,decision:'approve',revision:0}),id)).status,502);assert.equal(calls,1);});

test('always approve is separately proof-bound, and revocation uses an exact saved rule',async t=>{
 withEnv(t);let expected='approve_always',calls=0;
 globalThis.fetch=async (url,opt)=>{calls++;let body=JSON.parse(opt.body);
  if(url.endsWith('/v1/ui/setup/browser-approval-proof')){assert.deepEqual(body,{id,confirm:true,decision:expected,revision:0});return Response.json({workspaceId:ws,issued:123456,proof:'a'.repeat(64)});}
  assert.deepEqual(body,{confirm:true,decision:expected,revision:0});
  return Response.json({workspaceId:ws,result:expected==='revoke'?{state:'revoked',id,host:'example.com',revision:1}:{...row,revision:2,state:'approved',approvedSessionId:'3'.repeat(32)}});
 };
 assert.equal((await decideBrowserApproval(post({confirm:true,decision:expected,revision:0}),id)).status,200);
 expected='revoke';
 assert.equal((await decideBrowserApproval(post({confirm:true,decision:expected,revision:0}),id)).status,200);
 assert.equal(calls,4);
});
test('remembered host rules are shown only in the private inbox, not tray metadata',async t=>{
 withEnv(t);const standing=[{id,host:'example.com',revision:0}];
 globalThis.fetch=async url=>url.endsWith('browser-approvals')?Response.json({workspaceId:ws,items:[],standing}):Response.json({schema:'potbot-tool-upgrades-s11/v1',items:[]});
 const privateResult=await (await approvalInbox(get())).json();assert.deepEqual(privateResult.standing,standing);
 const notice=await (await approvalInbox(get(),true)).json();assert.equal(notice.count,0);assert.equal(notice.complete,true);assert.doesNotMatch(JSON.stringify(notice),/example.com/);
});

test('native owner exact scope appears in tray count only, no authority or names',async t=>{
 withEnv(t);
 const native={id:'6'.repeat(32),mode:'owner-native-connect-v1',workspaceId:ws,sessionId:'7'.repeat(32),
 accountId:ws,taskSha256:'c'.repeat(64),primaryHost:'fixture.example',hosts:['fixture.example','accounts.example'],
 tlsPort:443,ownerOnly:true,opaqueTls:true,pathAndMethodRestrictions:false,remember:false,agentAccess:false,
 expiresAt:123456.25,scopeSha256:'d'.repeat(64),revision:0,state:'pending'};
 globalThis.fetch=async url=>url.endsWith('browser-approvals')?Response.json({workspaceId:ws,items:[],nativeOwnerSignIns:[native]}):
 Response.json({schema:'potbot-tool-upgrades-s11/v1',items:[]});
 const d=await (await approvalInbox(get(),true)).json();
 assert.equal(d.count,1);assert.equal(d.browserCount,1);assert.equal(d.complete,true);
 assert.doesNotMatch(JSON.stringify(d),/fixture.example|accounts.example|scopeSha256/);
 const detail=await (await approvalInbox(get())).json();assert.deepEqual(detail.nativeOwnerSignIns,[native]);
});
test('native owner proof uses its distinct route and digest; altered receipt rejected',async t=>{
 withEnv(t);let calls=0,change=false;
 const native={id,mode:'owner-native-connect-v1',workspaceId:ws,sessionId:'7'.repeat(32),
 accountId:ws,taskSha256:'c'.repeat(64),primaryHost:'fixture.example',hosts:['fixture.example','accounts.example'],
 tlsPort:443,ownerOnly:true,opaqueTls:true,pathAndMethodRestrictions:false,remember:false,agentAccess:false,
 expiresAt:123456.25,scopeSha256:'d'.repeat(64),revision:1,state:'active'};
 const body={confirm:true,decision:'approve-opaque-host-scope',revision:0,scopeSha256:native.scopeSha256};
 globalThis.fetch=async(url,opt)=>{calls++;
  if(url.endsWith('/v1/ui/setup/native-owner-approval-proof')){
   assert.equal(opt.headers['X-Potbot-Setup-Token'],env.POTBOT_UI_SETUP_TOKEN);
   assert.deepEqual(JSON.parse(opt.body),{id,...body});
   return Response.json({workspaceId:ws,issued:123456,proof:'a'.repeat(64)});
  }
  assert.equal(url,'http://127.0.0.1:8766/v1/xpra/native-owner-approvals/'+id);
  assert.equal(opt.headers['X-Potbot-Setup-Token'],undefined);
  assert.deepEqual(JSON.parse(opt.body),body);
  return Response.json({workspaceId:ws,result:{...native,scopeSha256:change?'e'.repeat(64):native.scopeSha256}});
 };
 assert.equal((await decideBrowserApproval(post({confirm:true,decision:body.decision,revision:0}),id)).status,400);
 assert.equal(calls,0);
 const ok=await decideBrowserApproval(post(body),id);
 assert.equal(ok.status,200);assert.deepEqual(await ok.json(),native);
 change=true;assert.equal((await decideBrowserApproval(post(body),id)).status,502);
 assert.equal(calls,4);
});

test('native owner viewer uses distinct one-use proof and local raw relay',async t=>{
 withEnv(t);let calls=0;const body={confirm:true,decision:'open-native-owner',revision:1,scopeSha256:'d'.repeat(64)};
 globalThis.fetch=async(url,opt)=>{
  calls++;
  if(url.endsWith('/v1/ui/setup/native-owner-viewer-proof')){
   assert.deepEqual(JSON.parse(opt.body),{id,...body});
   return Response.json({workspaceId:ws,issued:123456,proof:'a'.repeat(64),nonce:'b'.repeat(32)});
  }
  assert.equal(url,'http://127.0.0.1:8766/v1/xpra/native-owner-viewers/'+id);
  assert.equal(opt.headers['X-Potbot-Viewer-Nonce'],'b'.repeat(32));
  assert.equal(opt.headers['X-Potbot-Approval-Proof'],undefined);
  return Response.json({workspaceId:ws,approvalId:id,revision:1,scopeSha256:body.scopeSha256,ownerControl:true,expiresInSeconds:30,transport:'xpra-native-binary',ticket:'v'.repeat(43)});
 };
 const r=await decideBrowserApproval(post(body),id);assert.equal(r.status,200);
 const d=await r.json();assert.equal(d.wsUrl,'ws://127.0.0.1:8766/v1/xpra/native-owner/ws?ticket='+'v'.repeat(43));assert.equal(calls,2);
});
