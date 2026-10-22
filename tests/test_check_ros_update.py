"""Unit tests for check_ros_update. Stdlib only, so they run inside the bot image."""

import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

import check_ros_update as bot  # noqa: E402

logging.disable(logging.CRITICAL)

CHANGELOG = """What's new in 7.22 (2026-Mar-09 10:38):

*) bgp - added BGP unnumbered support;
*) bridge - added <MLAG> support & more;

What's new in 7.21.3 (2026-Feb-20 12:00):

*) system - fixed something;
"""


def response(text="", status=200, json_data=None):
    resp = mock.Mock()
    resp.text = text
    resp.status_code = status
    resp.json.return_value = json_data
    if status >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"HTTP {status}")
    else:
        resp.raise_for_status.return_value = None
    return resp


class TempDataDirMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        data_dir = Path(self._tmp.name)
        patches = [
            mock.patch.object(bot, "DATA_DIR", data_dir),
            mock.patch.object(bot, "VERSIONS_FILE", data_dir / "last_versions.json"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)


class TestPersistence(TempDataDirMixin, unittest.TestCase):
    def test_missing_file_returns_empty(self):
        self.assertEqual(bot.load_last_versions(), {})

    def test_roundtrip(self):
        bot.save_last_versions({"stable": "7.22"})
        self.assertEqual(bot.load_last_versions(), {"stable": "7.22"})

    def test_corrupted_file_returns_empty(self):
        bot.VERSIONS_FILE.write_text("{not json")
        self.assertEqual(bot.load_last_versions(), {})


class TestFetch(unittest.TestCase):
    @mock.patch.object(bot.requests, "get")
    def test_latest_version_parsed(self, get):
        get.return_value = response("7.22 1741516680\n")
        self.assertEqual(bot.fetch_latest_version("stable"), "7.22")
        get.assert_called_once_with(
            bot.CHANNELS["stable"]["version_url"], timeout=bot.REQUEST_TIMEOUT
        )

    @mock.patch.object(bot.requests, "get")
    def test_latest_version_empty_response(self, get):
        get.return_value = response("   ")
        self.assertIsNone(bot.fetch_latest_version("stable"))

    @mock.patch.object(bot.requests, "get")
    def test_latest_version_http_error(self, get):
        get.return_value = response(status=500)
        self.assertIsNone(bot.fetch_latest_version("long-term"))

    @mock.patch.object(bot.requests, "get", side_effect=requests.ConnectionError("down"))
    def test_latest_version_network_error(self, _get):
        self.assertIsNone(bot.fetch_latest_version("stable"))

    @mock.patch.object(bot.requests, "get")
    def test_changelog(self, get):
        get.return_value = response(CHANGELOG)
        self.assertEqual(bot.fetch_changelog("7.22"), CHANGELOG)
        get.assert_called_once_with(
            "https://download.mikrotik.com/routeros/7.22/CHANGELOG",
            timeout=bot.REQUEST_TIMEOUT,
        )

    @mock.patch.object(bot.requests, "get")
    def test_changelog_http_error(self, get):
        get.return_value = response(status=404)
        self.assertIsNone(bot.fetch_changelog("7.22"))


class TestExtractVersionNotes(unittest.TestCase):
    def test_first_block(self):
        notes = bot.extract_version_notes(CHANGELOG, "7.22")
        self.assertTrue(notes.startswith("What's new in 7.22"))
        self.assertIn("BGP unnumbered", notes)
        self.assertNotIn("7.21.3", notes)
        self.assertFalse(notes.endswith("\n"))

    def test_last_block(self):
        notes = bot.extract_version_notes(CHANGELOG, "7.21.3")
        self.assertTrue(notes.startswith("What's new in 7.21.3"))
        self.assertIn("fixed something", notes)
        self.assertNotIn("BGP", notes)

    def test_unknown_version(self):
        self.assertEqual(bot.extract_version_notes(CHANGELOG, "6.49"), "")


class TestFormatting(unittest.TestCase):
    def test_escape_html(self):
        self.assertEqual(bot.escape_html("a & <b>"), "a &amp; &lt;b&gt;")

    def test_message_contents(self):
        notes = bot.extract_version_notes(CHANGELOG, "7.22")
        msg = bot.format_telegram_message("stable", "7.22", notes)
        self.assertIn("🟢 <b>RouterOS Stable 7.22</b>", msg)
        self.assertIn("&lt;MLAG&gt; support &amp; more", msg)
        self.assertIn("<pre>", msg)
        self.assertIn("</pre>", msg)
        self.assertIn(bot.DOWNLOAD_PAGE_URL, msg)
        self.assertIn("/routeros/7.22/CHANGELOG", msg)

    def test_long_message_truncated(self):
        notes = "\n".join(f"*) item {i} - " + "x" * 80 + ";" for i in range(200))
        msg = bot.format_telegram_message("long-term", "7.20.8", notes)
        self.assertLessEqual(len(msg), bot.TELEGRAM_MAX_LENGTH)
        self.assertIn("... (truncated)</pre>", msg)
        self.assertIn("Full Changelog", msg)


class TestSendTelegram(unittest.TestCase):
    @mock.patch.object(bot.requests, "post")
    def test_success(self, post):
        post.return_value = response(json_data={"ok": True})
        self.assertTrue(bot.send_telegram_message("hi"))
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertEqual(payload["text"], "hi")

    @mock.patch.object(bot.requests, "post")
    def test_api_not_ok(self, post):
        post.return_value = response(json_data={"ok": False, "description": "bad"})
        self.assertFalse(bot.send_telegram_message("hi"))

    @mock.patch.object(bot.requests, "post")
    def test_http_error(self, post):
        post.return_value = response(status=400)
        self.assertFalse(bot.send_telegram_message("hi"))


class TestCheckAndNotify(TempDataDirMixin, unittest.TestCase):
    def run_check(self, latest, sent_ok=True, changelog=CHANGELOG):
        with mock.patch.object(bot, "fetch_latest_version", side_effect=lambda ch: latest.get(ch)), \
                mock.patch.object(bot, "fetch_changelog", return_value=changelog), \
                mock.patch.object(bot, "send_telegram_message", return_value=sent_ok) as send:
            bot.check_and_notify()
        return send

    def test_new_versions_sent_and_saved(self):
        send = self.run_check({"stable": "7.22", "long-term": "7.21.3"})
        self.assertEqual(send.call_count, 2)
        self.assertIn("RouterOS Stable 7.22", send.call_args_list[0].args[0])
        self.assertIn("RouterOS Long-term 7.21.3", send.call_args_list[1].args[0])
        self.assertEqual(bot.load_last_versions(), {"stable": "7.22", "long-term": "7.21.3"})

    def test_known_versions_not_resent(self):
        bot.save_last_versions({"stable": "7.22", "long-term": "7.21.3"})
        send = self.run_check({"stable": "7.22", "long-term": "7.21.3"})
        send.assert_not_called()

    def test_only_changed_channel_sent(self):
        bot.save_last_versions({"stable": "7.21", "long-term": "7.21.3"})
        send = self.run_check({"stable": "7.22", "long-term": "7.21.3"})
        self.assertEqual(send.call_count, 1)
        self.assertEqual(bot.load_last_versions()["stable"], "7.22")

    def test_failed_send_not_saved(self):
        send = self.run_check({"stable": "7.22", "long-term": "7.21.3"}, sent_ok=False)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(bot.load_last_versions(), {})

    def test_unavailable_version_skipped(self):
        send = self.run_check({"stable": None, "long-term": "7.21.3"})
        self.assertEqual(send.call_count, 1)
        self.assertNotIn("stable", bot.load_last_versions())

    def test_missing_changelog_still_notifies(self):
        send = self.run_check({"stable": "7.22", "long-term": "7.22"}, changelog=None)
        self.assertEqual(send.call_count, 2)
        self.assertIn("Could not fetch release notes", send.call_args_list[0].args[0])


    def test_dry_run_prints_without_sending_or_saving(self):
        with mock.patch.object(bot, "fetch_latest_version", return_value="7.22"), \
                mock.patch.object(bot, "fetch_changelog", return_value=CHANGELOG), \
                mock.patch.object(bot, "send_telegram_message") as send, \
                mock.patch("builtins.print") as printed:
            bot.check_and_notify(dry_run=True)
        send.assert_not_called()
        self.assertIn("RouterOS Stable 7.22", printed.call_args_list[0].args[0])
        self.assertFalse(bot.VERSIONS_FILE.exists())


class StopLoop(Exception):
    pass


class TestMain(unittest.TestCase):
    def run_main(self, *args, token="token", chat="@chan"):
        with mock.patch.object(sys, "argv", ["check_ros_update.py", *args]), \
                mock.patch.object(bot, "TELEGRAM_BOT_TOKEN", token), \
                mock.patch.object(bot, "TELEGRAM_CHAT_ID", chat):
            bot.main()

    def test_missing_token_exits(self):
        with mock.patch.object(bot, "check_and_notify") as check:
            with self.assertRaises(SystemExit) as ctx:
                self.run_main("--once", token="")
        self.assertEqual(ctx.exception.code, 1)
        check.assert_not_called()

    def test_missing_chat_id_exits(self):
        with self.assertRaises(SystemExit):
            self.run_main("--once", chat="")

    def test_dry_run_does_not_need_credentials(self):
        with mock.patch.object(bot, "check_and_notify") as check:
            self.run_main("--dry-run", token="", chat="")
        check.assert_called_once_with(dry_run=True)

    def test_once_runs_single_check(self):
        with mock.patch.object(bot, "check_and_notify") as check, \
                mock.patch.object(bot.time, "sleep") as sleep:
            self.run_main("--once")
        check.assert_called_once_with(dry_run=False)
        sleep.assert_not_called()

    def test_loop_survives_errors_and_sleeps_interval(self):
        # First cycle crashes, second succeeds, then stop the infinite loop from sleep()
        with mock.patch.object(bot, "check_and_notify", side_effect=[RuntimeError("boom"), None]) as check, \
                mock.patch.object(bot.time, "sleep", side_effect=[None, StopLoop]) as sleep:
            with self.assertRaises(StopLoop):
                self.run_main()
        self.assertEqual(check.call_count, 2)
        sleep.assert_called_with(bot.CHECK_INTERVAL_MINUTES * 60)


@unittest.skipUnless(os.getenv("RUN_LIVE_TESTS"), "set RUN_LIVE_TESTS=1 to hit MikroTik servers")
class TestLiveEndpoints(unittest.TestCase):
    """Detects changes in MikroTik endpoints/format and TLS/network issues in the image."""

    def test_channels_and_changelog(self):
        for channel in bot.CHANNELS:
            with self.subTest(channel=channel):
                version = bot.fetch_latest_version(channel)
                self.assertRegex(version or "", r"^\d+\.\d+(\.\d+)?$")
                changelog = bot.fetch_changelog(version)
                self.assertIsNotNone(changelog)
                notes = bot.extract_version_notes(changelog, version)
                self.assertTrue(notes.startswith(f"What's new in {version}"), notes[:200])


if __name__ == "__main__":
    unittest.main()
