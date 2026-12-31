#!/usr/bin/env bash
# PilothouseAI installer for Linux and macOS (bash 3.2+). Interactive by default; scriptable with flags / environment variables.
#
#   ./install.sh                                  interactive, installs into this folder
#   ./install.sh --install-dir ~/PilothouseAI     copies the program there and installs it there
#   PILOTHOUSE_WEB_PASSWORD=... GROQ_API_KEY=... ./install.sh --non-interactive --litellm no --tts no --web-port 8185
#
# Flags: --install-dir DIR  --non-interactive|-y  --web-port N --bridge-port N --litellm-port N --tts-port N
#        --litellm yes|no|ask  --tts yes|no|ask  --tts-device auto|cpu|cuda  --autostart yes|no|ask  --shortcuts yes|no|ask
#        --no-auth  --import-env-keys  --reset-config  --start  --dry-run-system  --shortcut-root DIR  --python PATH  --task-name NAME
# Environment: PILOTHOUSE_WEB_PASSWORD; provider keys GROQ_API_KEY GEMINI_API_KEY OPENROUTER_API_KEY NVIDIA_API_KEY DEEPSEEK_API_KEY are copied into .env ONLY with --import-env-keys
#
# The Claude page (the bridge) is Windows-only for now, so it is switched off here; the chat page, login, push and TTS work.
# Nothing is installed system-wide and no root rights are needed. The optional autostart (systemd --user / launchd) and the launcher
# entry are created only if you say yes and are recorded so uninstall.sh can remove them.
set -u
set -o pipefail

INSTALL_DIR=""; NONINT=0; WEB_PORT=0; BRIDGE_PORT=0; LITELLM_PORT=0; TTS_PORT=0
LITELLM=ask; TTS=ask; TTS_DEVICE=auto; AUTOSTART=ask; SHORTCUTS=ask
NO_AUTH=0; IMPORT_ENV=0; RESET_CONFIG=0; START=0; DRY=0; SHORTCUT_ROOT=""; PYTHON=""; TASK_NAME="pilothouseai"
SOURCE_URL="https://github.com/FaigBagirov/PilothouseAI/archive/refs/heads/main.tar.gz"

while [ $# -gt 0 ]; do
  case "$1" in
    --install-dir) INSTALL_DIR="$2"; shift 2;;
    --non-interactive|-y|--yes) NONINT=1; shift;;
    --web-port) WEB_PORT="$2"; shift 2;;
    --bridge-port) BRIDGE_PORT="$2"; shift 2;;
    --litellm-port) LITELLM_PORT="$2"; shift 2;;
    --tts-port) TTS_PORT="$2"; shift 2;;
    --litellm) LITELLM="$2"; shift 2;;
    --tts) TTS="$2"; shift 2;;
    --tts-device) TTS_DEVICE="$2"; shift 2;;
    --autostart) AUTOSTART="$2"; shift 2;;
    --shortcuts) SHORTCUTS="$2"; shift 2;;
    --no-auth) NO_AUTH=1; shift;;
    --import-env-keys) IMPORT_ENV=1; shift;;
    --reset-config) RESET_CONFIG=1; shift;;
    --start) START=1; shift;;
    --dry-run-system) DRY=1; shift;;
    --shortcut-root) SHORTCUT_ROOT="$2"; shift 2;;
    --python) PYTHON="$2"; shift 2;;
    --task-name) TASK_NAME="$2"; shift 2;;
    --source-url) SOURCE_URL="$2"; shift 2;;
    -h|--help) sed -n '2,16p' "$0"; exit 0;;
    *) echo "unknown option: $1 (see --help)"; exit 2;;
  esac
done
[ -t 0 ] || NONINT=1

# ------------------------------------------------------------------------------------------------ helpers
step() { printf '\n== %s\n' "$1"; }
ok()   { printf '   [ok] %s\n' "$1"; }
warn() { printf '   [!]  %s\n' "$1"; }
die()  { printf '\nERROR: %s\n' "$1" >&2; exit 1; }

