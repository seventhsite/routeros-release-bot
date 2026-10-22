#!/bin/bash
#
# Keeps the bot up to date: base Docker image (latest stable Python 3),
# Python dependencies and local code changes. Rebuilds only when something
# changed, runs tests against the new image and restarts the container only
# if they pass. Otherwise the running container is left untouched.
#
# Usage: ./update.sh [--force] [--check]
#   --force  rebuild and restart even if nothing changed
#   --check  only report what is outdated, change nothing
#
# Notifications go to a private chat via the Zabbix bot (NOT the release channel).
# Set in .env:
#   ZABBIX_BOT_TOKEN=...   token of the Zabbix alerts bot
#   ZABBIX_CHAT_ID=...     your user ID (you must /start the bot first)

set -euo pipefail

PROJECT_DIR="/opt/routeros-release-bot"
ENV_FILE="$PROJECT_DIR/.env"
SERVICE="mikrotik-notify"
CONTAINER="mikrotik-notify"
LOG_TAG="routeros-release-bot-update"
IGNORED_PACKAGES="pip setuptools wheel"
# Files baked into the image; a difference from the running container means local changes
TRACKED_FILES="check_ros_update.py requirements.txt"

FORCE=false
CHECK_ONLY=false
for arg in "$@"; do
    case "$arg" in
        --force) FORCE=true ;;
        --check) CHECK_ONLY=true ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

# Logging function for systemd journal
log_info() {
    echo "INFO: $1" | systemd-cat -t "$LOG_TAG" -p info
    echo "INFO: $1"
}

log_error() {
    echo "ERROR: $1" | systemd-cat -t "$LOG_TAG" -p err
    echo "ERROR: $1" >&2
}

log_warning() {
    echo "WARNING: $1" | systemd-cat -t "$LOG_TAG" -p warning
    echo "WARNING: $1"
}

# Read a single variable from .env without exporting the rest of it
read_env_var() {
    [ -f "$ENV_FILE" ] || return 0
    { grep -E "^$1=" "$ENV_FILE" || true; } | tail -n1 | cut -d= -f2- | sed -e 's/^["'\'']//' -e 's/["'\'']$//'
}

html_escape() {
    sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' <<< "$1"
}

NOTIFY_CHAT_ID="${ZABBIX_CHAT_ID:-$(read_env_var ZABBIX_CHAT_ID)}"
NOTIFY_BOT_TOKEN="${ZABBIX_BOT_TOKEN:-$(read_env_var ZABBIX_BOT_TOKEN)}"

# Function to send message to Telegram
send_telegram_message() {
    local message="$1"
    local is_error="${2:-false}"

    if [ -z "$NOTIFY_BOT_TOKEN" ] || [ -z "$NOTIFY_CHAT_ID" ]; then
        log_warning "ZABBIX_BOT_TOKEN or ZABBIX_CHAT_ID not set. Skipping notification."
        return 0
    fi

    local emoji="🚀"
    if [ "$is_error" = "true" ]; then
        emoji="❌"
    fi

    local response_file response
    response_file=$(mktemp)
    response=$(curl -s -w "%{http_code}" -o "$response_file" \
        -X POST "https://api.telegram.org/bot$NOTIFY_BOT_TOKEN/sendMessage" \
        --data-urlencode "chat_id=$NOTIFY_CHAT_ID" \
        --data-urlencode "text=$emoji $message" \
        -d "parse_mode=HTML" \
        --connect-timeout 10 \
        --max-time 30) || {
        log_error "Failed to send Telegram notification (curl failed)"
        rm -f "$response_file"
        return 1
    }

    if [ "$response" = "200" ]; then
        log_info "Telegram notification sent successfully"
    else
        log_error "Failed to send Telegram notification (HTTP $response)"
        log_error "Response: $(cat "$response_file")"
    fi
    rm -f "$response_file"
}

# Error handler
error_handler() {
    local exit_code=$?
    local line_number=$1
    log_error "Script failed at line $line_number with exit code $exit_code"
    send_telegram_message "<b>RouterOS Release Bot update FAILED!</b>

💥 <b>Error at line $line_number</b>: <code>$(html_escape "$BASH_COMMAND")</code>
🔢 <b>Exit code:</b> $exit_code" true || true
}

trap 'error_handler $LINENO' ERR

# Prevent concurrent runs (e.g. cron + manual)
exec 9>"/tmp/$LOG_TAG.lock"
if ! flock -n 9; then
    log_warning "Another update is already running. Exiting."
    exit 0
fi

cd "$PROJECT_DIR"
log_info "Starting RouterOS Release Bot update check"

container_running() {
    [ "$(docker inspect --format '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" = "true" ]
}

changes=()

# 1. Base image (FROM in Dockerfile)
base_image=$(awk 'toupper($1) == "FROM" { print $2; exit }' Dockerfile)
if [ "$CHECK_ONLY" = "true" ]; then
    log_info "Skipping base image pull in --check mode"
else
    old_base_id=$(docker image inspect --format '{{.Id}}' "$base_image" 2>/dev/null || true)
    log_info "Pulling base image $base_image"
    docker pull --quiet "$base_image" >/dev/null
    new_base_id=$(docker image inspect --format '{{.Id}}' "$base_image")
    if [ "$old_base_id" != "$new_base_id" ]; then
        changes+=("base image $base_image updated")
        log_info "Base image $base_image has been updated"
    fi
