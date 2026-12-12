# Native desktop implementation

Potbot now has two intentional user interfaces:

- **Native local Qt 6 client** — the default local surface on Windows, macOS and
  graphical Linux. It renders before service provisioning starts and monitors
  backend, managed WSL, Xpra and the remote web interface independently.
- **Next.js web client** — retained for remote/browser access. Set
  `POTBOT_LOCAL_UI=web` to keep browser-first startup. Headless Linux defaults
  to web mode automatically.

M1 established persistent workspace chrome, startup status and an application
area. CFG02 now adds native settings, all seven saved preferences, local model and
Python tool inventories, workspace swarm inspection and reviewed grant-revocation
requests through the existing backend APIs. CFG03 extends it with live workspace
configuration and native worker drain/restart controls backed by protected SQL
state and a node-host supervisor. See the
[live-controls guide](cfg03-live-configuration-and-node-controls.md). Chat, graph
and Xpra application panes retain their next milestones.

![Implemented native model inventory](../images/native-settings-models.png)

*Actual offscreen Qt fixture capture with synthetic records; no inference or real
node qualification is established. See the [native settings guide](cfg02-native-python-settings.md)
for actions, credential boundaries and actual acceptance.*

## Startup contract

The local process creates and shows `QMainWindow` before starting the existing
one-click provisioning path in a daemon thread. The workspace therefore exists
while PostgreSQL, WSL, the Syn parent keystore, operator, Xpra and Next.js come
online. Xpra being offline or reporting zero application windows is a status,
never a reason to replace the workspace with an error view.

## Credential hardening included in M1

Managed Windows WSL no longer makes Potbot's own `CredentialStore` depend on
D-Bus Secret Service readiness. Potbot calls the authenticated parent-keystore
RPC directly. The `org.freedesktop.secrets` façade remains available for
third-party Linux applications that require GNOME/Secret Service compatibility,
but it is no longer an authority or a dependency of Potbot itself.

The Windows custody handoff also stops the retired
`potbot-syn-operator.service` after quiescing the old scheduled task, preventing
a stale WSL operator from intermittently calling a dead custody transport.

## Next milestones

1. Move native chat/session history and reasoning graph views into Qt.
2. Add native application inventory and launch controls.
3. Reuse the qualified Xpra protocol path for native application panes.
4. Extend native model/download acquisition and tool/operator setup beyond the implemented inventories and preferences.
5. Keep API/view-model contracts shared with Next.js so remote and native clients
   cannot silently diverge.

## Python desktop workbench parity

**In progress under U13.** Bring the Python Qt client up to the web workbench's
supported operator workflows using the same Home APIs, run history and
authorization decisions.

1. Start with checked research. Add session history, evidence selection,
   hypothesis, critique and synthesis progress, approval and interruption
   controls, and the final checked result with its sources and receipts.
   Show each step's effective and preferred model, its selection reason,
   held candidates and fallback, and any advisory benchmark awaiting review.
2. Extend the same coverage to the operation workbench. Include capability
   and Xpra readiness, checked launch, progress, cancellation, verified
   artifacts and result download. Use the existing backend checks for
   approval, ownership, budgets and recovery from uncertain outcomes.
3. Qualify both clients on the same installed Home service. Start a research
   run in Qt, resume it in the browser, then reopen the completed result in
   Qt. Confirm the same run ID, model decisions, stage history and receipts.
   Exercise held routes, approval denial, reconnect and interruption through
   both clients. For future workbench additions, run the shared acceptance
   cases against both interfaces and retain paired captures and a short demo.

![Web checked research workbench showing stage progress and available controls](../media/r7-checked-reasoning-workbench.png)

*Existing web workbench captured with synthetic run data. It shows the
stage controls and receipts shared by the two clients.*

### Interrupt checked research from Qt

Open **Checked research**, enter the exact run ID, and select **Inspect run**.
Qt shows the retained decision and job IDs for the current stage. For an active
run, select **Interrupt run** and confirm. The existing Home controller prevents
new stages and requests cancellation of linked jobs. The interrupted run and
its receipts stay readable, and an in-flight job can still need reconciliation.
If the command reply is unconfirmed, inspect the same run before sending another
command. Qt never resends the interruption automatically.

This increment needs no migration or new API. Rollback reverts the native
client control only; the existing web control and saved run state are unchanged.
Offscreen Qt tests exercise confirmation and recovery with a fixture transport.
Evidence selection and installed cross-client acceptance remain separate work.

### Browse saved checked-research runs

In Qt or the browser's **Checked reasoning** workbench, select **Load history**.
The list shows up to 20 runs at a time for the current workspace and principal,
newest created first. Select **Older runs** to page backward or **Load history**
to return to the newest page. Choose a run and select **Inspect selected run**
to read its current checkpoint. Loading history alone never advances a run or
fetches its plan, evidence, or answer.

Both clients use a read-only endpoint backed by the existing checked-run table
and owner index. The listing returns only run IDs, creation times, states, and
stage indexes. No migration is required. Rolling back the history controls
does not change stored runs; inspection by an exact run ID remains available.
