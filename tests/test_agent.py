import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent.agent.scheduler as scheduler_module
from agent.agent.policy_engine import PolicyEngine
from agent.agent.journal import Journal
from agent.agent.reporter import Reporter
from agent.agent.scheduler import AgentScheduler


class TestPolicyEngine(unittest.TestCase):
    def setUp(self):
        self.engine = PolicyEngine()
        self.policy = {
            "paused": False,
            "allowed": True,
            "metered": True,
            "current_day": 10,
            "last_reset_day": 10,
            "spent_today": 40,
            "daily_cap": 100,
        }

    def test_approves_transfer_within_daily_cap(self):
        result = self.engine.evaluate_transfer(self.policy, 30, 1_000)

        self.assertTrue(result["approved"])
        self.assertEqual(result["remaining_before"], 60)
        self.assertEqual(result["remaining_after"], 30)

    def test_rejects_transfer_when_executor_is_paused(self):
        self.policy["paused"] = True

        result = self.engine.evaluate_transfer(self.policy, 10, 1_000)

        self.assertFalse(result["approved"])
        self.assertIn("Executor is paused", result["reasons"])

    def test_rejects_disallowed_token(self):
        self.policy["allowed"] = False

        result = self.engine.evaluate_transfer(self.policy, 10, 1_000)

        self.assertFalse(result["approved"])
        self.assertIn(
            "Token is not an allowed target",
            result["reasons"],
        )

    def test_rejects_token_without_metering(self):
        self.policy["metered"] = False

        result = self.engine.evaluate_transfer(self.policy, 10, 1_000)

        self.assertFalse(result["approved"])
        self.assertIn(
            "Token is not registered for metering",
            result["reasons"],
        )

    def test_rejects_transfer_above_daily_cap(self):
        result = self.engine.evaluate_transfer(self.policy, 61, 1_000)

        self.assertFalse(result["approved"])
        self.assertIn(
            "Daily token spending cap exceeded",
            result["reasons"],
        )

    def test_daily_spending_resets_on_new_day(self):
        self.policy["current_day"] = 11
        self.policy["last_reset_day"] = 10

        result = self.engine.evaluate_transfer(self.policy, 90, 1_000)

        self.assertTrue(result["approved"])
        self.assertEqual(result["effective_spent"], 0)
        self.assertEqual(result["remaining_before"], 100)

    def test_rejects_zero_or_negative_amount(self):
        for amount in (0, -1):
            with self.subTest(amount=amount):
                result = self.engine.evaluate_transfer(
                    self.policy,
                    amount,
                    1_000,
                )
                self.assertFalse(result["approved"])
                self.assertIn(
                    "Transfer amount must be positive",
                    result["reasons"],
                )


class TestJournal(unittest.TestCase):
    def test_saves_and_reads_evaluation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "test.db"
            journal = Journal(db_path)

            result = {
                "approved": True,
                "amount": 25,
                "reasons": [],
            }

            journal.save_evaluation(
                "0xToken",
                "0xRecipient",
                25,
                result,
            )

            records = journal.get_recent_evaluations()

            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["token_address"], "0xToken")
            self.assertEqual(records[0]["recipient"], "0xRecipient")
            self.assertEqual(records[0]["amount"], "25")
            self.assertTrue(records[0]["approved"])
            self.assertEqual(records[0]["result"], result)

    def test_rejects_non_positive_limit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            journal = Journal(Path(temp_dir) / "test.db")

            with self.assertRaises(ValueError):
                journal.get_recent_evaluations(0)


