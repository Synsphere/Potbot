# Explicit Dragon Qwen memory pressure setting

This is an opt-in operational resource policy, not a new model qualification
or a benchmark-policy change. It applies only to the exact packaged creator
Qwen profile (canonical profile SHA256
73b62d70057fe7aec7a8566a5343cddf4ea3ad97431a06eb0b525504319469e8)
on the Windows host named Dragon, with the exact already-verified GPU
identity, driver, native artifact, runtime and authenticated service
frontend owner proof. The explicit native-exclusive desktop layout is
required. No other profile, host, generic route or model inherits this option.

Configure the already selected native desktop service for its next start:

```powershell
potbot service home-creator-native --config C:\path\native-owner.json --exclusive --allow-qwen-dragon-memory-pressure
```

The ordinary policy is unchanged by default. To revoke the memory-pressure
option while keeping the exact native-exclusive layout, select the same
configuration again without the flag:

```powershell
potbot service home-creator-native --config C:\path\native-owner.json --exclusive
```

The opt-in omits only the conservative cold/resident free RAM/VRAM thresholds.
It retains the actual unmodified telemetry, disk capacity, thermal/utilization,
exact GPU/driver identity, signed frontend listener, all other competing
owner/endpoint checks, process incarnation, artifact, bounded timeout,
durable one-shot receipt and cleanup requirements. The local existing
admission journal includes the selected policy and actual scalar cold and
resident resource observations. No process is stopped to obtain extra
memory, no benchmark evidence or model qualification is altered, and the
normal service does not acquire a global override.

Low free memory can still cause real allocation failure, OS paging or poor
responsiveness; an attempted allocation is not a promise that the model will
load. A technical startup/completion failure remains controlled and the
exact owned process is stopped; no uncertain dispatch is replayed or
reported as a successful model answer. A missing verified owner or admission
returns only the honestly identified bounded controller result. User
approval for this specific profile is not permission for unrestricted
models, tools or external actions.
