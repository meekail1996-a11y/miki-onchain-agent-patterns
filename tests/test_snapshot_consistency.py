import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from agent.agent.chain_reader import ChainReader

EXECUTOR = "0x1111111111111111111111111111111111111111"
TOKEN = "0x2222222222222222222222222222222222222222"
SNAPSHOT_BLOCK = 12345


def make_view_function(value):
    call_mock = Mock(return_value=value)
    function_mock = Mock()
    function_mock.call = call_mock
    return function_mock, call_mock


class TestSnapshotConsistency(unittest.TestCase):
    """All reads in one cycle must use the same block identifier."""

    def setUp(self):
        values = {
            "paused": False,
            "allowedTargets": True,
            "meteredTokenKnown": True,
            "tokenCapPerDay": 1_000_000,
            "tokenSpentToday": 100_000,
            "lastTokenResetDay": 10,
            "spendingCapPerDay": 5_000_000,
            "dailySpent": 200_000,
            "lastSpendingResetDay": 10,
            "nonce": 7,
            "agentSigner": "0x3333333333333333333333333333333333333333",
            "meteredTokenCount": 1,
        }

        self.getter_calls = {}
        functions = {}

        for name, value in values.items():
            function, call_mock = make_view_function(value)
            functions[name] = Mock(return_value=function)
            self.getter_calls[name] = call_mock

        self.balance_function, self.balance_call = make_view_function(5000)

        self.executor_contract = SimpleNamespace(
            functions=SimpleNamespace(**functions)
        )
        self.token_contract = SimpleNamespace(
            functions=SimpleNamespace(balanceOf=Mock(return_value=self.balance_function))
        )

        self.eth = Mock()
        self.eth.get_code.return_value = b"\x01"
        self.eth.get_block.return_value = {
            "number": SNAPSHOT_BLOCK,
            "hash": bytes.fromhex("ab" * 32),
            "timestamp": 864000,
        }
        self.eth.get_balance.return_value = 123456

        def contract_factory(address, abi):
            if address.lower() == EXECUTOR.lower():
                return self.executor_contract
            return self.token_contract

        self.eth.contract.side_effect = contract_factory

        self.reader = ChainReader.__new__(ChainReader)
        self.reader.web3 = SimpleNamespace(eth=self.eth)
        self.reader.chain_id = 84532

    def test_all_reads_use_the_same_snapshot_block(self):
        self.reader.require_contract(
            EXECUTOR, "executor", block_identifier=SNAPSHOT_BLOCK
        )
        self.reader.require_contract(
            TOKEN, "token", block_identifier=SNAPSHOT_BLOCK
        )

        self.reader.read_executor_policy(
            EXECUTOR, TOKEN, block_identifier=SNAPSHOT_BLOCK
        )

        self.reader.get_token_balance(
            TOKEN, EXECUTOR, block_identifier=SNAPSHOT_BLOCK
        )

        for name, call_mock in self.getter_calls.items():
            with self.subTest(getter=name):
                call_mock.assert_called_once_with(
                    block_identifier=SNAPSHOT_BLOCK
                )

        self.balance_call.assert_called_once_with(
            block_identifier=SNAPSHOT_BLOCK
        )

        # Stage 4 caches bytecode per (address, block): the two
        # `require_contract` calls and the policy read share two fetches.
        self.assertEqual(self.eth.get_code.call_count, 2)

        for call in self.eth.get_code.call_args_list:
            self.assertEqual(
                call.kwargs["block_identifier"], SNAPSHOT_BLOCK
            )

        self.eth.get_balance.assert_called_once_with(
            EXECUTOR, block_identifier=SNAPSHOT_BLOCK
        )


if __name__ == "__main__":
    unittest.main()
