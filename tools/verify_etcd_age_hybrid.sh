#!/usr/bin/env bash
# Rehearse age migration locally. Never contact an etcd endpoint.
set -euo pipefail
umask 077
ulimit -c 0

if [[ $# != 2 || ! -f $1 || ! -f $2 ]]; then
    echo "Usage: $0 SNAPSHOT.snap.zst.age AGE_IDENTITY" >&2
    exit 2
fi
for tool in age age-keygen zstd etcdutl cmp; do
    command -v "$tool" >/dev/null
done
[[ $(stat -f -c %T /dev/shm) == tmpfs ]] || exit 1
work=$(mktemp -d /dev/shm/talos-pq.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' HUP INT TERM

age-keygen -pq -o "$work/trial.key" 2>/dev/null
age-keygen -y "$work/trial.key" > "$work/recipient"
age -d -i "$2" "$1" > "$work/original.zst"
age -R "$work/recipient" -o "$work/trial.age" "$work/original.zst"
[[ $(sed -n '2{p;q;}' "$work/trial.age") == "-> mlkem768x25519 "* ]]
age -d -i "$work/trial.key" "$work/trial.age" > "$work/verified.zst"
cmp "$work/original.zst" "$work/verified.zst"
zstd -dqc "$work/verified.zst" > "$work/snapshot.db"
etcdutl snapshot status "$work/snapshot.db" -w json
etcdutl snapshot restore "$work/snapshot.db" --data-dir "$work/restore" > "$work/restore.log" 2>&1
test -s "$work/restore/member/snap/db"
echo 'Hybrid age round trip and isolated etcdutl restore passed.'
