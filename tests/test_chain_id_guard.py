"""The reader refuses to work without a pinned chain id.

A missing or malformed `network.expected_chain_id` is a `ValueError` raised
before any provider is built, and a mismatched chain id stops the cycle before a
single policy value is read. There is no default network to fall back to.
"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent.agent.chain_reader as chain_reader_module
import agent.main as main_module
from agent.agent.chain_reader import ChainReader
from agent.agent.config import load_config
from agent.agent.identity import code_hash
from agent.agent.journal import Journal
from agent.agent.reporter import Reporter
from agent.main import run_once

RPC_URL = "http://127.0.0.1:8545"
TOKEN = "0x2222222222222222222222222222222222222222"
EXECUTOR = "0x3333333333333333333333333333333333333333"
RECIPIENT = "0x4444444444444444444444444444444444444444"

BASE_SEPOLIA = 84532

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




def fake_web3(chain_id):
    """A Web3 stand-in that records construction and answers `chain_id`."""

    class FakeEth:
        def __init__(self):
            self.chain_id = chain_id

    class FakeWeb3:
        built = []

        def __init__(self, provider):
            self.eth = FakeEth()
            FakeWeb3.built.append(self)

        @staticmethod
        def HTTPProvider(url, request_kwargs=None):
            return object()

        def is_connected(self):
            return True

    return FakeWeb3


def make_config():
    return {
        "network": {"rpc_url": RPC_URL, "expected_chain_id": BASE_SEPOLIA},
        "contracts": {"executor_address": EXECUTOR, "token_address": TOKEN},
        "identity": dict(IDENTITY),
        "agent": {
            "recipient_address": RECIPIENT,
            "transfer_amount": "1000",
            "interval_seconds": 86400,
            "dry_run": True,
        },
    }


class TestChainIdIsRequired(unittest.TestCase):
    def test_a_missing_chain_id_fails_before_a_provider_is_built(self):
        web3 = fake_web3(1)

        with mock.patch.object(chain_reader_module, "Web3", web3):
            with self.assertRaises(ValueError) as context:
                ChainReader(RPC_URL)

        self.assertIn("expected_chain_id", str(context.exception))
        self.assertEqual(web3.built, [])

    def test_none_and_invalid_values_are_rejected(self):
        for value in (None, 0, -1, True, "84532", 84532.0):
            with self.subTest(value=value):
                with mock.patch.object(chain_reader_module, "Web3", fake_web3(1)):
                    with self.assertRaises(ValueError) as context:
                        ChainReader(RPC_URL, value)

                self.assertIn("expected_chain_id", str(context.exception))

    def test_an_explicit_integer_is_accepted(self):
        web3 = fake_web3(BASE_SEPOLIA)

        with mock.patch.object(chain_reader_module, "Web3", web3):
            reader = ChainReader(RPC_URL, BASE_SEPOLIA)

        self.assertEqual(reader.chain_id, BASE_SEPOLIA)
        self.assertEqual(len(web3.built), 1)


class TestWrongChainId(unittest.TestCase):
    def test_a_mismatch_fails_in_the_constructor(self):
        with mock.patch.object(chain_reader_module, "Web3", fake_web3(1)):
            with self.assertRaises(ValueError) as context:
                ChainReader(RPC_URL, BASE_SEPOLIA)

        message = str(context.exception)
        self.assertIn("Wrong network", message)
        self.assertIn(str(BASE_SEPOLIA), message)
        self.assertIn("1", message)


class TestRunOnceChainId(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp = Path(self._temp.name)
        self.journal = Journal(self.temp / "agent.db")
        self.reporter = Reporter(self.temp / "reports")

    def test_a_config_without_a_chain_id_fails_closed(self):
        config = make_config()
        del config["network"]["expected_chain_id"]
        web3 = fake_web3(1)

        with mock.patch.object(chain_reader_module, "Web3", web3):
            with self.assertRaises(ValueError) as context:
                run_once(config, self.journal, self.reporter)

        self.assertIn("expected_chain_id", str(context.exception))
        self.assertEqual(web3.built, [])
        self.assertEqual(self.journal.get_recent_evaluations(), [])

    def test_a_wrong_chain_id_records_nothing(self):
        with mock.patch.object(chain_reader_module, "Web3", fake_web3(1)):
            with self.assertRaises(ValueError) as context:
                run_once(make_config(), self.journal, self.reporter)

        self.assertIn("Wrong network", str(context.exception))
        self.assertEqual(self.journal.get_recent_evaluations(), [])


class TestConfigRequiresExplicitChainId(unittest.TestCase):
    """A missing key must fail at load time, not silently become Base Sepolia."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp = Path(self._temp.name)

    def write(self, network):
        path = self.temp / "agent.json"
        path.write_text(
            json.dumps(
                {
                    "network": network,
                    "contracts": {
                        "executor_address": EXECUTOR,
                        "token_address": TOKEN,
                    },
                    "agent": {
                        "recipient_address": RECIPIENT,
                        "transfer_amount": "1000",
                        "dry_run": True,
                    },
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_a_missing_key_is_rejected(self):
        path = self.write({"rpc_url": RPC_URL})

        with self.assertRaises(ValueError) as context:
            load_config(path, environ={})

        self.assertIn("network.expected_chain_id", str(context.exception))

    def test_every_invalid_shape_is_rejected(self):
        for value in (None, True, False, "84532", 84532.0, 0, -1):
            with self.subTest(value=value):
                path = self.write(
                    {"rpc_url": RPC_URL, "expected_chain_id": value}
                )

                with self.assertRaises(ValueError) as context:
                    load_config(path, environ={})

                self.assertIn(
                    "network.expected_chain_id", str(context.exception)
                )

    def test_an_explicit_value_is_preserved(self):
        path = self.write(
            {"rpc_url": RPC_URL, "expected_chain_id": BASE_SEPOLIA}
        )

        config = load_config(path, environ={})

        self.assertEqual(config["network"]["expected_chain_id"], BASE_SEPOLIA)
        self.assertIsInstance(config["network"]["expected_chain_id"], int)

    def test_main_refuses_before_a_provider_or_any_file(self):
        path = self.write({"rpc_url": RPC_URL})
        web3 = fake_web3(BASE_SEPOLIA)
        stderr = io.StringIO()

        with mock.patch.object(chain_reader_module, "Web3", web3):
            with contextlib.redirect_stderr(stderr):
                code = main_module.main(
                    [
                        "--config",
                        str(path),
                        "--db",
                        str(self.temp / "run" / "agent.db"),
                        "--reports",
                        str(self.temp / "run" / "reports"),
                    ]
                )

        self.assertEqual(code, 1)
        self.assertIn("network.expected_chain_id", stderr.getvalue())
        self.assertEqual(web3.built, [])
        self.assertFalse((self.temp / "run").exists())


if __name__ == "__main__":
    unittest.main()
