#!/bin/bash
# fast_run_as_r00t.sh — LazyOwn full-stack orchestrator
#
# Speed-run launcher: brings up every core service in a tmux session.
#
# Fixed panes:
#   [0] Recon        — lazynmap full scan
#   [1] Network      — addhosts + ping sweep
#   [2] C2 implant   — createcredentials + c2 launch
#   [3] Auto-loop    — autonomous loop (waits SLEEP_START)
#   [4] lazyc2       — Flask C2 server (unprivileged)
#   [5] www          — HTTP file server + certs
#   [6] VPN          — tun interface
#
# Optional panes (driven by payload.json flags):
#   DeepSeek/Ollama, Discord C2, Telegram C2, Cloudflare tunnel, NC revshell

SESSION="lazyown_sessions"
VPN=1
VENV_PATH="env"
JSON_FILE="payload.json"
NO_ATTACH=0   # set to 1 by --no-attach (MCP mode -- skip tmux attach at the end)
TARGET_UID=1000
TARGET_GID=1000
CHOWN_INTERVAL=30
# Seconds to wait for the LazyOwn shell to finish loading plugins and reach
# its prompt before typed follow-up commands are sent into the pane.
STARTUP_WAIT=25

# ── Pretty-print helpers ──────────────────────────────────────────────────────
log()    { gum log --time rfc822 --level info "    [+] $*"; }
spin()   { gum spin --spinner dot --title "$*" -- sleep 0.1; }
err_box(){ gum style \
               --foreground 212 --border-foreground 212 --border double \
               --align center --width 50 --margin "1 2" --padding "2 4" \
               "$*"; }

# ── Read payload.json ─────────────────────────────────────────────────────────
_jq() { jq -r ".$1" "$JSON_FILE"; }

C2_PORT=$(_jq c2_port)
DOMAIN=$(_jq domain)
C2_USER=$(_jq c2_user)
C2_PASS=$(_jq c2_pass)
SLEEP_START=$(_jq sleep_start)
OS_ID=$(_jq os_id)
ENABLE_TELEGRAM_C2=$(_jq enable_telegram_c2)
ENABLE_DISCORD_C2=$(_jq enable_discord_c2)
ENABLE_DEEPSEEK=$(_jq enable_deepseek)
LOCAL_LLM=$(_jq local_llm)
[[ -z "$LOCAL_LLM" || "$LOCAL_LLM" == "null" ]] && LOCAL_LLM="none"
# Legacy flag: enable_deepseek=true without local_llm means the ollama pane.
[[ "$ENABLE_DEEPSEEK" == "true" && "$LOCAL_LLM" == "none" ]] && LOCAL_LLM="ollama"
ENABLE_NC=$(_jq enable_nc)
ENABLE_CF=$(_jq enable_cloudflare)
CERTPASS=$(_jq cert_pass)
TUNNEL=""

if [[ -z "$CERTPASS" || "$CERTPASS" == "null" ]]; then
    CERTPASS=$(openssl rand -hex 16)
    log "Generated random cert password (stored in payload.json cert_pass)"
    tmp=$(mktemp)
    jq --arg v "$CERTPASS" '.cert_pass = $v' "$JSON_FILE" > "$tmp" && mv "$tmp" "$JSON_FILE"
fi

# ── Ensure gum is installed ───────────────────────────────────────────────────
ensure_gum() {
    command -v gum &>/dev/null && return
    sudo mkdir -p /etc/apt/keyrings
    curl -fsSL https://repo.charm.sh/apt/gpg.key \
        | sudo gpg --dearmor -o /etc/apt/keyrings/charm.gpg
    echo "deb [signed-by=/etc/apt/keyrings/charm.gpg] https://repo.charm.sh/apt/ * *" \
        | sudo tee /etc/apt/sources.list.d/charm.list
    sudo apt update && sudo apt install -y gum
}

# ── Dependency check ──────────────────────────────────────────────────────────
check_deps() {
    for dep in tmux jq go; do
        command -v "$dep" &>/dev/null && continue
        err_box "Error: $dep is required but not installed."
        exit 1
    done
}

# ── Re-exec as root if needed ─────────────────────────────────────────────────
check_sudo() {
    [[ "$EUID" -eq 0 ]] && return
    err_box "[S] This script will reload as r00t ..."
    local extra_flags=""
    [[ "$NO_ATTACH" -eq 1 ]] && extra_flags="--no-attach"
    exec sudo "$0" --vpn "$VPN" $extra_flags
}