# decide MODE QUESTION DEFAULT_INTERACTIVE(1/0) DEFAULT_NONINTERACTIVE(1/0) -> returns 0 for yes
decide() {
  case "$1" in yes) return 0;; no) return 1;; esac
  if [ "$NONINT" = 1 ]; then [ "$4" = 1 ]; return; fi
  local hint="y/N"; [ "$3" = 1 ] && hint="Y/n"
  local a; read -r -p "$2 [$hint] " a
  if [ -z "$a" ]; then [ "$3" = 1 ]; return; fi
  case "$a" in y|Y|yes|YES|Yes) return 0;; *) return 1;; esac
}

read_secret() { local v; read -r -s -p "$1: " v; printf '\n' >&2; printf '%s' "$v"; }

# ph_setup.py; secrets travel in PH_IN_<NAME> variables of this one shell step only (never on a command line)
ph() { "$VENV_PY" -I "$ROOT/scripts/ph_setup.py" "$@"; }
ph_secret() { # NAME VALUE -- args...
  local name="$1" val="$2"; shift 2
  export "PH_IN_$name=$val"; ph "$@"; local rc=$?; unset "PH_IN_$name"; return $rc
}

# ------------------------------------------------------------------------------------------------ 0. where
step "PilothouseAI installer"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
HAVE_SOURCE=0; [ -n "$HERE" ] && [ -f "$HERE/run.py" ] && [ -f "$HERE/web/server.py" ] && HAVE_SOURCE=1
if [ -z "$INSTALL_DIR" ]; then if [ $HAVE_SOURCE = 1 ]; then INSTALL_DIR="$HERE"; else INSTALL_DIR="$HOME/PilothouseAI"; fi; fi
mkdir -p "$INSTALL_DIR" || die "cannot create $INSTALL_DIR"
ROOT="$(cd "$INSTALL_DIR" && pwd)"
echo "Install folder: $ROOT"
SOURCE="$HERE"
if [ $HAVE_SOURCE = 0 ]; then
  case "$SOURCE_URL" in *"<user>"*) die "Not started from a PilothouseAI checkout and no real --source-url is set. Download the project (git clone or archive) and run install.sh inside it.";; esac
  step "Downloading the program"
  mkdir -p "$ROOT/_download"
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$SOURCE_URL" -o "$ROOT/_download/src.tar.gz" || die "download failed"
  else wget -q "$SOURCE_URL" -O "$ROOT/_download/src.tar.gz" || die "download failed"; fi
  tar -xzf "$ROOT/_download/src.tar.gz" -C "$ROOT/_download" || die "cannot unpack the archive"
  SOURCE="$(find "$ROOT/_download" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  [ -f "$SOURCE/run.py" ] || die "the downloaded archive does not look like PilothouseAI"
fi
INPLACE=0; [ "$(cd "$SOURCE" && pwd)" = "$ROOT" ] && INPLACE=1

# ------------------------------------------------------------------------------------------------ 1. Python
step "Python 3.10 or newer"
SYS_PY=""
for c in "$PYTHON" python3.13 python3.12 python3.11 python3.10 python3 python; do
  [ -z "$c" ] && continue
  command -v "$c" >/dev/null 2>&1 || continue
  if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then SYS_PY="$(command -v "$c")"; break; fi
done
[ -n "$SYS_PY" ] || die "Python 3.10 or newer was not found. Install it (Debian/Ubuntu: sudo apt install python3 python3-venv python3-pip; macOS: brew install python; or https://www.python.org/downloads/) and run this installer again. Use --python PATH to point at one."
ok "Python $("$SYS_PY" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])') at $SYS_PY"
"$SYS_PY" -c 'import venv, ensurepip' 2>/dev/null || die "This Python has no venv/ensurepip (Debian/Ubuntu: sudo apt install python3-venv)."

# ------------------------------------------------------------------------------------------------ 2. files
if [ $INPLACE = 0 ]; then
  step "Copying the program files"
  for i in run.py web bridge scripts tts docs config.example.toml .env.example requirements.txt requirements-litellm.txt requirements-openhands.txt LICENSE README.md install.ps1 install.cmd install.sh uninstall.ps1 uninstall.sh; do
    [ -e "$SOURCE/$i" ] || continue
    tar -C "$SOURCE" --exclude=__pycache__ --exclude='*.pyc' --exclude=venv --exclude=models -cf - "$i" | tar -C "$ROOT" -xf - || die "copy of $i failed"
  done
  ok "program files are in $ROOT"
