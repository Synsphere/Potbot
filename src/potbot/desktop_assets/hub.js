import {validXpraWindow, xpraFrameURL} from "./xpra-contract.js";
const decoder=document.querySelector("#decoder"), panes=new Map();
const secret=location.hash.slice(1);
if(!/^[A-Za-z0-9_-]{43}$/.test(secret)) throw new Error("Invalid native viewer scope");
const config=await fetch("/native/config/"+secret,{cache:"no-store"}).then(r=>{if(!r.ok)throw new Error("Native viewer unavailable");return r.json();});
const bridge=await new Promise(resolve=>new QWebChannel(qt.webChannelTransport,c=>resolve(c.objects.native)));
function control(id,command){decoder.contentWindow?.postMessage({type:"potbot:xpra-control",channel:config.channel,id,...command},location.origin);}
let input=false;
function publish(pane){if(pane.child&&!pane.child.closed)pane.child.postMessage({type:"potbot:native-meta",info:pane.info,scope:config.scope,input},location.origin);}
function open(info){
  const old=panes.get(info.id);
  if(old&&old.info.generation===info.generation){old.info=info;publish(old);return;}
  if(old){old.child?.close();panes.delete(info.id);}
  bridge.windowEvent(JSON.stringify({kind:"open",...info}),accepted=>{
    if(!accepted)return;
    const child=window.open("/native/window.html?id="+info.id+"&generation="+info.generation,"potbot-"+info.id+"-"+info.generation);
    if(child)panes.set(info.id,{info,child,visible:false});
  });
}
window.potbotInput=enabled=>{input=enabled===true;control(null,{action:"set-input",enabled:input});for(const pane of panes.values())publish(pane);};
window.potbotDisconnected=()=>{
  input=false;control(null,{action:"set-input",enabled:false});
  for(const pane of panes.values()){
    control(pane.info.id,{action:"visibility",visible:false});
    pane.child?.postMessage({type:"potbot:native-disconnected"},location.origin);
  }
};
window.addEventListener("message",event=>{
  const data=event.data;
  if(event.origin!==location.origin||!data)return;
  if(event.source===decoder.contentWindow&&data.type==="potbot:xpra"&&data.channel===config.channel){
    if(data.action==="ready"){control(null,{action:"set-input",enabled:input});return;}
    if(data.action==="open"){const info=validXpraWindow(data);if(info)open(info);return;}
    if(data.action==="disconnected"){window.potbotDisconnected();bridge.transportLost();return;}
    const pane=panes.get(data.id);
    if(!pane||pane.info.generation!==data.generation){data.bitmap?.close();return;}
    if(data.action==="close"){
      pane.child?.close();panes.delete(data.id);bridge.windowEvent(JSON.stringify({kind:"close",id:data.id,generation:data.generation}));return;
    }
    if(data.action==="frame"){
      if(!pane.visible||!pane.child||pane.child.closed){data.bitmap?.close();return;}
      try{pane.child.postMessage(data,location.origin,[data.bitmap]);}catch{data.bitmap?.close();}
    }
    return;
  }
  const pane=panes.get(data.id);
  if(!pane||event.source!==pane.child||data.generation!==pane.info.generation)return;
  if(data.type==="potbot:native-ready"){
    pane.visible=true;publish(pane);control(data.id,{action:"visibility",visible:true});control(data.id,{action:"frame"});
  }else if(data.type==="potbot:native-control"){
    if(data.command?.action==="visibility")pane.visible=data.command.visible===true;
    control(data.id,data.command||{});
  }
});
const url=xpraFrameURL(config.websocket,config.channel);
decoder.src=url+"&potbot_native=1";