# ── CLI argument parsing ──────────────────────────────────────────────────────
parse_args() {
    while [[ "$#" -gt 0 ]]; do
        case $1 in
            --vpn)
                [[ "$2" =~ ^[0-9]+$ ]] \
                    || { err_box "Error: --vpn must be an integer."; exit 1; }
                VPN=$2; shift ;;
            --no-attach)
                NO_ATTACH=1 ;;   # MCP/automation mode: skip blocking tmux attach
            *) err_box "Error: Unknown option: $1"; exit 1 ;;
        esac
        shift
    done
}

# ── tmux helpers ──────────────────────────────────────────────────────────────

# Send one or more commands to the active tmux pane
t_send() {
    for cmd in "$@"; do tmux send-keys -t "$SESSION" "$cmd" C-m; done
}

# Open a new pane (split v or h), start LazyOwn shell with optional run flags,
# then send any follow-up commands once the shell is up.
# Usage: t_lazyown <v|h> <delay_secs> <run_flags> [cmd1] [cmd2] ...
t_lazyown() {
    local split=$1 delay=$2 flags=$3; shift 3
    tmux split-window "-${split}"
    t_send "sleep ${delay} && bash -c './run ${flags}'"
    [[ "$#" -gt 0 ]] && sleep "${STARTUP_WAIT}"
    for cmd in "$@"; do
        t_send "$cmd"
        sleep 2
    done
}

# Open a new pane running a command as unprivileged user 1000 (with venv).
# Usage: t_priv_user <v|h> <command_string>
t_priv_user() {
    local split=$1; shift
    tmux split-window "-${split}"
    t_send "sleep 5 && sudo -u \#1000 bash -c 'source \"${VENV_PATH}/bin/activate\" && $*'"
}

# ── Background chown watcher ──────────────────────────────────────────────────
# Re-chowns the project tree to the operator UID/GID every $CHOWN_INTERVAL
# seconds while the tmux session is alive, so root-owned writes from the panes
# do not leave files the unprivileged user cannot read on the next ./run.
# Survives the parent script exiting (MCP mode --no-attach).
start_chown_watcher() {
    local project_root="$PWD"
    local session_name="$SESSION"
    local uid="$TARGET_UID"
    local gid="$TARGET_GID"
    local interval="$CHOWN_INTERVAL"
    nohup setsid bash -c "
        trap 'chown -R ${uid}:${gid} \"${project_root}\" 2>/dev/null; exit 0' TERM INT
        while tmux has-session -t '${session_name}' 2>/dev/null || pgrep -f 'lazyown.py' >/dev/null 2>&1; do
            chown -R ${uid}:${gid} '${project_root}' 2>/dev/null
            chown ${uid}:${gid} '${project_root}/payload.json' 2>/dev/null
            chmod 644 '${project_root}/payload.json' 2>/dev/null
            sleep ${interval}
        done
        chown -R ${uid}:${gid} '${project_root}' 2>/dev/null
        chown ${uid}:${gid} '${project_root}/payload.json' 2>/dev/null
        chmod 644 '${project_root}/payload.json' 2>/dev/null
    " >/dev/null 2>&1 &
    disown
}

# ── Stale C2 cleanup ──────────────────────────────────────────────────────────
# A lazyc2.py left over from a previous run keeps the C2 port bound, so the
# fresh instance dies with "Address already in use". Kill only stale C2
# processes whose working directory is THIS installation.
kill_stale_c2() {
    local port="$1"
    for pid in $(pgrep -f "lazyc2\.py" 2>/dev/null); do
        local cwd
        cwd=$(readlink "/proc/${pid}/cwd" 2>/dev/null)
        if [[ "$cwd" == "$PWD" ]]; then
            kill "$pid" 2>/dev/null || true
            log "Killed stale C2 process (pid ${pid})."
        fi
    done
    sleep 1
    if command -v fuser &>/dev/null; then
        fuser -k "${port}/tcp" 2>/dev/null || true
        sleep 1
    fi
}

# ── Stale LazyOwn pane cleanup ────────────────────────────────────────────────
# Panes from a previous run keep the auto-crypto flock and the tmux layout
# alive, so a fresh shell blocks in session decryption and never reaches its
# command. Kill only "-c" shells whose working directory is THIS install (an
# interactive ./run is left untouched), then drop the stale tmux session so a
# new one starts clean.
kill_stale_lazyown() {
    local pid cwd
    for pid in $(pgrep -f "lazyown\.py -c" 2>/dev/null); do
        cwd=$(readlink "/proc/${pid}/cwd" 2>/dev/null)
        if [[ "$cwd" == "$PWD" ]]; then
            kill "$pid" 2>/dev/null || true
            log "Killed stale LazyOwn pane (pid ${pid})."
        fi
    done
    sleep 1
    if tmux has-session -t "$SESSION" 2>/dev/null; then
        tmux kill-session -t "$SESSION" 2>/dev/null || true
        log "Killed stale tmux session '$SESSION'."
    fi
}

