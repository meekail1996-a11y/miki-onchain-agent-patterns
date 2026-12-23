"""Tests for the read-only proposal CLI (`agent/cli.py`).

No network: live mode is exercised against a fake reader that returns one
snapshot block, and offline mode against the labelled mock. The decisions
asserted here are the demo's: 1 OAGD allowed under a 10 OAGD daily cap,
11 OAGD rejected with the exact cap reason.
"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent.agent.identity import code_hash
from agent.cli import (
    CliError,
    evaluate_proposal,
    main,
    parse_base_units,
    parse_token_amount,
)

EXECUTOR = "0x1111111111111111111111111111111111111111"
TOKEN = "0x2222222222222222222222222222222222222222"
RECIPIENT = "0x3333333333333333333333333333333333333333"
SIGNER = "0x4444444444444444444444444444444444444444"
ADMIN = "0x5555555555555555555555555555555555555555"

EXECUTOR_CODE = b"\x60\x00"
TOKEN_CODE = b"\x60\x01"
ZERO_WORD = bytes(32)


def make_config():
    return {
        "network": {
            "rpc_url": "https://example.invalid",
            "expected_chain_id": 84532,
        },
        "contracts": {
            "executor_address": EXECUTOR,
            "token_address": TOKEN,
        },
        "identity": {
            "expected_executor_code_hash": code_hash(EXECUTOR_CODE),
            "expected_token_code_hash": code_hash(TOKEN_CODE),
            "expected_agent_signer": SIGNER,
            "expected_admin": ADMIN,
            "allow_proxies": False,
        },
        "agent": {
            "recipient_address": RECIPIENT,
            "transfer_amount": "1000000",
            "interval_seconds": 86400,
            "dry_run": True,
        },
    }


class FakeReader:
    """One snapshot block: 10 OAGD cap, 0 spent, 100 OAGD balance."""

    def __init__(self, policy=None, balance=100_000_000):
        self.policy = policy or {
            "paused": False,
            "allowed": True,
            "metered": True,
            "current_day": 7,
            "last_reset_day": 7,
            "spent_today": 0,
            "daily_cap": 10_000_000,
        }
        self.balance = balance
        self.blocks_seen = []

    def get_network_info(self):
        return {
            "chain_id": 84532,
            "block_number": 123,
            "block_hash": "0x" + "ab" * 32,
            "block_timestamp": 7 * 86400,
            "current_day": 7,
        }

    def require_contract(self, address, label="address", block_identifier=None):
        self.blocks_seen.append(block_identifier)
        return address

    def read_contract_identity(self, executor, token, block_identifier=None):
        self.blocks_seen.append(block_identifier)
        return {
            "executor_address": executor,
            "token_address": token,
            "executor_code": EXECUTOR_CODE,
            "token_code": TOKEN_CODE,
            "agent_signer": SIGNER,
            "executor_admin": ADMIN,
            "executor_implementation_slot": ZERO_WORD,
            "executor_beacon_slot": ZERO_WORD,
            "token_implementation_slot": ZERO_WORD,
            "token_beacon_slot": ZERO_WORD,
        }

    def get_token_balance(self, token, account, block_identifier=None):
        self.blocks_seen.append(block_identifier)
        return self.balance

    def read_executor_policy(self, executor, token, block_identifier=None):
        self.blocks_seen.append(block_identifier)
        return dict(self.policy)

    def get_block_hash(self, block_number):
        return "0x" + "ab" * 32


class TestAmountParsing(unittest.TestCase):
    def test_whole_token_amounts_convert_at_six_decimals(self):
        self.assertEqual(parse_token_amount("1"), 1_000_000)
        self.assertEqual(parse_token_amount("11"), 11_000_000)
        self.assertEqual(parse_token_amount("1.5"), 1_500_000)
        self.assertEqual(parse_token_amount("0.000001"), 1)

    def test_decimals_are_explicit(self):
        self.assertEqual(parse_token_amount("2", decimals=18), 2 * 10**18)
        self.assertEqual(parse_token_amount("2", decimals=0), 2)

    def test_excess_precision_is_refused_not_rounded(self):
        with self.assertRaises(CliError):
            parse_token_amount("1.0000001")

    def test_non_plain_amounts_are_refused(self):
        for text in ("0", "0.0", "-1", "+1", "1e6", "1,000", "", "abc", "1."):
            with self.subTest(text=text):
                with self.assertRaises(CliError):
                    parse_token_amount(text)

    def test_base_units_must_be_positive_uint256(self):
        self.assertEqual(parse_base_units("1000000"), 1_000_000)
        for text in ("0", "-5", "1.5", "abc", str(1 << 256)):
            with self.subTest(text=text):
                with self.assertRaises(CliError):
                    parse_base_units(text)


class TestEvaluateProposal(unittest.TestCase):
    def test_one_oagd_allowed_live(self):
        reader = FakeReader()
        result = evaluate_proposal(
            make_config(), 1_000_000, RECIPIENT, reader=reader
        )
        self.assertEqual(result["decision"], "allowed")
        self.assertEqual(result["source"], "live_rpc")
        self.assertEqual(result["rejection_reasons"], [])
        self.assertEqual(result["evaluation"]["remaining_after"], 9_000_000)
        self.assertFalse(result["transaction_sent"])
        self.assertFalse(result["signature_created"])
        # Every read pinned to the one snapshot block.
        self.assertEqual(set(reader.blocks_seen), {123})

    def test_eleven_oagd_rejected_with_exact_reason_live(self):
        result = evaluate_proposal(
            make_config(), 11_000_000, RECIPIENT, reader=FakeReader()
        )
        self.assertEqual(result["decision"], "rejected")
        self.assertEqual(
            result["rejection_reasons"],
            ["Daily token spending cap exceeded"],
        )
        self.assertIn("Daily token spending cap exceeded", result["explanation"])
        self.assertIn("11000000", result["explanation"])
        self.assertIn("10000000", result["explanation"])

    def test_offline_mock_is_labelled_and_decides_the_same(self):
        allowed = evaluate_proposal(
            make_config(), 1_000_000, RECIPIENT, offline=True
        )
        rejected = evaluate_proposal(
            make_config(), 11_000_000, RECIPIENT, offline=True
        )
        self.assertEqual(allowed["source"], "offline_mock")
        self.assertIn("Offline mock", allowed["warning"])
        self.assertNotIn("network", allowed)
        self.assertEqual(allowed["decision"], "allowed")
        self.assertEqual(rejected["decision"], "rejected")
        self.assertEqual(
            rejected["rejection_reasons"],
            ["Daily token spending cap exceeded"],
        )

    def test_paused_executor_rejection_reason(self):
        policy = dict(FakeReader().policy, paused=True)
        result = evaluate_proposal(
            make_config(),
            1_000_000,
            RECIPIENT,
            reader=FakeReader(policy=policy),
        )
        self.assertEqual(result["rejection_reasons"], ["Executor is paused"])

    def test_invalid_recipient_and_amount_are_refused(self):
        with self.assertRaises(ValueError):
            evaluate_proposal(
                make_config(), 1_000_000, "not-an-address", offline=True
            )
        with self.assertRaises(CliError):
            evaluate_proposal(make_config(), 0, RECIPIENT, offline=True)
        with self.assertRaises(CliError):
            evaluate_proposal(make_config(), True, RECIPIENT, offline=True)

    def test_dry_run_must_be_true(self):
        config = make_config()
        config["agent"]["dry_run"] = False
        with self.assertRaises(CliError):
            evaluate_proposal(config, 1_000_000, RECIPIENT, offline=True)

    def test_identity_mismatch_stops_live_evaluation(self):
        config = make_config()
        config["identity"]["expected_token_code_hash"] = code_hash(b"\x99")
        with self.assertRaises(ValueError):
            evaluate_proposal(
                config, 1_000_000, RECIPIENT, reader=FakeReader()
            )


class TestMain(unittest.TestCase):
    def _run(self, argv, reader=None):
        config = make_config()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = main(
                    ["--config", str(path)] + argv, reader=reader
                )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_main_offline_one_oagd_exits_zero_with_json(self):
        code, out, _ = self._run(["--amount", "1", "--offline"])
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["decision"], "allowed")
        self.assertEqual(result["amount_base_units"], "1000000")
        self.assertEqual(result["recipient"], RECIPIENT)

    def test_main_offline_eleven_oagd_exits_two_with_exact_reason(self):
        code, out, _ = self._run(
            ["--amount", "11", "--to", RECIPIENT, "--offline"]
        )
        self.assertEqual(code, 2)
        result = json.loads(out)
        self.assertEqual(result["decision"], "rejected")
        self.assertEqual(
            result["rejection_reasons"],
            ["Daily token spending cap exceeded"],
        )

    def test_main_live_with_injected_reader(self):
        code, out, _ = self._run(["--amount", "1"], reader=FakeReader())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["source"], "live_rpc")

    def test_main_validation_error_is_json_on_stderr_exit_one(self):
        code, out, err = self._run(["--amount", "1.0000001", "--offline"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["transaction_sent"])
        self.assertIn("fractional digits", payload["error"])

    def test_main_missing_amount_is_exit_one_not_two(self):
        code, _, err = self._run(["--offline"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(err)["ok"])


if __name__ == "__main__":
    unittest.main()
