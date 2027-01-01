# Talos API recovery

The 2027-01-01 change affects the Talos API on TCP 50000 only. All three
control planes run Talos 1.15.0. Use the matching talosctl from the workstation
dotfiles restore script. Kubernetes and etcd retain separate CAs.

## Recover workstation access

The private directory `~/.local/state/talos-api/20270101-mldsa/` holds
`before/` and `after/` archives, each with encrypted machine configurations
named by node address and an encrypted workstation profile. Preserve both
sets and the encrypted rotation output off the workstation. Keep the
[hybrid age recovery identity](talos-etcd-backup.md#recovery-key-and-independent-copy)
separately. The archives contain CA signing material. Never publish them.

For this rotation, use the **after** profile while its certificate is valid.
Check for subsequent rotations and renew the admin certificate before
2028-01-01. Run in Bash from the private directory.

```bash
set -euo pipefail
umask 077
sha256sum -c after/SHA256SUMS
key="$HOME/.config/talos-backup/age-mlkem-20270101.key"
for ip in 192.168.30.100 192.168.30.209 192.168.30.242; do
  age -d -i "$key" after/config.age |
    talosctl --talosconfig /dev/stdin -e "$ip" -n "$ip" version
done
```

After verification, restore the profile to a private file with mode 0600.
Preserve any other contexts. Rebuild future join material from current
control-plane secrets. Pre-rotation machine configurations carry the old CA.
Avoid replaying whole archived configurations over later cluster changes.

## Return to classical signatures

Follow the [Talos rotation procedure](https://docs.siderolabs.com/talos/v1.15/security/ca-rotation)
with a working current admin profile. Restoring the old client alone cannot
restore trust. The private directory contains `rollback.sh`. With **no
arguments** it checks the original archives and runs a dry run. Verify all
three nodes directly before proceeding. Dry run skips connectivity tests.

For an approved rollback, take fresh encrypted copies, schedule outside the
hourly backup window and follow the scoped maintenance notification policy.
`./rollback.sh --rotate-to-P384` rotates to a **new P-384 CA** using
`--talos=true --kubernetes=false --etcd=false --with-pqc=false`. The tool
writes sensitive output including signing keys. Keep it encrypted even on
failure. The script checks the new profile against each node and leaves it
in the reported private recovery directory. Preserve the node list when
installing it, then archive fresh configurations. If interrupted, determine
which profile works directly on each node before attempting further changes.

Check all nine endpoint-to-node paths, the generated backup certificate
and role `os:etcd:backup`, and the next scheduled upload. Compare Kubernetes
and etcd certificate fingerprints against the pre-change baseline.
