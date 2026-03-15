#!/usr/bin/env python3
"""
MikroTik RouterOS Release Notifier

Periodically checks for new RouterOS releases (Stable and Long-term channels)
and sends notifications with release notes to a Telegram channel.
"""

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
CHECK_INTERVAL_MINUTES = int(os.getenv("CHECK_INTERVAL_MINUTES", "60"))

DATA_DIR = Path(os.getenv("DATA_DIR", "."))
VERSIONS_FILE = DATA_DIR / "last_versions.json"

# MikroTik endpoints
CHANNELS = {
    "stable": {
        "version_url": "https://download.mikrotik.com/routeros/NEWESTa7.stable",
        "label": "Stable",
        "emoji": "🟢",
    },
    "long-term": {
        "version_url": "https://download.mikrotik.com/routeros/NEWESTa7.long-term",
        "label": "Long-term",
        "emoji": "🔵",
    },
}

CHANGELOG_URL_TEMPLATE = "https://download.mikrotik.com/routeros/{version}/CHANGELOG"
DOWNLOAD_PAGE_URL = "https://mikrotik.com/download"

TELEGRAM_MAX_LENGTH = 4096
REQUEST_TIMEOUT = 30

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------


def load_last_versions() -> dict:
    """Load previously seen versions from disk."""
    if VERSIONS_FILE.exists():
        try:
            return json.loads(VERSIONS_FILE.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("Failed to read %s: %s", VERSIONS_FILE, exc)
    return {}


def save_last_versions(versions: dict) -> None:
    """Persist the current version state to disk."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    VERSIONS_FILE.write_text(json.dumps(versions, indent=2))


# ---------------------------------------------------------------------------
# MikroTik API helpers
# ---------------------------------------------------------------------------


def fetch_latest_version(channel: str) -> str | None:
    """
    Fetch the latest version string for a given channel.

    The response format is: ``<version> <unix_timestamp>``
    """
    url = CHANNELS[channel]["version_url"]
    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        parts = resp.text.strip().split()
        if parts:
            return parts[0]
    except requests.RequestException as exc:
        log.error("Failed to fetch latest version for %s: %s", channel, exc)
    return None


def fetch_changelog(version: str) -> str | None:
    """Download the CHANGELOG file for a specific RouterOS version."""
    url = CHANGELOG_URL_TEMPLATE.format(version=version)
    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        return resp.text
    except requests.RequestException as exc:
        log.error("Failed to fetch changelog for %s: %s", version, exc)
    return None


def extract_version_notes(changelog: str, version: str) -> str:
    """
    Extract only the release notes for a specific version.

    The CHANGELOG file contains notes for ALL versions in descending order.
    Each version block starts with ``What's new in <version> ...:``.
    """
    marker = f"What's new in {version}"
    lines = changelog.splitlines()

    capture = False
    result: list[str] = []

    for line in lines:
        if marker in line:
            capture = True
            result.append(line)
            continue

        if capture:
            # A new version block starts — stop capturing
            if line.startswith("What's new in ") and marker not in line:
                break
            result.append(line)

    # Strip trailing blank lines
    while result and not result[-1].strip():
        result.pop()

    return "\n".join(result)


# ---------------------------------------------------------------------------
# Telegram helpers
# ---------------------------------------------------------------------------


def escape_html(text: str) -> str:
    """Escape special characters for Telegram HTML parse mode."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def format_telegram_message(
    channel_key: str, version: str, release_notes: str
) -> str:
    """Build a nicely formatted Telegram message."""
    ch = CHANNELS[channel_key]
    header = (
        f'{ch["emoji"]} <b>RouterOS {ch["label"]} {version}</b>\n\n'
    )
    footer = (
        f'\n\n🔗 <a href="{DOWNLOAD_PAGE_URL}">Download</a> | '
        f'<a href="{CHANGELOG_URL_TEMPLATE.format(version=version)}">Full Changelog</a>'
    )

    # Escape the release notes for HTML
    notes_escaped = escape_html(release_notes)
    body = f"<pre>{notes_escaped}</pre>"

    # Check total length and truncate if necessary
    max_body_len = TELEGRAM_MAX_LENGTH - len(header) - len(footer) - 50
    if len(body) > max_body_len:
        # Truncate the raw notes, then re-wrap
        truncated = notes_escaped[: max_body_len - len("<pre></pre>") - 20]
        # Cut at the last newline to avoid broken lines
        last_nl = truncated.rfind("\n")
        if last_nl > 0:
            truncated = truncated[:last_nl]
        body = f"<pre>{truncated}\n\n... (truncated)</pre>"

    return header + body + footer


