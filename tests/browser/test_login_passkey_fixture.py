"""Opt-in actual local WebAuthn login, virtual authenticator used ONLY in this test."""

from __future__ import annotations

import hashlib
import json
import os
import time
from uuid import uuid4

import pytest

from potbot.controller.browser_login import LoginGrant, LoginResolver
from potbot.domain.auth import WorkspaceContext

pytestmark = pytest.mark.skipif(
    os.environ.get("POTBOT_RUN_LOGIN_WEBAUTHN") != "1",
    reason="explicit synthetic WebAuthn acceptance not requested",
)
ORIGIN = "https://login.example.com"
HTML = """<!doctype html><button id=signin>Sign in with passkey</button><script>
const b64 = a => Array.from(new Uint8Array(a));
window.register = async () => {
 const c = await navigator.credentials.create({publicKey:{
 challenge:new Uint8Array(32).fill(1),rp:{id:'login.example.com',name:'Synthetic fixture'},
 user:{id:new Uint8Array([1,2,3]),name:'fixture',displayName:'Fixture'},
 pubKeyCredParams:[{type:'public-key',alg:-7}],
 authenticatorSelection:{residentKey:'required',userVerification:'required'},
 timeout:5000,attestation:'none'}});
 window.credential = c;
 return {id:b64(c.rawId),key:b64(c.response.getPublicKey())};
};
document.querySelector('#signin').addEventListener('click',async e=>{
 if(!e.isTrusted) return;
 try {
  const c=await navigator.credentials.get({publicKey:{challenge:new Uint8Array(32).fill(2),
   rpId:'login.example.com',userVerification:'required',timeout:5000,
   allowCredentials:[{id:window.credential.rawId,type:'public-key'}]}});
  window.assertion={id:b64(c.rawId),client:b64(c.response.clientDataJSON),
  auth:b64(c.response.authenticatorData),signature:b64(c.response.signature)};
 } catch(e) {window.assertion={error:e.name};}
});
</script>"""


def test_actual_virtual_passkey_is_tried_before_any_password_store():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True, args=["--disable-gpu", "--disable-background-networking"]
        )
        try:
            ctx = browser.new_context(service_workers="block")
            ctx.route(
                "**/*",
                lambda route: (
                    route.fulfill(status=200, content_type="text/html", body=HTML)
                    if route.request.url == ORIGIN + "/"
                    else route.abort()
                ),
            )
            page = ctx.new_page()
            page.goto(ORIGIN + "/")
            cdp = ctx.new_cdp_session(page)
            # Test-only virtual credential; NO production WebAuthn command or
            # user-verification bypass is granted by the login resolver.
            cdp.send("WebAuthn.enable")
            cdp.send(
                "WebAuthn.addVirtualAuthenticator",
                {
                    "options": {
                        "protocol": "ctap2",
                        "transport": "internal",
                        "hasResidentKey": True,
                        "hasUserVerification": True,
                        "isUserVerified": True,
                        "automaticPresenceSimulation": True,
                    }
                },
            )
            registered = page.evaluate("window.register()")
            events = []

            class NativeFixture:
                def probe(self, source, grant):
                    events.append(("probe", source))
                    assert grant.origin == ORIGIN
                    return "available" if source == "passkey" else "unsupported"

                def attempt(self, source, grant):
                    events.append(("attempt", source))
                    assert source == "passkey" and grant.origin == ORIGIN
                    page.get_by_role("button", name="Sign in with passkey", exact=True).click()
                    page.wait_for_function("window.assertion !== undefined")
                    received = page.evaluate("window.assertion")
                    assert received["id"] == registered["id"]
                    client = bytes(received["client"])
                    data = json.loads(client)
                    assert data["origin"] == ORIGIN and data["type"] == "webauthn.get"
                    import base64

                    assert base64.urlsafe_b64decode(data["challenge"] + "==") == bytes([2]) * 32
                    auth = bytes(received["auth"])
                    assert auth[:32] == hashlib.sha256(b"login.example.com").digest()
                    assert auth[32] & 0x05 == 0x05
                    # WebAuthn ES256 uses ASN.1 DER ECDSA. Convert the two
                    # integers to WebCrypto's fixed-width raw signature.
                    der = bytes(received["signature"])
                    assert len(der) >= 8 and der[0] == 0x30 and der[1] == len(der) - 2
                    offset = 2
                    parts = []
                    for _ in range(2):
                        assert der[offset] == 2
                        size = der[offset + 1]
                        value = der[offset + 2 : offset + 2 + size]
                        assert len(value) == size and 1 <= size <= 33 and not value[0] & 0x80
                        parts.append(int.from_bytes(value, "big").to_bytes(32, "big"))
                        offset += 2 + size
                    assert offset == len(der)
                    signed = auth + hashlib.sha256(client).digest()
                    assert page.evaluate(
                        """async ({key,signature,data}) => {
                         const k=await crypto.subtle.importKey('spki',new Uint8Array(key),
                                  {name:'ECDSA',namedCurve:'P-256'},false,['verify']);
                         return crypto.subtle.verify({name:'ECDSA',hash:'SHA-256'},k,
                                  new Uint8Array(signature),new Uint8Array(data));
                    }""",
                        {
                            "key": registered["key"],
                            "signature": list(b"".join(parts)),
                            "data": list(signed),
                        },
                    )
                    return "verified"

            actor = WorkspaceContext(uuid4(), uuid4())
            grant = LoginGrant(
                uuid4(),
                actor,
                "a" * 32,
                ORIGIN,
                uuid4(),
                "b" * 64,
                time.time() + 300,
                ("passkey", "browser_vault", "native_keystore"),
            )
            result = LoginResolver(connected=NativeFixture(), native=None).resolve(
                "login",
                grant,
                actor=actor,
                session=grant.session,
                task_sha256=grant.task_sha256,
                current_url=lambda: page.url,
                still_granted=lambda: True,
            )
            assert result.status == "verified" and result.attempted_source == "passkey"
            assert events == [("probe", "passkey"), ("attempt", "passkey")]
        finally:
            browser.close()
