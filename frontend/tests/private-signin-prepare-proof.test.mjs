import {test} from 'node:test';
import assert from 'node:assert/strict';
import {preparePrivateSignIn} from '../src/lib/server/private-signin-prepare.ts';
const ws='123e4567-e89b-12d3-a456-426614174000';
const id='1'.repeat(32), origin='http://127.0.0.1:3100';
const env={POTBOT_UI_COOKIE_SECRET:'s'.repeat(40),POTBOT_UI_PUBLIC_ORIGIN:origin,POTBOT_UI_WORKSPACE_ID:ws,POTBOT_UI_BACKEND_URL:'http://127.0.0.1:8765',POTBOT_UI_BACKEND_TOKEN:'backend-test-token',POTBOT_UI_XPRA_BRIDGE_URL:'http://127.0.0.1:8766',POTBOT_UI_XPRA_BRIDGE_TOKEN:'b'.repeat(40),POTBOT_UI_XPRA_PUBLIC_WS_URL:'ws://127.0.0.1:8766/v1/xpra/ws',POTBOT_UI_SETUP_TOKEN:'k'.repeat(40)};
function withEnv(t){ const old={...process.env};Object.assign(process.env,env);const fetch=globalThis.fetch;t.after(()=>{globalThis.fetch=fetch;for(const k of Object.keys(env)){if(old[k]===undefined)delete process.env[k];else process.env[k]=old[k]}}); }
const body={confirm:true,requestId:ws,agentId:null,createAgent:true,accountId:ws,url:'https://fixture.example.com/login',task:'Read account',postPaths:[],maxPosts:0,readAfterSignIn:false};
const request=()=>new Request(origin+'/api/ui/approvals/prepare-signin',{method:'POST',headers:{origin,'x-potbot-workspace':ws,'content-type':'application/json'},body:JSON.stringify(body)});
test('setup proof binds full body and no setup token reaches WSL',async t=>{
 withEnv(t);let calls=0;
 globalThis.fetch=async(url,opt)=>{
  calls++;assert.deepEqual(JSON.parse(opt.body),body);
  if(url.endsWith('/v1/ui/setup/private-signin-proof')){
   assert.equal(opt.headers['X-Potbot-Setup-Token'],env.POTBOT_UI_SETUP_TOKEN);
   return Response.json({workspaceId:ws,issued:123456,proof:'a'.repeat(64)});
  }
  assert.equal(url,'http://127.0.0.1:8766/v1/xpra/private-signin/prepare');
  assert.equal(opt.headers['X-Potbot-Setup-Token'],undefined);
  assert.equal(opt.headers['X-Potbot-Approval-Proof'],'a'.repeat(64));
  assert.equal(opt.headers['X-Potbot-Approval-Time'],'123456');
  return Response.json({workspaceId:ws,result:{kind:'browser.private_signin',id:'2'.repeat(32),agentId:ws,sessionId:'3'.repeat(32),origin:'https://fixture.example.com',accountId:ws,taskSha256:'4'.repeat(64),postPaths:[],maxPosts:0,readAfterSignIn:false,expiresAt:123456,state:'pending',revision:0}});
 };
 const r=await preparePrivateSignIn(request());assert.equal(r.status,200);assert.equal(calls,2);
});
test('host denial and a wrong-workspace proof stop before dispatch',async t=>{
 withEnv(t);let calls=0;
 globalThis.fetch=async url=>{calls++;assert.ok(url.endsWith('/v1/ui/setup/private-signin-proof'));return new Response(null,{status:403});};
 assert.equal((await preparePrivateSignIn(request())).status,403);assert.equal(calls,1);
 globalThis.fetch=async()=>{calls++;return Response.json({workspaceId:'wrong',issued:123456,proof:'a'.repeat(64)});};
 assert.equal((await preparePrivateSignIn(request())).status,502);assert.equal(calls,2);
});
