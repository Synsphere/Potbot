# Home research: one-use approved public citations

This follow-up to scoped Home browser routing reuses the existing research
owner. It does not duplicate external retrieval, transport, search providers,
worker admission, research source extraction, citation building, budget
accounting or the Home graph. Ordinary Home, the existing browser scope and
global hosted disclosure defaults are unchanged.

## Operator workflow

1. In the normal Research Workbench, choose the task/need/repository context,
   approved public source/search route and exact existing external research
   policy. Admit and queue the real external research action through its
   existing operator setup and disclosure confirmation. Follow the retained
   result until the existing owner verifies the signed receipts, source and
   extraction bytes, and settled usage. No new web downloader is installed.
2. Review a short exact citation from the completed result using the existing
   source/citation endpoints. The exact URL must be a public HTTPS URL without
   credentials, query, fragment, local/private address or redirect. Select a
   precise UTF-8 byte range and check the returned citation hash, raw digest,
   native research receipt digest, and quote hash. This profile allows 1–3
   reviewed citations, no more than 25 total quoted words per source URL and
   at most 1024 bytes per citation. A freshness-constrained research query
   also needs a known source-reported publication time within its allowance.
3. Explicitly approve the one exact public/synthetic Home task, every chosen
   quote/URL and zero-cost hosted role/model/difficulty/configuration. Use
   authenticated operator POST /v1/ui/research/home-grants with existing
   bearer, exact origin, expected principal, separate setup token and stable
   idempotency key. Body schema potbot-public-home-research-grant/v1 includes
   confirm true; grant_id, workspace_id, principal_id, task_sha256 (canonical
   Home user packet including USER: prefix), expires_unix (at most five
   minutes), citations and route_scope. Each citation has alias S1–S3, spec
   (the existing literal citation spec), url, raw_sha256, receipt_sha256
   and citation_sha256. The existing public Home route scope uses purpose
   research_public_citations and citation_grants_sha256 over canonical
   ordered citation descriptors; exact provider rules, output bound and
   invocation cap are unchanged. This grant authorizes no future task,
   provider or private evidence.
4. Send the marked single user turn in a new empty durable Home chat using
   the already implemented scoped BFF. It selects the exact current research
   grant rather than browser grant. Only the specific approved citation
   tool is registered. Existing externally retrieved evidence is re-audited
   before projection; no source is fetched again. The graph receives only
   opaque public alias, literal reviewed quote, public source URL and
   publication/retrieval time, not research run, artifact, workspace, task,
   repository, credentials, arbitrary DOM or unreviewed source text.
5. A synthesizer must cite only aliases actually returned by the registered
   tool; unknown/malformed aliases, citation-free output, model-written
   URLs, changed/expired grant and unavailable evidence fail closed. Links
   are rendered from the accepted host projection, never reconstructed or
   invented by the model. Actual terminal identity, stop and usage remain
   exact. Intermediate unverified model content is not independently
   published; the validated synthesized result passes through the existing
   durable chat settlement before SSE DONE. Citation identity/provenance
   is verified, not automatic proof of every semantic assertion or source
   truth.

## Limits and testing

The existing Research Workbench must be configured and separately authorized
before actual retrieval. This branch cannot silently create provider
credentials or a live source policy. The scoped route still requires exact
current live qualification and explicit free-account confirmation for actual
reasoning, evaluation and synthesis model nodes, plus research specialization
if a model investigator is invoked; no local GPU fallback during render.
Offline model results cannot be promoted automatically.

112 Python tests passed in canonical pytest importlib mode, comprising the
existing scoped router regressions, new research grant/HTTP/graph tests and
existing citation/workbench boundary tests. The existing PDF fixture helper
was importable; two unrelated Linux-only PDF fixture tests fail on Windows
when collected separately (read-only unlink and POSIX absolute path), so
the focused run excludes collection of that helper module. Three actual Node
BFF tests passed, including verified research citation output settled in
the durable Home session, and failed research returning indeterminate without
a successful stream or invented links. Ruff passes.

Added a real Linux/PostgreSQL integration fixture using the existing external
research worker's synthetic HTTP sources, actual signed receipts, raw source
and extraction audit, operator grant, exact citation and one-shot projection;
not run locally because WSL/renderer resources are reserved. No external
HTTP or hosted model calls were made in this draft. No real Home startup
or live model qualification is claimed. The separate namespace import repair
for #152 must be merged before this branch so that canonical CI can collect
the unchanged existing router tests.
