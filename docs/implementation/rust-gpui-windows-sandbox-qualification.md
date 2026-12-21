# Rust and GPUI Windows sandbox qualification

**Status: planned.** This is an end-to-end qualification of Potbot's development
workflow. Give Potbot an empty project and a brief for a small Windows MP3 player.
Potbot provisions the project, generates the Rust and GPUI app, builds and tests
it, diagnoses a playback defect, and hands over the verified application and
source. The Rust tools and workflows must ship as reusable Potbot capabilities.

[Unified roadmap](unified-development-roadmap.md) ·
[Workspace sandbox contract](../workspace-sandboxing.md) ·
[Typed debugger Cogs](08-debugger-python-first.md)

```mermaid
flowchart LR
    Project["New project and empty Git baseline"] --> Generate["Generate and review Rust source"]
    Generate --> Build["Check, test and build offline"]
    Build --> Windows["Run GPUI and measure audio in the Windows guest"]
    Windows --> Debug["Reproduce, debug and fix a seek defect"]
    Debug --> Verify["Verify a clean rebuild and store private artifacts"]
```

Planned workflow. The qualification run supplies the Windows screenshots and a
captioned playback and debugger recording.

## 1. Provision an empty project and qualify the workers

- Through Potbot's normal project entry point, register a new isolated workspace,
  initialize its private Git repository with an empty baseline, and prepare a
  fenced candidate. If the current flow requires an imported repository, add
  controller-owned bootstrap using the existing workspace, snapshot, lease and
  task stores. Potbot may use a generic Cargo scaffold. The application must be
  generated from the brief and the retained diff must show the generated work.
- Keep the existing Linux Bubblewrap worker for portable Rust checking where
  useful. Add a controller-managed, disposable Windows x64 VM worker for native
  work. Require an authenticated, private job channel, a pinned guest image, one
  workspace per instance, and limits for time, processes, memory and disk. The
  controller supplies only candidate inputs and approved tools. Disable host
  drive and clipboard sharing, keep developer credentials out of the guest, and
  use a guest desktop and audio endpoint scoped to the run. Potbot's documented
  native Windows path currently fails closed. The Windows run stays blocked
  until the new worker passes isolation and cleanup tests.
