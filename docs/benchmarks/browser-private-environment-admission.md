# Controlled browser final environment admission

After deploying the private AF_UNIX/profile mount correction, one real
operator-selected controlled browser start was refused before process creation.
The native workspace inventory remained empty; no worker audit was created,
the acquired application lease completed, and no public navigation or account
access occurred. The live error was intentionally redacted.

The source-level reproduction isolated the final dispatch fence: the browser
builder adds the exact private XDG_CONFIG_HOME needed by Chromium, but the
generic shared sandbox environment allowlist did not admit that key. The
unchanged final validator refused both workspace and Agent private browser
launch fixtures (2 failures; all 9 negative fixtures denied).

The correction admits this one environment value only after confirming the
fixed browser command, read-only root and exact private home/two supported
tmpfs profiles, private directory layout, no writable host bind, one exact
XDG configuration value and final private HOME/cache values. Generic worker
commands, mismatched paths, later overrides, duplicate XDG configuration,
missing or wrong mounts, and foreign writable binds still fail closed.
Existing private IPC tests and new final validator regressions pass (19 total).
No live retry was performed without deploying the correction. No authority,
network policy or generic environment setting was broadened.