fi

if container_running; then
    # 2. Python version and dependencies inside the running container
    old_python=$(docker exec "$CONTAINER" python -c 'import platform; print(platform.python_version())')
    log_info "Checking outdated Python packages in container (Python $old_python)"
    outdated=$(docker exec "$CONTAINER" pip list --outdated --disable-pip-version-check --format=json \
        | docker exec -i "$CONTAINER" python -c '
import json, sys
ignored = set(sys.argv[1].split())
pkgs = [p for p in json.load(sys.stdin) if p["name"].lower() not in ignored]
print(" ".join("{name} {version}→{latest_version}".format(**p) for p in pkgs))
' "$IGNORED_PACKAGES")
    if [ -n "$outdated" ]; then
        changes+=("python packages: $outdated")
        log_info "Outdated Python packages: $outdated"
    fi

    # 3. Local code changes not yet deployed
    for file in $TRACKED_FILES; do
        if ! docker exec "$CONTAINER" cat "/app/$file" 2>/dev/null | cmp -s - "$file"; then
            changes+=("local changes in $file")
            log_info "$file differs from the deployed version"
        fi
    done
else
    old_python="none"
    changes+=("container $CONTAINER is not running")
    log_warning "Container $CONTAINER is not running"
fi

if [ "${#changes[@]}" -eq 0 ] && [ "$FORCE" = "false" ]; then
    log_info "Everything is up to date. Exiting without updates."
    exit 0
fi

[ "$FORCE" = "true" ] && changes+=("forced rebuild")

if [ "$CHECK_ONLY" = "true" ]; then
    log_info "Updates available: ${changes[*]}"
    exit 0
fi

# Build
image=$(docker compose config --images "$SERVICE")
old_image_id=$(docker image inspect --format '{{.Id}}' "$image" 2>/dev/null || true)

log_info "Building new Docker image $image"
docker compose build --pull --no-cache "$SERVICE"

# Put the previous image back under its tag so a later `docker compose up` won't use a broken build
rollback_image() {
    if [ -n "$old_image_id" ]; then
        docker tag "$old_image_id" "$image"
        log_warning "Restored previous image for $image"
    fi
    docker image prune -f >/dev/null || true
}

# Test the new image before touching the running container
log_info "Running tests against the new image"
test_log=$(mktemp)
if ! docker run --rm \
        -v "$PROJECT_DIR/tests:/app/tests:ro" \
        -e RUN_LIVE_TESTS=1 \
        -e PYTHONDONTWRITEBYTECODE=1 \
        "$image" python -m unittest discover -s tests >"$test_log" 2>&1; then
    log_error "Tests failed on the new image, keeping the current container"
    cat "$test_log" >&2
    rollback_image
    trap - ERR
    send_telegram_message "<b>RouterOS Release Bot update aborted: tests failed</b>

🔄 <b>Pending changes:</b>
$(printf '• %s\n' "${changes[@]}" | while IFS= read -r line; do html_escape "$line"; done)

<pre>$(tail -c 2500 "$test_log" | while IFS= read -r line; do html_escape "$line"; done)</pre>

♻️ Old container is still running" true || true
    rm -f "$test_log"
    exit 1
fi
log_info "Tests passed: $(grep -E '^(Ran|OK)' "$test_log" | tr '\n' ' ')"
rm -f "$test_log"

new_python=$(docker run --rm "$image" python -c 'import platform; print(platform.python_version())')

log_info "Restarting services"
docker compose up -d --force-recreate "$SERVICE"

# Give the bot a moment to start (or crash)
sleep 10

if ! container_running || [ "$(docker inspect --format '{{.RestartCount}}' "$CONTAINER")" -gt 0 ]; then
    log_error "Container $CONTAINER is not healthy after update, rolling back"
    container_logs=$(docker logs --tail 20 "$CONTAINER" 2>&1 || true)
    echo "$container_logs" >&2
    rollback_image
    docker compose up -d --force-recreate "$SERVICE" || true
    trap - ERR
    send_telegram_message "<b>RouterOS Release Bot crashed after update, rolled back</b>

<pre>$(tail -n 8 <<< "$container_logs" | tail -c 2500 | while IFS= read -r line; do html_escape "$line"; done)</pre>" true || true
    exit 1
fi

log_info "Cleaning up dangling Docker images"
docker image prune -f >/dev/null

LAST_COMMIT_MESSAGE=$(git log -1 --pretty=format:"%h - %s (%ar)")
if [ -n "$(git status --porcelain -- $TRACKED_FILES Dockerfile)" ]; then
    LAST_COMMIT_MESSAGE+=" + uncommitted changes"
fi

send_telegram_message "<b>RouterOS Release Bot updated</b>

🔄 <b>Changes:</b>
$(printf '• %s\n' "${changes[@]}" | while IFS= read -r line; do html_escape "$line"; done)

🐍 Python: $old_python → $new_python
📝 <code>$(html_escape "$LAST_COMMIT_MESSAGE")</code>

✅ Tests passed, container is running" || true

log_info "Update completed successfully!"
