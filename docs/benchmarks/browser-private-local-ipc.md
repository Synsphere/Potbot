# Controlled browser private local IPC regression

On the running dc4bf8a operator the privileged memory custody correction
advanced the real browser launch into Chromium initialization. The exact new
startup receipt was chromium_launch/initialization_failed. A closed-category
scan of the empty-browser startup trace identified ProcessSingleton profile
protection aborts, a bind(AF_UNIX, SingletonSocket) EPERM and a subsequent
connect ENOENT. The old X11 client seccomp profile allowed AF_UNIX connect,
but denied bind/listen/accept. The later trace integrity failure occurred
during final accounting, not the initial Chromium launch.

The new browser-specific seccomp profile is selected only for the exact
fixed Playwright/Patchright worker recipes. It allows local AF_UNIX
bind/listen/accept in addition to the previously approved X11 client
operations, retains the existing AF_UNIX-only socket/socketpair filter and
all non-IPC syscall denies. Normal X11 clients, terminals and other tools
still use their existing profiles. Seccomp cannot inspect a sockaddr path,
so the launch wrapper must provide the second boundary: a verified
unshared network namespace and rootfs, read-only persistent home/config,
private tmpfs for Chromium's home/cache/profile and scratch, no writable
host bind or additional arbitrary mount, and the original exact read-only
X11 and optional CONNECT broker mounts. Agent homes remain agent-specific
and other agents' data remain hidden.

This changes neither external network approval nor the CONNECT broker.
No model, account, web navigation or live browser replay is performed by
unit tests. A full browser acceptance still needs merged runtime deployment
and fresh verified startup.


### Current browser state and output contract

The fixed worker already creates a new ephemeral browser context with
accept_downloads=False. The private temporary HOME, cache, config and
Chromium profile last for the active application session; this does not
remove a previously supported persistent browser profile or download
destination. The approved local-file read contract remains read-only.
Any future browser download or persistent artifact export still needs a
separate admitted, bounded output-release capability. No secret or profile
is copied out of the private session.

### Isolated Linux kernel proof

The exact new seccomp filter was executed as the normal non-root user in a
disposable qualification WSL distro, within actual Bubblewrap network and
mount namespaces. The browser profile successfully bound, listened, accepted,
connected and transferred local AF_UNIX stream bytes in its private tmpfs.
A named socket write to the persistent read-only home was denied. Creation
of IPv4 TCP/UDP, IPv6, AF_NETLINK and raw AF_PACKET sockets all failed with
EPERM. Only the private loopback interface was visible and no routes existed.
A second child using the unchanged ordinary X11 profile still rejected local
bind with EPERM and all of those external socket families. Both child
processes exited zero; the synthetic home and scratch on the host remained
unchanged. No external account or live service was touched.

Eight mount/recipe admission and exclusivity tests passed as well. This
qualifies the narrow local IPC mechanism, not a deployed full browser run.
