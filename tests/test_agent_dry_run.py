
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent.main as main_module
from agent.agent.adapter import AgentAdapter
from agent.agent.chain_reader import (
    ZERO_ADDRESS,
    build_transfer_calldata,
    normalize_address,
)
from agent.agent.config import BASE_SEPOLIA_CHAIN_ID, load_config
from agent.agent.identity import code_hash
from agent.agent.journal import Journal
from agent.agent.reporter import Reporter
from agent.main import parse_amount, run_once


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


def make_config(**agent_overrides):
    agent = {
        "recipient_address": RECIPIENT,
        "transfer_amount": "1000",
        "interval_seconds": 86400,
        "dry_run": True,
    }
    agent.update(agent_overrides)

    return {
        "network": {
            "rpc_url": "http://127.0.0.1:8545",
            "expected_chain_id": 84532,
        },
        "contracts": {
            "executor_address": EXECUTOR,
            "token_address": TOKEN,
        },
        "identity": dict(IDENTITY),
        "agent": agent,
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
    """A stand-in for ChainReader: no node, no network, no clock."""

    def __init__(self, policy=None, balance=5_000, code_missing=None):
        self.policy = make_policy() if policy is None else policy
        self.balance = balance
        self.code_missing = code_missing or set()
        self.require_contract_calls = []
        self.balance_calls = []
        self.snapshot_blocks = []
        self.verified_blocks = []
        self.canonical_block_hash = "0x" + "ab" * 32

    def require_contract(self, address, label="address", block_identifier=None):
        checksummed = normalize_address(address, label)
        self.require_contract_calls.append((label, checksummed))
        self.snapshot_blocks.append(block_identifier)

        if label in self.code_missing:
            raise ValueError(f"{label} has no contract code")

        return checksummed

    def get_token_balance(self, token_address, account, block_identifier=None):
        self.balance_calls.append((token_address, account))
        self.snapshot_blocks.append(block_identifier)
        return self.balance

    def read_executor_policy(
        self, executor_address, token_address, block_identifier=None
    ):
        self.snapshot_blocks.append(block_identifier)
        return dict(self.policy)

    def read_contract_identity(
        self, executor_address, token_address, block_identifier=None
    ):
        self.snapshot_blocks.append(block_identifier)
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
        self.verified_blocks.append(block_number)
        return self.canonical_block_hash


class DryRunTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)

        self.temp_dir = Path(self._temp.name)
        self.journal = Journal(self.temp_dir / "agent.db")
        self.reporter = Reporter(self.temp_dir / "reports")

    def run_agent(self, config=None, reader=None):
        return run_once(
            make_config() if config is None else config,
            self.journal,
            self.reporter,
            reader=reader or FakeReader(),
        )


class TestNormalizeAddress(unittest.TestCase):
    def test_returns_checksummed_address(self):
        result = normalize_address(
            "0xabcdef0123456789abcdef0123456789abcdef01"
        )

        self.assertNotEqual(
            result,
            "0xabcdef0123456789abcdef0123456789abcdef01",
        )
        self.assertEqual(
            result.lower(),
            "0xabcdef0123456789abcdef0123456789abcdef01",
        )

    def test_rejects_zero_address(self):
        with self.assertRaises(ValueError) as context:
            normalize_address(ZERO_ADDRESS, "contracts.executor_address")

        self.assertIn("zero address", str(context.exception))
        self.assertIn("contracts.executor_address", str(context.exception))

    def test_rejects_invalid_address(self):
        for value in ("", "0x1234", "not-an-address", None, 42):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_address(value)


class TestBuildTransferCalldata(unittest.TestCase):
    def test_encodes_selector_and_arguments(self):
        calldata = build_transfer_calldata(RECIPIENT, 1000)

        self.assertTrue(calldata.startswith("0xa9059cbb"))
        # 4-byte selector plus two 32-byte words.
        self.assertEqual(len(calldata), 2 + 8 + 128)
        self.assertTrue(calldata.endswith(format(1000, "064x")))
        self.assertIn(RECIPIENT[2:].lower(), calldata)

    def test_rejects_non_positive_amount(self):
        for amount in (0, -1):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    build_transfer_calldata(RECIPIENT, amount)

    def test_rejects_amount_beyond_uint256(self):
        with self.assertRaises(ValueError):
            build_transfer_calldata(RECIPIENT, 1 << 256)

    def test_rejects_non_integer_amount(self):
        for amount in ("1000", 1.5, True, None):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    build_transfer_calldata(RECIPIENT, amount)

    def test_rejects_zero_recipient(self):
        with self.assertRaises(ValueError):
            build_transfer_calldata(ZERO_ADDRESS, 10)


