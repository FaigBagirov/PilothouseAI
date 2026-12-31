#!/usr/bin/env bash
# Removes what install.sh created: stops the services this install started, removes the autostart unit / launcher entry that were
# recorded in .pilothouse-install.json, deletes the virtual environments and (unless --keep-data) the data, config.toml and .env.
# In-place installs keep the program files; copied installs lose the whole folder.
#
#   ./uninstall.sh                 asks
#   ./uninstall.sh --yes           no questions
#   ./uninstall.sh --yes --keep-data
#   ./uninstall.sh --dry-run
set -u
ROOT=""; YES=0; KEEP=0; DRY=0; FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --install-dir) ROOT="$2"; shift 2;;
    --yes|-y|--non-interactive) YES=1; shift;;
    --keep-data) KEEP=1; shift;;
    --dry-run) DRY=1; shift;;
    --force) FORCE=1; shift;;
    -h|--help) sed -n '2,10p' "$0"; exit 0;;
    *) echo "unknown option: $1"; exit 2;;
  esac
done
[ -n "$ROOT" ] || ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
ROOT="$(cd "$ROOT" && pwd)" || { echo "No such folder"; exit 1; }
[ -f "$ROOT/run.py" ] || { echo "ERROR: $ROOT does not look like a PilothouseAI folder (no run.py)."; exit 1; }
[ "$ROOT" = "/" ] || [ "$ROOT" = "$HOME" ] && { echo "ERROR: refusing to work on $ROOT"; exit 1; }
MAN="$ROOT/.pilothouse-install.json"
if [ ! -f "$MAN" ] && [ $FORCE = 0 ]; then echo "ERROR: no install record (.pilothouse-install.json) in $ROOT. Use --force to clean the usual folders anyway."; exit 1; fi

# the install record is plain JSON written by ph_setup.py; read it with whatever python is at hand
mget() { # key -> prints value(s), one per line
  PY="$ROOT/venv/bin/python"; [ -x "$PY" ] || PY="$(command -v python3 || command -v python)"
  "$PY" -c 'import json,sys
d=json.load(open(sys.argv[1])); v=d.get(sys.argv[2],"")
print("\n".join(v) if isinstance(v,list) else v)' "$MAN" "$1" 2>/dev/null
}
MODE=inplace; [ -f "$MAN" ] && MODE="$(mget mode)"
rm_path() { [ -e "$1" ] || return 0; if [ $DRY = 1 ]; then echo "   DRY RUN: would remove $1"; else rm -rf -- "$1"; echo "   removed $1"; fi; }

echo "Uninstalling PilothouseAI from $ROOT ($([ "$MODE" = copy ] && echo 'copied install: the folder is removed' || echo 'in-place install: program files stay'))"
if [ $YES = 0 ] && [ $DRY = 0 ]; then
  if [ $KEEP = 0 ]; then read -r -p "Also delete your chats, config.toml and secrets (.env)? [y/N] " a; case "$a" in y|Y|yes) ;; *) KEEP=1;; esac; fi
  read -r -p "Remove PilothouseAI from $ROOT now? [y/N] " a; case "$a" in y|Y|yes) ;; *) echo "Nothing changed."; exit 0;; esac
fi

# 1. services
if [ -x "$ROOT/venv/bin/python" ]; then
  echo "Stopping services started by this install ..."
  if [ $DRY = 1 ]; then echo "   DRY RUN: run.py stop"; else ( cd "$ROOT" && venv/bin/python run.py stop ) || true; fi
fi

# 2. autostart
if [ -f "$MAN" ]; then
  SD="$(mget systemd)"; LD="$(mget launchd)"
  if [ -n "$SD" ]; then
    echo "Removing systemd user service '$SD' ..."
    if [ $DRY = 0 ]; then systemctl --user disable --now "$SD" 2>/dev/null || true; fi
  fi
  if [ -n "$LD" ]; then echo "Unloading launchd agent ..."; [ $DRY = 0 ] && { launchctl unload "$LD" 2>/dev/null || true; }; fi
  mget file | while IFS= read -r f; do [ -n "$f" ] && rm_path "$f"; done
  [ -n "$SD" ] && [ $DRY = 0 ] && systemctl --user daemon-reload 2>/dev/null
fi

# 3. files
cd "$(dirname "$ROOT")" || cd /
GEN="venv venv-litellm tts/venv _download .pilothouse-install.json scripts/pilothouseai.sh"
DATA="data config.toml .env"
if [ "$MODE" != copy ]; then
  for g in $GEN; do rm_path "$ROOT/$g"; done
  [ $KEEP = 0 ] && for u in $DATA; do rm_path "$ROOT/$u"; done
  [ $DRY = 0 ] && find "$ROOT" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null
elif [ $KEEP = 0 ]; then
  rm_path "$ROOT"
else
  for f in "$ROOT"/* "$ROOT"/.[!.]*; do
    n="$(basename "$f")"; case " $DATA " in *" $n "*) continue;; esac
    rm_path "$f"
  done
fi
if [ $DRY = 0 ]; then if [ -d "$ROOT" ]; then echo "Left in $ROOT: $(ls -A "$ROOT" | tr '\n' ' ')"; else echo "[ok] the install folder is gone"; fi; fi
echo "Done. Python itself, Claude Code and your Claude sessions were not touched."
