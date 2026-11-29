# Windows managed WSL host custody cleanup

The managed `Potbot-SynOperator` WSL distribution is a Linux execution host,
not the Windows Operator keystore. Windows Operator authority is retained by
Syn's `windows-dpapi-host` broker and only its bounded named-pipe bridge is
forwarded into WSL.

The revision-7 Windows host bootstrap installs Python, D-Bus user-session
support, build prerequisites and the GNOME Keyring binary needed by restricted
Syn Agents. Global GNOME user units remain masked for the Windows Operator.
Each Agent starts its own private daemon under its separate native UID; Syn
owns its private terminal unlock. Installing the binary creates no identity
and unlocks no collection. `libsecret-tools` is not required by this path.

![Operator and Agent custody boundaries](media/syn-agent-custody.svg)

*Existing architecture illustration, separate from native runtime evidence.
Private password and native consent screens are deliberately not captured.*

Older Potbot host receipts can contain `custody: linux-secret-service` and the
legacy `native-keystore` setup checkpoint. A ready revision-3 receipt is
migrated in place to `windows-dpapi-host` without starting a Linux credential
daemon or replacing any Operator identity. The old checkpoint name remains
accepted only so interrupted installations can resume safely.

The custom WSL-kernel activation path also must not start a credential daemon
when it reboots the owned distribution. Its next ordinary WSL command is
sufficient to boot the distribution again.

Native Linux remains unchanged: it continues to use Secret Service and may
install GNOME Keyring explicitly. macOS continues to use Keychain.

## Acceptance

- Fresh Windows WSL provisioning includes the private-Agent keyring dependency.
- Revision-6 receipts migrate through the owned setup lock to revision 7.
- Run the current host setup before enrollment. A legacy revision-6 bootstrap
  can remove the binary; a saved receipt or package installation is not live
  Agent startup evidence.
- Global Operator keyring units stay masked; no private Agent UID is terminated.
- Kernel activation never calls a Linux keystore bootstrap.
- Windows Syn commands still fail closed when the DPAPI bridge is unavailable.
