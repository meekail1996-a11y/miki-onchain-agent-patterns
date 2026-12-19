"""Malformed configuration and policy must fail loudly, not be retried.

Every error here is a `ValueError`, which `AgentScheduler` treats as fatal: a
missing key cannot be fixed by sleeping for a day. A field that is absent is
never replaced by a default - a missing `paused` is not `paused: false`.
"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent.agent.scheduler as scheduler_module
import agent.main as main_module
from agent.agent.config import load_config, require_config_keys, require_keys
from agent.agent.identity import code_hash
from agent.agent.journal import Journal
from agent.agent.policy_engine import PolicyEngine
from agent.agent.reporter import Reporter
from agent.agent.scheduler import FATAL_ERRORS, AgentScheduler
from agent.main import run_once

TOKEN = "0x2222222222222222222222222222222222222222"
EXECUTOR = "0x3333333333333333333333333333333333333333"
RECIPIENT = "0x4444444444444444444444444444444444444444"

EXECUTOR_CODE = bytes.fromhex("6001600055600055")
TOKEN_CODE = bytes.fromhex("6002600055600055")
EMPTY_SLOT = b"\x00" * 32
AGENT_SIGNER = "0x5555555555555555555555555555555555555555"
ADMIN = "0x7777777777777777777777777777777777777777"
IDENTITY = {
    "expected_executor_code_hash": code_hash(EXECUTOR_CODE),
    "expected_token_code_hash": code_hash(TOKEN_CODE),
    "expected_agent_signer": AGENT_SIGNER,
    "expected_admin": ADMIN,
    "allow_proxies": False,
}



POLICY_FIELDS = (
    "paused",
    "allowed",
    "metered",
    "current_day",
    "last_reset_day",
    "spent_today",
    "daily_cap",
)

VALID_POLICY = {
    "paused": False,
    "allowed": True,
    "metered": True,
    "current_day": 10,
    "last_reset_day": 10,
    "spent_today": 0,
    "daily_cap": 1_000_000,
}


def make_config():
    return {
        "network": {"rpc_url": "http://127.0.0.1:8545", "expected_chain_id": 84532},
        "contracts": {"executor_address": EXECUTOR, "token_address": TOKEN},
        "identity": dict(IDENTITY),
        "agent": {
            "recipient_address": RECIPIENT,
            "transfer_amount": "1000",
            "interval_seconds": 86400,
            "dry_run": True,
        },
    }


class FakeReader:
    """No node: every read is answered from the fixture."""

    def require_contract(self, address, label="address", block_identifier=None):
        return address

    def get_token_balance(self, token_address, account, block_identifier=None):
        return 5_000

    def read_executor_policy(self, executor_address, token_address, block_identifier=None):
        return dict(VALID_POLICY)

    def read_contract_identity(
        self, executor_address, token_address, block_identifier=None
    ):
        return {
            "executor_code": EXECUTOR_CODE,
            "token_code": TOKEN_CODE,
            "agent_signer": AGENT_SIGNER,
            "executor_admin": ADMIN,
            "executor_implementation_slot": EMPTY_SLOT,
            "executor_beacon_slot": EMPTY_SLOT,
            "token_implementation_slot": EMPTY_SLOT,
            "token_beacon_slot": EMPTY_SLOT,
        }

    def get_network_info(self):
        return {
            "chain_id": 84532,
            "block_number": 12345,
            "block_hash": "0x" + "ab" * 32,
            "block_timestamp": 864_000,
            "current_day": 10,
        }

    def get_block_hash(self, block_number):
        if not hasattr(self, "verified_blocks"):
            self.verified_blocks = []
        self.verified_blocks.append(block_number)
        network = self.get_network_info()
        return getattr(self, "canonical_block_hash", network["block_hash"])



class RunOnceCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp = Path(self._temp.name)
        self.journal = Journal(self.temp / "agent.db")
        self.reporter = Reporter(self.temp / "reports")

    def run_with(self, config, reader=None):
        return run_once(
            config, self.journal, self.reporter, reader=reader or FakeReader()
        )


class TestMissingConfigKeys(RunOnceCase):
    def test_missing_recipient_address_names_the_key(self):
        config = make_config()
        del config["agent"]["recipient_address"]

        with self.assertRaises(ValueError) as context:
            self.run_with(config)

        self.assertIn("agent.recipient_address", str(context.exception))

    def test_missing_transfer_amount_names_the_key(self):
        config = make_config()
        del config["agent"]["transfer_amount"]

        with self.assertRaises(ValueError) as context:
            self.run_with(config)

        self.assertIn("agent.transfer_amount", str(context.exception))

    def test_missing_contract_address_names_the_key(self):
        for key in ("executor_address", "token_address"):
            with self.subTest(key=key):
                config = make_config()
                del config["contracts"][key]

                with self.assertRaises(ValueError) as context:
                    self.run_with(config)

                self.assertIn(f"contracts.{key}", str(context.exception))

    def test_a_null_value_counts_as_missing(self):
        config = make_config()
        config["agent"]["recipient_address"] = None

        with self.assertRaises(ValueError) as context:
            self.run_with(config)

        self.assertIn("agent.recipient_address", str(context.exception))

    def test_a_non_object_section_is_rejected(self):
        with self.assertRaises(ValueError) as context:
            require_keys(["not", "a", "dict"], ("recipient_address",), "agent")

        self.assertIn("agent", str(context.exception))

    def test_a_missing_section_is_rejected(self):
        config = make_config()
        del config["agent"]

        with self.assertRaises(ValueError) as context:
            require_config_keys(config)

        self.assertIn("agent", str(context.exception))

    def test_a_valid_config_still_runs(self):
        outcome = self.run_with(make_config())

        self.assertTrue(outcome["evaluation"]["approved"])
        self.assertEqual(outcome["evaluation"]["remaining_before"], 1_000_000)


class TestPolicyFields(unittest.TestCase):
    def setUp(self):
        self.engine = PolicyEngine()

    def test_every_missing_field_is_named(self):
        for field in POLICY_FIELDS:
            with self.subTest(field=field):
                policy = dict(VALID_POLICY)
                del policy[field]

                with self.assertRaises(ValueError) as context:
                    self.engine.evaluate_transfer(policy, 10, 5_000)

                self.assertIn(field, str(context.exception))

    def test_a_null_field_is_not_a_default(self):
        for field in ("paused", "daily_cap"):
            with self.subTest(field=field):
                policy = dict(VALID_POLICY, **{field: None})

                with self.assertRaises(ValueError) as context:
                    self.engine.evaluate_transfer(policy, 10, 5_000)

                self.assertIn(field, str(context.exception))

    def test_wrong_types_are_rejected(self):
        for field, value in (
            ("paused", 0),
            ("daily_cap", "100"),
            ("current_day", 10.5),
            ("spent_today", True),
        ):
            with self.subTest(field=field):
                policy = dict(VALID_POLICY, **{field: value})

                with self.assertRaises(ValueError) as context:
                    self.engine.evaluate_transfer(policy, 10, 5_000)

                self.assertIn(field, str(context.exception))

    def test_negative_values_are_rejected(self):
        policy = dict(VALID_POLICY, daily_cap=-1)

        with self.assertRaises(ValueError):
            self.engine.evaluate_transfer(policy, 10, 5_000)

    def test_a_valid_policy_still_evaluates(self):
        result = self.engine.evaluate_transfer(VALID_POLICY, 30, 5_000)

        self.assertTrue(result["approved"])
        self.assertEqual(result["remaining_after"], 999_970)


class TestMalformedConfigIsFatal(unittest.TestCase):
    def test_configuration_errors_are_fatal(self):
        for error in (ValueError, KeyError, TypeError):
            with self.subTest(error=error.__name__):
                self.assertIn(error, FATAL_ERRORS)

    def test_a_missing_key_stops_the_loop_without_sleeping(self):
        def task():
            config = make_config()
            del config["agent"]["recipient_address"]
            require_config_keys(config)

        scheduler = AgentScheduler(
            task, interval_seconds=86400, max_consecutive_errors=3
        )

        with mock.patch.object(scheduler_module.time, "sleep") as sleep:
            with self.assertRaises(ValueError):
                scheduler.run_forever()

        sleep.assert_not_called()
        self.assertEqual(scheduler.consecutive_errors, 0)
        self.assertFalse(scheduler.running)

    def test_a_policy_missing_a_field_is_fatal_in_the_loop(self):
        broken = dict(VALID_POLICY)
        del broken["daily_cap"]

        class BrokenReader(FakeReader):
            def read_executor_policy(self, *args, **kwargs):
                return dict(broken)

        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            journal = Journal(temp / "agent.db")
            reporter = Reporter(temp / "reports")

            def task():
                run_once(make_config(), journal, reporter, reader=BrokenReader())

            scheduler = AgentScheduler(
                task, interval_seconds=86400, max_consecutive_errors=3
            )

            with mock.patch.object(scheduler_module.time, "sleep") as sleep:
                with self.assertRaises(ValueError):
                    scheduler.run_forever()

            sleep.assert_not_called()
            self.assertEqual(scheduler.consecutive_errors, 0)


class TestLoadTimeValidation(unittest.TestCase):
    def write(self, config):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        path = Path(self._temp.name) / "agent.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def test_a_missing_contract_address_fails_at_load(self):
        config = make_config()
        del config["contracts"]["token_address"]

        with self.assertRaises(ValueError) as context:
            load_config(self.write(config), environ={})

        self.assertIn("contracts.token_address", str(context.exception))

    def test_a_config_without_transfer_amount_still_loads(self):
        """The RPC-precedence fixture depends on this staying loadable."""

        config = make_config()
        del config["agent"]["transfer_amount"]

        loaded = load_config(self.write(config), environ={})

        self.assertEqual(loaded["network"]["rpc_url"], "http://127.0.0.1:8545")


class TestMainRefusesBeforeSideEffects(unittest.TestCase):
    def test_missing_transfer_amount_exits_without_creating_anything(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            config = make_config()
            del config["agent"]["transfer_amount"]

            path = temp / "agent.json"
            path.write_text(json.dumps(config), encoding="utf-8")

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main_module.main(
                    [
                        "--config",
                        str(path),
                        "--db",
                        str(temp / "run" / "agent.db"),
                        "--reports",
                        str(temp / "run" / "reports"),
                    ]
                )

            self.assertEqual(code, 1)
            self.assertIn("agent.transfer_amount", stderr.getvalue())
            self.assertFalse((temp / "run").exists())


if __name__ == "__main__":
    unittest.main()
