import { test } from 'node:test';
import assert from 'node:assert/strict';
import { POST as chat } from '../src/app/api/ui/chat/route.ts';
import { validChatInput } from '../src/lib/live-schema.ts';
const origin = 'http://127.0.0.1:3100';
const ws = '123e4567-e89b-12d3-a456-426614174000';
const grant = '123e4567-e89b-12d3-a456-426614174001';
const messages = [{role:'user',content:'Verify approved public URL'}];
const body = {workspaceId:ws,messages,publicTestGrant:grant,maxOutputTokens:256};
test('public scoped Home BFF preserves exact grant and one public user turn; ordinary path unchanged', async t=>{
  const original = {...process.env};
  const prevFetch=globalThis.fetch;
  const vars={POTBOT_UI_PASSWORD:'synthetic-private-operator-password',POTBOT_UI_COOKIE_SECRET:'s'.repeat(64),
    POTBOT_UI_PUBLIC_ORIGIN:origin,POTBOT_UI_BACKEND_URL:'http://127.0.0.1:8000',
    POTBOT_UI_BACKEND_TOKEN:'synthetic-workspace-token',POTBOT_UI_WORKSPACE_ID:ws,POTBOT_UI_MODEL:'potbot'};
  Object.assign(process.env, vars);
  t.after(()=>{globalThis.fetch=prevFetch; for(const k of Object.keys(vars)){
    if(k in original)process.env[k]=original[k];else delete process.env[k];}});
  function req(b, o=origin){return new Request(origin+'/api/ui/chat',{method:'POST',headers:{origin:o,'Content-Type':'application/json'},body:JSON.stringify(b)});}
  assert.deepEqual(validChatInput(body,ws),{messages,publicTest:{grant,maxOutputTokens:256}});
  for(const b of [{...body,publicTestGrant:'bad'},{...body,maxOutputTokens:0},{...body,messages:[...messages,...messages]},
    {...body,system:'private'},{workspaceId:ws,messages,publicTestGrant:grant}]) assert.equal(validChatInput(b,ws),null);
  let sent=[];
  globalThis.fetch=async(input, init)=>{
    assert.equal(new URL(input).pathname,'/v1/chat/completions');
    sent.push(JSON.parse(init.body));
    return new Response('data: [DONE]\n\n',{headers:{'content-type':'text/event-stream','x-potbot-run-id':'a'.repeat(32)}});
  };
  const scoped=await chat(req(body));
  assert.equal(scoped.status,200);
  assert.equal(scoped.headers.get('x-potbot-run-id'),'a'.repeat(32));
  assert.deepEqual(sent[0],{model:'potbot',messages,stream:true,potbot_public_test_grant:grant,max_tokens:256});
  assert.equal((await chat(req({workspaceId:ws,messages}))).status,200);
  assert.deepEqual(sent[1],{model:'potbot',messages,stream:true});
  assert.equal((await chat(req(body,'https://untrusted.invalid'))).status,403);
  assert.equal((await chat(req({...body,messages:[...messages,...messages]}))).status,400);
  process.env.POTBOT_UI_MODEL='gemini/model';
  assert.equal((await chat(req(body))).status,400);
  assert.equal(sent.length,2);
});


test('actual durable Home send admits only fresh scoped turn and settles SSE before completion', async t=>{
  const {POST:send}=await import('../src/app/api/ui/sessions/[sessionId]/send/route.ts');
  const original={...process.env}, previous=globalThis.fetch;
  const vars={POTBOT_UI_PASSWORD:'synthetic-private-operator-password',POTBOT_UI_COOKIE_SECRET:'s'.repeat(64),
    POTBOT_UI_PUBLIC_ORIGIN:origin,POTBOT_UI_BACKEND_URL:'http://127.0.0.1:8000',
    POTBOT_UI_BACKEND_TOKEN:'synthetic-workspace-token',POTBOT_UI_WORKSPACE_ID:ws,POTBOT_UI_MODEL:'potbot'};
  Object.assign(process.env,vars);
  t.after(()=>{globalThis.fetch=previous;for(const k of Object.keys(vars)){
    if(k in original)process.env[k]=original[k];else delete process.env[k];}});
  const chatId='123e4567-e89b-12d3-a456-426614174002';
  const requestId='123e4567-e89b-12d3-a456-426614174003';
  const turnId='123e4567-e89b-12d3-a456-426614174004';
  const text='Check approved public target';
  const input={workspaceId:ws,requestId,text,publicTestGrant:grant,maxOutputTokens:256};
  const prior={id:'123e4567-e89b-12d3-a456-426614174005',ordinal:1,user:'private prior',
    assistant:'private response',state:'completed',runId:null};
  const state={history:false,race:false}, calls=[];
  globalThis.fetch=async(input,init)=>{
    const path=new URL(input).pathname, payload=init.body ? JSON.parse(init.body):null;
    calls.push([path,payload]);
    if(path==='/v1/ui/sessions/'+chatId) return Response.json({session:{id:chatId,title:'Public test',
      revision:0,updatedAt:'2027-01-02T00:00:00Z'},turns:state.history?[prior]:[]});
    if(path.endsWith('/turns')) return Response.json({id:turnId,created:true,state:'pending',
      messages:state.race?[{role:'user',content:'private prior'},{role:'assistant',content:'private response'},
        {role:'user',content:text}]:[{role:'user',content:text}]});
    if(path.endsWith('/finish')) return Response.json({ok:true});
    if(path==='/v1/chat/completions') return new Response(
      'data: {"choices":[{"delta":{"content":"Public test matched"},"finish_reason":null}]}\n\n'+
      'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
      {headers:{'content-type':'text/event-stream','x-potbot-run-id':'a'.repeat(32)}});
    throw new Error('Unexpected upstream');
  };
  const req=(body)=>new Request(origin+'/api/ui/sessions/'+chatId+'/send',
    {method:'POST',headers:{origin,'Content-Type':'application/json'},body:JSON.stringify(body)});
  const params={params:Promise.resolve({sessionId:chatId})};
  const ok=await send(req(input),params);
  assert.equal(ok.status,200);
  assert.ok((await ok.text()).includes('[DONE]'));
  assert.deepEqual(calls[2],['/v1/chat/completions',{model:'potbot',messages:[{role:'user',content:text}],
    stream:true,potbot_public_test_grant:grant,max_tokens:256}]);
  assert.deepEqual(calls[3][1],{status:'completed',assistant:'Public test matched',runId:'a'.repeat(32)});
  calls.length=0; state.history=true;
  assert.equal((await send(req(input),params)).status,409);
  assert.equal(calls.length,1);
  calls.length=0; state.history=false; state.race=true;
  assert.equal((await send(req(input),params)).status,409);
  assert.equal(calls.some(c=>c[0]==='/v1/chat/completions'),false);
  assert.deepEqual(calls.at(-1)[1],{status:'indeterminate',assistant:null,runId:null});
  calls.length=0; state.race=false;
  const ordinary=await send(req({workspaceId:ws,requestId,text}),params);
  assert.equal(ordinary.status,200); assert.ok((await ordinary.text()).includes('[DONE]'));
  assert.deepEqual(calls[1],['/v1/chat/completions',{model:'potbot',messages:[{role:'user',content:text}],stream:true}]);
});


