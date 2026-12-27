import {potbotConfigForRequest,upstream} from "./potbot.ts";
import {xpraBridgeConfigForWorkspace} from "./xpra.ts";
import {boundedJSON,requireOperator,safeError,validOrigin} from "./security.ts";
import {nativeOwnerApproval} from "../browser-approvals.ts";
import {workbenchJSON} from "./operation-workbench.ts";

export async function prepareNativeOwnerSignIn(request: Request): Promise<Response> {
  const operator=requireOperator(request); if(operator instanceof Response)return operator;
  if(!validOrigin(request,operator)||new URL(request.url).search||!/^http:\/\/(127\.0\.0\.1|localhost):[0-9]{1,5}$/.test(operator.publicOrigin))
    return safeError("Explicit local native owner setup required.",403);
  const config=potbotConfigForRequest(request),bridge=config&&xpraBridgeConfigForWorkspace(config.workspaceId);
  const setup=process.env.POTBOT_UI_SETUP_TOKEN;
  if(!config||!bridge||!setup||!/^[!-~]{32,4096}$/.test(setup))return safeError("Native owner setup unavailable.",503);
  let raw:unknown;
  try{raw=await boundedJSON(request,4096)}catch{return safeError("Invalid native owner setup.",400)}
  if(!raw||typeof raw!=="object"||Array.isArray(raw))return safeError("Invalid native owner setup.",400);
  const body=raw as Record<string,unknown>;
  if(Object.keys(body).sort().join(",")!=="accountId,confirm,hosts,primaryHost,principalId,sessionId,taskSha256,url,workspaceId"||
    body.confirm!==true||body.workspaceId!==config.workspaceId||typeof body.sessionId!=="string"||
    !/^[a-f0-9]{32}$/.test(body.sessionId)||typeof body.accountId!=="string"||typeof body.principalId!=="string"||
    typeof body.taskSha256!=="string"||typeof body.primaryHost!=="string"||typeof body.url!=="string"||
    !Array.isArray(body.hosts))return safeError("Explicit exact native owner setup required.",400);
  try{
    const payload=JSON.stringify(body);
    const grant=await upstream(config,"/v1/ui/setup/native-owner-prepare-proof",{method:"POST",
      headers:{Origin:operator.publicOrigin,"X-Potbot-Setup-Token":setup,"Content-Type":"application/json"},body:payload},10000);
    if(!grant.ok)return safeError("Host refused native owner preparation.",grant.status===403?403:503);
    const proof=await workbenchJSON(grant,4096) as {workspaceId?:unknown;issued?:unknown;proof?:unknown};
    if(proof.workspaceId!==bridge.workspaceId||!Number.isSafeInteger(proof.issued)||typeof proof.proof!=="string"||!/^[a-f0-9]{64}$/.test(proof.proof))
      return safeError("Invalid host preparation proof; no request sent.",502);
    const response=await fetch(`${bridge.base}/v1/xpra/native-owner-approvals/prepare`,{method:"POST",redirect:"error",cache:"no-store",
      signal:AbortSignal.timeout(10000),headers:{Authorization:`Bearer ${bridge.secret}`,Origin:operator.publicOrigin,
      "X-Potbot-Approval-Time":String(proof.issued),"X-Potbot-Approval-Proof":proof.proof,"Content-Type":"application/json"},body:payload});
    if(!response.ok)return safeError("Native owner preparation rejected or indeterminate; do not replay.",response.status===403?403:409);
    const result=await workbenchJSON(response,16384) as {workspaceId?:unknown;result?:unknown};
    const row=nativeOwnerApproval(result.result,bridge.workspaceId);
    if(result.workspaceId!==bridge.workspaceId||!row||row.state!=="pending"||row.revision!==0||row.sessionId!==body.sessionId||
      row.accountId!==body.accountId||row.taskSha256!==body.taskSha256||row.primaryHost!==body.primaryHost||
      JSON.stringify(row.hosts)!==JSON.stringify(body.hosts))return safeError("Native owner preparation receipt invalid; refresh.",502);
    return Response.json(row,{headers:{"Cache-Control":"private, no-store"}});
  }catch{return safeError("Native owner preparation outcome uncertain; do not replay.",503)}
}
