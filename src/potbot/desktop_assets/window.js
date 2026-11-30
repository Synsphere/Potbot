import {attachXpraCanvas,deliverXpraFrame,xpraFrameStats,markXpraInput} from "./xpra-frames.js";
import {XWINDOW_ID,normalizedPointerPosition,validXpraControl,validXpraWindow} from "./xpra-contract.js";
const params=new URLSearchParams(location.search),id=params.get("id"),generation=Number(params.get("generation"));
if(!XWINDOW_ID.test(id||"")||!Number.isSafeInteger(generation)||generation<1||!window.opener)throw new Error("Invalid original window");
const surface=document.querySelector("canvas"),footer=document.querySelector("footer");
const detachCanvas=attachXpraCanvas(id,surface,generation);
let input=false,live=true,scope="Native application";
const send=command=>{if(validXpraControl(command))window.opener.postMessage({type:"potbot:native-control",id,generation,command},location.origin);};
window.potbotNativeVisible=visible=>{send({action:"visibility",visible:visible===true});if(visible)send({action:"frame"});};
window.potbotNativeDetach=()=>{send({action:"blur"});window.potbotNativeVisible(false);};
window.addEventListener("message",event=>{
 if(event.origin!==location.origin||event.source!==window.opener||!event.data)return;
 const data=event.data;
 if(data.type==="potbot:native-meta"){
  const info=validXpraWindow(data.info);
  if(!info||info.id!==id||info.generation!==generation)return;
  document.title=info.title;
  scope=String(data.scope||"Native application").slice(0,240);
  input=data.input===true&&live;
 }else if(data.type==="potbot:native-disconnected"){
  live=false;input=false;footer.textContent="Disconnected · retained pixels · "+scope;
 }else if(data.type==="potbot:xpra"&&data.action==="frame"){
  const disposition=deliverXpraFrame(id,data.bitmap,data);
  if(disposition==="resync")send({action:"frame"});
 }
});
function pointer(event){return normalizedPointerPosition(event.clientX,event.clientY,surface.getBoundingClientRect(),surface.width,surface.height);}
surface.addEventListener("mousemove",e=>{if(input){const p=pointer(e);if(p)send({action:"pointer",...p});}});
for(const [name,pressed]of[["mousedown",true],["mouseup",false]])surface.addEventListener(name,e=>{if(!input)return;e.preventDefault();surface.focus();const p=pointer(e);if(p){markXpraInput(id);send({action:"button",...p,button:e.button,pressed});}});
surface.addEventListener("wheel",e=>{if(!input)return;e.preventDefault();const p=pointer(e);if(p){markXpraInput(id);send({action:"wheel",...p,deltaY:Math.max(-1000,Math.min(1000,e.deltaY))});}},{passive:false});
for(const [name,pressed]of[["keydown",true],["keyup",false]])surface.addEventListener(name,e=>{if(!input)return;e.preventDefault();markXpraInput(id);send({action:"key",key:e.key,code:e.code,pressed,shiftKey:e.shiftKey,ctrlKey:e.ctrlKey,altKey:e.altKey,metaKey:e.metaKey});});
surface.addEventListener("focus",()=>{if(input)send({action:"focus"});});
surface.addEventListener("blur",()=>send({action:"blur"}));
surface.addEventListener("contextmenu",e=>e.preventDefault());
window.addEventListener("pagehide",()=>{window.potbotNativeDetach();detachCanvas();});
setInterval(()=>{if(!live)return;const s=xpraFrameStats(id);footer.textContent=(input?"Input enabled":"Read only")+" · "+scope+"\nObserved "+(s?.fps||0)+" fps · target 60 fps";},500);
window.opener.postMessage({type:"potbot:native-ready",id,generation},location.origin);