def send_telegram_message(text: str) -> bool:
    """Send a message via the Telegram Bot API."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            log.error("Telegram API error: %s", data)
            return False
        log.info("Telegram message sent successfully")
        return True
    except requests.RequestException as exc:
        log.error("Failed to send Telegram message: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Main logic
# ---------------------------------------------------------------------------


def check_and_notify(dry_run: bool = False) -> None:
    """Check all channels for new versions and send notifications."""
    last_versions = load_last_versions()

    for channel_key, channel_info in CHANNELS.items():
        log.info(
            "Checking %s channel for new RouterOS version...",
            channel_info["label"],
        )

        latest = fetch_latest_version(channel_key)
        if latest is None:
            log.warning("Could not determine latest version for %s", channel_key)
            continue

        previous = last_versions.get(channel_key)
        log.info(
            "%s channel: latest=%s, previous=%s",
            channel_info["label"],
            latest,
            previous,
        )

        if latest == previous:
            log.info("No new version for %s channel", channel_info["label"])
            continue

        log.info(
            "New %s version detected: %s (was %s)",
            channel_info["label"],
            latest,
            previous or "unknown",
        )

        # Fetch and parse release notes
        changelog = fetch_changelog(latest)
        if changelog:
            release_notes = extract_version_notes(changelog, latest)
        else:
            release_notes = "(Could not fetch release notes)"

        # Format and send
        message = format_telegram_message(channel_key, latest, release_notes)

        if dry_run:
            log.info("=== DRY RUN — would send the following message ===")
            print(message)
            print("=" * 60)
        else:
            if send_telegram_message(message):
                last_versions[channel_key] = latest
                save_last_versions(last_versions)
            else:
                log.error(
                    "Failed to send notification for %s %s, will retry next cycle",
                    channel_info["label"],
                    latest,
                )

    # In dry-run mode, still save versions so repeated dry-runs show behaviour
    if dry_run and last_versions != load_last_versions():
        log.info("Dry-run: saving versions so subsequent runs skip known versions")
        save_last_versions(
            {k: fetch_latest_version(k) or v for k, v in {**load_last_versions(), **{c: "" for c in CHANNELS}}.items()}
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check for new MikroTik RouterOS releases and notify via Telegram"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print messages to stdout instead of sending to Telegram",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single check and exit (no loop)",
    )
    args = parser.parse_args()

    if not args.dry_run:
        if not TELEGRAM_BOT_TOKEN:
            log.error("TELEGRAM_BOT_TOKEN is not set")
            sys.exit(1)
        if not TELEGRAM_CHAT_ID:
            log.error("TELEGRAM_CHAT_ID is not set")
            sys.exit(1)

    log.info("RouterOS Release Notifier started")
    log.info(
        "Tracking channels: %s",
        ", ".join(ch["label"] for ch in CHANNELS.values()),
    )
    log.info("Check interval: %d minutes", CHECK_INTERVAL_MINUTES)

    if args.once or args.dry_run:
        check_and_notify(dry_run=args.dry_run)
    else:
        while True:
            try:
                check_and_notify(dry_run=False)
            except Exception:
                log.exception("Unexpected error during check cycle")
            log.info("Sleeping for %d minutes...", CHECK_INTERVAL_MINUTES)
            time.sleep(CHECK_INTERVAL_MINUTES * 60)


if __name__ == "__main__":
    main()
