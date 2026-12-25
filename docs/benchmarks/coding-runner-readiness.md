# Explicit Windows coding runner readiness

Home API and Xpra liveness are not evidence that coding is ready. The Home
coding controller and worker require an explicit operator-assigned Linux
runner on Windows, inherited by both processes through the existing
POTBOT_CODING_WSL configuration. Linux Python, Git, Bubblewrap, prlimit and
libseccomp must be available there. The runner must access the exact registered
workspace root and be independently qualified through its isolated snapshot,
candidate and test operations. Setting a distribution name is not qualification;
Port 8765 health, application readiness, and model grants are separate gates.
Do not auto-select Ubuntu, another personal distro, or the managed Xpra distro.

The coding catalogue now distinguishes missing or invalid assignment, native
Linux and explicit-but-unverified assignment. The approved, read-only snapshot
preflight must still complete. If its trusted archive cannot be read in the
assigned workspace, the API returns the fixed reason
runner_workspace_mount_unavailable (no path or raw native stderr). Do not work
around it by copying private data, allowing unverified mounts or weakening
the sandbox. A verified managed storage adapter or explicit provisioned
dedicated workspace is required. The provider and model policy are unchanged.

## Actual 25 December acceptance

The restarted Home HTTP API and Xpra reported healthy. The Windows service
had no explicit coding distribution assignment and rejected snapshot preflight
with HTTP 503, before model dispatch. The same synthetic Git baseline was
retained. In a separate explicitly selected dedicated qualification distro
(non-root user with all required tools), the existing read-only coding adapter
failed to open its verified workspace archive, both for the registered Z:
workspace and an independent disposable C: synthetic workspace. The native
transport returned exit 1 at the trusted bootstrap, not a model error.
No assignment, mount, live routing, account, or original repository was changed.
Neither configuration is considered qualified.
