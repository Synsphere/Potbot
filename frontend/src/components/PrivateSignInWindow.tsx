"use client";
import {useEffect,useRef,useState} from "react";
import {validXpraFrame,validXpraWindow,xpraFrameURL} from "@/lib/xpra-contract";

export type PrivateWindowTicket={approvalId:string;workspaceId:string;agentId:string;sessionId:string;origin:string;wsUrl:string;inputToken:string;revision:number};

export function PrivateSignInWindow({ticket,onClose}:{ticket:PrivateWindowTicket;onClose:()=>void}){
 const [src,setSrc]=useState<string|null>(null),[ready,setReady]=useState(false),[busy,setBusy]=useState(false),[notice,setNotice]=useState("Connecting private view.");
 const iframe=useRef<HTMLIFrameElement>(null),canvas=useRef<HTMLCanvasElement>(null),entry=useRef<HTMLInputElement>(null);
 const inflight=useRef(false),live=useRef(false);
 useEffect(()=>{
  const channel=Array.from(crypto.getRandomValues(new Uint8Array(16))).map(b=>b.toString(16).padStart(2,"0")).join("");
  let active=true,connected=false,id="",generation=0,sequence=0;
  const command=(action:string,extra:Record<string,unknown>={})=>iframe.current?.contentWindow?.postMessage({type:"potbot:xpra-control",channel,action,...extra},location.origin);
  const clear=()=>{live.current=false;setReady(false);if(canvas.current){canvas.current.width=1;canvas.current.height=1;}if(entry.current)entry.current.value="";};
  const stop=()=>{connected=false;clear();setSrc(null);setNotice("Private view closed or disconnected. Refresh before explicitly opening another view. No input was replayed.");};
  const watchdog=setTimeout(stop,12000);
  const message=(e:MessageEvent)=>{
   const d=e.data;const bitmap=d?.action==="frame"&&d.bitmap instanceof ImageBitmap?d.bitmap:null;
   // Other panes own their own frames; do not touch their bitmaps.
   if(e.origin!==location.origin||e.source!==iframe.current?.contentWindow||d?.channel!==channel||d.type!=="potbot:xpra")return;
   try{
    if(!active)return;
    if(d.action==="ready"){if(connected)return;connected=true;clearTimeout(watchdog);command("set-fps",{fps:10});}
    else if(d.action==="disconnected")stop();
    else if(d.action==="open"&&connected){
      const w=validXpraWindow(d);if(!w)return;
      if(id&&id!==w.id)return;
      id=w.id;generation=w.generation;sequence=0;clear();command("visibility",{id,visible:true});command("frame",{id});
    }else if(d.action==="close"&&d.id===id){id="";sequence=0;clear();}
    else if(bitmap&&connected&&id&&canvas.current){
      const f=validXpraFrame(d,bitmap);if(!f||f.id!==id||f.generation!==generation||f.sequence<=sequence)return;
      if(!f.full&&(sequence===0||f.sequence!==sequence+1||canvas.current.width!==f.surfaceWidth||canvas.current.height!==f.surfaceHeight)){command("frame",{id});return;}
      if(f.full){canvas.current.width=f.surfaceWidth;canvas.current.height=f.surfaceHeight;}
      canvas.current.getContext("2d",{alpha:false})?.drawImage(bitmap,f.x,f.y);sequence=f.sequence;
      if(!live.current){live.current=true;setReady(true);setNotice("Private view ready. Only you can send page input; account verification is still separate.");}
    }
   }finally{bitmap?.close();}
  };
  window.addEventListener("message",message);
  try{setSrc(xpraFrameURL(ticket.wsUrl,channel));}catch{stop();}
  return ()=>{active=false;clearTimeout(watchdog);window.removeEventListener("message",message);live.current=false;if(entry.current)entry.current.value="";};
 },[ticket]);
 async function send(event:Record<string,unknown>){
  if(!live.current||inflight.current)return;
  inflight.current=true;setBusy(true);
  try{
   const r=await fetch("/api/ui/approvals/private-input",{method:"POST",credentials:"same-origin",cache:"no-store",
    headers:{"X-Potbot-Workspace":ticket.workspaceId,"X-Potbot-Private-Input":ticket.inputToken,"Content-Type":"application/json"},body:JSON.stringify(event)});
   if(!r.ok||(await r.json()).status!=="sent")throw Error();
   setNotice("Input sent. Check the original page before sending another action.");
  }catch{live.current=false;setReady(false);if(canvas.current){canvas.current.width=1;canvas.current.height=1;}setSrc(null);setNotice("Input outcome uncertain. Private view closed; do not replay the action.");}
  finally{inflight.current=false;setBusy(false);}
 }
 return <section aria-label="Private original Xpra sign-in" style={{border:"1px solid currentColor",padding:12}}>
  <h3>Private sign-in: {ticket.origin}</h3><p role="status">{notice}</p>
  <button type="button" onClick={onClose}>Close private view</button>
  {src&&<iframe ref={iframe} src={src} title="Private Xpra decoder" className="xpra-protocol-frame" style={{position:"absolute",width:1,height:1,opacity:0,pointerEvents:"none"}} aria-hidden="true" tabIndex={-1} sandbox="allow-scripts allow-same-origin"/>}
  <canvas ref={canvas} width={1} height={1} style={{display:ready?"block":"none",maxWidth:"100%",height:"auto"}} aria-label="Original private browser window" role="img"/>
  <p>Use Tab to focus a page field, send text to that field, and Enter to submit when the page is ready. These controls cannot operate native browser or OS passkey dialogs.</p>
  <form autoComplete="off" onSubmit={e=>{e.preventDefault();const value=entry.current?.value??"";if(entry.current)entry.current.value="";if(value)void send({kind:"text",text:value});}}>
   <label>Private text <input ref={entry} type="password" autoComplete="off" maxLength={128} disabled={!ready||busy}/></label>
   <button disabled={!ready||busy}>Send to focused field</button>
  </form>
  {["Tab","Enter","Escape","Backspace","Delete","Home","End","ArrowLeft","ArrowRight","ArrowUp","ArrowDown","Space"].map(key=><button key={key} type="button" disabled={!ready||busy} onClick={()=>void send({kind:"key",key})}>{key}</button>)}
  <p>Closing this view does not prove sign-in. The agent remains paused until independent account verification and transport closure.</p>
 </section>;
}