class TestReporter(unittest.TestCase):
    def test_generates_dry_run_report_without_transaction(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            reporter = Reporter(temp_dir)

            result = {
                "approved": True,
                "amount": 25,
                "reasons": [],
            }

            report_path = reporter.generate(
                "0xToken",
                "0xRecipient",
                result,
            )

            report = json.loads(
                report_path.read_text(encoding="utf-8")
            )

            self.assertTrue(report_path.exists())
            self.assertEqual(report["mode"], "DRY_RUN")
            self.assertFalse(report["transaction_sent"])
            self.assertFalse(report["signature_created"])
            self.assertEqual(report["evaluation"], result)


    def test_report_records_cmc_disabled_status(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            reporter = Reporter(temp_dir)
            report_path = reporter.generate(
                "0xToken",
                "0xRecipient",
                {"approved": True, "reasons": []},
                market_context={
                    "provider": "CoinMarketCap",
                    "status": "disabled",
                    "quotes": [],
                    "reason": "api_key_not_configured",
                },
            )
            report = json.loads(report_path.read_text(encoding="utf-8"))

            self.assertEqual(report["market_context"]["status"], "disabled")
            self.assertFalse(report["transaction_sent"])
            self.assertFalse(report["signature_created"])

    def test_report_records_cmc_unavailable_status(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            reporter = Reporter(temp_dir)
            report_path = reporter.generate(
                "0xToken",
                "0xRecipient",
                {"approved": True, "reasons": []},
                market_context={
                    "provider": "CoinMarketCap",
                    "status": "unavailable",
                    "quotes": [],
                    "reason": "CmcTransportError",
                },
            )
            report = json.loads(report_path.read_text(encoding="utf-8"))

            self.assertEqual(report["market_context"]["status"], "unavailable")
            self.assertEqual(report["market_context"]["quotes"], [])
            self.assertFalse(report["transaction_sent"])
            self.assertFalse(report["signature_created"])

    def test_report_records_cmc_available_btc_and_eth_quotes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            reporter = Reporter(temp_dir)
            quotes = [
                {
                    "id": 1,
                    "symbol": "BTC",
                    "price_usd": 90000.0,
                    "percent_change_24h": 1.5,
                    "last_updated": "2026-12-09T12:00:00Z",
                },
                {
                    "id": 1027,
                    "symbol": "ETH",
                    "price_usd": 3000.0,
                    "percent_change_24h": -0.5,
                    "last_updated": "2026-12-09T12:00:00Z",
                },
            ]
            report_path = reporter.generate(
                "0xToken",
                "0xRecipient",
                {"approved": True, "reasons": []},
                market_context={
                    "provider": "CoinMarketCap",
                    "status": "available",
                    "quotes": quotes,
                },
            )
            report = json.loads(report_path.read_text(encoding="utf-8"))

            self.assertEqual(report["market_context"]["status"], "available")
            self.assertEqual(report["market_context"]["quotes"], quotes)
            self.assertFalse(report["transaction_sent"])
            self.assertFalse(report["signature_created"])

class TestScheduler(unittest.TestCase):
    """Guard and configuration errors stop the loop; runtime errors stay bounded."""

    def quiet_logs(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_successful_cycle_resets_the_error_counter(self):
        self.quiet_logs()
        failures = [ConnectionError("rpc down"), ConnectionError("rpc down")]

        def task():
            if failures:
                raise failures.pop(0)

        scheduler = AgentScheduler(task, interval_seconds=1, max_consecutive_errors=3)

        scheduler.run_once()
        scheduler.run_once()
        self.assertEqual(scheduler.consecutive_errors, 2)

        scheduler.run_once()
        self.assertEqual(scheduler.consecutive_errors, 0)

    def test_gives_up_after_max_consecutive_errors(self):
        self.quiet_logs()

        def task():
            raise ConnectionError("rpc down")

        scheduler = AgentScheduler(task, interval_seconds=1, max_consecutive_errors=3)

        scheduler.run_once()
        scheduler.run_once()
        self.assertEqual(scheduler.consecutive_errors, 2)

        with self.assertRaises(ConnectionError):
            scheduler.run_once()

    def test_dry_run_guard_failure_stops_immediately(self):
        self.quiet_logs()

        def task():
            raise RuntimeError("Refusing to run: agent.dry_run must be true")

        scheduler = AgentScheduler(task, interval_seconds=1, max_consecutive_errors=5)

        with self.assertRaises(RuntimeError):
            scheduler.run_once()

        self.assertEqual(scheduler.consecutive_errors, 0)

    def test_configuration_error_stops_immediately(self):
        self.quiet_logs()

        def task():
            raise ValueError("agent.interval_seconds must be a positive integer")

        scheduler = AgentScheduler(task, interval_seconds=1, max_consecutive_errors=5)

        with self.assertRaises(ValueError):
            scheduler.run_once()

        self.assertEqual(scheduler.consecutive_errors, 0)

    def test_run_forever_propagates_a_guard_failure_without_sleeping(self):
        self.quiet_logs()

        def task():
            raise RuntimeError("Refusing to run: agent.dry_run must be true")

        scheduler = AgentScheduler(task, interval_seconds=1, max_consecutive_errors=3)

        with mock.patch.object(scheduler_module.time, "sleep") as sleep:
            with self.assertRaises(RuntimeError):
                scheduler.run_forever()

        sleep.assert_not_called()
        self.assertFalse(scheduler.running)

    def test_run_forever_stops_after_bounded_failures(self):
        self.quiet_logs()

        def task():
            raise ConnectionError("rpc down")

        scheduler = AgentScheduler(task, interval_seconds=1, max_consecutive_errors=2)

        with mock.patch.object(scheduler_module.time, "sleep") as sleep:
            with self.assertRaises(ConnectionError):
                scheduler.run_forever()

        self.assertEqual(sleep.call_count, 1)
        self.assertFalse(scheduler.running)

    def test_stop_ends_the_loop(self):
        self.quiet_logs()
        scheduler = None

        def task():
            scheduler.stop()

        scheduler = AgentScheduler(task, interval_seconds=1, max_consecutive_errors=3)

        with mock.patch.object(scheduler_module.time, "sleep") as sleep:
            scheduler.run_forever()

        sleep.assert_not_called()
        self.assertFalse(scheduler.running)

    def test_rejects_invalid_constructor_arguments(self):
        for interval in (0, -1, True, "60", None):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    AgentScheduler(lambda: None, interval_seconds=interval)

        for limit in (0, -1, True, "3", None):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    AgentScheduler(
                        lambda: None,
                        interval_seconds=1,
                        max_consecutive_errors=limit,
                    )


if __name__ == "__main__":
    unittest.main()