else ok "installing in place (this folder is the program folder)"; fi

# ------------------------------------------------------------------------------------------------ 3. venv
step "Virtual environment and packages"
export PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONUTF8=1
VENV_PY="$ROOT/venv/bin/python"
if [ ! -x "$VENV_PY" ]; then "$SYS_PY" -m venv "$ROOT/venv" || die "venv creation failed"; ok "created $ROOT/venv"; else ok "venv exists, reusing"; fi
"$VENV_PY" -m pip install --upgrade --progress-bar off pip || die "pip upgrade failed"
"$VENV_PY" -m pip install --progress-bar off -r "$ROOT/requirements.txt" || die "installing requirements failed"
ok "web server and launcher packages installed"
ph manifest --root "$ROOT" --set "mode=$([ $INPLACE = 1 ] && echo inplace || echo copy)" --add created=venv --add created=data >/dev/null

FRESH_CFG=0; if [ $RESET_CONFIG = 1 ] || [ ! -f "$ROOT/config.toml" ]; then FRESH_CFG=1; fi
CFG=()

# ------------------------------------------------------------------------------------------------ 4. LiteLLM
step "LiteLLM gateway (routes the chat to the model providers)"
LITELLM_WAS=0; [ -x "$ROOT/venv-litellm/bin/python" ] && LITELLM_WAS=1
DEF_L=$LITELLM_WAS; [ $FRESH_CFG = 1 ] && DEF_L=1
if decide "$LITELLM" "Install the LiteLLM gateway into its own environment (large download, needed for the chat page)?" $DEF_L $DEF_L; then
  [ -x "$ROOT/venv-litellm/bin/python" ] || "$SYS_PY" -m venv "$ROOT/venv-litellm" || die "venv-litellm creation failed"
  "$ROOT/venv-litellm/bin/python" -m pip install --upgrade --progress-bar off pip || die "pip upgrade failed"
  "$ROOT/venv-litellm/bin/python" -m pip install --progress-bar off -r "$ROOT/requirements-litellm.txt" || die "installing LiteLLM failed"
  [ -x "$ROOT/venv-litellm/bin/litellm" ] || die "litellm was not created in venv-litellm/bin"
  CFG+=(--litellm on --litellm-command "$ROOT/venv-litellm/bin/litellm")
  ph manifest --root "$ROOT" --add created=venv-litellm >/dev/null
  ok "LiteLLM installed"
else
  if [ $FRESH_CFG = 1 ] || [ "$LITELLM" = no ]; then CFG+=(--litellm off); fi
  warn "LiteLLM skipped. The chat page needs a gateway: set [litellm] url in config.toml to your own, or re-run this installer."
fi

# ------------------------------------------------------------------------------------------------ 5. Claude Code
step "Claude Code"
if command -v claude >/dev/null 2>&1; then ok "found $(command -v claude) $(claude --version 2>/dev/null | head -n 1)"
else warn "Claude Code ('claude') was not found; install it from https://docs.claude.com/en/docs/claude-code if you want the Claude page later."; fi
warn "The bridge (Claude page) supports Windows only for now: it is switched off here ([bridge] enabled = false)."
if [ $FRESH_CFG = 1 ]; then CFG+=(--bridge off); fi

# ------------------------------------------------------------------------------------------------ 6. config
step "Configuration"
[ $RESET_CONFIG = 1 ] && CFG+=(--reset)
if [ "$NONINT" = 0 ] && [ "$WEB_PORT$BRIDGE_PORT$LITELLM_PORT" = "000" ]; then
  if ! decide ask "Use the default ports (web 8085, LiteLLM 8090)?" 1 1; then
    read -r -p "Port for the web page [8085]: " a; [[ "$a" =~ ^[0-9]+$ ]] && WEB_PORT=$a
    read -r -p "Port for LiteLLM [8090]: " a; [[ "$a" =~ ^[0-9]+$ ]] && LITELLM_PORT=$a
  fi
