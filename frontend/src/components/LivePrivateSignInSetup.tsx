"use client";
import {useRef,useState} from "react";
import {privateSignInApproval} from "@/lib/browser-approvals";

export function LivePrivateSignInSetup({workspaceId,onPrepared}:{workspaceId:string;onPrepared:()=>Promise<void>}){
 const [busy,setBusy]=useState(false),[notice,setNotice]=useState("");
 const inFlight=useRef(false);
 const [createAgent,setCreateAgent]=useState(false);
 const [google,setGoogle]=useState(false);
 const [agent,setAgent]=useState(""),[account,setAccount]=useState(""),[url,setUrl]=useState(""),[task,setTask]=useState(""),[paths,setPaths]=useState(""),[budget,setBudget]=useState("1"),[readAfter,setReadAfter]=useState(false);
 const uuid=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
 async function prepare(){
  if(inFlight.current||!workspaceId||(!createAgent&&!uuid.test(agent))||!uuid.test(account))return;
  const postPaths=paths.split("\n").map(s=>s.trim()).filter(Boolean);
  let origin:string;try{const u=new URL(url);if(u.protocol!=="https:"||u.search||u.hash||u.username||u.password)throw Error();origin=u.origin;}catch{setNotice("Enter an exact HTTPS page URL without query or fragment.");return;}
  if(!window.confirm(`${createAgent?"Enroll a new dedicated test agent and start":"Start"} one fresh private agent browser for ${origin}, navigate read-only to ${url}, and request sign-in permission? No account submission is authorized yet.`))return;
  inFlight.current=true;setBusy(true);setNotice("Preparing the real agent browser; startup may take two minutes.");
  try{
   const r=await fetch("/api/ui/approvals/prepare-signin",{method:"POST",credentials:"same-origin",headers:{"X-Potbot-Workspace":workspaceId,"Content-Type":"application/json"},
    body:JSON.stringify({confirm:true,requestId:crypto.randomUUID(),agentId:createAgent?null:agent,createAgent,accountId:account,url,task,postPaths,maxPosts:postPaths.length?Number(budget):0,readAfterSignIn:readAfter,...(google?{identityProvider:origin==="https://distrokid.com"?"distrokid-google-v1":"google-v1"}:{})})});
   if(!r.ok||!privateSignInApproval(await r.json()))throw Error();
   await onPrepared();setNotice("Original agent browser prepared. Review the separate private sign-in approval below.");
  }catch{setNotice("Preparation outcome unconfirmed. Refresh the inbox and application inventory; do not repeat the request automatically.");}
  finally{inFlight.current=false;setBusy(false);}
 }
 return <details><summary>Prepare live private sign-in</summary>
  <p>Use an already enrolled agent, or explicitly enroll a dedicated test agent. The exact host gets a disposable read-only CONNECT broker; sign-in requires an additional approval. Enter no credentials here.</p>
  <form onSubmit={e=>{e.preventDefault();void prepare()}}>
   <label><input type="checkbox" checked={createAgent} onChange={e=>setCreateAgent(e.target.checked)} disabled={busy}/> Enroll new dedicated test agent</label><br/>
   {!createAgent&&<label>Enrolled agent UUID <input required value={agent} onChange={e=>setAgent(e.target.value)} disabled={busy}/></label>}<br/>
   <label>Account reference UUID <input required value={account} onChange={e=>setAccount(e.target.value)} disabled={busy}/></label>
   <button type="button" onClick={()=>setAccount(crypto.randomUUID())} disabled={busy}>New account reference</button><br/>
   <label>Exact HTTPS login page <input required type="url" value={url} onChange={e=>setUrl(e.target.value)} disabled={busy}/></label><br/>
   <label>Task (no credentials) <input required maxLength={512} value={task} onChange={e=>setTask(e.target.value)} disabled={busy}/></label><br/>
   <label>Exact same-origin authentication POST paths (one per line; blank means none) <textarea value={paths} onChange={e=>setPaths(e.target.value)} disabled={busy}/></label><br/>
   <label><input type="checkbox" checked={google} onChange={e=>setGoogle(e.target.checked)} disabled={busy}/> Include Google sign-in and its CAPTCHA in the same approval (24 provider POSTs maximum; DistroKid additionally requests its two exact OAuth intermediary GET/HEAD endpoints)</label><br/>
   <label>Maximum POST submissions <input type="number" min={1} max={16} value={budget} onChange={e=>setBudget(e.target.value)} disabled={busy}/></label><br/>
   <label><input type="checkbox" checked={readAfter} onChange={e=>setReadAfter(e.target.checked)} disabled={busy}/> Allow authenticated reads after independent verification</label><br/>
   <button disabled={busy||!workspaceId||(!createAgent&&!uuid.test(agent))||!uuid.test(account)}>Prepare read-only browser and request sign-in</button>
  </form><p role="status">{notice}</p>
 </details>;
}
