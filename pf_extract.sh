#!/usr/bin/env bash
# pf_extract.sh - copy pagefile.sys out of a WinLab acquisition's frozen disk.
#
# USAGE:
#   ./pf_extract.sh RUN_ID RUNTAG [LABEL ...]
#   ./pf_extract.sh -h | --help | -v | --version
#
# DESCRIPTION:
#   For each point (default: pre pressure post-shutdown) under WINLAB_ROOT/runs/RUN_ID/acq/, the
#   frozen qcow2 named in disk.ref is attached READ-ONLY with qemu-nbd, the largest partition is
#   taken as the Windows volume, pagefile.sys is found in its root with Sleuth Kit (fls) and
#   copied out with icat to MCSTORE_ROOT/RUNTAG/pf/<label>-pagefile.bin. Size and SHA-256 go to
#   <label>-pagefile.json beside it. qemu-nbd, icat and the hash all run in a memory-limited systemd
#   scope, because a large copy on the host can push the running VM into swap; even so, prefer
#   to extract when no run is active. The device is taken under an flock on NBD_LOCK, so
#   other tools on the host that use the same device should take the same lock file.
#
# ENVIRONMENT: WINLAB_ROOT (/mnt/lab/winlab), MCSTORE_ROOT (/mnt/lab/winlab/mcstore), NBD (/dev/nbd7),
#   NBD_LOCK (/tmp/nbd-<device>.lock)
# EXIT: 0 every requested point extracted, 1 at least one point failed, 2 usage
VERSION="0.2.0"
set -uo pipefail
case "${1:-}" in -h|--help|"") sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0;; -v|--version) echo "$VERSION"; exit 0;; esac
[ $# -ge 2 ] || { echo "pf_extract.sh: RUN_ID and RUNTAG are both needed (see --help)" >&2; exit 2; }
RUN=$1; TAG=$2; shift 2
[[ "$RUN" =~ ^[A-Za-z0-9._-]+$ && "$TAG" =~ ^[A-Za-z0-9]{6}$ ]] || { echo "pf_extract.sh: bad RUN_ID or RUNTAG" >&2; exit 2; }
LABELS=${*:-pre pressure post-shutdown}
WR=${WINLAB_ROOT:-/mnt/lab/winlab}
A=$WR/runs/$RUN/acq
O=${MCSTORE_ROOT:-$WR/mcstore}/$TAG/pf
NBD=${NBD:-/dev/nbd7}
SCOPE="sudo -n systemd-run --scope -q -p MemoryHigh=2G -p MemoryMax=3G nice -n 19"
[ -d "$A" ] || { echo "pf_extract.sh: no acquisitions at $A" >&2; exit 4; }
exec 9>"${NBD_LOCK:-/tmp/nbd-$(basename "$NBD").lock}"
mkdir -p "$O"
sudo -n modprobe nbd max_part=0 2>/dev/null || true
rc=0
for L in $LABELS; do
  [ -f "$A/$L/disk.ref" ] || { echo "== $L: no disk.ref under $A/$L; skipped"; rc=1; continue; }
  F=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['frozen_disk'])" "$A/$L/disk.ref")
  flock 9
  sudo -n qemu-nbd -d "$NBD" >/dev/null 2>&1
  # qemu-nbd is the process that reads the image, so IT must be in the memory-limited scope; with
  # only icat scoped, the page cache of a 2 GiB read during run CTC003 pushed the VM into swap and
  # the guest clock fell 26 s behind (2026-12-04). Better still: extract when no run is active.
  if ! $SCOPE qemu-nbd -r -f qcow2 -c "$NBD" "$F"; then echo "== $L: nbd attach failed for $F"; flock -u 9; rc=1; continue; fi
  sleep 2
  # largest partition, in sectors: "slot start end length description"
  OFF=$(sudo -n mmls "$NBD" | awk '$3 ~ /^[0-9]+$/ && $5 ~ /^[0-9]+$/ { if ($5 + 0 > m) { m = $5 + 0; s = $3 + 0 } } END { print s }')
  INODE=$(sudo -n fls -o "$OFF" "$NBD" | awk -F'[ :\t]+' 'tolower($NF) == "pagefile.sys" { print $2 }' | head -1)
  INODE=${INODE%%-*}
  if [ -z "$OFF" ] || [ -z "$INODE" ]; then echo "== $L: pagefile.sys not found (partition offset '$OFF')"; sudo -n qemu-nbd -d "$NBD" >/dev/null; flock -u 9; rc=1; continue; fi
  $SCOPE icat -o "$OFF" "$NBD" "$INODE" > "$O/$L-pagefile.bin"; irc=$?
  sudo -n qemu-nbd -d "$NBD" >/dev/null
  flock -u 9
  SIZE=$(stat -c %s "$O/$L-pagefile.bin")
  SHA=$($SCOPE sha256sum "$O/$L-pagefile.bin" | cut -d' ' -f1)
  printf '{"label": "%s", "run": "%s", "frozen_disk": "%s", "partition_offset_sectors": %s, "inode": "%s", "icat_exit": %s, "bytes": %s, "sha256": "%s"}\n' \
    "$L" "$RUN" "$F" "$OFF" "$INODE" "$irc" "$SIZE" "$SHA" | tee "$O/$L-pagefile.json"
  [ "$irc" -eq 0 ] && [ "$SIZE" -gt 0 ] || rc=1
done
exit $rc