fi
[ "$WEB_PORT" -gt 0 ] && CFG+=(--web-port "$WEB_PORT")
[ "$BRIDGE_PORT" -gt 0 ] && CFG+=(--bridge-port "$BRIDGE_PORT")
[ "$LITELLM_PORT" -gt 0 ] && CFG+=(--litellm-port "$LITELLM_PORT")
if [ $NO_AUTH = 1 ]; then CFG+=(--auth off); elif [ $FRESH_CFG = 1 ]; then CFG+=(--auth on); fi
ph init-config --root "$ROOT" "${CFG[@]+"${CFG[@]}"}" || die "writing config.toml failed"
P_WEB="$(ph get --root "$ROOT" --key web.port)"; P_LITELLM="$(ph get --root "$ROOT" --key litellm.port)"
CHK="$P_WEB"; [ "$(ph get --root "$ROOT" --key litellm.enabled)" = "true" ] && CHK="$CHK $P_LITELLM"
for p in $CHK; do ph port-free "$p" >/dev/null 2>&1 || warn "port $p already answers - choose another one with the --*-port flags if this is not an earlier PilothouseAI."; done
ok "config.toml ready (web $P_WEB, litellm $P_LITELLM)"

# ------------------------------------------------------------------------------------------------ 7. secrets
step "Secrets (.env) - typed input is hidden and never shown or logged"
ENV_FILE="$ROOT/.env"
ph set-env --file "$ENV_FILE" --keys NONE >/dev/null            # creates .env from the template, owner-only
for k in GROQ_API_KEY GEMINI_API_KEY OPENROUTER_API_KEY NVIDIA_API_KEY DEEPSEEK_API_KEY; do
  v=""; [ $IMPORT_ENV = 1 ] && v="${!k:-}"             # provider keys are never copied from the environment unless asked
  if [ "$NONINT" = 0 ]; then
    hint="Enter skips"; if ph has-env --file "$ENV_FILE" --name "$k"; then hint="Enter keeps the current key"; elif [ -n "$v" ]; then hint="Enter imports \$$k"; fi
    typed="$(read_secret "$k ($hint)")"
    if [ -n "$typed" ]; then v="$typed"; elif ph has-env --file "$ENV_FILE" --name "$k"; then v=""; fi
  fi
  if [ -n "$v" ]; then ph_secret "$k" "$v" set-env --file "$ENV_FILE" --keys "$k" --overwrite >/dev/null; fi
done
unset v typed
ph gen-key --file "$ENV_FILE" --name LITELLM_MASTER_KEY --prefix sk-ph- >/dev/null
SHOWN_PW=""
if [ $NO_AUTH = 0 ]; then
  pw="${PILOTHOUSE_WEB_PASSWORD:-}"
  HAVE_HASH=0; ph has-env --file "$ENV_FILE" --name WEB_SIMPLE_PASSWORD_HASH && HAVE_HASH=1
  if [ "$NONINT" = 0 ] && [ -z "$pw" ]; then
    if [ $HAVE_HASH = 1 ]; then pw="$(read_secret "Web password (Enter keeps the current one)")"
    else
      while true; do
        p1="$(read_secret "Choose a web password (Enter generates a random one)")"; [ -z "$p1" ] && break
        p2="$(read_secret "Repeat the password")"
        if [ "$p1" = "$p2" ]; then pw="$p1"; break; fi
        warn "The two entries differ, try again."
      done
    fi
  fi
  if [ -z "$pw" ] && [ $HAVE_HASH = 0 ]; then pw="$(ph rand-password)"; SHOWN_PW="$pw"; fi
  if [ -n "$pw" ]; then ph_secret WEB_PASSWORD "$pw" set-password --file "$ENV_FILE" >/dev/null && ok "password stored as a salted hash"; else ok "keeping the current web password"; fi
  unset pw p1 p2
else warn "Login is OFF (--no-auth). The web server will only start on a loopback address (127.0.0.1 / ::1); any other [web] host is refused."; fi

