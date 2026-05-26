import datetime as dt
import unittest

from codex_continue.cli import (
    LimitWatcher,
    codex_command,
    parse_absolute_time,
    parse_duration,
)


class ParseTests(unittest.TestCase):
    def test_parse_duration(self):
        self.assertEqual(
            parse_duration("2 hours 15 minutes"),
            dt.timedelta(hours=2, minutes=15),
        )

    def test_parse_absolute_time_rolls_to_tomorrow(self):
        now = dt.datetime(2026, 5, 26, 23, 0, tzinfo=dt.timezone.utc)

        self.assertEqual(
            parse_absolute_time("10:32 PM", now),
            dt.datetime(2026, 5, 27, 22, 32, tzinfo=dt.timezone.utc),
        )

    def test_limit_watcher_detects_relative_duration(self):
        watcher = LimitWatcher()

        detected = watcher.feed("You've hit your usage limit. Please try again in 1 minute.")

        self.assertIsNotNone(detected)
        _, raw = detected
        self.assertEqual(raw, "1 minute")

    def test_codex_command_defaults_to_codex(self):
        self.assertEqual(codex_command([]), ["codex"])

    def test_codex_command_passes_prompt_to_codex(self):
        self.assertEqual(
            codex_command(["--", "finish this task"]),
            ["codex", "finish this task"],
        )

    def test_codex_command_treats_codex_as_a_regular_argument(self):
        self.assertEqual(
            codex_command(["--", "codex", "finish this task"]),
            ["codex", "codex", "finish this task"],
        )


if __name__ == "__main__":
    unittest.main()
