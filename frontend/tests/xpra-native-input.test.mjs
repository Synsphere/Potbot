import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source=readFileSync(new URL("../vendor/xpra-html5/potbot-window-bridge.js",import.meta.url),"utf8");
const channel="a".repeat(32),origin="http://127.0.0.1:31001";
function fixture(native=true){
  const listeners=new Map(),parent={postMessage(){}},events=[];
  const window={parent,addEventListener(name,handler){listeners.set(name,handler);}};
  vm.runInNewContext(source,{window,location:{origin,search:`?potbot_channel=${channel}&potbot_native=${native?1:0}`},URLSearchParams,XpraClient:class{},XpraWindow:class{}});
  const client={connected:false,server_readonly:false,release_keys(){events.push(this.server_readonly);}};
  function send(enabled,overrides={}){
    listeners.get("message")({source:parent,origin,data:{type:"potbot:xpra-control",channel,action:"set-input",enabled},...overrides});
  }
  return {bridge:window.PotbotXpraBridge,client,events,send};
}

test("native input follows an acknowledged lease and releases held keys before read-only",()=>{
  const {bridge,client,events,send}=fixture();
  bridge.bindClient(client);
  assert.equal(client.server_readonly,true);
  client.connected=true;
  bridge.ready();
  assert.equal(client.server_readonly,true);
  events.length=0;
  send(true);
  assert.equal(client.server_readonly,false);
  send(false);
  assert.deepEqual(events,[false]);
  assert.equal(client.server_readonly,true);
  send(true);
  bridge.onClose();
  assert.equal(client.server_readonly,true);
  assert.deepEqual(events,[false,false]);
});

test("decoder hello and delayed binding cannot lose the current native input state",()=>{
  const {bridge,client,send}=fixture();
  send(true);
  bridge.bindClient(client);
  assert.equal(client.server_readonly,true);
  client.connected=true;
  bridge.ready();
  assert.equal(client.server_readonly,false);
  send(false);
  client.server_readonly=false;
  bridge.ready();
  assert.equal(client.server_readonly,true);
});

test("foreign origins, sources, channels and invalid values cannot enable decoder input",()=>{
  const {bridge,client,send}=fixture();
  bridge.bindClient(client);client.connected=true;
  send(true,{origin:"http://127.0.0.1:31002"});
  send(true,{source:{}});
  send(true,{data:{type:"potbot:xpra-control",channel:"b".repeat(32),action:"set-input",enabled:true}});
  send("true");
  assert.equal(client.server_readonly,true);
  const web=fixture(false);
  web.bridge.bindClient(web.client);web.client.connected=true;
  web.client.server_readonly=true;
  web.send(true);
  assert.equal(web.client.server_readonly,true);
});

for(const native of [true,false]) test(`connection callback retains keyboard capture with unchanged ${native?"native":"web"} readonly policy`,()=>{
  const {bridge,client}=fixture(native);
  client.capture_keyboard=false;
  bridge.bindClient(client);client.connected=true;
  const readonly=client.server_readonly;
  bridge.ready();
  assert.equal(client.capture_keyboard,true);
  assert.equal(client.server_readonly,readonly);
});
