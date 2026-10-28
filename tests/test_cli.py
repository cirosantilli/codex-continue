import datetime as dt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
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
        self.assertEqual(detected.raw, "1 minute")
        self.assertEqual(detected.kind, "usage limit")

    def test_limit_watcher_detects_capacity_with_configured_delay(self):
        for delay in (0, 5, 12):
            with self.subTest(delay=delay):
                watcher = LimitWatcher() if delay == 5 else LimitWatcher(capacity_retry_seconds=delay)
                before = dt.datetime.now().astimezone()
                detected = watcher.feed(
                    "■ Selected model is at capacity. Please try a different model."
                    "\r\n\r\n› Ask Codex to do anything"
                )
                after = dt.datetime.now().astimezone()

                self.assertIsNotNone(detected)
                self.assertEqual(detected.kind, "model capacity")
                self.assertGreaterEqual(
                    detected.reset_at, before + dt.timedelta(seconds=delay)
                )
                self.assertLessEqual(
                    detected.reset_at, after + dt.timedelta(seconds=delay)
                )

    def test_capacity_message_can_span_chunks_and_wrapped_lines(self):
        watcher = LimitWatcher()
        self.assertIsNone(watcher.feed("\x1b[31m■ Selected model is at cap"))
        self.assertIsNotNone(watcher.feed("acity.\x1b[0m\r\nPlease try a different model."))
        watcher.reset()
        self.assertIsNone(watcher.feed("› Ask Codex to do anything"))
        self.assertIsNotNone(watcher.feed("Selected model\r\nis at capacity."))

    def test_capacity_retries_in_same_session_without_usage_grace(self):
        with tempfile.TemporaryDirectory() as directory:
            codex = Path(directory) / "codex"
            codex.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                "for attempt in range(2):\n"
                "    print('■ Selected model is at capacity. Please try a different model.', flush=True)\n"
                "    prompt = sys.stdin.readline().strip()\n"
                "    if prompt != 'Resume work':\n"
                "        sys.exit(1)\n"
                "print('TASK RESUMED', flush=True)\n"
            )
            codex.chmod(0o755)
            result = subprocess.run(
                [
                    sys.executable, "-m", "codex_continue",
                    "--capacity-retry-seconds", "1",
                    "--continue-prompt", "Resume work",
                    "--key-delay", "0",
                ],
                env={**os.environ, "PATH": directory + os.pathsep + os.environ["PATH"]},
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                text=True,
                timeout=10,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("TASK RESUMED", result.stdout)
        self.assertEqual(result.stdout.count("model capacity detected:"), 2)
        self.assertEqual(result.stdout.count("injected prompt and pressed Enter."), 2)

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
