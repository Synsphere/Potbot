import {test} from 'node:test';
import assert from 'node:assert/strict';
import {prepareNativeOwnerSignIn} from '../src/lib/server/native-owner-prepare.ts';
const workspace='123e4567-e89b-12d3-a456-426614174000',origin='http://127.0.0.1:3100';
const env={POTBOT_UI_COOKIE_SECRET:'s'.repeat(40),POTBOT_UI_PUBLIC_ORIGIN:origin,POTBOT_UI_WORKSPACE_ID:workspace,POTBOT_UI_BACKEND_URL:'http://127.0.0.1:8765',POTBOT_UI_BACKEND_TOKEN:'backend-test-token',POTBOT_UI_XPRA_BRIDGE_URL:'http://127.0.0.1:8766',POTBOT_UI_XPRA_BRIDGE_TOKEN:'b'.repeat(40),POTBOT_UI_XPRA_PUBLIC_WS_URL:'ws://127.0.0.1:8766/v1/xpra/ws',POTBOT_UI_SETUP_TOKEN:'k'.repeat(40)};
const body={confirm:true,workspaceId:workspace,principalId:workspace,sessionId:'1'.repeat(32),accountId:workspace,taskSha256:'2'.repeat(64),primaryHost:'fixture.example',hosts:['fixture.example'],url:'https://fixture.example/'};
const row={mode:'owner-native-connect-v1',workspaceId:workspace,sessionId:body.sessionId,accountId:body.accountId,taskSha256:body.taskSha256,primaryHost:body.primaryHost,hosts:body.hosts,tlsPort:443,ownerOnly:true,opaqueTls:true,pathAndMethodRestrictions:false,remember:false,agentAccess:false,expiresAt:123456,id:'3'.repeat(32),scopeSha256:'4'.repeat(64),revision:0,state:'pending'};
function withEnv(t){const old={...process.env};Object.assign(process.env,env);const fetch=globalThis.fetch;t.after(()=>{globalThis.fetch=fetch;for(const key of Object.keys(env)){if(old[key]===undefined)delete process.env[key];else process.env[key]=old[key]}})}
const request=()=>new Request(origin+'/api/ui/approvals/prepare-native-owner',{method:'POST',headers:{origin,'x-potbot-workspace':workspace,'content-type':'application/json'},body:JSON.stringify(body)});
test('native preparation obtains exact host proof, never sends setup token to broker',async t=>{
 withEnv(t);let calls=0;
 globalThis.fetch=async(url,opt)=>{calls++;assert.deepEqual(JSON.parse(opt.body),body);
  if(url.endsWith('/v1/ui/setup/native-owner-prepare-proof')){assert.equal(opt.headers['X-Potbot-Setup-Token'],env.POTBOT_UI_SETUP_TOKEN);return Response.json({workspaceId:workspace,issued:123456,proof:'a'.repeat(64)})}
  assert.equal(url,'http://127.0.0.1:8766/v1/xpra/native-owner-approvals/prepare');assert.equal(opt.headers['X-Potbot-Setup-Token'],undefined);
  assert.equal(opt.headers['X-Potbot-Approval-Proof'],'a'.repeat(64));return Response.json({workspaceId:workspace,result:row});
 };
 const r=await prepareNativeOwnerSignIn(request());assert.equal(r.status,200);assert.deepEqual(await r.json(),row);assert.equal(calls,2);
});
test('native preparation refuses wrong host proof and wrong-scope receipt',async t=>{
 withEnv(t);let calls=0;globalThis.fetch=async()=>{calls++;return Response.json({workspaceId:'wrong',issued:123456,proof:'a'.repeat(64)})};
 assert.equal((await prepareNativeOwnerSignIn(request())).status,502);assert.equal(calls,1);
 globalThis.fetch=async url=>url.endsWith('/native-owner-prepare-proof')?Response.json({workspaceId:workspace,issued:123456,proof:'a'.repeat(64)}):Response.json({workspaceId:workspace,result:{...row,sessionId:'5'.repeat(32)}});
 assert.equal((await prepareNativeOwnerSignIn(request())).status,502);
});
