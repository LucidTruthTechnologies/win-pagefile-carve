#!/usr/bin/env bash
# run_ct.sh - one chosen-text pagefile run on a WinLab host.
#
# USAGE:
#   ./run_ct.sh RUNTAG [--mcoff] [--hold=SECONDS] [--dry-run]
#   ./run_ct.sh -h | --help | -v | --version
#
# OPTIONS:
#   RUNTAG        six letters or digits; also the seed of the planted blob
#   --mcoff       the control run: memory compression off. The lab user's password is set to never
#                 expire, the guest restarts and signs itself in, then the run proceeds like any other
#   --mcoff=task  the same control with nobody signed in: a startup task (SYSTEM) plants and
#                 applies pressure. winlab cannot type its clock correction in such a run
#   --hold=N      seconds the memory hog holds at its floor (default 180)
#   --dry-run     print the steps; run nothing, write nothing
#   -h, --help    this text          -v, --version   version number
#
# DESCRIPTION:
#   Builds the blob (ct_pages.py) if RUNTAG has none, then: winlab run begin (revert, pre) -> kit
#   server up -> net up (lab scope) -> guest ct.ps1 plant (blob streamed into guest memory, working
#   set emptied, process stays alive) -> guest go.ps1 hog (memory filled to the 150 MB floor, held,
#   released) -> acquire pressure -> net down -> run end (post, shutdown, post-shutdown) -> server down.
#   Every step goes to $R/driver.log with a UTC time stamp. Results: $R = MCSTORE_ROOT/RUNTAG.
#
# ENVIRONMENT: WINLAB (~/.local/bin/winlab), MCSTORE_ROOT (/mnt/lab/winlab/mcstore), HOG_DIR (~/src/hog,
#   which supplies lab/windows/go.ps1 only), WINLAB_PYTHON (~/.local/share/pipx/venvs/winlab/bin/python, runs guest_signin.py)
# EXIT: 0 done, 2 usage, 3 a server already listens, winlab refused or the sign-in failed, 4 the guest never reported a step
VERSION="0.4.0"
set -uo pipefail
case "${1:-}" in -h|--help|"") sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; exit 0;; -v|--version) echo "$VERSION"; exit 0;; esac
TAG=$1; MCOFF=""; HOLD=180; DRY=""
SIGNIN_PY=${WINLAB_PYTHON:-$HOME/.local/share/pipx/venvs/winlab/bin/python}
for opt in "${@:2}"; do
  case "$opt" in --mcoff) MCOFF=signin;; --mcoff=task) MCOFF=task;; --hold=*) HOLD=${opt#--hold=};; --dry-run) DRY=1;;
    *) echo "run_ct.sh: unknown option $opt (see --help)" >&2; exit 2;; esac
done
[[ "$TAG" =~ ^[A-Za-z0-9]{6}$ ]] || { echo "run_ct.sh: RUNTAG must be six letters or digits" >&2; exit 2; }
[[ "$HOLD" =~ ^[0-9]+$ ]] || { echo "run_ct.sh: --hold takes seconds" >&2; exit 2; }
W=${WINLAB:-$HOME/.local/bin/winlab}
R=${MCSTORE_ROOT:-/mnt/lab/winlab/mcstore}/$TAG
LAB=${HOG_DIR:-$HOME/src/hog}   # only for the memory-hog script, lab/windows/go.ps1
HERE=$(cd "$(dirname "$0")" && pwd)           # this study's own scripts
H=http://192.168.122.1:6969
LOG=$R/driver.log

