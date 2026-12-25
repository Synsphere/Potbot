# Read-only immutable image transition planning

The current workspace lease ledger binds one immutable image digest per
workspace. A same-workspace companion using a second rootfs cannot reuse that
ledger image pin or grant. Do not overlay a signed rootfs, copy a worker into
the current image, or bypass the exact image/qualification checks.

The operator can run `python -m potbot.tools.image_transition_plan` inside the
native Linux controller with administrator access to the existing root-owned
selection and exact manifest. Pass the requested variant, actual published
source commit and digest, actual compressed image bytes from a verified
registry manifest, free bytes on the **host drive backing the WSL VHD**,
active queue count and existing Cog grant revision count. These are advisory
planning inputs and not an approval or signature. The command is read-only
and does not initialize, expire or reconcile a lease. It reports the current
image/selection agreement and revision, held rows, conservative disk staging
estimate and rollback/admission steps. No successful plan authorizes activation.

The main workspace inspection confirmed an exact existing system image pin,
no active/indeterminate lease or queued job, and two existing grant revisions.
The proposed independently signed StemLab metadata image has a different
immutable digest. The host backing volume had only about 1.3 GiB available;
the compressed image is 0.514 GiB, and conservative staging plus reserve
requires about 5.05 GiB. The actual unpacked size is not yet known. Therefore
the read-only plan correctly blocked staging. Nothing was downloaded,
reimaged, granted, or restarted by the planner.

If the operator later approves a transition and adequate disk is measured,
retain the existing rootfs and selection for rollback; first stage and
independently verify candidate signature and host qualification without
removing the old image. Re-check the actual queue and held/indeterminate
leases and the observed image revision, review all existing grant installation
identities against the candidate, and only then use the existing guarded
image revision CAS and supported owned-service restart. Rollback uses the
same independently qualified image-pin CAS and idle-workspace checks.
The separate native Cog profile/agent/task/read grant remains required.

If planning reports held leases, the `held_lease_kinds` and
`lease_recovery_paths` fields distinguish Xpra application leases from all
other held operations, without exposing operation names or bearer tokens.
They are directions for an independent operator review, not recovery authority.
For Xpra, first verify no unrelated jobs or apps will be interrupted and obtain
approval for the normal Potbot stop/start. The Windows launcher records whether
the owned managed WSL distribution has actually stopped. On the next start,
the existing Linux recovery checks the stop/boot proof and quiescence of worker
and privileged launcher cgroups before a durable private recovery receipt and
exact lease CAS. It does not certify the interrupted audit or replay a browser
action. Non-Xpra operations require their own operator reconciliation; never
assume a restart clears them. Re-run this read-only planner after recovery.
The reported estimated disk headroom is not a measured extraction guarantee.
