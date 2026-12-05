#!/usr/bin/env bash
# run_cat.sh - the browser demonstration: a cat gallery in a Chrome Incognito window, then memory
# pressure, then the pagefile. One run on a WinLab host (the study's VM controller).
#
# USAGE:
#   demo/run_cat.sh RUNTAG KITDIR [--hold=SECONDS] [--view=SECONDS] [--dry-run]
#   demo/run_cat.sh -h | --help | -v | --version
#
# OPTIONS:
#   RUNTAG        six letters or digits
#   KITDIR        the kit/ folder cat_kit.py wrote, plus chrome.msi (the Chrome enterprise MSI)
#   --hold=N      seconds the memory hog holds at its floor (default 180)
#   --view=N      seconds the gallery stays on screen before the pressure starts (default 120)
#   --minimize    after viewing, minimize every window (the Incognito window stays open) and wait
#                 60 s before the pressure, as a user who moves on to something else would
#   --dry-run     print the steps; run nothing, write nothing
#
# DESCRIPTION:
#   winlab run begin (revert) -> kit server up -> net up (lab scope) -> ct.ps1 chrome (installs Chrome
#   into the run's overlay) -> Chrome opened with --incognito on the gallery -> screenshot -> ct.ps1
#   hog with the Incognito window still open -> screenshot -> acquire pressure -> net down -> run end
#   (post, shutdown, post-shutdown) -> server down. Every step goes to $R/driver.log with a UTC stamp.
#   Results: $R = MCSTORE_ROOT/RUNTAG.
#
# ENVIRONMENT: WINLAB (~/.local/bin/winlab), MCSTORE_ROOT (/mnt/lab/winlab/mcstore)
# EXIT: 0 done, 2 usage, 3 winlab or the server refused, 4 the guest never reported a step
VERSION="0.1.0"
set -uo pipefail
case "${1:-}" in -h|--help|"") sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0;; -v|--version) echo "$VERSION"; exit 0;; esac
[ $# -ge 2 ] || { echo "run_cat.sh: RUNTAG and KITDIR are both needed (see --help)" >&2; exit 2; }
TAG=$1; KIT=$2; HOLD=180; VIEW=120; DRY=""; MIN=""
for opt in "${@:3}"; do
  case "$opt" in --hold=*) HOLD=${opt#--hold=};; --view=*) VIEW=${opt#--view=};; --dry-run) DRY=1;; --minimize) MIN=1;;
    *) echo "run_cat.sh: unknown option $opt (see --help)" >&2; exit 2;; esac
done
[[ "$TAG" =~ ^[A-Za-z0-9]{6}$ ]] || { echo "run_cat.sh: RUNTAG must be six letters or digits" >&2; exit 2; }
[[ "$HOLD" =~ ^[0-9]+$ && "$VIEW" =~ ^[0-9]+$ ]] || { echo "run_cat.sh: --hold and --view take seconds" >&2; exit 2; }
[ -f "$KIT/gallery.html" ] && [ -f "$KIT/chrome.msi" ] || { echo "run_cat.sh: $KIT needs gallery.html and chrome.msi" >&2; exit 2; }
W=${WINLAB:-$HOME/.local/bin/winlab}
R=${MCSTORE_ROOT:-/mnt/lab/winlab/mcstore}/$TAG
HERE=$(cd "$(dirname "$0")/.." && pwd)
H=http://192.168.122.1:6969
LOG=$R/driver.log
CHROME='"C:\Program Files\Google\Chrome\Application\chrome.exe"'

say() { if [ -n "$DRY" ]; then echo "$*"; else echo "$(date -u +%FT%TZ) $*" | tee -a "$LOG"; fi; }
win() { if [ -n "$DRY" ]; then echo "  winlab $*"; return 0; fi; "$W" "$@" >>"$LOG" 2>&1; }
shot() { if [ -n "$DRY" ]; then echo "  screenshot $1"; return 0; fi; "$W" vnc screenshot "$R/$1.png" >>"$LOG" 2>&1 || say "screenshot $1 failed"; }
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
finish() {
  win net down; say "net down"
  win run end; say "run end"
  [ -n "${SERVER:-}" ] && kill "$SERVER" 2>/dev/null
  say "server stopped"
}

if [ -n "$DRY" ]; then echo "DRY RUN: $TAG view $VIEW hold $HOLD; R=$R"
else
  mkdir -p "$R/log"; touch "$R/log/collect.jsonl"
  rm -rf "$R/kit"; cp -r "$KIT" "$R/kit" && cp "$HERE/ct.ps1" "$R/kit/" || { echo "run_cat.sh: cannot stage the kit" >&2; exit 2; }
  say "=== cat run $TAG view $VIEW hold $HOLD${MIN:+ minimize} gallery sha256 $(sha256sum "$R/kit/gallery.html" | cut -c1-16) commit $(git -C "$HERE" rev-parse --short HEAD 2>/dev/null)"
  if ss -ltn | grep -qE '192\.168\.122\.1:6969 '; then say "ABORT: something already listens on 6969"; exit 3; fi
fi
if [ -n "$DRY" ]; then echo "  winlab run begin cat-$TAG"; RUN=DRYRUN
else RUN=$("$W" run begin "cat-$TAG" 2>>"$LOG" | tail -1); fi
say "run id $RUN"
[ -n "$RUN" ] || { say "ABORT: winlab run begin gave no run id"; exit 3; }
if [ -n "$DRY" ]; then echo "  server up: python3 \$HERE/ct_server.py --kit \$R/kit --log-dir \$R/log"
else
  nohup python3 "$HERE/ct_server.py" --kit "$R/kit" --log-dir "$R/log" >"$R/server.out" 2>&1 &
  SERVER=$!; sleep 2
  kill -0 "$SERVER" 2>/dev/null || { say "ABORT: server exited: $(tail -2 "$R/server.out")"; SERVER=""; finish; exit 3; }
fi
win net up --scope lab; say "net up"
win vnc run "ipconfig /renew"; [ -z "$DRY" ] && sleep 20

nc=$(steps chrome)
win vnc run-elevated "powershell -ep bypass -c iwr $H/kit/ct.ps1 -o C:\\ct.ps1;C:\\ct.ps1 chrome"
wait_step chrome "${nc:-0}" 900 || { finish; exit 4; }
if [ -z "$DRY" ] && ! grep '"step": "chrome"' "$R/log/collect.jsonl" | tail -1 | grep -q '"ok": true'; then
  say "ABORT: Chrome did not install"; finish; exit 4
fi
win vnc run "$CHROME --incognito --no-first-run --no-default-browser-check $H/kit/gallery.html"
say "Chrome Incognito opened on the gallery; viewing ${VIEW}s"
[ -z "$DRY" ] && sleep "$VIEW"
shot gallery
if [ -n "$MIN" ]; then
  win vnc run "powershell -w hidden -c (New-Object -ComObject Shell.Application).MinimizeAll()"
  say "all windows minimized; the Incognito window stays open"
  [ -z "$DRY" ] && sleep 60
  shot minimized
fi

nh=$(steps hog)
win vnc run-elevated "powershell -ep bypass -f C:\\ct.ps1 hog $HOLD"
wait_step hog "${nh:-0}" $((HOLD + 1500)) || say "WARNING: no hog report; the pressure point may not be under pressure"
shot after-hog
say "acquire pressure"; win acquire pressure || say "acquire pressure exit $?"
finish
say "=== done $RUN"
[ -z "$DRY" ] && echo "$RUN" > "$R/run_id"
exit 0