say() { if [ -n "$DRY" ]; then echo "$*"; else echo "$(date -u +%FT%TZ) $*" | tee -a "$LOG"; fi; }
win() { if [ -n "$DRY" ]; then echo "  winlab $*"; return 0; fi; "$W" "$@" >>"$LOG" 2>&1; }
steps() { grep -c "\"step\": \"$1\"" "$R/log/collect.jsonl" 2>/dev/null || true; }
wait_step() {  # wait_step STEP COUNT_BEFORE TIMEOUT
  local step=$1 n=$2 timeout=$3
  if [ -n "$DRY" ]; then echo "  wait <= ${timeout}s for report '$step'"; return 0; fi
  for _ in $(seq 1 $((timeout / 3))); do
    [ "$(steps "$step")" -gt "$n" ] && { say "guest $step reported"; return 0; }
    sleep 3
  done
  say "guest $step: NO REPORT within ${timeout}s"; return 1
}
finish() {  # close the run whatever happened, so the lab is never left with an open window
  win net down; say "net down"
  win run end; say "run end"
  [ -n "${SERVER:-}" ] && kill "$SERVER" 2>/dev/null
  say "server stopped"
}

if [ -n "$DRY" ]; then echo "DRY RUN: $TAG${MCOFF:+ mcoff=$MCOFF} hold $HOLD; R=$R LAB=$LAB"
else
  mkdir -p "$R/kit" "$R/log"; touch "$R/log/collect.jsonl"; rm -f "$R/kit/ctstop"
fi
if [ -n "$DRY" ]; then echo "  python3 \$HERE/ct_pages.py build --seed $TAG --out \$R/kit  (only when \$R/kit/blob.bin is absent)"
elif [ ! -f "$R/kit/blob.bin" ]; then
  python3 "$HERE/ct_pages.py" build --seed "$TAG" --out "$R/kit" >>"$LOG" 2>&1 || { say "ABORT: blob build failed"; exit 2; }
  mv "$R/kit/manifest.json" "$R/manifest.json"   # the guest can fetch anything in kit/: the manifest stays outside
fi
if [ -z "$DRY" ]; then
  cp "$HERE/ct.ps1" "$LAB/lab/windows/go.ps1" "$R/kit/" || { say "ABORT: cannot copy guest scripts"; exit 2; }
  say "=== run $TAG${MCOFF:+ mcoff=$MCOFF} hold $HOLD blob sha256 $(sha256sum "$R/kit/blob.bin" | cut -c1-16) lab $(cat "$LAB/COMMIT" 2>/dev/null | head -1) carve $(git -C "$HERE" rev-parse --short HEAD 2>/dev/null)"
  if ss -ltn | grep -qE '192\.168\.122\.1:6969 '; then say "ABORT before run begin: something already listens on 6969"; exit 3; fi
fi

if [ -n "$DRY" ]; then echo "  winlab run begin mc-$TAG"; RUN=DRYRUN
else RUN=$("$W" run begin "mc-$TAG" 2>>"$LOG" | tail -1); fi
say "run id $RUN"
[ -n "$RUN" ] || { say "ABORT: winlab run begin gave no run id"; exit 3; }
if [ -n "$DRY" ]; then echo "  server up: python3 \$HERE/ct_server.py --kit \$R/kit --log-dir \$R/log"
else
  nohup python3 "$HERE/ct_server.py" --kit "$R/kit" --log-dir "$R/log" >"$R/server.out" 2>&1 &
  SERVER=$!; sleep 2
  if ! kill -0 "$SERVER" 2>/dev/null; then say "ABORT: server exited: $(tail -2 "$R/server.out")"; SERVER=""; finish; exit 3; fi
  say "server pid $SERVER: $(head -1 "$R/server.out")"
fi
win net up --scope lab; say "net up"
win vnc run "ipconfig /renew"; [ -z "$DRY" ] && sleep 20
[ -z "$DRY" ] && "$W" clock check 2>&1 | grep skew | tee -a "$LOG"