class TestLoadConfig(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp_dir = Path(self._temp.name)

    def write_config(self, **sections):
        config = make_config()
        config["network"]["rpc_url"] = ""
        config.update(sections)

        path = self.temp_dir / "agent.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def test_environment_variable_overrides_file(self):
        path = self.write_config()
        config = load_config(
            path,
            environ={"BASE_SEPOLIA_RPC_URL": "https://env.example"},
        )

        self.assertEqual(config["network"]["rpc_url"], "https://env.example")

    def test_file_value_used_without_environment_variable(self):
        path = self.write_config()
        path.write_text(
            json.dumps(
                {
                    "network": {
                        "rpc_url": "https://file.example",
                        "expected_chain_id": 84532,
                    },
                    "contracts": {
                        "executor_address": EXECUTOR,
                        "token_address": TOKEN,
                    },
                    "agent": {
                        "recipient_address": RECIPIENT,
                        "dry_run": True,
                    },
                }
            ),
            encoding="utf-8",
        )

        config = load_config(path, environ={})

        self.assertEqual(config["network"]["rpc_url"], "https://file.example")

    def test_missing_rpc_url_is_an_error(self):
        path = self.write_config()

        with self.assertRaises(ValueError) as context:
            load_config(path, environ={})

        self.assertIn("BASE_SEPOLIA_RPC_URL", str(context.exception))

    def test_missing_file_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            load_config(self.temp_dir / "absent.json", environ={})

    def test_missing_section_is_an_error(self):
        path = self.temp_dir / "partial.json"
        path.write_text(
            json.dumps({"network": {"rpc_url": "http://x"}}),
            encoding="utf-8",
        )

        with self.assertRaises(ValueError) as context:
            load_config(path, environ={})

        self.assertIn("contracts", str(context.exception))

    def test_missing_chain_id_is_an_error(self):
        path = self.temp_dir / "nochain.json"
        path.write_text(
            json.dumps(
                {
                    "network": {"rpc_url": "http://x"},
                    "contracts": {
                        "executor_address": EXECUTOR,
                        "token_address": TOKEN,
                    },
                    "agent": {
                        "recipient_address": RECIPIENT,
                        "dry_run": True,
                    },
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaises(ValueError) as context:
            load_config(path, environ={})

        self.assertIn("network.expected_chain_id", str(context.exception))


class ConfigLoadingCase(unittest.TestCase):
    """Load a config from a temporary file."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp_dir = Path(self._temp.name)

    def load(self, network=None, agent=None):
        config = {
            "network": {
                "rpc_url": "https://example.invalid",
                "expected_chain_id": BASE_SEPOLIA_CHAIN_ID,
            },
            "contracts": {
                "executor_address": EXECUTOR,
                "token_address": TOKEN,
            },
            "agent": {
                "recipient_address": RECIPIENT,
                "transfer_amount": "1",
                "dry_run": True,
            },
        }

        if network:
            config["network"].update(network)
        if agent:
            config["agent"].update(agent)

        path = self.temp_dir / "agent.json"
        path.write_text(json.dumps(config), encoding="utf-8")

        return load_config(path, environ={})


class TestExpectedChainId(ConfigLoadingCase):
    """The chain-id guard must never end up unset."""

    def test_a_missing_value_is_rejected(self):
        config = {
            "network": {"rpc_url": "https://example.invalid"},
            "contracts": {
                "executor_address": EXECUTOR,
                "token_address": TOKEN,
            },
            "agent": {
                "recipient_address": RECIPIENT,
                "transfer_amount": "1",
                "dry_run": True,
            },
        }
        path = self.temp_dir / "missing-chain.json"
        path.write_text(json.dumps(config), encoding="utf-8")

        with self.assertRaises(ValueError) as context:
            load_config(path, environ={})

        self.assertIn("network.expected_chain_id", str(context.exception))

    def test_explicit_null_is_rejected(self):
        with self.assertRaises(ValueError) as context:
            self.load(network={"expected_chain_id": None})

        self.assertIn("network.expected_chain_id", str(context.exception))

    def test_blank_string_is_rejected(self):
        for value in ("", "   "):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as context:
                    self.load(network={"expected_chain_id": value})

                self.assertIn("network.expected_chain_id", str(context.exception))

    def test_explicit_chain_id_is_preserved(self):
        config = self.load(network={"expected_chain_id": 1})

        self.assertEqual(config["network"]["expected_chain_id"], 1)

    def test_base_sepolia_is_valid_when_configured_explicitly(self):
        config = self.load(
            network={"expected_chain_id": BASE_SEPOLIA_CHAIN_ID}
        )

        self.assertEqual(
            config["network"]["expected_chain_id"],
            BASE_SEPOLIA_CHAIN_ID,
        )
        self.assertIsInstance(config["network"]["expected_chain_id"], int)

    def test_a_numeric_string_is_rejected(self):
        for value in ("1", "84532", "  84532  "):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as context:
                    self.load(network={"expected_chain_id": value})

                self.assertIn("network.expected_chain_id", str(context.exception))

    def test_non_numeric_string_is_rejected(self):
        for value in ("base-sepolia", "84532abc", "1_000", "١"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as context:
                    self.load(network={"expected_chain_id": value})

                self.assertIn("network.expected_chain_id", str(context.exception))

    def test_boolean_is_rejected(self):
        for value in (True, False):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.load(network={"expected_chain_id": value})

    def test_zero_and_negative_are_rejected(self):
        for value in (0, -1):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as context:
                    self.load(network={"expected_chain_id": value})

                self.assertIn("must be positive", str(context.exception))

    def test_float_is_rejected(self):
        with self.assertRaises(ValueError):
            self.load(network={"expected_chain_id": 84532.0})


class TestIntervalSeconds(ConfigLoadingCase):
    """`--loop` must fail at load time."""

    def test_missing_value_defaults_to_daily_interval(self):
        config = self.load()

        self.assertEqual(config["agent"]["interval_seconds"], 86400)

    def test_positive_integer_is_preserved(self):
        config = self.load(agent={"interval_seconds": 3600})

        self.assertEqual(config["agent"]["interval_seconds"], 3600)

    def test_numeric_string_is_coerced_to_int(self):
        config = self.load(agent={"interval_seconds": "3600"})

        self.assertEqual(config["agent"]["interval_seconds"], 3600)
        self.assertIsInstance(config["agent"]["interval_seconds"], int)

    def test_rejects_boolean_null_and_non_integers(self):
        for value in (True, False, None, 1.5, "daily", "", [3600]):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as context:
                    self.load(agent={"interval_seconds": value})

                self.assertIn("agent.interval_seconds", str(context.exception))

    def test_rejects_zero_and_negative(self):
        for value in (0, -3600, "-1", "0"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.load(agent={"interval_seconds": value})

    def test_rejected_interval_never_reaches_the_scheduler(self):
        with self.assertRaises(ValueError):
            self.load(agent={"interval_seconds": "soon"})


class TestParseAmount(unittest.TestCase):
    def test_accepts_integer_strings(self):
        self.assertEqual(parse_amount("1000000"), 1_000_000)
        self.assertEqual(parse_amount(1000), 1000)

    def test_rejects_bad_values(self):
        for value in (0, "-5", "abc", None, True, ""):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_amount(value)


class TestRunOnce(DryRunTestCase):
    def test_adapter_request_overrides_static_transfer_config(self):
        config = make_config()
        config["agent"].pop("recipient_address")
        config["agent"].pop("transfer_amount")

        adapter = AgentAdapter(normalize_address)
        request = adapter.parse({
            "agent_id": "demo-agent",
            "request_id": "request-001",
            "recipient": "0x6666666666666666666666666666666666666666",
            "amount": "2500",
        })

        outcome = run_once(
            config,
            self.journal,
            self.reporter,
            reader=FakeReader(),
            request=request,
        )

        report = json.loads(
            Path(outcome["report_path"]).read_text(encoding="utf-8")
        )
        proposal = report["proposal"]

        self.assertEqual(proposal["recipient"], request.recipient)
        self.assertEqual(proposal["amount"], "2500")
        self.assertEqual(
            proposal["calldata"],
            build_transfer_calldata(request.recipient, 2500),
        )
        self.assertTrue(report["evaluation"]["approved"])
        self.assertFalse(report["transaction_sent"])
        self.assertFalse(report["signature_created"])

    def test_approved_run_records_evaluation_and_report(self):
        outcome = self.run_agent()

        evaluation = outcome["evaluation"]
        self.assertTrue(evaluation["approved"])
        self.assertEqual(evaluation["remaining_before"], 1_000_000)
        self.assertEqual(evaluation["remaining_after"], 999_000)

        records = self.journal.get_recent_evaluations()
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]["approved"])
        self.assertEqual(records[0]["amount"], "1000")

        report = json.loads(
            Path(outcome["report_path"]).read_text(encoding="utf-8")
        )
        self.assertEqual(report["mode"], "DRY_RUN")
        self.assertFalse(report["transaction_sent"])
        self.assertFalse(report["signature_created"])
        self.assertEqual(report["proposal"]["mode"], "DRY_RUN")
        self.assertEqual(report["proposal"]["value_wei"], "0")
        self.assertEqual(
            report["proposal"]["calldata"],
            build_transfer_calldata(RECIPIENT, 1000),
        )
        self.assertEqual(report["proposal"]["executor_token_balance"], "5000")
        self.assertEqual(report["policy"]["daily_cap"], 1_000_000)
        self.assertEqual(report["network"]["chain_id"], 84532)

    def test_run_once_uses_one_snapshot_for_all_reader_calls(self):
        reader = FakeReader()

        outcome = self.run_agent(reader=reader)

        expected_block = 12345
        # executor code, token code, identity, balance, policy
        self.assertEqual(reader.snapshot_blocks, [expected_block] * 5)

        report = json.loads(
            Path(outcome["report_path"]).read_text(encoding="utf-8")
        )
        self.assertEqual(report["network"]["block_number"], expected_block)
        self.assertEqual(report["network"]["block_hash"], "0x" + "ab" * 32)

    def test_proposal_never_contains_a_transaction_hash(self):
        outcome = self.run_agent()
        report = json.loads(
            Path(outcome["report_path"]).read_text(encoding="utf-8")
        )

        serialized = json.dumps(report).lower()
        for forbidden in ("tx_hash", "transaction_hash", "signature\"", "signed"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, serialized)

    def test_refuses_to_run_when_dry_run_is_not_true(self):
        for value in (False, "true", None, 1):
            with self.subTest(value=value):
                reader = FakeReader()
                with self.assertRaises(RuntimeError) as context:
                    self.run_agent(make_config(dry_run=value), reader=reader)

                self.assertIn("dry_run", str(context.exception))
                self.assertEqual(reader.require_contract_calls, [])

    def test_paused_executor_is_rejected_but_still_recorded(self):
        outcome = self.run_agent(
            reader=FakeReader(policy=make_policy(paused=True))
        )

        self.assertFalse(outcome["evaluation"]["approved"])
        self.assertIn("Executor is paused", outcome["evaluation"]["reasons"])

        report = json.loads(
            Path(outcome["report_path"]).read_text(encoding="utf-8")
        )
        self.assertFalse(report["evaluation"]["approved"])
        self.assertFalse(report["transaction_sent"])

    def test_transfer_above_cap_is_rejected(self):
        reader = FakeReader(policy=make_policy(daily_cap=500))

        outcome = self.run_agent(reader=reader)

        self.assertFalse(outcome["evaluation"]["approved"])
        self.assertIn(
            "Daily token spending cap exceeded",
            outcome["evaluation"]["reasons"],
        )

    def test_checks_code_at_both_contract_addresses(self):
        reader = FakeReader()

        self.run_agent(reader=reader)

        labels = [label for label, _ in reader.require_contract_calls]
        self.assertIn("executor", labels)
        self.assertIn("token", labels)

    def test_missing_contract_code_stops_before_journaling(self):
        reader = FakeReader(code_missing={"token"})

        with self.assertRaises(ValueError):
            self.run_agent(reader=reader)

        self.assertEqual(self.journal.get_recent_evaluations(), [])

    def test_zero_address_config_is_rejected(self):
        config = make_config()
        config["contracts"]["executor_address"] = ZERO_ADDRESS

        with self.assertRaises(ValueError) as context:
            self.run_agent(config, reader=FakeReader())

        self.assertIn("zero address", str(context.exception))


class NetworkTripwire:
    """Counts any attempt to build the real network client."""

    constructions = 0

    def __init__(self, *args, **kwargs):
        NetworkTripwire.constructions += 1
        raise AssertionError("the real network client was constructed")


class TestDryRunGuardBeforeSideEffects(unittest.TestCase):
    """`dry_run` is checked before any client, database file or report directory."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp_dir = Path(self._temp.name)

    def write_config(self, **agent_overrides):
        config = make_config()
        config["network"]["rpc_url"] = "http://127.0.0.1:9"
        config["agent"].update(agent_overrides)

        path = self.temp_dir / "agent.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def run_main(self, config_path, name="run"):
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            code = main_module.main(
                [
                    "--config",
                    str(config_path),
                    "--db",
                    str(self.temp_dir / name / "agent.db"),
                    "--reports",
                    str(self.temp_dir / name / "reports"),
                ]
            )

        return code, stderr.getvalue()

    def test_dry_run_false_creates_no_database_or_report_directory(self):
        code, message = self.run_main(self.write_config(dry_run=False))

        self.assertEqual(code, 1)
        self.assertIn("dry_run", message)
        self.assertFalse((self.temp_dir / "run").exists())

    def test_dry_run_false_never_builds_a_client_or_opens_a_socket(self):
        connections = []

        def tripwire_connect(sock, address):
            connections.append(address)
            raise AssertionError(f"network connection attempted: {address}")

        NetworkTripwire.constructions = 0

        with mock.patch.object(
            main_module, "ChainReader", NetworkTripwire
        ), mock.patch("socket.socket.connect", tripwire_connect):
            for value in (False, "true", None, 0, 1):
                with self.subTest(value=value):
                    code, _ = self.run_main(
                        self.write_config(dry_run=value),
                        name=f"run-{value}",
                    )
                    self.assertEqual(code, 1)

        self.assertEqual(NetworkTripwire.constructions, 0)
        self.assertEqual(connections, [])

    def test_tripwire_is_load_bearing(self):
        """Control: with `dry_run: true` the guard lets the client be built."""

        NetworkTripwire.constructions = 0

        with mock.patch.object(main_module, "ChainReader", NetworkTripwire):
            with self.assertRaises(AssertionError):
                self.run_main(self.write_config(dry_run=True))

        self.assertEqual(NetworkTripwire.constructions, 1)


class TestParseAmountIsStrict(unittest.TestCase):
    """Only positive ASCII decimal digits: int() alone is too permissive."""

    def test_rejects_underscores_and_signs(self):
        for value in ("1_000", "+1000", "-1000", "1,000", "1 000"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_amount(value)

    def test_rejects_whitespace(self):
        for value in (" 1000", "1000 ", " 1000 ", "   ", "\t1000", "1000\n"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_amount(value)

    def test_rejects_non_ascii_digits(self):
        for value in ("\u0661\u0660\u0660\u0660", "\uff11\uff10\uff10\uff10"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_amount(value)

    def test_accepts_the_smallest_positive_amount(self):
        self.assertEqual(parse_amount("1"), 1)
        self.assertEqual(parse_amount(1), 1)

    def test_rejects_every_zero_form(self):
        for value in ("0", "00", 0, "+0"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_amount(value)


if __name__ == "__main__":
    unittest.main()
