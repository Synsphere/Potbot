# Approved read-only browser navigation redirects

A live Google Accounts approval launched correctly and its initial HTTPS
request returned a redirect. The browser command then fenced while its
complete audit retired cleanly (392 of 392 kernel exit records). A retained
audit showed one brokered CONNECT to accounts.google.com and redirect markers
on that same host. Playwright documents that a route handler is invoked only
for the first URL of a redirect.

Explicit top-level read-only navigation now mediates redirects through
the existing approved HTTPS broker. The interceptor may substitute an inert,
noncached and internally marked placeholder only for the current controlled
page's exact top-level GET navigation. The command checks the placeholder
response, validates the target's HTTPS origin, and starts a fresh browser
navigation for the next hop. Each new URL is checked again by the existing
broker, and the final browser address is the actual final URL. The command
has a shared eight-second deadline and a four-hop limit, detects loops and
never retries an uncertain mutation. Unbound subresource redirects and
cross-origin targets fail closed; no direct Chromium network access,
cookie forwarding, POST, credential handling, or verification bypass is
enabled. A separate login authorization and native credential handoff
are still required for actual authentication.

Reference: https://playwright.dev/python/docs/api/class-page#page-route

The rendered-worker receipt now requires all six named cases for each of
the four pinned browser profiles, including the brokered redirect test.
The checker rejects missing, duplicate or substituted cases, and a unit
check compares the explicit allowlist with the actual test definitions.