- Pin the Rust toolchain and `x86_64-pc-windows-msvc` target, MSVC build tools and
  Windows SDK (including the shader compiler needed by the chosen GPUI release),
  GPUI and the platform crate, audio dependencies, and debugger. Verify their
  exact installed identities and preflight native window rendering and the guest
  audio endpoint. Acquire dependencies through Potbot's existing approved
  acquisition flow and stage the reviewed lockfile and read-only vendored
  sources. Check, test and build with `--frozen` in the offline worker. Keep
  Cargo, Rustup, build outputs and temp paths under workspace-owned storage,
  backed by Z: scratch on this host. [GPUI Windows guide](https://gpui.rs/docs/platforms/windows/)
  · [Cargo vendoring](https://doc.rust-lang.org/cargo/commands/cargo-vendor.html)
- Exercise the normal admission path against benign fixtures. Verify that a
  workspace can access its own source and scratch, and that requests for a
  sibling workspace, host files, unapproved network access or foreign processes
  are denied. Verify that expiration, cancellation, resource exhaustion and a
  worker disconnect account for or stop the entire owned process tree. Reconcile
  prior effects before resuming or dispatching a replacement.

## 2. Add Rust tools and reusable development workflows

Register typed request and result contracts in the built-in tool catalogue and
dispatch through the existing controller, supervisor and execution ledger.
Expose target and worker requirements through capability discovery.

| Capability | Required behavior |
| --- | --- |
| Project and dependency inspection | Scaffold a binary into the leased candidate. Inspect Cargo packages, targets, features and dependencies using versioned `cargo metadata`. Review manifest and lockfile edits together. |
| Code navigation | Use a pinned, supervised rust-analyzer for diagnostics, go-to-definition and references. Bind requests and results to a source revision. Apply workspace edits through the existing patch workflow. Keep background checks, build scripts and proc macros disabled for navigation until their execution is admitted inside the worker. |
| Format, lint, build and test | Offer typed operations for rustfmt, Cargo check, Clippy, Cargo build, and full or selected Cargo tests. Support package, target and profile selection. Parse Cargo JSON diagnostics into paths, spans, codes and suggestions, preserve test exit status and bounded logs, and use Cargo's artifact records to select the exact executable. |
| Run and observe | Launch the admitted artifact in its worker under a bounded, cancellable lease. Capture exit status and logs. Allow window input, screenshots and audio observation for the selected app session. |
| Debug | Route the pinned native adapter through the existing DAP Cogs. Admit launch, breakpoints, pause, step in/over/out, continue, threads, stack frames, scopes, bounded locals, and termination. Qualify attach and detach separately for an owned process if offered. |

Accept structured, bounded arguments. Keep repository configuration, build scripts,
proc macros, compiler wrappers and test binaries under worker policy. Treat
commands, diagnostics and source supplied by tools as untrusted inputs.
Bind debugger sessions to the workspace, candidate revision, executable and
matching PDB observed in the build, process start identity, adapter pin, and
source mappings. Start by qualifying `lldb-dap` against the pinned MSVC/PDB
build. Gate evaluation and debugger commands separately. Reject stale handles
after resume and mismatched symbols or targets before inspection. Reuse the
existing session cleanup and receipt/replay rules. [Cargo integration formats](https://doc.rust-lang.org/cargo/reference/external-tools.html)
· [rust-analyzer configuration](https://rust-analyzer.github.io/book/configuration.html)
· [LLDB DAP guide](https://lldb.llvm.org/use/lldbdap.html)

Install two versioned workflows discoverable from Potbot's ordinary project
flow:

1. **Rust project development** provisions the workspace, scaffolds the
   project, captures dependency inputs, navigates and edits the candidate,
   formats, checks, lints, runs tests, builds and launches. Exercise a compiler
   error and use its structured spans to drive a fix before rerunning the checks.
2. **Rust defect repair** reproduces a failure, maps the debug build to source,
   observes the faulty state, applies a fenced patch, reruns the failing test,
   runs the full relevant suite, and hands off to independent verification.
   Prove both workflows on a second small Rust fixture to establish reuse.

## 3. Generate the MP3 player and repair a known defect

Build a single-window GPUI app with a file picker, track name, play/pause,
elapsed time and duration, seek, and volume. Use a reviewed Rust audio library
such as [Rodio](https://docs.rs/rodio/latest/rodio/) to decode a local MP3 and
send samples to the Windows audio endpoint. Keep playback and rendering
responsive while opening files. Handle cancelled selection, corrupt files,
missing audio output and clean shutdown without a crash. Use a redistributable,
synthetic MP3 with two distinguishable sections and record how it was generated.

Once the first build passes, have the verification fixture introduce a
seek-unit regression on a separate candidate without supplying the patch to the
repair workflow. Drive the actual seek control on the known MP3 and observe the
wrong position. Through Potbot, hit a verified breakpoint in the seek path,
step into the conversion, inspect the requested and computed positions, and
record the source-bound stop. Add a failing regression test, patch the defect
and repeat the same UI gesture. Independently verify that the target section
plays, that pause/resume and volume affect audio output, and that closing the
window stops playback. Test a panic in a separate small fixture for stack and
source attribution using a stop supported by the qualified adapter.

## 4. Acceptance and handoff

| Gate | Evidence required |
| --- | --- |
| New project to runnable app | Workspace and empty baseline IDs, generated diff, pinned manifest and lockfile, sandboxed check/Clippy/test/build results, Windows executable identity and launches on the named worker image. |
| Native UI and MP3 playback | Guest window capture and captioned recording of the actual fixture. Correlate seek position and audio-signal changes on the guest output. Capture expected error states and confirm clean exit. |
| Debug and repair | Retain the original failure, verified DAP stop, stack and local values, candidate diff, failing/passing regression results and independent UI/audio replay on the fixed build. Exercise cancellation and disconnect while stopped. |
| Isolation and recovery | Reopen the controller, reconcile a lost acknowledgement before retry and read back events and receipts from durable storage. Verify out-of-scope operations were denied, no duplicate effects were observed, and owned sessions and processes are released. |
| Repeatable delivery | An independent verifier rebuilds offline from a fresh candidate, smoke-tests the resulting Windows release executable, and retrieves the versioned source, executable ZIP, checksums, dependency notices and run report through Potbot's artifact interface. Retain debug symbols in the private evidence bundle. |

Use CI for tool contracts and portable fixtures. Use a dedicated Windows
qualification run for GPU rendering, actual audio, native DAP, cleanup and
artifact readback. Record distinct verdicts for each worker and gate, including
unavailable prerequisites. An external build or playback control run may help
diagnose a failure. It cannot qualify Potbot's end-to-end route.
