"""Stage 4 / F4: contract identity is verified, and recognised proxies are refused.

The agent pins three things at one snapshot block: the executor's runtime
bytecode hash, the token's runtime bytecode hash, and the executor's
`agentSigner()` value. Bytecode at the configured address is not evidence that
it is the right contract, and a working `balanceOf()` is not evidence that a
token is the right token.

Every test here is read-only. Nothing signs, sends, or broadcasts anything.
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from agent.agent.chain_reader import (
    EIP1967_BEACON_SLOT,
    EIP1967_IMPLEMENTATION_SLOT,
    ChainReader,
    ContractNotFoundError,
    IdentityReadError,
)
from agent.agent.identity import (
    IdentityError,
    ProxyNotSupportedError,
    code_hash,
    is_eip1167,
    normalize_code_hash,
    require_identity_config,
    verify_contract_identity,
)
from agent.agent.journal import Journal
from agent.agent.reporter import Reporter
from agent.main import run_once

TOKEN = "0x2222222222222222222222222222222222222222"
EXECUTOR = "0x3333333333333333333333333333333333333333"
RECIPIENT = "0x4444444444444444444444444444444444444444"
SIGNER = "0x5555555555555555555555555555555555555555"
OTHER_SIGNER = "0x6666666666666666666666666666666666666666"
ADMIN = "0x7777777777777777777777777777777777777777"
OTHER_ADMIN = "0x8888888888888888888888888888888888888888"
SNAPSHOT_BLOCK = 12345

EXECUTOR_CODE = bytes.fromhex("6001600055600055")
TOKEN_CODE = bytes.fromhex("6002600055600055")
EMPTY_WORD = b"\x00" * 32
SET_WORD = b"\x00" * 31 + b"\x01"

EIP1167_CODE = bytes.fromhex(
    "363d3d373d3d3d363d73" + "11" * 20 + "5af43d82803e903d91602b57fd5bf3"
)


def make_identity(**overrides):
    identity = {
        "expected_executor_code_hash": code_hash(EXECUTOR_CODE),
        "expected_token_code_hash": code_hash(TOKEN_CODE),
        "expected_agent_signer": SIGNER,
        "expected_admin": ADMIN,
        "allow_proxies": False,
    }
    identity.update(overrides)
    return identity


def identity_config(**overrides):
    """A normalised identity mapping, as `require_identity_config` returns it."""

    return require_identity_config({"identity": make_identity(**overrides)})


def make_observations(**overrides):
    observations = {
        "executor_code": EXECUTOR_CODE,
        "token_code": TOKEN_CODE,
        "agent_signer": SIGNER,
        "executor_admin": ADMIN,
        "executor_implementation_slot": EMPTY_WORD,
        "executor_beacon_slot": EMPTY_WORD,
        "token_implementation_slot": EMPTY_WORD,
        "token_beacon_slot": EMPTY_WORD,
    }
    observations.update(overrides)
    return observations


def make_config(identity=None):
    config = {
        "network": {"rpc_url": "http://127.0.0.1:8545", "expected_chain_id": 84532},
        "contracts": {"executor_address": EXECUTOR, "token_address": TOKEN},
        "agent": {
            "recipient_address": RECIPIENT,
            "transfer_amount": "1000",
            "interval_seconds": 86400,
            "dry_run": True,
        },
    }
    if identity is not None:
        config["identity"] = identity
    return config


def make_policy():
    return {
        "paused": False,
        "allowed": True,
        "metered": True,
        "current_day": 10,
        "last_reset_day": 10,
        "spent_today": 0,
        "daily_cap": 1_000_000,
    }


def make_reader(
    executor_code=EXECUTOR_CODE,
    token_code=TOKEN_CODE,
    signer=SIGNER,
    admin=ADMIN,
    storage=None,
    signer_error=None,
    admin_error=None,
    storage_error=None,
):
    """A `ChainReader` whose node is a mock that records calls."""

    storage = {} if storage is None else storage
    codes = {
        EXECUTOR.lower(): bytes(executor_code),
        TOKEN.lower(): bytes(token_code),
    }

    def get_code(address, block_identifier=None):
        return codes[address.lower()]

    def get_storage_at(address, position, block_identifier=None):
        if storage_error is not None:
            raise storage_error
        return storage.get((address.lower(), position), EMPTY_WORD)

    if signer_error is not None:
        signer_call = Mock(side_effect=signer_error)
    else:
        signer_call = Mock(return_value=signer)

    eth = Mock()
    eth.get_code.side_effect = get_code
    eth.get_storage_at.side_effect = get_storage_at
    if admin_error is not None:
        admin_call = Mock(side_effect=admin_error)
    else:
        admin_call = Mock(return_value=admin)

    eth.contract.return_value = SimpleNamespace(
        functions=SimpleNamespace(
            agentSigner=Mock(return_value=SimpleNamespace(call=signer_call)),
            admin=Mock(return_value=SimpleNamespace(call=admin_call)),
        )
    )

    reader = ChainReader.__new__(ChainReader)
    reader.web3 = SimpleNamespace(eth=eth)
    reader.chain_id = 84532
    return reader, eth, signer_call


class TestHashConfiguration(unittest.TestCase):
    """A hash is required, and it must be a hash rather than something close."""

    def test_a_missing_identity_section_is_rejected(self):
        with self.assertRaises(IdentityError) as context:
            require_identity_config(make_config())

        self.assertIn("identity", str(context.exception))

    def test_every_missing_key_is_named(self):
        for key in (
            "expected_executor_code_hash",
            "expected_token_code_hash",
            "expected_agent_signer",
            "expected_admin",
        ):
            with self.subTest(key=key):
                identity = make_identity()
                del identity[key]

                with self.assertRaises(IdentityError) as context:
                    require_identity_config({"identity": identity})

                self.assertIn(f"identity.{key}", str(context.exception))

    def test_a_blank_value_counts_as_missing(self):
        for value in ("", "   ", None):
            with self.subTest(value=value):
                identity = make_identity(expected_executor_code_hash=value)

                with self.assertRaises(IdentityError) as context:
                    require_identity_config({"identity": identity})

                self.assertIn(
                    "identity.expected_executor_code_hash",
                    str(context.exception),
                )

    def test_malformed_hashes_are_rejected(self):
        for value in (
            "ab" * 32,
            "0x" + "ab" * 31,
            "0x" + "ab" * 33,
            "0x" + "zz" * 32,
            "0x" + "ab" * 16 + " " + "ab" * 16,
            "0x0x" + "ab" * 31,
            42,
            b"\xab" * 32,
        ):
            with self.subTest(value=value):
                with self.assertRaises(IdentityError):
                    normalize_code_hash(value, "identity.expected_token_code_hash")

    def test_a_valid_hash_is_lowercased(self):
        self.assertEqual(
            normalize_code_hash("0X" + "AB" * 32, "hash"),
            "0x" + "ab" * 32,
        )

    def test_the_signer_must_be_an_address_and_not_zero(self):
        for value in ("", "0x1234", SIGNER + "00", "0x" + "00" * 20):
            with self.subTest(value=value):
                identity = make_identity(expected_agent_signer=value)

                with self.assertRaises(IdentityError):
                    require_identity_config({"identity": identity})

    def test_the_admin_must_be_an_address_and_not_zero(self):
        for value in ("", "0x1234", ADMIN + "00", "0x" + "00" * 20):
            with self.subTest(value=value):
                identity = make_identity(expected_admin=value)

                with self.assertRaises(IdentityError):
                    require_identity_config({"identity": identity})

    def test_allow_proxies_defaults_to_false(self):
        identity = make_identity()
        del identity["allow_proxies"]

        resolved = require_identity_config({"identity": identity})

        self.assertIs(resolved["allow_proxies"], False)

    def test_allow_proxies_true_is_refused(self):
        """Proxy execution is not implemented, so the configuration is refused."""

        with self.assertRaises(IdentityError) as context:
            require_identity_config({"identity": make_identity(allow_proxies=True)})

        message = str(context.exception)
        self.assertIn("allow_proxies", message)
        self.assertIn("not implemented", message)

    def test_allow_proxies_must_be_a_boolean(self):
        for value in (0, 1, "false", None):
            with self.subTest(value=value):
                with self.assertRaises(IdentityError):
                    require_identity_config(
                        {"identity": make_identity(allow_proxies=value)}
                    )


class TestMinimalProxyDetection(unittest.TestCase):
    def test_the_exact_clone_shape_is_detected(self):
        self.assertTrue(is_eip1167(EIP1167_CODE))

    def test_near_misses_are_not_called_clones(self):
        for code in (
            b"",
            EIP1167_CODE + b"\x00",
            EIP1167_CODE[:-1],
            EIP1167_CODE[:10] + b"\x11" * 20 + b"\x00" * 15,
            EXECUTOR_CODE,
        ):
            with self.subTest(length=len(code)):
                self.assertFalse(is_eip1167(code))


class TestProxyRejection(unittest.TestCase):
    """A recognised proxy is refused, whatever its wrapper bytecode hashes to."""

    def test_an_eip1967_implementation_proxy_is_rejected(self):
        observations = make_observations(executor_implementation_slot=SET_WORD)

        with self.assertRaises(ProxyNotSupportedError) as context:
            verify_contract_identity(observations, identity_config())

        self.assertIn("EIP-1967 implementation", str(context.exception))

    def test_an_eip1967_beacon_proxy_is_rejected(self):
        observations = make_observations(executor_beacon_slot=SET_WORD)

        with self.assertRaises(ProxyNotSupportedError) as context:
            verify_contract_identity(observations, identity_config())

        self.assertIn("EIP-1967 beacon", str(context.exception))

    def test_a_token_proxy_is_rejected(self):
        for field in ("token_implementation_slot", "token_beacon_slot"):
            with self.subTest(field=field):
                observations = make_observations(**{field: SET_WORD})

                with self.assertRaises(ProxyNotSupportedError) as context:
                    verify_contract_identity(observations, identity_config())

                self.assertIn("token", str(context.exception))

    def test_an_eip1167_executor_is_rejected(self):
        observations = make_observations(executor_code=EIP1167_CODE)

        with self.assertRaises(ProxyNotSupportedError) as context:
            verify_contract_identity(observations, identity_config())

        self.assertIn("EIP-1167", str(context.exception))

    def test_an_eip1167_token_is_rejected(self):
        observations = make_observations(token_code=EIP1167_CODE)

        with self.assertRaises(ProxyNotSupportedError) as context:
            verify_contract_identity(observations, identity_config())

        self.assertIn("EIP-1167", str(context.exception))

    def test_a_proxy_is_diagnosed_before_a_hash_mismatch(self):
        """A configured wrapper hash must not turn a proxy into a pass."""

        observations = make_observations(
            executor_implementation_slot=SET_WORD,
            executor_code=b"\x60\x00",
        )

        with self.assertRaises(ProxyNotSupportedError):
            verify_contract_identity(
                observations,
                identity_config(
                    expected_executor_code_hash=code_hash(b"\x60\x00")
                ),
            )


class TestIdentityVerification(unittest.TestCase):
    def test_the_configured_identity_is_accepted(self):
        summary = verify_contract_identity(make_observations(), identity_config())

        self.assertEqual(summary["expected_executor_code_hash"], code_hash(EXECUTOR_CODE))
        self.assertEqual(summary["expected_token_code_hash"], code_hash(TOKEN_CODE))
        self.assertEqual(summary["agent_signer"], SIGNER)
        self.assertEqual(summary["admin"], ADMIN)

    def test_a_wrong_executor_hash_is_rejected(self):
        observations = make_observations(executor_code=b"\x60\x01")

        with self.assertRaises(IdentityError) as context:
            verify_contract_identity(observations, identity_config())

        message = str(context.exception)
        self.assertIn("executor runtime code hash mismatch", message)
        self.assertIn(code_hash(EXECUTOR_CODE), message)
        self.assertIn(code_hash(b"\x60\x01"), message)

    def test_a_wrong_token_hash_is_rejected(self):
        observations = make_observations(token_code=b"\x60\x02")

        with self.assertRaises(IdentityError) as context:
            verify_contract_identity(observations, identity_config())

        message = str(context.exception)
        self.assertIn("token runtime code hash mismatch", message)
        # A working `balanceOf()` cannot stand in for the token's identity.
        self.assertNotIn("executor runtime code hash mismatch", message)

    def test_the_correct_signer_is_accepted_and_a_wrong_one_is_not(self):
        verify_contract_identity(
            make_observations(agent_signer=SIGNER), identity_config()
        )

        with self.assertRaises(IdentityError) as context:
            verify_contract_identity(
                make_observations(agent_signer=OTHER_SIGNER), identity_config()
            )

        message = str(context.exception)
        self.assertIn("agentSigner() mismatch", message)
        self.assertIn(OTHER_SIGNER, message)

    def test_the_correct_admin_is_accepted_and_a_wrong_one_is_not(self):
        verify_contract_identity(
            make_observations(executor_admin=ADMIN), identity_config()
        )

        with self.assertRaises(IdentityError) as context:
            verify_contract_identity(
                make_observations(executor_admin=OTHER_ADMIN), identity_config()
            )

        message = str(context.exception)
        self.assertIn("admin() mismatch", message)
        self.assertIn(OTHER_ADMIN, message)

    def test_an_address_with_no_code_is_rejected(self):
        for field in ("executor_code", "token_code"):
            with self.subTest(field=field):
                observations = make_observations(**{field: b""})

                with self.assertRaises(IdentityError) as context:
                    verify_contract_identity(observations, identity_config())

                self.assertIn("no runtime bytecode", str(context.exception))

    def test_a_missing_signer_value_is_rejected(self):
        for value in (None, "0x" + "00" * 20, "not-an-address", b"\x01" * 20):
            with self.subTest(value=value):
                with self.assertRaises(IdentityError):
                    verify_contract_identity(
                        make_observations(agent_signer=value), identity_config()
                    )


class TestChainReaderIdentityReads(unittest.TestCase):
    def test_every_read_is_pinned_to_the_snapshot_block(self):
        reader, eth, signer_call = make_reader()

        observations = reader.read_contract_identity(
            EXECUTOR, TOKEN, block_identifier=SNAPSHOT_BLOCK
        )

        self.assertEqual(observations["executor_code"], EXECUTOR_CODE)
        self.assertEqual(observations["token_code"], TOKEN_CODE)
        self.assertEqual(observations["agent_signer"], SIGNER)

        for call in eth.get_code.call_args_list:
            self.assertEqual(call.kwargs["block_identifier"], SNAPSHOT_BLOCK)

        for call in eth.get_storage_at.call_args_list:
            self.assertEqual(call.kwargs["block_identifier"], SNAPSHOT_BLOCK)

        signer_call.assert_called_once_with(block_identifier=SNAPSHOT_BLOCK)

        slots = {call.args[1] for call in eth.get_storage_at.call_args_list}
        self.assertEqual(
            slots,
            {
                int(EIP1967_IMPLEMENTATION_SLOT, 16),
                int(EIP1967_BEACON_SLOT, 16),
            },
        )

    def test_bytecode_is_not_fetched_twice_in_one_cycle(self):
        reader, eth, _ = make_reader()

        reader.require_contract(EXECUTOR, "executor", block_identifier=SNAPSHOT_BLOCK)
        reader.require_contract(TOKEN, "token", block_identifier=SNAPSHOT_BLOCK)
        reader.read_contract_identity(
            EXECUTOR, TOKEN, block_identifier=SNAPSHOT_BLOCK
        )
        reader.read_contract_identity(
            EXECUTOR, TOKEN, block_identifier=SNAPSHOT_BLOCK
        )

        self.assertEqual(eth.get_code.call_count, 2)

    def test_the_code_cache_is_per_block(self):
        reader, eth, _ = make_reader()

        reader.read_contract_identity(EXECUTOR, TOKEN, block_identifier=1)
        reader.read_contract_identity(EXECUTOR, TOKEN, block_identifier=2)

        self.assertEqual(eth.get_code.call_count, 4)

    def test_an_address_without_code_raises(self):
        reader, _, _ = make_reader(executor_code=b"")

        with self.assertRaises(ContractNotFoundError):
            reader.read_contract_identity(
                EXECUTOR, TOKEN, block_identifier=SNAPSHOT_BLOCK
            )

    def test_a_signer_read_failure_is_not_a_zero_address(self):
        reader, _, _ = make_reader(
            signer_error=ConnectionError("https://rpc.example/KEY boom")
        )

        with self.assertRaises(IdentityReadError) as context:
            reader.read_contract_identity(
                EXECUTOR, TOKEN, block_identifier=SNAPSHOT_BLOCK
            )

        message = str(context.exception)
        self.assertIn("agentSigner", message)
        self.assertNotIn("rpc.example", message)
        self.assertNotIn("KEY", message)

    def test_an_admin_read_failure_is_not_a_zero_address(self):
        reader, _, _ = make_reader(
            admin_error=ConnectionError("https://rpc.example/KEY boom")
        )

        with self.assertRaises(IdentityReadError) as context:
            reader.read_contract_identity(
                EXECUTOR, TOKEN, block_identifier=SNAPSHOT_BLOCK
            )

        message = str(context.exception)
        self.assertIn("admin", message)
        self.assertNotIn("rpc.example", message)

    def test_a_storage_read_failure_is_not_an_empty_slot(self):
        reader, _, _ = make_reader(
            storage_error=ConnectionError("https://rpc.example/KEY boom")
        )

        with self.assertRaises(IdentityReadError) as context:
            reader.read_contract_identity(
                EXECUTOR, TOKEN, block_identifier=SNAPSHOT_BLOCK
            )

        message = str(context.exception)
        self.assertIn("storage slot", message)
        self.assertNotIn("rpc.example", message)

    def test_a_block_identifier_is_required(self):
        reader, _, _ = make_reader()

        with self.assertRaises(ValueError):
            reader.read_contract_identity(EXECUTOR, TOKEN)


class FakeReader:
    """No node: identity observations and policy come from the fixture."""

    def __init__(self, observations=None, balance=5_000):
        self.observations = (
            make_observations() if observations is None else observations
        )
        self.balance = balance
        self.blocks = []
        self.identity_reads = 0

    def require_contract(self, address, label="address", block_identifier=None):
        self.blocks.append(block_identifier)
        return address

    def read_contract_identity(
        self, executor_address, token_address, block_identifier=None
    ):
        self.blocks.append(block_identifier)
        self.identity_reads += 1
        return dict(self.observations)

    def get_token_balance(self, token_address, account, block_identifier=None):
        self.blocks.append(block_identifier)
        return self.balance

    def read_executor_policy(
        self, executor_address, token_address, block_identifier=None
    ):
        self.blocks.append(block_identifier)
        return make_policy()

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



class TestRunOnceIdentity(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.temp = Path(self._temp.name)
        self.journal = Journal(self.temp / "agent.db")
        self.reporter = Reporter(self.temp / "reports")

    def run_agent(self, reader, identity=None):
        return run_once(
            make_config(make_identity() if identity is None else identity),
            self.journal,
            self.reporter,
            reader=reader,
        )

    def assert_nothing_written(self):
        self.assertEqual(self.journal.get_recent_evaluations(), [])
        self.assertEqual(list((self.temp / "reports").glob("*.json")), [])

    def test_a_verified_identity_runs_the_cycle(self):
        reader = FakeReader()

        outcome = self.run_agent(reader)

        self.assertTrue(outcome["evaluation"]["approved"])
        self.assertEqual(reader.identity_reads, 1)
        self.assertEqual(len(self.journal.get_recent_evaluations()), 1)
        self.assertEqual(len(list((self.temp / "reports").glob("*.json"))), 1)

    def test_all_reads_share_the_snapshot_block(self):
        reader = FakeReader()

        self.run_agent(reader)

        self.assertEqual(len(reader.blocks), 5)
        self.assertEqual(set(reader.blocks), {SNAPSHOT_BLOCK})

    def test_a_hash_mismatch_writes_nothing(self):
        reader = FakeReader(observations=make_observations(token_code=b"\x60\x02"))

        with self.assertRaises(IdentityError):
            self.run_agent(reader)

        self.assert_nothing_written()

    def test_snapshot_reorg_writes_nothing(self):
        reader = FakeReader()
        reader.canonical_block_hash = "0x" + "cd" * 32

        with self.assertRaisesRegex(RuntimeError, "no longer canonical"):
            self.run_agent(reader)

        self.assertEqual(reader.verified_blocks, [SNAPSHOT_BLOCK])
        self.assert_nothing_written()

    def test_a_signer_mismatch_writes_nothing(self):
        reader = FakeReader(observations=make_observations(agent_signer=OTHER_SIGNER))

        with self.assertRaises(IdentityError):
            self.run_agent(reader)

        self.assert_nothing_written()

    def test_an_admin_mismatch_writes_nothing(self):
        reader = FakeReader(observations=make_observations(executor_admin=OTHER_ADMIN))

        with self.assertRaises(IdentityError):
            self.run_agent(reader)

        self.assert_nothing_written()

    def test_a_proxy_writes_nothing(self):
        reader = FakeReader(
            observations=make_observations(executor_beacon_slot=SET_WORD)
        )

        with self.assertRaises(ProxyNotSupportedError):
            self.run_agent(reader)

        self.assert_nothing_written()

    def test_a_missing_identity_config_stops_before_any_read(self):
        reader = FakeReader()
        config = make_config()
        config["identity"] = {"expected_executor_code_hash": ""}

        with self.assertRaises(IdentityError):
            run_once(config, self.journal, self.reporter, reader=reader)

        self.assertEqual(reader.blocks, [])
        self.assert_nothing_written()


class TestMainRefusesWithoutIdentity(unittest.TestCase):
    def test_no_database_or_report_directory_is_created(self):
        import contextlib
        import io
        import json

        import agent.main as main_module

        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            path = temp / "agent.json"
            path.write_text(json.dumps(make_config()), encoding="utf-8")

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
            self.assertIn("identity", stderr.getvalue())
            self.assertFalse((temp / "run").exists())


if __name__ == "__main__":
    unittest.main()
