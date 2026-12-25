# WSL coding controller staging (incremental evidence)

A synthetic, two-file Git repository in a dedicated C: workspace was used for
an actual disposable WSL qualification-distro proof. A fresh private mount
namespace exposed only the registered synthetic workspace to the controller,
using the existing exact drvfs/9p mount validator (root-owned parent,
rw,nosuid,nodev,noexec; exact Windows source identity). The test ran as the
normal non-root operator. No live service configuration, global mount, model,
credentials or real user repository was touched.

The existing validated snapshot format was reused. The controller staged exactly
two approved regular files onto a private Linux filesystem, checked both source
hashes, checked the immutable candidate fingerprint and verified that a candidate
edit did not change the source. The candidate was removed at scope exit; no
mount remained outside the private namespace. Wrong approval digest, changed
source bytes, and a Windows-backed destination were all rejected. The isolated
native proof exited 0. This is **controller staging evidence, not model or full
coding execution qualification**.

## Integration requirements

1. Obtain the approved immutable snapshot and commit/tree identity from the
   registered repository authority; a model must never select these paths or
   supply its own approval digest. Do not copy raw .git configuration or execute
   host Git hooks/filters in the native controller.
2. Have a separately provisioned, private, non-root controller with the exact
   registered storage mount. Stage to a trusted native Linux candidate root
   accessible through a trusted broker, not to any Windows-backed directory.
3. Admit the actual worker in an independent mount namespace with no Windows
   filesystems and only its scoped Linux candidate and required immutable
   runtime mounted. Retain current audit/limits and never give it the registered
   source mount. Staging alone is not worker admission.
4. Bind candidate/check receipts to the approved snapshot and verify original
   repository identity again before proposing any diff. Write-back requires
   the existing explicit approval and optimistic state revalidation; this
   component cannot apply changes. Unavailable assignments still fail closed.