# ------------------------------------------------------------------------------------------------ 8. TTS
step "Text to speech (optional)"
TTS_WAS=0; [ "$(ph get --root "$ROOT" --key tts.enabled)" = "true" ] && TTS_WAS=1
if decide "$TTS" "Install local Russian text-to-speech (Silero; downloads PyTorch + a 140 MB model; models are CC BY-NC, non-commercial use)?" $TTS_WAS $TTS_WAS; then
  DEVICE="$TTS_DEVICE"; INDEX=""
  if [ "$(uname -s)" = "Linux" ]; then
    TAG="$(ph cuda-tag)"
    if [ "$DEVICE" = auto ]; then
      DEVICE=cpu
      if [ "$TAG" != cpu ] && [ "$NONINT" = 0 ] && decide ask "An NVIDIA GPU was found (wheel set $TAG). Use CUDA PyTorch (about 2.5 GB) instead of the CPU build (about 200 MB)?" 1 0; then DEVICE=cuda; fi
    fi
    if [ "$DEVICE" = cuda ] && [ "$TAG" = cpu ]; then warn "No usable NVIDIA driver found: using the CPU build."; DEVICE=cpu; fi
    if [ "$DEVICE" = cuda ]; then INDEX="https://download.pytorch.org/whl/$TAG"; else INDEX="https://download.pytorch.org/whl/cpu"; fi
  else DEVICE=cpu; fi                                           # macOS: the default PyPI wheel (CPU / Apple GPU)
  TTS_PY="$ROOT/tts/venv/bin/python"
  [ -x "$TTS_PY" ] || "$SYS_PY" -m venv "$ROOT/tts/venv" || die "tts venv creation failed"
  "$TTS_PY" -m pip install --upgrade --progress-bar off pip || die "pip upgrade failed"
  echo "   Installing PyTorch ($DEVICE) - this is a big download ..."
  if [ -n "$INDEX" ]; then "$TTS_PY" -m pip install --progress-bar off torch --index-url "$INDEX" || die "PyTorch install failed"
  else "$TTS_PY" -m pip install --progress-bar off torch || die "PyTorch install failed"; fi
  "$TTS_PY" -m pip install --progress-bar off -r "$ROOT/tts/requirements-tts.txt" || die "installing TTS packages failed"
  SILERO_MODEL_DIR="$ROOT/data/tts/models" "$TTS_PY" "$ROOT/tts/silero_server.py" --download || die "model download failed"
  T=(init-config --root "$ROOT" --tts on --tts-python "$TTS_PY" --tts-device "$DEVICE"); [ "$TTS_PORT" -gt 0 ] && T+=(--tts-port "$TTS_PORT")
  ph "${T[@]}" >/dev/null
  ph manifest --root "$ROOT" --add created=tts/venv >/dev/null
  TP="$(ph get --root "$ROOT" --key tts.port)"
  ph port-free "$TP" >/dev/null 2>&1 || warn "TTS port $TP already answers (another program?). Re-run with --tts-port <free port> before starting, or the bundled server will not start."
  ok "Silero TTS installed ($DEVICE); it starts together with the other services"
elif [ "$TTS" = no ] || [ $FRESH_CFG = 1 ]; then
  ph init-config --root "$ROOT" --tts off >/dev/null; ok "TTS is off: the web pages hide all read-aloud controls"
else echo "   not touched"; fi

# ------------------------------------------------------------------------------------------------ 9. launchers, autostart, entry
step "Start scripts"
cat > "$ROOT/scripts/pilothouseai.sh" <<EOF
#!/usr/bin/env bash
# start | stop | status (generated by install.sh)
cd "\$(dirname "\$0")/.." || exit 1
exec venv/bin/python run.py "\${1:-start}"
EOF
chmod +x "$ROOT/scripts/pilothouseai.sh"
ok "scripts/pilothouseai.sh start|stop|status"

step "Start at login (optional)"
if decide "$AUTOSTART" "Start PilothouseAI automatically when you log in (user level, no root)?" 0 0; then
  if [ "$(uname -s)" = "Linux" ]; then
    UNIT_DIR="${SHORTCUT_ROOT:+$SHORTCUT_ROOT/systemd-user}"; UNIT_DIR="${UNIT_DIR:-$HOME/.config/systemd/user}"
    UNIT="$UNIT_DIR/$TASK_NAME.service"
    UNIT_TEXT="[Unit]
Description=PilothouseAI
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$ROOT
ExecStart=$ROOT/venv/bin/python $ROOT/run.py supervise --config $ROOT/config.toml
Restart=on-failure

