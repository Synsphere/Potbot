import { potbotConfigForRequest } from "./potbot.ts";
import { xpraBridgeConfigForWorkspace } from "./xpra.ts";
import { boundedJSON, requireOperator, safeError, validOrigin } from "./security.ts";

export async function privateSignInInput(request:Request):Promise<Response>{
  const operator=requireOperator(request);if(operator instanceof Response)return operator;
  const token=request.headers.get("x-potbot-private-input");
  if(!validOrigin(request,operator)||new URL(request.url).search||!token||!/^[A-Za-z0-9_-]{43}$/.test(token))
    return safeError("Private operator input required.",403);
  const config=potbotConfigForRequest(request),bridge=config&&xpraBridgeConfigForWorkspace(config.workspaceId);
  if(!bridge)return safeError("Private input unavailable.",503);
  let data:unknown;
  try{data=await boundedJSON(request,2048)}catch{return safeError("Invalid private input.",400)}
  try{
    const r=await fetch(`${bridge.base}/v1/xpra/private-signin/input`,{
      method:"POST",redirect:"error",cache:"no-store",signal:AbortSignal.timeout(15000),
      headers:{Authorization:`Bearer ${bridge.secret}`,Origin:operator.publicOrigin,
        "X-Potbot-Private-Input":token,"Content-Type":"application/json"},body:JSON.stringify(data),
    });
    if(!r.ok)return safeError("Private input unavailable or indeterminate; do not replay.",409);
    const receipt=await r.json();
    if(receipt?.status!=="sent")return safeError("Private input outcome unconfirmed.",409);
    return Response.json({status:"sent"},{headers:{"Cache-Control":"private, no-store"}});
  }catch{return safeError("Private input outcome unconfirmed; do not repeat automatically.",503)}
}
