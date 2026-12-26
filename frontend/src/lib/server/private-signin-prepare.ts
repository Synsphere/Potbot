import {potbotConfigForRequest,upstream} from "./potbot.ts";
import {xpraBridgeConfigForWorkspace} from "./xpra.ts";
import {boundedJSON,requireOperator,safeError,validOrigin} from "./security.ts";
import {privateSignInApproval} from "../browser-approvals.ts";
import {workbenchJSON} from "./operation-workbench.ts";

export async function preparePrivateSignIn(request:Request):Promise<Response>{
 const operator=requireOperator(request);if(operator instanceof Response)return operator;
 if(!validOrigin(request,operator)||new URL(request.url).search)return safeError("Explicit local operator setup required.",403);
 const config=potbotConfigForRequest(request),bridge=config&&xpraBridgeConfigForWorkspace(config.workspaceId);
 const setup=process.env.POTBOT_UI_SETUP_TOKEN;
 if(!config||!bridge||!setup||!/^[!-~]{32,4096}$/.test(setup))return safeError("Operator setup unavailable.",503);
 let body:unknown;
 try{body=await boundedJSON(request,4096)}catch{return safeError("Invalid private sign-in setup.",400)}
 try{
  const payload=JSON.stringify(body);
  const grant=await upstream(config,"/v1/ui/setup/private-signin-proof",{method:"POST",
   headers:{Origin:operator.publicOrigin,"X-Potbot-Setup-Token":setup,"Content-Type":"application/json"},body:payload},10000);
  if(!grant.ok)return safeError("Host refused private sign-in setup before any browser launch.",grant.status===403?403:503);
  const proof=await workbenchJSON(grant,4096) as {workspaceId?:unknown;issued?:unknown;proof?:unknown};
  if(proof.workspaceId!==bridge.workspaceId||!Number.isSafeInteger(proof.issued)||typeof proof.proof!=="string"||!/^[a-f0-9]{64}$/.test(proof.proof))
   return safeError("Invalid host preparation proof; no browser launched.",502);
  const response=await fetch(`${bridge.base}/v1/xpra/private-signin/prepare`,{method:"POST",redirect:"error",cache:"no-store",
   signal:AbortSignal.timeout(175000),headers:{Authorization:`Bearer ${bridge.secret}`,Origin:operator.publicOrigin,
    "X-Potbot-Approval-Time":String(proof.issued),"X-Potbot-Approval-Proof":proof.proof,"Content-Type":"application/json"},body:payload});
  if(!response.ok)return safeError("Private browser preparation refused or indeterminate; refresh without retrying.",response.status===403?403:409);
  const raw=await workbenchJSON(response,4096) as {workspaceId?:unknown;result?:unknown};
  const row=privateSignInApproval(raw.result);
  if(raw.workspaceId!==bridge.workspaceId||!row||row.state!=="pending")return safeError("Private sign-in request receipt invalid.",502);
  return Response.json(row,{headers:{"Cache-Control":"private, no-store"}});
 }catch{return safeError("Private browser setup outcome uncertain; do not replay.",503)}
}