[Install]
WantedBy=default.target"
    if [ $DRY = 1 ]; then echo "   DRY RUN: would write $UNIT and run: systemctl --user enable --now $TASK_NAME"; printf '%s\n' "$UNIT_TEXT" | sed 's/^/      | /'
    else
      mkdir -p "$UNIT_DIR"; printf '%s\n' "$UNIT_TEXT" > "$UNIT"
      ph manifest --root "$ROOT" --add "file=$UNIT" >/dev/null
      if [ -z "$SHORTCUT_ROOT" ]; then systemctl --user daemon-reload && systemctl --user enable --now "$TASK_NAME" && ph manifest --root "$ROOT" --set "systemd=$TASK_NAME" >/dev/null && ok "systemd user service '$TASK_NAME' enabled"; else ok "unit written to $UNIT (not enabled: --shortcut-root given)"; fi
    fi
  else
    PLIST_DIR="${SHORTCUT_ROOT:+$SHORTCUT_ROOT/LaunchAgents}"; PLIST_DIR="${PLIST_DIR:-$HOME/Library/LaunchAgents}"
    PLIST="$PLIST_DIR/com.pilothouseai.plist"
    PLIST_TEXT="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\"><dict>
<key>Label</key><string>com.pilothouseai</string>
<key>ProgramArguments</key><array><string>$ROOT/venv/bin/python</string><string>$ROOT/run.py</string><string>supervise</string><string>--config</string><string>$ROOT/config.toml</string></array>
<key>WorkingDirectory</key><string>$ROOT</string>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
</dict></plist>"
    if [ $DRY = 1 ]; then echo "   DRY RUN: would write $PLIST and run: launchctl load $PLIST"
    else
      mkdir -p "$PLIST_DIR"; printf '%s\n' "$PLIST_TEXT" > "$PLIST"
      ph manifest --root "$ROOT" --add "file=$PLIST" >/dev/null
      if [ -z "$SHORTCUT_ROOT" ]; then launchctl load "$PLIST" && ph manifest --root "$ROOT" --set "launchd=$PLIST" >/dev/null && ok "launchd agent loaded"; fi
    fi
  fi
else echo "   skipped"; fi

step "Application menu entry (optional)"
if [ "$(uname -s)" = "Linux" ] && decide "$SHORTCUTS" "Create an application-menu entry that starts PilothouseAI and opens the page?" 0 0; then
  APPS="${SHORTCUT_ROOT:+$SHORTCUT_ROOT/applications}"; APPS="${APPS:-${XDG_DATA_HOME:-$HOME/.local/share}/applications}"
  DESK="$APPS/pilothouseai.desktop"
  mkdir -p "$APPS"
  cat > "$DESK" <<EOF
[Desktop Entry]
Type=Application
Name=PilothouseAI
Comment=Start PilothouseAI and open the page
Exec=sh -c '"$ROOT/venv/bin/python" "$ROOT/run.py" start && "$ROOT/venv/bin/python" "$ROOT/scripts/ph_setup.py" open-ui --root "$ROOT"'
Terminal=false
Categories=Network;Utility;
EOF
  ph manifest --root "$ROOT" --add "file=$DESK" >/dev/null; ok "entry created: $DESK"
else echo "   skipped"; fi

# ------------------------------------------------------------------------------------------------ 10. finish
step "Done"
START_NOW=$START
if [ $START = 0 ] && [ "$NONINT" = 0 ]; then decide ask "Start PilothouseAI now?" 1 0 && START_NOW=1; fi
if [ "$START_NOW" = 1 ]; then ( cd "$ROOT" && "$VENV_PY" run.py start ); fi
echo
echo "Installed in:      $ROOT"
echo "Web page:          http://127.0.0.1:$P_WEB/"
echo "Settings:          $ROOT/config.toml      (secrets: $ROOT/.env, owner-only)"
echo "Data (chats etc.): $ROOT/data"
echo "Start / stop:      $ROOT/scripts/pilothouseai.sh start|stop|status"
echo "Uninstall:         $ROOT/uninstall.sh"
if [ -n "$SHOWN_PW" ]; then echo; echo "Generated web password (shown only now, only a hash is stored): $SHOWN_PW"; fi
