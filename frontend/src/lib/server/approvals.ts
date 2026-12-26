import { createHash } from "node:crypto";
import { browserApproval, standingBrowserApproval, revokedBrowserApproval, type BrowserApproval, type StandingBrowserApproval } from "../browser-approvals.ts";
import { privateSignInApproval,type PrivateSignInApproval } from "../browser-approvals.ts";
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
  let privateSignIns: PrivateSignInApproval[] = [];
  const unavailable: string[] = [];
  const bridge = xpraBridgeConfigForWorkspace(config.workspaceId);
  await Promise.all([ (async () => {
    try {
      if (!bridge) throw Error();
      const r = await fetch(`${bridge.base}/v1/xpra/browser-approvals`, {headers:{Authorization:`Bearer ${bridge.secret}`}, redirect:"error",cache:"no-store",signal:AbortSignal.timeout(7000)});
      if (!r.ok) throw Error();
      const raw = await workbenchJSON(r, 65536) as {workspaceId?:unknown;items?:unknown;standing?:unknown;privateSignIns?:unknown};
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
    const refs=[...browsers.map(x=>`browser:${x.id}:${x.revision}`),...privateSignIns.filter(x=>x.state==="pending").map(x=>`signin:${x.id}:${x.revision}`),...tools.map(x=>`tool:${x.id}:${x.revision}`)].sort();
    return Response.json({schema:"potbot.approval-notices/v1",count:refs.length,browserCount:browsers.length+privateSignIns.filter(x=>x.state==="pending").length,toolCount:tools.length,
      fingerprint:createHash("sha256").update(JSON.stringify(refs)).digest("hex"),complete:unavailable.length===0},{headers});
  }
  return Response.json({workspaceId:config.workspaceId,browsers,tools,standing,privateSignIns,unavailable},{headers});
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
  if(Object.keys(data).sort().join(",")!=="confirm,decision,revision"||data.confirm!==true||!Number.isSafeInteger(data.revision)||Number(data.revision)<0||!["approve","approve_always","decline","revoke","signin_approve","signin_decline","signin_revoke","signin_open"].includes(String(data.decision)))return safeError("Explicit exact approval required.",400);
  try {
    const grant=await upstream(config,"/v1/ui/setup/browser-approval-proof",{method:"POST",headers:{Origin:operator.publicOrigin,"X-Potbot-Setup-Token":setup,"Content-Type":"application/json"},body:JSON.stringify({id,...data})},10000);
    if(!grant.ok)return safeError("Host operator authorization refused before the decision.",grant.status===403?403:503);
    const proof=await workbenchJSON(grant,4096) as {workspaceId?:unknown;issued?:unknown;proof?:unknown};
    if(proof.workspaceId!==bridge.workspaceId||!Number.isSafeInteger(proof.issued)||typeof proof.proof!=="string"||!/^[a-f0-9]{64}$/.test(proof.proof))return safeError("Invalid host approval proof; no decision sent.",502);
    const r=await fetch(`${bridge.base}/v1/xpra/browser-approvals/${id}`,{method:"POST",redirect:"error",cache:"no-store",signal:AbortSignal.timeout(175000),headers:{Authorization:`Bearer ${bridge.secret}`,Origin:operator.publicOrigin,"X-Potbot-Approval-Time":String(proof.issued),"X-Potbot-Approval-Proof":proof.proof,"Content-Type":"application/json"},body:JSON.stringify(data)});
    if(r.status===403)return safeError("Operator setup authorization refused before the decision. The request remains pending; check credential service health.",403);
    if(!r.ok)return safeError("Decision unavailable or indeterminate; refresh without retrying.",r.status===409?409:503);
    const result=await workbenchJSON(r,4096) as {workspaceId?:unknown;result?:unknown};
    if(result.workspaceId!==bridge.workspaceId)return safeError("Invalid approval receipt; refresh.",502);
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
