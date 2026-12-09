"""The endpoint URL carries an API key, so it must never be echoed.

Every message here is built from a fake key; the point of the suite is that a
provider error, a chained traceback and the scheduler log all lose it while an
ordinary message and a checksummed address survive intact.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent.main as main_module
from agent.agent.chain_reader import REDACTED, redact_exception, redact_url
from agent.agent.scheduler import AgentScheduler

FAKE_KEY = "sk_live_FAKEKEY_do_not_leak"
FAKE_URL = f"https://base-sepolia.example/rpc/v2/{FAKE_KEY}?api_key={FAKE_KEY}"

TOKEN = "0x2222222222222222222222222222222222222222"
EXECUTOR = "0x3333333333333333333333333333333333333333"
RECIPIENT = "0x4444444444444444444444444444444444444444"

CHECKSUM_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"


class TestRedactUrl(unittest.TestCase):
    def test_removes_the_whole_url_and_every_sensitive_part(self):
        message = f"HTTPError 401 for url: {FAKE_URL} (api_key={FAKE_KEY})"

        redacted = redact_url(message, FAKE_URL)

        self.assertNotIn(FAKE_KEY, redacted)
        self.assertNotIn("base-sepolia.example", redacted)
        self.assertIn(REDACTED, redacted)
        self.assertIn("HTTPError 401", redacted)

    def test_removes_a_path_only_fragment(self):
        message = f"Max retries exceeded with url: /rpc/v2/{FAKE_KEY}"

        redacted = redact_url(message, FAKE_URL)

        self.assertNotIn(FAKE_KEY, redacted)
        self.assertIn("Max retries exceeded", redacted)

    def test_removes_a_query_only_fragment(self):
        message = f"GET failed: api_key={FAKE_KEY}"

        redacted = redact_url(message, FAKE_URL)

        self.assertNotIn(FAKE_KEY, redacted)

    def test_keeps_an_ordinary_error_readable(self):
        self.assertEqual(
            redact_url("Executor is paused", FAKE_URL),
            "Executor is paused",
        )

    def test_keeps_a_checksummed_address(self):
        message = f"{CHECKSUM_ADDRESS} is not an allowed target"

        self.assertEqual(redact_url(message, FAKE_URL), message)

    def test_redacts_the_url_but_not_the_address_in_one_message(self):
        message = f"call to {CHECKSUM_ADDRESS} failed at {FAKE_URL}"

        redacted = redact_url(message, FAKE_URL)

        self.assertIn(CHECKSUM_ADDRESS, redacted)
        self.assertNotIn(FAKE_KEY, redacted)

    def test_tolerates_a_missing_url(self):
        self.assertEqual(redact_url("Executor is paused", None), "Executor is paused")
        self.assertEqual(redact_url("", FAKE_URL), "")


class TestRedactException(unittest.TestCase):
    @staticmethod
    def chained_error():
        try:
            try:
                raise ConnectionError(f"Max retries exceeded with url: {FAKE_URL}")
            except ConnectionError as inner:
                raise RuntimeError("reading executor policy failed") from inner
        except RuntimeError as error:
            return error

    def test_a_chained_provider_exception_is_redacted(self):
        text = redact_exception(self.chained_error(), FAKE_URL)

        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn("base-sepolia.example", text)
        self.assertIn("RuntimeError", text)
        self.assertIn("ConnectionError", text)
        self.assertIn("reading executor policy failed", text)

    def test_a_traceback_without_a_url_stays_useful(self):
        try:
            raise ValueError("Executor is paused")
        except ValueError as error:
            text = redact_exception(error, FAKE_URL)

        self.assertIn("Executor is paused", text)
        self.assertIn("ValueError", text)


class TestMainRedaction(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp = Path(self._temp.name)

        self.config_path = self.temp / "agent.json"
        self.config_path.write_text(
            json.dumps(
                {
                    "network": {"rpc_url": FAKE_URL, "expected_chain_id": 84532},
                    "contracts": {
                        "executor_address": EXECUTOR,
                        "token_address": TOKEN,
                    },
                    "identity": {
                        "expected_executor_code_hash": "0x" + "ab" * 32,
                        "expected_token_code_hash": "0x" + "cd" * 32,
                        "expected_agent_signer": RECIPIENT,
                        "expected_admin": RECIPIENT,
                        "allow_proxies": False,
                    },
                    "agent": {
                        "recipient_address": RECIPIENT,
                        "transfer_amount": "1000",
                        "interval_seconds": 86400,
                        "dry_run": True,
                    },
                }
            ),
            encoding="utf-8",
        )

    def run_main(self):
        stderr = io.StringIO()
        argv = [
            "--config",
            str(self.config_path),
            "--db",
            str(self.temp / "agent.db"),
            "--reports",
            str(self.temp / "reports"),
        ]

        with mock.patch.dict(
            os.environ, {"BASE_SEPOLIA_RPC_URL": FAKE_URL}, clear=False
        ):
            with contextlib.redirect_stderr(stderr):
                code = main_module.main(argv)

        return code, stderr.getvalue()

    def test_a_provider_exception_does_not_leak_the_key(self):
        def boom(*args, **kwargs):
            raise ConnectionError(f"Max retries exceeded with url: {FAKE_URL}")

        with mock.patch.object(main_module, "ChainReader", boom):
            code, message = self.run_main()

        self.assertEqual(code, 1)
        self.assertNotIn(FAKE_KEY, message)
        self.assertIn("Agent stopped", message)
        self.assertIn(REDACTED, message)

    def test_an_unexpected_exception_traceback_does_not_leak_the_key(self):
        def boom(*args, **kwargs):
            raise Exception(f"boom while contacting {FAKE_URL}")

        with mock.patch.object(main_module, "ChainReader", boom):
            code, message = self.run_main()

        self.assertEqual(code, 1)
        self.assertNotIn(FAKE_KEY, message)
        self.assertIn("Traceback", message)


class TestSchedulerRedaction(unittest.TestCase):
    def test_the_logged_traceback_is_redacted(self):
        def task():
            raise ConnectionError(f"rpc failed: {FAKE_URL}")

        scheduler = AgentScheduler(
            task,
            interval_seconds=1,
            max_consecutive_errors=1,
            redactor=lambda text: redact_url(text, FAKE_URL),
        )

        with self.assertLogs(level="ERROR") as captured:
            with self.assertRaises(ConnectionError):
                scheduler.run_once()

        output = "\n".join(captured.output)

        self.assertNotIn(FAKE_KEY, output)
        self.assertIn("Agent cycle failed", output)
        self.assertIn("ConnectionError", output)

    def test_without_a_redactor_the_message_is_unchanged(self):
        def task():
            raise ConnectionError("rpc down")

        scheduler = AgentScheduler(
            task, interval_seconds=1, max_consecutive_errors=1
        )

        with self.assertLogs(level="ERROR") as captured:
            with self.assertRaises(ConnectionError):
                scheduler.run_once()

        self.assertIn("rpc down", "\n".join(captured.output))


if __name__ == "__main__":
    unittest.main()
