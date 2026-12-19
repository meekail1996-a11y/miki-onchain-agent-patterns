"""Stage 3 / F1: the executor's token balance is part of the approval decision.

The balance is the token's smallest-unit integer, exactly as `balanceOf` returns
it: nothing is scaled by guessed decimals, and nothing is computed in floating
point. A balance that cannot be read stops the cycle instead of approving.

Every test here is read-only. There is no key, no signature, no transaction.
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from agent.agent.chain_reader import BalanceReadError, ChainReader
from agent.agent.identity import code_hash
from agent.agent.journal import Journal
from agent.agent.policy_engine import PolicyEngine
from agent.agent.reporter import Reporter
from agent.main import run_once

TOKEN = "0x2222222222222222222222222222222222222222"
EXECUTOR = "0x3333333333333333333333333333333333333333"
RECIPIENT = "0x4444444444444444444444444444444444444444"
SNAPSHOT_BLOCK = 12345
AMOUNT = 1_000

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



def make_config(amount=AMOUNT):
    return {
        "network": {"rpc_url": "http://127.0.0.1:8545", "expected_chain_id": 84532},
        "contracts": {
            "executor_address": EXECUTOR,
            "token_address": TOKEN,
        },
        "identity": dict(IDENTITY),
        "agent": {
            "recipient_address": RECIPIENT,
            "transfer_amount": str(amount),
            "interval_seconds": 86400,
            "dry_run": True,
        },
    }


def make_policy(**overrides):
    policy = {
        "paused": False,
        "allowed": True,
        "metered": True,
        "current_day": 10,
        "last_reset_day": 10,
        "spent_today": 0,
        "daily_cap": 1_000_000,
    }
    policy.update(overrides)
    return policy


class FakeReader:
    """A node stand-in that records the block every read was pinned to."""

    def __init__(self, balance=5_000, policy=None, balance_error=None):
        self.balance = balance
        self.policy = make_policy() if policy is None else policy
        self.balance_error = balance_error
        self.blocks = []

    def require_contract(self, address, label="address", block_identifier=None):
        self.blocks.append(block_identifier)
        return address

    def get_token_balance(self, token_address, account, block_identifier=None):
        self.blocks.append(block_identifier)

        if self.balance_error is not None:
            raise self.balance_error

        return self.balance

    def read_executor_policy(
        self, executor_address, token_address, block_identifier=None
    ):
        self.blocks.append(block_identifier)
        return dict(self.policy)

    def read_contract_identity(
        self, executor_address, token_address, block_identifier=None
    ):
        self.blocks.append(block_identifier)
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
            "block_number": SNAPSHOT_BLOCK,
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



class TestBalanceDecision(unittest.TestCase):
    """The balance changes `approved`, not just a report field."""

    def setUp(self):
        self.engine = PolicyEngine()
        self.policy = make_policy()

    def test_balance_below_the_amount_is_rejected(self):
        result = self.engine.evaluate_transfer(self.policy, AMOUNT, AMOUNT - 1)

        self.assertFalse(result["approved"])
        self.assertFalse(result["balance_sufficient"])
        self.assertEqual(result["balance_shortfall"], 1)
        self.assertEqual(result["executor_balance"], AMOUNT - 1)
        self.assertIn("Insufficient token balance", " ".join(result["reasons"]))

    def test_balance_equal_to_the_amount_is_accepted(self):
        result = self.engine.evaluate_transfer(self.policy, AMOUNT, AMOUNT)

        self.assertTrue(result["approved"])
        self.assertTrue(result["balance_sufficient"])
        self.assertEqual(result["balance_shortfall"], 0)

    def test_balance_above_the_amount_is_accepted(self):
        result = self.engine.evaluate_transfer(
            self.policy, AMOUNT, AMOUNT * 2
        )

        self.assertTrue(result["approved"])
        self.assertTrue(result["balance_sufficient"])

    def test_zero_balance_rejects_every_positive_transfer(self):
        for amount in (1, 2, 10**30):
            with self.subTest(amount=amount):
                result = self.engine.evaluate_transfer(self.policy, amount, 0)

                self.assertFalse(result["approved"])
                self.assertIn(
                    "Insufficient token balance",
                    " ".join(result["reasons"]),
                )

    def test_a_full_uint256_balance_is_compared_exactly(self):
        # The two values differ by one: a float comparison would call them equal.
        cap = 2**256 - 1
        policy = make_policy(daily_cap=cap)

        accepted = self.engine.evaluate_transfer(policy, cap, cap)
        rejected = self.engine.evaluate_transfer(policy, cap, cap - 1)

        self.assertTrue(accepted["approved"])
        self.assertFalse(rejected["approved"])

    def test_an_unreadable_balance_is_never_an_approval(self):
        for balance in (None, True, "1000", 1000.0, -1):
            with self.subTest(balance=balance):
                with self.assertRaises(ValueError):
                    self.engine.evaluate_transfer(self.policy, AMOUNT, balance)

    def test_the_balance_cannot_be_left_out(self):
        with self.assertRaises(TypeError):
            self.engine.evaluate_transfer(self.policy, AMOUNT)

    def test_existing_policy_checks_still_reject_with_ample_balance(self):
        ample = 10**24

        for overrides, reason in (
            ({"paused": True}, "Executor is paused"),
            ({"allowed": False}, "Token is not an allowed target"),
            ({"metered": False}, "Token is not registered for metering"),
            ({"spent_today": 999_900}, "Daily token spending cap exceeded"),
        ):
            with self.subTest(reason=reason):
                result = self.engine.evaluate_transfer(
                    make_policy(**overrides), AMOUNT, ample
                )

                self.assertFalse(result["approved"])
                self.assertIn(reason, result["reasons"])

    def test_an_insufficient_balance_does_not_hide_the_cap_check(self):
        result = self.engine.evaluate_transfer(
            make_policy(daily_cap=10), 50, 0
        )

        self.assertFalse(result["approved"])
        self.assertIn("Insufficient token balance", " ".join(result["reasons"]))
        self.assertIn("Daily token spending cap exceeded", result["reasons"])


class TestBalanceReadIsStrict(unittest.TestCase):
    """`ChainReader.get_token_balance` returns a base-unit int, or raises."""

    def make_reader(self, value=None, error=None):
        call = Mock(side_effect=error) if error is not None else Mock(return_value=value)
        functions = SimpleNamespace(
            balanceOf=Mock(return_value=SimpleNamespace(call=call))
        )
        eth = Mock()
        eth.contract.return_value = SimpleNamespace(functions=functions)

        reader = ChainReader.__new__(ChainReader)
        reader.web3 = SimpleNamespace(eth=eth)
        reader.chain_id = 84532
        return reader

    def test_returns_the_exact_integer(self):
        reader = self.make_reader(value=1_234_567)

        self.assertEqual(
            reader.get_token_balance(TOKEN, EXECUTOR, block_identifier=SNAPSHOT_BLOCK),
            1_234_567,
        )

    def test_a_provider_failure_is_a_balance_read_error(self):
        reader = self.make_reader(
            error=ConnectionError("https://rpc.example/KEY boom")
        )

        with self.assertRaises(BalanceReadError) as context:
            reader.get_token_balance(TOKEN, EXECUTOR, block_identifier=SNAPSHOT_BLOCK)

        message = str(context.exception)
        self.assertIn("Could not read the token balance", message)
        # The provider text can carry the endpoint, so it is not echoed.
        self.assertNotIn("rpc.example", message)
        self.assertNotIn("KEY", message)
        self.assertIsInstance(context.exception.__cause__, ConnectionError)

    def test_a_non_integer_result_is_refused(self):
        for value in ("1000", 10.5, None, True):
            with self.subTest(value=value):
                reader = self.make_reader(value=value)

                with self.assertRaises(BalanceReadError):
                    reader.get_token_balance(
                        TOKEN, EXECUTOR, block_identifier=SNAPSHOT_BLOCK
                    )

    def test_a_negative_result_is_refused(self):
        reader = self.make_reader(value=-1)

        with self.assertRaises(BalanceReadError):
            reader.get_token_balance(TOKEN, EXECUTOR, block_identifier=SNAPSHOT_BLOCK)

    def test_the_snapshot_block_is_required(self):
        with self.assertRaises(ValueError):
            self.make_reader(value=1).get_token_balance(TOKEN, EXECUTOR)


class TestRunOnceEnforcesBalance(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp = Path(self._temp.name)
        self.journal = Journal(self.temp / "agent.db")
        self.reporter = Reporter(self.temp / "reports")

    def run_agent(self, reader):
        return run_once(make_config(), self.journal, self.reporter, reader=reader)

    def test_an_insufficient_balance_is_journalled_as_not_approved(self):
        outcome = self.run_agent(FakeReader(balance=AMOUNT - 1))

        self.assertFalse(outcome["evaluation"]["approved"])
        self.assertEqual(
            outcome["proposal"]["executor_token_balance"], str(AMOUNT - 1)
        )

        records = self.journal.get_recent_evaluations()
        self.assertEqual(len(records), 1)
        self.assertFalse(records[0]["approved"])

    def test_an_exact_balance_is_approved(self):
        outcome = self.run_agent(FakeReader(balance=AMOUNT))
        self.assertTrue(outcome["evaluation"]["approved"])

    def test_a_zero_balance_is_not_approved(self):
        outcome = self.run_agent(FakeReader(balance=0))
        self.assertFalse(outcome["evaluation"]["approved"])

    def test_a_balance_read_failure_stops_the_cycle_and_writes_nothing(self):
        reader = FakeReader(balance_error=BalanceReadError("provider is down"))

        with self.assertRaises(ValueError):
            self.run_agent(reader)

        self.assertEqual(self.journal.get_recent_evaluations(), [])
        self.assertEqual(list((self.temp / "reports").glob("*.json")), [])

    def test_balance_and_policy_reads_use_one_block_snapshot(self):
        reader = FakeReader(balance=5_000)
        self.run_agent(reader)

        # executor code, token code, identity, balance, policy
        self.assertEqual(len(reader.blocks), 5)
        self.assertEqual(set(reader.blocks), {SNAPSHOT_BLOCK})


if __name__ == "__main__":
    unittest.main()
