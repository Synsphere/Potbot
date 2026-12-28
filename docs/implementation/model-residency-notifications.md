# Model residency progress notifications

The shared VibeFlow CUE tray is the notification surface for Potbot; there is no
separate placement tray. The placement coordinator may inject
`potbot.vibeflow.notify_model_residency` as its metadata-only observer. An
operation has a fresh opaque ID assigned to its exact durable placement
intent, actual registered model tag, device (CPU/GPU) and load/unload direction.
Report started after durable intent, completed only after the placement
receipt/residency check is verified and persisted, or uncertain if the outcome
cannot be established. Never notify completion from an unverified response.
Failed and cancelled are terminal states for operations whose outcomes are
known. A notification is not an approval or evidence that placement succeeded.

Ollama currently provides no granular placement measurement. Pass null progress
for these operations; the new shared tray displays an indeterminate progress
bar. If a future backend provides measured progress, pass the actual percent
and an increasing explicit revision for each running update and final state.
Do not invent a timeline or force 100% merely because an operation ends.

Potbot sends schema-1 CUE details, not prompts, credentials, store paths, raw
exception strings or authorization data. A lost notification never changes
placement outcome or retries execution. Existing pinned VibeFlow releases
accept the metadata as ordinary CUE observations. The reusable progress card,
operation snapshot and in-place update capability require the reviewed shared
VibeFlow progress release. Do not point the dependency at a moving checkout or
claim deployment until the exact package has been released and verified, the
dependency lock updated, and the account-wide tray restarted.

IPC remains best effort. If a terminal event is lost, the last observed running
status is not proof of continued work or success. Use the residency manager's
durable placement receipts for authoritative state.
