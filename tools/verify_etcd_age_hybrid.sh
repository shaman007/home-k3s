#!/usr/bin/env bash
# Rehearse locally or check an actual hybrid backup. Never contact an etcd endpoint.
set -euo pipefail
umask 077
ulimit -c 0

mode=rehearse
if [[ ${1:-} == --verify-production ]]; then
    mode=verify
    shift
fi
if [[ $# != 2 || ! -f $1 || ! -f $2 ]]; then
    echo "Usage: $0 [--verify-production] SNAPSHOT.snap.zst.age AGE_IDENTITY" >&2
    exit 2
fi
for tool in age age-keygen zstd etcdutl cmp; do
    command -v "$tool" >/dev/null
done
[[ $(stat -f -c %T /dev/shm) == tmpfs ]] || exit 1
work=$(mktemp -d /dev/shm/talos-pq.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' HUP INT TERM

snapshot=$1
identity=$2
if [[ $mode == rehearse ]]; then
    age-keygen -pq -o "$work/trial.key" 2>/dev/null
    age-keygen -y "$work/trial.key" > "$work/recipient"
    age -d -i "$identity" "$snapshot" > "$work/original.zst"
    snapshot=$work/trial.age
    identity=$work/trial.key
    age -R "$work/recipient" -o "$snapshot" "$work/original.zst"
fi
# Fail closed on extra recipients, including classical fallback keys.
LC_ALL=C awk '
    NR > 100 { exit }
    /^-> / { count++; type = $2 }
    /^--- / { complete = 1; exit }
    END { exit !(complete && count == 1 && type == "mlkem768x25519") }
' "$snapshot" || { echo "Expected a single hybrid age recipient" >&2; exit 1; }
age -d -i "$identity" "$snapshot" > "$work/verified.zst"
if [[ $mode == rehearse ]]; then
    cmp "$work/original.zst" "$work/verified.zst"
fi
zstd -dqc "$work/verified.zst" > "$work/snapshot.db"
etcdutl snapshot status "$work/snapshot.db" -w json
etcdutl snapshot restore "$work/snapshot.db" --data-dir "$work/restore" > "$work/restore.log" 2>&1
test -s "$work/restore/member/snap/db"
echo "Hybrid age check ($mode) and isolated etcdutl restore passed."