n=$(steps planted); nh=$(steps hog)
if [ "$MCOFF" = signin ]; then
  # CTC003 restarted the guest and waited 15 minutes at a sign-in screen. The cause was not a
  # missing sign-in: the guest signs in by itself at boot, but the lab user's password had passed
  # Windows' 42-day limit (image built 2026-09-27), so the automatic sign-in stopped at "Your
  # password has expired and must be changed". ct.ps1 noexpire clears that inside the run before
  # the restart (rehearsed 2026-12-04: the guest then restarts to the desktop). A probe checks
  # that a desktop answers; only if it does not is guest_signin.py tried (it types the lab
  # credential with winlab's VNC code and does not log the text).
  nm=$(steps mcoff); ni=$(steps ctinfo)
  win vnc run-elevated "powershell -ep bypass -c iwr $H/kit/ct.ps1 -o C:\\ct.ps1;iwr $H/kit/go.ps1 -o C:\\go.ps1;C:\\ct.ps1 noexpire;C:\\go.ps1 mcoff"
  wait_step mcoff "${nm:-0}" 300 || { finish; exit 4; }
  win vnc run-elevated "shutdown /r /t 0"; say "guest restart for memory compression off"
  [ -z "$DRY" ] && sleep 110
  win vnc run "ipconfig /renew"; [ -z "$DRY" ] && sleep 20
  win vnc run-elevated "powershell -ep bypass -f C:\\ct.ps1 info"
  if ! wait_step ctinfo "${ni:-0}" 90; then
    say "no desktop answered after the restart; trying the sign-in helper"
    "$SIGNIN_PY" "$HERE/guest_signin.py" >>"$LOG" 2>&1 || { say "ABORT: sign-in helper failed: $(tail -1 "$LOG")"; finish; exit 3; }
    win vnc run "ipconfig /renew"; sleep 20
    win vnc run-elevated "powershell -ep bypass -f C:\\ct.ps1 info"
    wait_step ctinfo "${ni:-0}" 90 || { say "ABORT: the guest is not signed in after the restart"; finish; exit 4; }
  fi
  [ -z "$DRY" ] && "$W" clock check 2>&1 | grep skew | tee -a "$LOG"
  MCOFF=""   # from here on: the ordinary plant and hog
fi
if [ "$MCOFF" = task ]; then
  # The same control with nobody signed in: one command before the restart does everything.
  # ct.ps1 arm turns compression off and registers a startup task (SYSTEM) that plants and then
  # starts the hog. Nothing is typed into the guest after the restart, so winlab cannot type its
  # clock correction either: acquire and run end report that, and the run is closed by hand with
  # `winlab run end --no-post` (CTE005).
  na=$(steps armed)
  win vnc run-elevated "powershell -ep bypass -c iwr $H/kit/ct.ps1 -o C:\\ct.ps1;iwr $H/kit/go.ps1 -o C:\\go.ps1;C:\\ct.ps1 arm $HOLD"
  wait_step armed "${na:-0}" 300 || { finish; exit 4; }
  if [ -z "$DRY" ] && ! grep '"step": "armed"' "$R/log/collect.jsonl" | tail -1 | grep -q '"ok": true'; then
    say "ABORT: the startup task was not registered"; finish; exit 4
  fi
  say "guest restarting with memory compression off; the startup task plants and applies pressure"
  wait_step planted "${n:-0}" 1200 || { finish; exit 4; }
  [ -z "$DRY" ] && "$W" clock check 2>&1 | grep skew | tee -a "$LOG"
else
  win vnc run-elevated "powershell -ep bypass -c iwr $H/kit/ct.ps1 -o C:\\ct.ps1;C:\\ct.ps1 plant"
  wait_step planted "${n:-0}" 900 || { finish; exit 4; }
fi
if [ -z "$DRY" ] && ! grep '"step": "planted"' "$R/log/collect.jsonl" | tail -1 | grep -q '"ok": true'; then
  say "ABORT: the plant did not report ok"; finish; exit 4
fi
if [ -z "$MCOFF" ]; then
  [ -z "$DRY" ] && sleep 30
  win vnc run-elevated "powershell -ep bypass -c iwr $H/kit/go.ps1 -o C:\\go.ps1;C:\\go.ps1 hog $HOLD"
fi
wait_step hog "${nh:-0}" $((HOLD + 1500)) || say "WARNING: no hog report; the pressure point may not be under pressure"
say "acquire pressure"; win acquire pressure || say "acquire pressure exit $?"
finish
say "=== done $RUN"
[ -z "$DRY" ] && echo "$RUN" > "$R/run_id"
exit 0
