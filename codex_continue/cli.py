#!/usr/bin/env python3
"""
codex-continue

Run Codex in a pty. When Codex says something like:

  You've hit your usage limit ... try again at 10:32 PM

or:

  You've hit your usage limit ... try again in 2 hours 15 minutes

this waits until the reset time, then injects:

  Continue

into the SAME running Codex session and sends a real terminal Enter key
(carriage return, \\r), not just a newline.

When the selected model is at capacity, retry after a configurable delay.

Install:
  pipx install codex-continue

Usage:
  codex-continue
  codex-continue -- "finish this task"
  codex-continue --continue-prompt "Continue exactly where you left off"
"""

from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass
import os
import re
import select
import shlex
import sys
import termios
import time
import tty

import pexpect

try:
    from . import __version__
except ImportError:
    __version__ = "0.1.1"


ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

LIMIT_AT_RE = re.compile(
    r"you[’']ve hit your usage limit.*?try again\s+at\s+([^\r\n.]+)",
    re.IGNORECASE | re.DOTALL,
)

LIMIT_IN_RE = re.compile(
    r"you[’']ve hit your usage limit.*?try again\s+in\s+([^\r\n.]+)",
    re.IGNORECASE | re.DOTALL,
)

CAPACITY_RE = re.compile(
    r"selected\s+model\s+is\s+at\s+capacity\.",
    re.IGNORECASE,
)

DURATION_RE = re.compile(
    r"(\d+)\s*"
    r"(weeks?|w|days?|d|hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)",
    re.IGNORECASE,
)

ORDINAL_RE = re.compile(r"(?<=\d)(st|nd|rd|th)\b", re.IGNORECASE)


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def parse_duration(s: str) -> dt.timedelta:
    total = dt.timedelta()
    found = False

    for n, unit in DURATION_RE.findall(s):
        found = True
        n = int(n)
        unit = unit.lower()

        if unit in {"w", "week", "weeks"}:
            total += dt.timedelta(weeks=n)
        elif unit in {"d", "day", "days"}:
            total += dt.timedelta(days=n)
        elif unit in {"h", "hr", "hrs", "hour", "hours"}:
            total += dt.timedelta(hours=n)
        elif unit in {"m", "min", "mins", "minute", "minutes"}:
            total += dt.timedelta(minutes=n)
        elif unit in {"s", "sec", "secs", "second", "seconds"}:
            total += dt.timedelta(seconds=n)

    if not found:
        raise ValueError(f"could not parse duration: {s!r}")

    return total


def parse_absolute_time(s: str, now: dt.datetime) -> dt.datetime:
    s = strip_ansi(s).strip()
    s = s.rstrip(" .)")
    s = ORDINAL_RE.sub("", s)
    s = re.sub(r"\s+", " ", s)

    formats = [
        "%I:%M %p",
        "%I %p",
        "%b %d, %Y %I:%M %p",
        "%B %d, %Y %I:%M %p",
        "%b %d %Y %I:%M %p",
        "%B %d %Y %I:%M %p",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %I:%M %p",
    ]

    for fmt in formats:
        try:
            parsed = dt.datetime.strptime(s, fmt)
        except ValueError:
            continue

        if "%Y" not in fmt:
            parsed = parsed.replace(year=now.year)

        if "%b" not in fmt and "%B" not in fmt and "%Y-%m-%d" not in fmt:
            parsed = parsed.replace(month=now.month, day=now.day)

        parsed = parsed.replace(tzinfo=now.tzinfo)

        # Bare "10:32 PM" means the next such local time.
        if "%b" not in fmt and "%B" not in fmt and "%Y-%m-%d" not in fmt:
            if parsed <= now:
                parsed += dt.timedelta(days=1)

        return parsed

    raise ValueError(f"could not parse absolute reset time: {s!r}")


@dataclass(frozen=True)
class DetectedLimit:
    reset_at: dt.datetime
    raw: str
    kind: str = "usage limit"


class LimitWatcher:
    def __init__(self, capacity_retry_seconds: int = 5) -> None:
        self.buf = ""
        self.capacity_retry_seconds = capacity_retry_seconds

    def feed(self, chunk: str) -> DetectedLimit | None:
        self.buf = (self.buf + strip_ansi(chunk))[-20000:]
        now = dt.datetime.now().astimezone()

        m = LIMIT_AT_RE.search(self.buf)
        if m:
            raw = m.group(1).strip().rstrip(" .)")
            return DetectedLimit(parse_absolute_time(raw, now), raw)

        m = LIMIT_IN_RE.search(self.buf)
        if m:
            raw = m.group(1).strip().rstrip(" .)")
            return DetectedLimit(now + parse_duration(raw), raw)

        m = CAPACITY_RE.search(self.buf)
        if m:
            return DetectedLimit(
                now + dt.timedelta(seconds=self.capacity_retry_seconds),
                m.group(0),
                "model capacity",
            )

        return None

    def reset(self) -> None:
        self.buf = ""


def term_size() -> tuple[int, int]:
    try:
        size = os.get_terminal_size()
        return size.lines, size.columns
    except OSError:
        return 24, 80


def codex_command(codex_args: list[str]) -> list[str]:
    args = list(codex_args)
    if args and args[0] == "--":
        args = args[1:]
    return ["codex", *args]