test('durable Home research preserves only completed verified citation output and fences uncertain response', async t=>{
  const { POST:send }=await import('../src/app/api/ui/sessions/[sessionId]/send/route.ts');
  const previous=globalThis.fetch, original={...process.env};
  const vars={POTBOT_UI_PASSWORD:'synthetic-research-operator',POTBOT_UI_COOKIE_SECRET:'r'.repeat(64),
    POTBOT_UI_PUBLIC_ORIGIN:origin,POTBOT_UI_BACKEND_URL:'http://127.0.0.1:8000',
    POTBOT_UI_BACKEND_TOKEN:'synthetic-workspace-token',POTBOT_UI_WORKSPACE_ID:ws,POTBOT_UI_MODEL:'potbot'};
  Object.assign(process.env,vars);
  t.after(()=>{globalThis.fetch=previous;for(const k of Object.keys(vars)){
    if(k in original)process.env[k]=original[k];else delete process.env[k];}});
  const id='123e4567-e89b-12d3-a456-426614174012';
  const requestId='123e4567-e89b-12d3-a456-426614174013';
  const turnId='123e4567-e89b-12d3-a456-426614174014';
  const question='What is the documented sample threshold?';
  const answer='The threshold is 42. [S1]\n\nSources:\n[S1] https://example.com/guide';
  const payload={workspaceId:ws,requestId,text:question,publicTestGrant:grant,maxOutputTokens:256};
  const params={params:Promise.resolve({sessionId:id})};
  const req=()=>new Request(origin+'/api/ui/sessions/'+id+'/send',{method:'POST',
    headers:{origin,'Content-Type':'application/json'},body:JSON.stringify(payload)});
  let fail=false,settled=[];
  globalThis.fetch=async(input,init)=>{
    const path=new URL(input).pathname, body=init.body?JSON.parse(init.body):null;
    if(path==='/v1/ui/sessions/'+id) return Response.json({session:{id,title:'Research',
      revision:0,updatedAt:'2027-01-02T00:00:00Z'},turns:[]});
    if(path.endsWith('/turns')) return Response.json({id:turnId,created:true,state:'pending',
      messages:[{role:'user',content:question}]});
    if(path.endsWith('/finish')){settled.push(body);return Response.json({ok:true});}
    if(path==='/v1/chat/completions'){
      assert.deepEqual(body,{model:'potbot',messages:[{role:'user',content:question}],stream:true,
        potbot_public_test_grant:grant,max_tokens:256});
      const s=fail?'event: error\ndata: {"error":"Unapproved citation"}\n\n':
        'data: '+JSON.stringify({choices:[{delta:{content:answer},finish_reason:null}]})+
        '\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n';
      return new Response(s,{headers:{'content-type':'text/event-stream','x-potbot-run-id':'a'.repeat(32)}});
    }
    throw new Error('Unexpected upstream');
  };
  const valid=await send(req(),params);
  assert.equal(valid.status,200);
  assert.ok((await valid.text()).includes('[DONE]'));
  assert.deepEqual(settled[0],{status:'completed',assistant:answer,runId:'a'.repeat(32)});
  fail=true;
  const invalid=await send(req(),params);
  const visible=await invalid.text();
  assert.ok(!visible.includes('[DONE]') && !visible.includes('https://example.com/guide'));
  assert.deepEqual(settled[1],{status:'indeterminate',assistant:null,runId:'a'.repeat(32)});
});
