#!/usr/bin/env bash
# Exercise the real sandbox in jobs that dispatch commands or capture repositories.
set -euo pipefail
bash scripts/ci_prepare_ubuntu_mirror.sh
sudo apt-get update
sudo apt-get install --yes bubblewrap libseccomp2 apparmor-profiles
restriction=/proc/sys/kernel/apparmor_restrict_unprivileged_userns
if [[ -r "$restriction" && "$(< "$restriction")" == 1 ]]; then
    profile=/usr/share/apparmor/extra-profiles/bwrap-userns-restrict
    test -r "$profile"
    sudo apparmor_parser --replace "$profile"
fi
bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL --ro-bind / / --clearenv /usr/bin/true
