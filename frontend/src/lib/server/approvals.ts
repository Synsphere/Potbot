import { createHash } from "node:crypto";
import { browserApproval, standingBrowserApproval, revokedBrowserApproval, type BrowserApproval, type StandingBrowserApproval } from "../browser-approvals.ts";
import { privateSignInApproval,type PrivateSignInApproval,nativeOwnerApproval,type NativeOwnerApproval } from "../browser-approvals.ts";
import { upgradeListing, type UpgradeRecord } from "../tool-upgrades.ts";
import { potbotConfigForRequest, upstream } from "./potbot.ts";
import { xpraBridgeConfigForWorkspace } from "./xpra.ts";
import { boundedJSON, requireOperator, safeError, validOrigin } from "./security.ts";
import { workbenchJSON } from "./operation-workbench.ts";

const headers = { "Cache-Control": "private, no-store" };
export async function approvalInbox(request: Request, noticesOnly = false): Promise<Response> {
  const operator = requireOperator(request); if (operator instanceof Response) return operator;
  if (new URL(request.url).search) return safeError("Unexpected approval query.", 400);
  const config = potbotConfigForRequest(request); if (!config) return safeError("Select an authorized workspace.", 503);
  let browsers: BrowserApproval[] = [], tools: UpgradeRecord[] = [], standing: StandingBrowserApproval[] = [];
  let privateSignIns: PrivateSignInApproval[] = [], nativeOwnerSignIns:NativeOwnerApproval[]=[];
  const unavailable: string[] = [];
  const bridge = xpraBridgeConfigForWorkspace(config.workspaceId);
  await Promise.all([ (async () => {
    try {
      if (!bridge) throw Error();
      const r = await fetch(`${bridge.base}/v1/xpra/browser-approvals`, {headers:{Authorization:`Bearer ${bridge.secret}`}, redirect:"error",cache:"no-store",signal:AbortSignal.timeout(7000)});
      if (!r.ok) throw Error();
      const raw = await workbenchJSON(r, 65536) as {workspaceId?:unknown;items?:unknown;standing?:unknown;privateSignIns?:unknown;nativeOwnerSignIns?:unknown};
      if (raw.workspaceId !== config.workspaceId || !Array.isArray(raw.items) || raw.items.length>128) throw Error();
      const rows = raw.items.map(browserApproval); if (rows.some(x=>!x || x.state!=="pending")) throw Error();
      browsers = rows as BrowserApproval[];
      if(raw.standing!==undefined){
        if(!Array.isArray(raw.standing)||raw.standing.length>32)throw Error();
        const parsed=raw.standing.map(standingBrowserApproval);
        if(parsed.some(x=>!x))throw Error();
        standing=parsed as StandingBrowserApproval[];
      }
      if(raw.privateSignIns!==undefined){
        if(!Array.isArray(raw.privateSignIns)||raw.privateSignIns.length>64)throw Error();
        const parsed=raw.privateSignIns.map(privateSignInApproval);
        if(parsed.some(x=>!x))throw Error();
        privateSignIns=parsed as PrivateSignInApproval[];
      }
      if(raw.nativeOwnerSignIns!==undefined){
        if(!Array.isArray(raw.nativeOwnerSignIns)||raw.nativeOwnerSignIns.length>64)throw Error();
        const parsed=raw.nativeOwnerSignIns.map(x=>nativeOwnerApproval(x,config.workspaceId));
        if(parsed.some(x=>!x||!['pending','activating','active'].includes(x.state)))throw Error();
        nativeOwnerSignIns=parsed as NativeOwnerApproval[];
      }
    } catch { unavailable.push("browser"); }
  })(), (async () => {
    try {
      const r=await upstream(config,"/v1/ui/tools/upgrades",{},7000); if(!r.ok)throw Error();
      const x=upgradeListing(await workbenchJSON(r,65536),config.workspaceId); if(!x)throw Error();
      tools=x.items.filter(row=>row.state==="awaiting_approval");
    } catch { unavailable.push("tools"); }
  })() ]);
  if (noticesOnly) {
    // Tray receives aggregate metadata only. No action URLs or setup token.
    const refs=[...browsers.map(x=>`browser:${x.id}:${x.revision}`),...privateSignIns.filter(x=>x.state==="pending").map(x=>`signin:${x.id}:${x.revision}`),...nativeOwnerSignIns.filter(x=>x.state==="pending").map(x=>`native-owner:${x.id}:${x.revision}`),...tools.map(x=>`tool:${x.id}:${x.revision}`)].sort();
    return Response.json({schema:"potbot.approval-notices/v1",count:refs.length,browserCount:browsers.length+privateSignIns.filter(x=>x.state==="pending").length+nativeOwnerSignIns.filter(x=>x.state==="pending").length,toolCount:tools.length,
      fingerprint:createHash("sha256").update(JSON.stringify(refs)).digest("hex"),complete:unavailable.length===0},{headers});
  }
  return Response.json({workspaceId:config.workspaceId,browsers,tools,standing,privateSignIns,nativeOwnerSignIns,unavailable},{headers});
}
export async function decideBrowserApproval(request: Request, id: string): Promise<Response> {
  const operator=requireOperator(request);if(operator instanceof Response)return operator;
  if(!validOrigin(request,operator)||new URL(request.url).search||!/^[a-f0-9]{32}$/.test(id))return safeError("Untrusted approval decision.",403);
  const config=potbotConfigForRequest(request);const bridge=config&&xpraBridgeConfigForWorkspace(config.workspaceId);
  const setup=process.env.POTBOT_UI_SETUP_TOKEN;
  if(!config||!bridge||!setup||!/^[!-~]{32,4096}$/.test(setup))return safeError("Operator setup permission unavailable.",503);
  let raw:unknown;try{raw=await boundedJSON(request,1024)}catch{return safeError("Invalid decision.",400)}
  if(!raw||typeof raw!=="object"||Array.isArray(raw))return safeError("Invalid decision.",400);
  const data=raw as Record<string,unknown>;
  const nativeViewer=data.decision==="open-native-owner";
  const native=nativeViewer||["approve-opaque-host-scope","decline-native-owner","revoke-native-owner"].includes(String(data.decision));
  const fields=native?"confirm,decision,revision,scopeSha256":"confirm,decision,revision";
  if(Object.keys(data).sort().join(",")!==fields||data.confirm!==true||typeof data.decision!=="string"||!Number.isSafeInteger(data.revision)||Number(data.revision)<0||
    (native?(typeof data.scopeSha256!=="string"||!/^[a-f0-9]{64}$/.test(data.scopeSha256)):![ "approve","approve_always","decline","revoke","signin_approve","signin_decline","signin_revoke","signin_open"].includes(data.decision)))return safeError("Explicit exact approval required.",400);
  try {
    if(nativeViewer){const endpoint=new URL(bridge.publicWs);if(endpoint.protocol!=="ws:"||endpoint.hostname!=="127.0.0.1")return safeError("Native owner viewer requires local desktop transport.",403);}
    const grant=await upstream(config,nativeViewer?"/v1/ui/setup/native-owner-viewer-proof":native?"/v1/ui/setup/native-owner-approval-proof":"/v1/ui/setup/browser-approval-proof",{method:"POST",headers:{Origin:operator.publicOrigin,"X-Potbot-Setup-Token":setup,"Content-Type":"application/json"},body:JSON.stringify({id,...data})},10000);
    if(!grant.ok)return safeError("Host operator authorization refused before the decision.",grant.status===403?403:503);
    const proof=await workbenchJSON(grant,4096) as {workspaceId?:unknown;issued?:unknown;proof?:unknown;nonce?:unknown};
    if(proof.workspaceId!==bridge.workspaceId||!Number.isSafeInteger(proof.issued)||typeof proof.proof!=="string"||!/^[a-f0-9]{64}$/.test(proof.proof))return safeError("Invalid host approval proof; no decision sent.",502);
    if(nativeViewer&&(typeof proof.nonce!=="string"||!/^[a-f0-9]{32}$/.test(proof.nonce)))return safeError("Invalid native viewer proof; no ticket issued.",502);
    const proofHeaders:Record<string,string>=nativeViewer?
      {"X-Potbot-Viewer-Time":String(proof.issued),"X-Potbot-Viewer-Proof":proof.proof,"X-Potbot-Viewer-Nonce":String(proof.nonce)}:
      {"X-Potbot-Approval-Time":String(proof.issued),"X-Potbot-Approval-Proof":proof.proof};
    const r=await fetch(`${bridge.base}/v1/xpra/${nativeViewer?"native-owner-viewers":native?"native-owner-approvals":"browser-approvals"}/${id}`,{method:"POST",redirect:"error",cache:"no-store",signal:AbortSignal.timeout(175000),headers:{Authorization:`Bearer ${bridge.secret}`,Origin:operator.publicOrigin,...proofHeaders,"Content-Type":"application/json"},body:JSON.stringify(data)});
    if(r.status===403)return safeError("Operator setup authorization refused before the decision. The request remains pending; check credential service health.",403);
    if(!r.ok)return safeError("Decision unavailable or indeterminate; refresh without retrying.",r.status===409?409:503);
    if(nativeViewer){
      const t=await workbenchJSON(r,4096) as Record<string,unknown>;
      if(!t||t.approvalId!==id||t.workspaceId!==bridge.workspaceId||t.revision!==data.revision||
        t.scopeSha256!==data.scopeSha256||t.ownerControl!==true||t.expiresInSeconds!==30||
        t.transport!=="xpra-native-binary"||typeof t.ticket!=="string"||!/^[A-Za-z0-9_-]{43}$/.test(t.ticket))
        return safeError("Invalid native owner viewer receipt; do not replay.",502);
      const ws=new URL(bridge.publicWs);ws.pathname="/v1/xpra/native-owner/ws";ws.searchParams.set("ticket",t.ticket);
      return Response.json({approvalId:id,workspaceId:bridge.workspaceId,revision:t.revision,scopeSha256:t.scopeSha256,wsUrl:ws.toString(),ownerControl:true},{headers});
    }
    const result=await workbenchJSON(r,native?16384:4096) as {workspaceId?:unknown;result?:unknown};
    if(result.workspaceId!==bridge.workspaceId)return safeError("Invalid approval receipt; refresh.",502);
    if(native){
      const row=nativeOwnerApproval(result.result,bridge.workspaceId);
      const state=data.decision==="approve-opaque-host-scope"?"active":data.decision==="decline-native-owner"?"declined":"revoked";
      if(!row||row.id!==id||row.scopeSha256!==data.scopeSha256||row.state!==state||row.revision!==Number(data.revision)+1)return safeError("Invalid native owner approval receipt; refresh.",502);
      return Response.json(row,{headers});
    }
    if(data.decision==="signin_open"){
      const t=result.result as Record<string,unknown>|null;
      if(!t||t.approvalId!==id||t.workspaceId!==bridge.workspaceId||t.revision!==Number(data.revision)+1||
        t.privateSignIn!==true||typeof t.viewOnly!=="boolean"||t.expiresInSeconds!==30||t.transport!=="xpra-native-binary"||
        typeof t.ticket!=="string"||!/^[A-Za-z0-9_-]{43}$/.test(t.ticket)||
        typeof t.inputToken!=="string"||!/^[A-Za-z0-9_-]{43}$/.test(t.inputToken))return safeError("Invalid private window receipt.",502);
      const ws=new URL(bridge.publicWs);ws.pathname="/v1/xpra/agent/ws";ws.searchParams.set("ticket",t.ticket);
      return Response.json({approvalId:id,workspaceId:bridge.workspaceId,agentId:t.agentId,sessionId:t.sessionId,
        origin:t.origin,revision:t.revision,wsUrl:ws.toString(),inputToken:t.inputToken,ownerControl:!t.viewOnly},{headers});
    }
    if(String(data.decision).startsWith("signin_")){
      const row=privateSignInApproval(result.result);
      const state=data.decision==="signin_approve"?"active":data.decision==="signin_decline"?"declined":"revoked";
      if(!row||row.id!==id||row.state!==state||row.revision<=Number(data.revision))return safeError("Invalid private sign-in receipt; refresh.",502);
      return Response.json(row,{headers});
    }
    if(data.decision==="revoke"){
      if(!revokedBrowserApproval(result.result,id,Number(data.revision)))return safeError("Invalid revocation receipt; refresh.",502);
      return Response.json(result.result,{headers});
    }
    const row=browserApproval(result.result);
    if(!row||row.id!==id||row.state!==(data.decision==="decline"?"declined":"approved")||row.revision<=Number(data.revision))return safeError("Invalid approval receipt; refresh.",502);
    return Response.json(row,{headers});
  }catch{return safeError("Decision outcome unavailable; do not repeat it automatically.",503)}
}