# ── Entry point ───────────────────────────────────────────────────────────────
ensure_gum
log "Start the OPSEC."

parse_args "$@"
check_deps

spin "Host discovery..."
./modules/hostdiscover.sh 2>/dev/null &

[[ "$ENABLE_CF" == "true" ]] && TUNNEL="1"

log "Checking sudo."
check_sudo

kill_stale_c2 "$C2_PORT"
kill_stale_lazyown

python3 scripts/key.py
log "Start the session."

touch sessions/sessionLazyOwn.json
spin "Chmod..."
chmod 777 sessions/sessionLazyOwn.json
spin "Chown..."
chown 1000:1000 . -R
spin "Start chown watcher..."
start_chown_watcher
log "Chown watcher armed (interval ${CHOWN_INTERVAL}s)."

# ── Build tmux workspace ──────────────────────────────────────────────────────
tmux new-session -d -s "$SESSION"

# [0] Recon — full nmap scan
t_send "sleep 5 && bash -c './run -c nmap'"

# [1] Network — add hosts to /etc/hosts + ping sweep
t_lazyown v 5 "-c ping" "addhosts $DOMAIN"

# [opt] Local LLM inference (operator picks the leg in payload.json local_llm)
[[ "$LOCAL_LLM" == "ollama" || "$LOCAL_LLM" == "both" ]] && \
    t_priv_user v "ollama run deepseek-r1:1.5b"
[[ "$LOCAL_LLM" == "llamacpp" || "$LOCAL_LLM" == "both" ]] && \
    t_priv_user v "bash scripts/lazy_llamacpp_serve.sh"

# [opt] Discord C2 bot
[[ "$ENABLE_DISCORD_C2" == "true" ]] && \
    t_priv_user v "python3 -W ignore discord_c2.py"

# [2] C2 implant — generate credentials then launch implant
t_lazyown v 5 "-c createcredentials" "c2 no_priv $OS_ID $TUNNEL"

# [3] Auto-loop — waits SLEEP_START seconds so C2 server is up before starting
t_lazyown h "$SLEEP_START" "-c auto"

# [4] lazyc2 — Flask C2 server (runs as unprivileged user 1000)
#
# The command is NOT typed raw into the pane: the pane shell is an
# interactive zsh and any C2 credential containing `!` (or $, backticks)
# dies on zsh history expansion ("event not found") before sudo runs.
# A launcher script + env file generated here keeps quoting out of the
# interactive shell entirely.
tmux split-window -h
cat > sessions/c2_launch.env <<EOF
LAZY_C2_PORT=$(printf %q "$C2_PORT")
LAZY_C2_USER=$(printf %q "$C2_USER")
LAZY_C2_PASS=$(printf %q "$C2_PASS")
EOF
cat > sessions/c2_launch.sh <<'EOF'
#!/bin/bash
source "sessions/c2_launch.env"
source "env/bin/activate"
sleep 9
exec python3 -W ignore lazyc2.py "$LAZY_C2_PORT" "$LAZY_C2_USER" "$LAZY_C2_PASS"
EOF
chmod 0755 sessions/c2_launch.sh
t_send "chown 1000:1000 payload.json sessions/c2_launch.env sessions/c2_launch.sh && chmod 644 payload.json sessions/c2_launch.env && sudo -u \\#1000 bash sessions/c2_launch.sh"

# Return to pane 0 to add www + vpn side by side
tmux select-pane -t 0

# [5] HTTP file server + certs (www)
tmux split-window -h
t_send "bash -c './run -c www'"

# [6] VPN — bring up tun interface
tmux split-window -h
t_send "bash -c './run -c \"vpn ${VPN}\"'"

# [opt] Netcat reverse shell listener
if [[ "$ENABLE_NC" == "true" ]]; then
    t_lazyown v 0 "" "createrevshell" "rnc"
fi

# [opt] Telegram C2 bot
[[ "$ENABLE_TELEGRAM_C2" == "true" ]] && \
    t_priv_user v "python3 -W ignore telegram_c2.py"

# [opt] Cloudflare tunnel
if [[ "$ENABLE_CF" == "true" ]]; then
    tmux split-window -v
    t_send "sleep 5 && sudo -u \#1000 bash -c './run'" "cloudflare_tunnel"
fi

tmux select-pane -t 5
log "Session ready."
if [[ "$NO_ATTACH" -eq 1 ]]; then
    log "MCP mode: tmux session '$SESSION' is running — attach manually: tmux attach -t $SESSION"
else
    log "Attaching to session..."
    tmux attach -t "$SESSION"
fi
