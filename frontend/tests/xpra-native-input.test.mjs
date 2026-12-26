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


test("native clicks/drag use live logical Xpra coordinates, not the hidden canvas",()=>{
  const handlers=new Map(),sent=[],parent={postMessage(){}};
  const window={parent,addEventListener:(name,handler)=>handlers.set(name,handler)};
  class XpraWindow {}
  const win={wid:42,w:100,h:80,x:140,y:70,title:"fixture",
    get_internal_geometry(){return {x:this.x,y:this.y,w:this.w,h:this.h};},
    canvas:{width:100,height:80,getBoundingClientRect:()=>({left:-21860,top:70})}};
  class XpraClient {
    id_to_window={}; connected=true; scale=2; server_readonly=true;
    _new_window(wid){win.client=this;this.id_to_window[wid]=win;}
    release_keys(){}
    release_buttons(){sent.push(["release-all"]);}
    on_mousemove(e,w){this.record("move",e,w);}
    on_mousedown(e,w){this.record("down",e,w);}
    on_mouseup(e,w){this.record("up",e,w);}
    on_mousescroll(e,w){this.record("wheel",e,w);}
    // Pinned upstream getMouse() and relative coordinate calculation:
    record(kind,e,w){sent.push([kind,(e.clientX+11)*this.scale-w.x,
       (e.clientY+7)*this.scale-w.y,e.button,e.buttons]);}
  }
  const Event=class{constructor(type,props){Object.assign(this,props);this.type=type;}};
  vm.runInNewContext(source,{window,location:{origin,search:"?potbot_channel="+channel+"&potbot_native=1"},
    URLSearchParams,XpraClient,XpraWindow,MouseEvent:Event,WheelEvent:Event,scrollX:11,scrollY:7});
  const client=new XpraClient();window.PotbotXpraBridge.bindClient(client);client._new_window(42);
  function dispatch(action,extra={}){
    handlers.get("message")({source:parent,origin,data:{type:"potbot:xpra-control",channel,id:"xwin-2a",action,...extra}});
  }
  dispatch("button",{x:15,y:21,button:0,pressed:true});assert.equal(sent.length,0);
  dispatch("set-input",{enabled:true});
  dispatch("button",{x:15,y:21,button:0,pressed:true});
  dispatch("pointer",{x:16,y:22});
  dispatch("button",{x:16,y:22,button:0,pressed:false});
  dispatch("button",{x:9,y:8,button:1,pressed:true});
  dispatch("button",{x:9,y:8,button:1,pressed:false});
  dispatch("button",{x:9,y:8,button:2,pressed:true});
  dispatch("button",{x:9,y:8,button:2,pressed:false});
  dispatch("wheel",{x:19,y:20,deltaY:120});
  assert.deepEqual(sent,[["down",15,21,0,1],["move",16,22,0,1],["up",16,22,0,0],
    ["down",9,8,1,4],["up",9,8,1,0],["down",9,8,2,2],["up",9,8,2,0],["wheel",19,20,0,0]]);
  dispatch("button",{x:9,y:8,button:5,pressed:true});
  dispatch("button",{x:9,y:8,button:0,pressed:"true"});
  assert.equal(sent.length,8);
  dispatch("set-input",{enabled:false});
  dispatch("button",{x:9,y:8,button:0,pressed:true});
  assert.deepEqual(sent.at(-1),["release-all"]);
});
