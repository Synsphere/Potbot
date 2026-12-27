# Native owner renderer proof, disposable X11 fixtures (27 December 2026)

These experiments used the previously signed Chromium rootfs
`f0348c40030bfb0d8f97d349b5bd3ee1ded0810f05cd615851bc5c8d63814b08`
and a hash-checked overlay of synthetic fixture code. They issued **zero
external requests** and used unique private displays, no actual user account,
and no Chromium sandbox-disable flags.

| Fixture | Outcome |
| --- | --- |
| 01:23 independent Xvfb baseline | Chromium window started; first process classifier found no renderer. |
| 01:25 headless static document | Synthetic DOM marker rendered; worker exited before its long-running GUI startup receipt. |
| 01:26 Xvfb software graphics | Captured visible Chromium New Tab, not the intended sandbox-status page. Initial role classifier still missed children. |
| 01:28 Xpra + dedicated cgroup + software graphics | Cgroup accounting discovered unclassified Chromium processes. |
| 01:29 Xvfb + corrected process classifier + software graphics | Every observed renderer passed nested user/PID/net, additional seccomp and zero effective capabilities, with no unavailable metadata. |
| 01:30 Xpra + corrected process classifier + software graphics | Same renderer kernel checks passed; screenshot capture alone is not page validation. |
| 01:31 normal Xpra browser recipe | **Fixture exit 0**: native process, window, renderer, zygote and GPU process observed; all renderer kernel checks passed. No software graphics override or synthetic page/diagnostic interception. |

The false-negative renderer finding was caused at least in part by overly
narrow argv[0] process-role detection. The corrected fixture recognizes
coalesced Chromium process titles and checks every observed live renderer
against the single browser baseline, while rejecting unknown live Chromium
roles, ambiguous metadata, and sandbox-disable flags. Dedicated cgroup
accounting is fixture-only: every group is unique, bounded to 2 GiB resident,
zero swap and 512 tasks, and verified empty/removed after dispatch. The last
four cgroup test launch receipts independently reported zero remaining
fixture cgroups; worker exit -15 is the intentional teardown.

The included PNG is the generic rendered New Tab from 01:26 (1,050 × 780,
17,488 bytes, SHA-256
`d9f6a1d9d6f89c849dbfc60cfed1392c4d311e651a4c3670525f78db4339d1a6`).
No sign-in page or account was involved.

**Not a production qualification:** even the successful ordinary Xpra test
used staged fixture code on an older signed image. It did not exercise an
authorized user viewer, the exact immutable new worker image, production
join helper, authenticated real sign-in, account verification or session
handoff. Do not mint a production qualification or alter live routing from
these receipts. The next acceptance stage must bind the exact signed image
and recipe to the root-owned scoped display/viewer and retirement proof.
