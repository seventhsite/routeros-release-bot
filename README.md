<p align="center">
  <img src="logo.png" alt="RouterOS Release Bot" width="200">
</p>

# MikroTik RouterOS Release Notifier

> 🔔 **Live updates are published to [@mikrotik_releases](https://t.me/mikrotik_releases)** — subscribe to get notified about new RouterOS versions!

Monitors MikroTik RouterOS releases and sends notifications with release notes to a Telegram channel.

Tracks both **Stable** and **Long-term** release channels.

## Features

- Checks for new RouterOS versions periodically
- Fetches and formats release notes (changelog)
- Sends nicely formatted messages to Telegram
- Tracks both Stable and Long-term channels independently
- Handles Telegram message length limits gracefully
- Docker-ready for easy deployment

## Example Notification

```
🟢 RouterOS Stable 7.22

What's new in 7.22 (2026-Mar-09 10:38):

*) bgp - added BGP unnumbered support;
*) bridge - added MLAG support per bridge interface;
*) console - added :continue and :break commands;
...

🔗 Download | Full Changelog
```

## Quick Start

### Prerequisites

1. Create a Telegram bot via [@BotFather](https://t.me/BotFather) and copy the token
2. Create a Telegram channel and add the bot as an administrator
3. Get the channel ID (forward a message from the channel to [@userinfobot](https://t.me/userinfobot))

### Configuration

```bash
cp .env.example .env
# Edit .env with your Telegram credentials
```

### Run with Docker (recommended)

```bash
docker compose up -d
```

Check logs:

```bash
docker compose logs -f
```

### Run directly

```bash
pip install -r requirements.txt
python check_ros_update.py
```

### CLI Options

| Flag | Description |
|------|-------------|
| `--dry-run` | Print messages to stdout instead of sending to Telegram |
| `--once` | Run a single check and exit (no continuous loop) |

### Dry run (test without sending)

```bash
python check_ros_update.py --dry-run
```

## Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `TELEGRAM_BOT_TOKEN` | Telegram Bot API token | (required) |
| `TELEGRAM_CHAT_ID` | Target channel/chat ID | (required) |
| `CHECK_INTERVAL_MINUTES` | Check interval in minutes | `60` |
| `DATA_DIR` | Directory for state persistence | `.` |
| `ZABBIX_BOT_TOKEN` | Zabbix bot token for `update.sh` reports | (optional) |
| `ZABBIX_CHAT_ID` | Private chat for `update.sh` reports | (optional) |

## Tests

Unit tests use only the standard library, so they run inside the bot image:

```bash
docker run --rm -v ./tests:/app/tests:ro routeros-release-bot-mikrotik-notify python -m unittest discover -s tests
```

Set `RUN_LIVE_TESTS=1` to also check the real MikroTik endpoints.

## Updating

`update.sh` keeps everything current: the base image (`python:3-alpine`, latest stable Python 3), Python dependencies and local code changes. It rebuilds only when something changed, runs the tests against the new image and restarts the bot only if they pass; if the bot crashes after the restart, the previous image is restored.

```bash
./update.sh          # update if needed
./update.sh --check  # only show what is outdated
./update.sh --force  # rebuild anyway
```

Reports and errors are sent by the Zabbix bot to `ZABBIX_CHAT_ID` (a private chat, not the release channel).

## How It Works

1. Fetches the latest version number from MikroTik's servers
2. Compares with the previously seen version (stored in `last_versions.json`)
3. If a new version is detected, fetches the CHANGELOG
4. Extracts release notes only for the new version
5. Formats and sends a Telegram message
6. Saves the new version to prevent duplicate notifications

## License

MIT
