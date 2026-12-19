"""A small loop for repeating one agent cycle.

A dropped RPC connection is worth retrying, so a temporary failure does not end
the run. Two kinds of failure are different:

- a configuration or guard error (``ValueError``, ``RuntimeError``,
  ``FileNotFoundError``) cannot be fixed by waiting, so it stops the loop at once
  instead of being logged forever while the process looks busy;
- a recoverable runtime failure is counted, and after
  ``max_consecutive_errors`` in a row the loop gives up and re-raises, so an
  unreachable endpoint cannot spin silently for days.
"""

import time
import logging
import traceback
from datetime import datetime, timezone

DEFAULT_MAX_CONSECUTIVE_ERRORS = 3

# Wrong configuration and the dry-run guard: retrying cannot fix these.
# `KeyError` and `TypeError` join them so a malformed nested section that
# slips past validation stops the loop instead of sleeping a day per retry.
FATAL_ERRORS = (ValueError, RuntimeError, FileNotFoundError, KeyError, TypeError)


class AgentScheduler:
    def __init__(
        self,
        task,
        interval_seconds=86400,
        max_consecutive_errors=DEFAULT_MAX_CONSECUTIVE_ERRORS,
        redactor=None,
    ):
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, int)
            or interval_seconds <= 0
        ):
            raise ValueError("Interval must be a positive integer")

        if (
            isinstance(max_consecutive_errors, bool)
            or not isinstance(max_consecutive_errors, int)
            or max_consecutive_errors <= 0
        ):
            raise ValueError("max_consecutive_errors must be a positive integer")

        self.task = task
        # Applied to every logged traceback. The caller owns the secret.
        self.redactor = redactor
        self.interval_seconds = interval_seconds
        self.max_consecutive_errors = max_consecutive_errors
        self.consecutive_errors = 0
        self.running = False

    def _describe_error(self, error):
        """A traceback for the log, passed through the caller's redactor."""

        text = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )

        return self.redactor(text) if self.redactor else text

    def run_once(self):
        started_at = datetime.now(timezone.utc).isoformat()
        logging.info("Agent cycle started at %s", started_at)

        try:
            self.task()
        except FATAL_ERRORS:
            logging.error(
                "Agent cycle failed with a configuration or guard error; "
                "stopping instead of retrying"
            )
            raise
        except Exception as error:
            self.consecutive_errors += 1
            logging.error(
                "Agent cycle failed (%s of %s consecutive errors)\n%s",
                self.consecutive_errors,
                self.max_consecutive_errors,
                self._describe_error(error),
            )

            if self.consecutive_errors >= self.max_consecutive_errors:
                logging.error(
                    "Giving up after %s consecutive failed cycles",
                    self.consecutive_errors,
                )
                raise
        else:
            self.consecutive_errors = 0
            logging.info("Agent cycle completed successfully")

    def run_forever(self):
        self.running = True
        logging.info(
            "Scheduler started. Interval: %s seconds, giving up after %s "
            "consecutive errors",
            self.interval_seconds,
            self.max_consecutive_errors,
        )

        try:
            while self.running:
                self.run_once()

                if not self.running:
                    break

                time.sleep(self.interval_seconds)
        finally:
            self.running = False

    def stop(self):
        self.running = False
