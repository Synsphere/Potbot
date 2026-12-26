/** Public browser approval metadata; no bearer, cookie, URL path or raw request. */
export type BrowserApproval = { id: string; kind: "browser.readonly_https"; host: string; sessionId: string;
  expiresAt: number; revision: number; state: string; approvedSessionId: string | null; browserTtlSeconds: number };
const ID = /^[a-f0-9]{32}$/;
const HOST = /^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])$/;
const states = new Set(["pending", "launching", "declined", "approved", "expired", "indeterminate"]);
export function browserApproval(value: unknown): BrowserApproval | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const x = value as Record<string, unknown>;
  if (Object.keys(x).sort().join(",") !== "approvedSessionId,browserTtlSeconds,expiresAt,host,id,kind,revision,sessionId,state" ||
      typeof x.id !== "string" || !ID.test(x.id) || typeof x.sessionId !== "string" || !ID.test(x.sessionId) ||
      x.kind !== "browser.readonly_https" || typeof x.host !== "string" || !HOST.test(x.host) || !x.host.includes(".") ||
      !Number.isSafeInteger(x.expiresAt) || Number(x.expiresAt) < 0 || !Number.isSafeInteger(x.revision) || Number(x.revision) < 0 ||
      typeof x.state !== "string" || !states.has(x.state) || x.browserTtlSeconds !== 600 ||
      !(x.approvedSessionId === null || typeof x.approvedSessionId === "string" && ID.test(x.approvedSessionId))) return null;
  return x as BrowserApproval;
}

export type StandingBrowserApproval = { id: string; host: string; revision: number };
export function standingBrowserApproval(value: unknown): StandingBrowserApproval | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const x = value as Record<string, unknown>;
  if (Object.keys(x).sort().join(",") !== "host,id,revision" ||
      typeof x.id !== "string" || !ID.test(x.id) || typeof x.host !== "string" ||
      !HOST.test(x.host) || !x.host.includes(".") || x.revision !== 0) return null;
  return x as StandingBrowserApproval;
}
export function revokedBrowserApproval(value: unknown, id: string, revision: number): boolean {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const x = value as Record<string, unknown>;
  return Object.keys(x).sort().join(",") === "host,id,revision,state" &&
      x.id === id && x.state === "revoked" && x.revision === revision + 1 &&
      typeof x.host === "string" && HOST.test(x.host) && x.host.includes(".");
}


export type PrivateSignInApproval = {id:string;kind:"browser.private_signin";agentId:string;sessionId:string;
  origin:string;accountId:string;taskSha256:string;postPaths:string[];maxPosts:number;readAfterSignIn:boolean;
  expiresAt:number;state:string;revision:number;identityProvider?:"google-v1"|"distrokid-google-v1"};
export function privateSignInApproval(value:unknown):PrivateSignInApproval|null {
  if(!value||typeof value!=="object"||Array.isArray(value))return null;
  const x=value as Record<string,unknown>;
  const uuid=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
  const keys=Object.keys(x).sort().join(",");
  if(!["accountId,agentId,expiresAt,id,kind,maxPosts,origin,postPaths,readAfterSignIn,revision,sessionId,state,taskSha256","accountId,agentId,expiresAt,id,identityProvider,kind,maxPosts,origin,postPaths,readAfterSignIn,revision,sessionId,state,taskSha256"].includes(keys)||
    (x.identityProvider!==undefined&&x.identityProvider!=="google-v1"&&x.identityProvider!=="distrokid-google-v1")||
    (x.identityProvider==="distrokid-google-v1"&&x.origin!=="https://distrokid.com")||
    x.kind!=="browser.private_signin"||typeof x.id!=="string"||!ID.test(x.id)||
    typeof x.sessionId!=="string"||!ID.test(x.sessionId)||typeof x.agentId!=="string"||!uuid.test(x.agentId)||
    typeof x.accountId!=="string"||!uuid.test(x.accountId)||typeof x.taskSha256!=="string"||!/^[a-f0-9]{64}$/.test(x.taskSha256)||
    typeof x.origin!=="string"||!/^https:\/\/[a-z0-9.-]+$/.test(x.origin)||
    !Array.isArray(x.postPaths)||x.postPaths.length>16||x.postPaths.some(p=>typeof p!=="string"||!p.startsWith("/")||p.startsWith("//")||/[?#%\\\x00-\x20]/.test(p))||
    !Number.isSafeInteger(x.maxPosts)||Number(x.maxPosts)<0||Number(x.maxPosts)>16||
    typeof x.readAfterSignIn!=="boolean"||!Number.isSafeInteger(x.expiresAt)||Number(x.expiresAt)<0||
    !Number.isSafeInteger(x.revision)||Number(x.revision)<0||typeof x.state!=="string"||
    !["pending","activating","active","declined","revoked","expired","indeterminate"].includes(x.state))return null;
  return x as PrivateSignInApproval;
}

export type NativeOwnerApproval = {
  mode:"owner-native-connect-v1"; workspaceId:string; sessionId:string; accountId:string;
  taskSha256:string; primaryHost:string; hosts:string[]; tlsPort:443;
  ownerOnly:true; opaqueTls:true; pathAndMethodRestrictions:false; remember:false; agentAccess:false;
  expiresAt:number; id:string; scopeSha256:string; revision:number; state:string;
};
export function nativeOwnerApproval(value:unknown, workspace:string):NativeOwnerApproval|null {
  if(!value||typeof value!=="object"||Array.isArray(value))return null;
  const x=value as Record<string,unknown>;
  const uuid=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
  const sha=/^[a-f0-9]{64}$/;
  const host=(h:unknown):h is string=>typeof h==="string"&&HOST.test(h)&&h.includes(".")&&
    !/^[0-9.]+$/.test(h)&&h.split(".").every(p=>p.length>0&&p.length<=63&&!p.startsWith("-")&&!p.endsWith("-")&&!p.startsWith("xn--"));
  const keys="accountId,agentAccess,expiresAt,hosts,id,mode,opaqueTls,ownerOnly,pathAndMethodRestrictions,primaryHost,remember,revision,scopeSha256,sessionId,state,taskSha256,tlsPort,workspaceId";
  if(Object.keys(x).sort().join(",")!==keys||x.mode!=="owner-native-connect-v1"||
    x.workspaceId!==workspace||!uuid.test(workspace)||typeof x.accountId!=="string"||!uuid.test(x.accountId)||
    typeof x.id!=="string"||!ID.test(x.id)||typeof x.sessionId!=="string"||!ID.test(x.sessionId)||
    typeof x.taskSha256!=="string"||!sha.test(x.taskSha256)||typeof x.scopeSha256!=="string"||!sha.test(x.scopeSha256)||
    !host(x.primaryHost)||!Array.isArray(x.hosts)||!x.hosts.length||x.hosts.length>32||
    !x.hosts.every(host)||new Set(x.hosts).size!==x.hosts.length||!x.hosts.includes(x.primaryHost)||
    x.tlsPort!==443||x.ownerOnly!==true||x.opaqueTls!==true||x.pathAndMethodRestrictions!==false||
    x.remember!==false||x.agentAccess!==false||typeof x.expiresAt!=="number"||!Number.isFinite(x.expiresAt)||
    x.expiresAt<0||x.expiresAt>Number.MAX_SAFE_INTEGER||!Number.isSafeInteger(x.revision)||Number(x.revision)<0||
    !["pending","activating","active","declined","revoked","expired","indeterminate"].includes(String(x.state)))return null;
  return x as NativeOwnerApproval;
}