def submit_to_codex(
    child: pexpect.spawn,
    text: str,
    enter_presses: int,
    key_delay: float,
) -> None:
    """
    Type text into the Codex TUI and submit it.

    Important bit: use carriage return, b"\\r", for Enter. Some TUIs do not
    treat pexpect.sendline(), which writes "\\n", the same as pressing Enter.
    """
    os.write(child.child_fd, text.encode("utf-8"))
    time.sleep(key_delay)

    for _ in range(max(1, enter_presses)):
        os.write(child.child_fd, b"\r")
        time.sleep(key_delay)


def interruptible_sleep_and_proxy(
    child: pexpect.spawn,
    stdout_fd: int,
    stdin_fd: int,
    sleep_seconds: float,
) -> bool:
    """
    Sleep while still proxying output from Codex and user keystrokes.

    Returns True if the child is still alive after sleeping.
    """
    deadline = time.monotonic() + max(0.0, sleep_seconds)

    while time.monotonic() < deadline:
        if not child.isalive():
            return False

        timeout = min(0.5, max(0.0, deadline - time.monotonic()))
        read_fds = [child.child_fd]

        if sys.stdin.isatty():
            read_fds.append(stdin_fd)

        readable, _, _ = select.select(read_fds, [], [], timeout)

        if child.child_fd in readable:
            try:
                data = os.read(child.child_fd, 8192)
            except OSError:
                return False

            if not data:
                return False

            os.write(stdout_fd, data)

        if stdin_fd in readable:
            try:
                data = os.read(stdin_fd, 8192)
            except OSError:
                data = b""

            if data:
                try:
                    os.write(child.child_fd, data)
                except OSError:
                    return False

    return child.isalive()


def main() -> int:
    ap = argparse.ArgumentParser(prog="codex-continue")
    ap.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    ap.add_argument(
        "--continue-prompt",
        default="Continue",
        help="Text to inject after the reset time or capacity retry delay.",
    )
    ap.add_argument(
        "--grace-seconds",
        type=int,
        default=90,
        help="Extra wait after the advertised reset time.",
    )
    ap.add_argument(
        "--capacity-retry-seconds",
        type=int,
        default=5,
        help="Wait before retrying when the selected model is at capacity (default: 5).",
    )
    ap.add_argument(
        "--enter-presses",
        type=int,
        default=1,
        help="Number of real Enter keypresses, carriage returns, to send after the prompt.",
    )
    ap.add_argument(
        "--key-delay",
        type=float,
        default=0.12,
        help="Small delay between typing the prompt and pressing Enter.",
    )
    ap.add_argument(
        "codex_args",
        nargs=argparse.REMAINDER,
        help="Arguments to pass to codex. Use -- before prompts or codex options.",
    )
    args = ap.parse_args()
    if args.capacity_retry_seconds < 0:
        ap.error("--capacity-retry-seconds must be non-negative")

    cmd = codex_command(args.codex_args)

    print(f"[codex-continue] running: {shlex.join(cmd)}", file=sys.stderr)

    child = pexpect.spawn(
        cmd[0],
        cmd[1:],
        encoding=None,
        echo=False,
        dimensions=term_size(),
    )

    watcher = LimitWatcher(capacity_retry_seconds=args.capacity_retry_seconds)

    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    old_term = None

    if sys.stdin.isatty():
        old_term = termios.tcgetattr(stdin_fd)
        tty.setraw(stdin_fd)

    try:
        while True:
            read_fds = [child.child_fd]

            if sys.stdin.isatty():
                read_fds.append(stdin_fd)

            readable, _, _ = select.select(read_fds, [], [], 0.2)

            if child.child_fd in readable:
                try:
                    data = os.read(child.child_fd, 8192)
                except OSError:
                    break

                if not data:
                    break

                os.write(stdout_fd, data)

                text = data.decode("utf-8", errors="replace")
                detected = watcher.feed(text)

                if detected:
                    reset_at, raw = detected.reset_at, detected.raw
                    now = dt.datetime.now().astimezone()
                    sleep_s = max(0.0, (reset_at - now).total_seconds())
                    if detected.kind == "usage limit":
                        sleep_s += args.grace_seconds

                    msg = (
                        f"\n[codex-continue] {detected.kind} detected: {raw!r}\n"
                        f"[codex-continue] retry time: {reset_at.isoformat()}\n"
                        f"[codex-continue] sleeping {int(sleep_s)} seconds, then injecting: "
                        f"{args.continue_prompt!r}\n"
                    )
                    os.write(stdout_fd, msg.encode("utf-8"))

                    # Avoid repeatedly matching the same already-seen limit text.
                    watcher.reset()

                    still_alive = interruptible_sleep_and_proxy(
                        child=child,
                        stdout_fd=stdout_fd,
                        stdin_fd=stdin_fd,
                        sleep_seconds=sleep_s,
                    )

                    if not still_alive:
                        os.write(
                            stdout_fd,
                            b"\n[codex-continue] Codex exited before I could inject Continue.\n",
                        )
                        return 124

                    submit_to_codex(
                        child=child,
                        text=args.continue_prompt,
                        enter_presses=args.enter_presses,
                        key_delay=args.key_delay,
                    )

                    os.write(
                        stdout_fd,
                        b"\n[codex-continue] injected prompt and pressed Enter.\n",
                    )

            if stdin_fd in readable:
                try:
                    data = os.read(stdin_fd, 8192)
                except OSError:
                    data = b""

                if data:
                    try:
                        os.write(child.child_fd, data)
                    except OSError:
                        break

            if not child.isalive():
                break

    finally:
        if old_term is not None:
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_term)

    child.close()
    return child.exitstatus if child.exitstatus is not None else 0


if __name__ == "__main__":
    raise SystemExit(main())
