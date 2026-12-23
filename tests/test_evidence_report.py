"""Mock-RPC tests for scripts/evidence_report.py (no network, no signing)."""

import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "evidence_report",
    Path(__file__).resolve().parent.parent / "scripts" / "evidence_report.py")
er = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(er)

EXECUTOR = er.DEFAULT_EXECUTOR
TOKEN = er.DEFAULT_TOKEN
ADMIN = "0x307D0379045B055e0b1Fe58AFebeE6070559fa0F"
SIGNER = "0xB8A38aa0f8446bA6FF392a9d295a8ec62b65821d"
EXECUTOR_CODE = bytes.fromhex("6080604052" + "00" * 100)
TOKEN_CODE = bytes.fromhex("6080604052" + "11" * 50)


def word(value):
    return "0x" + format(value, "064x")


def addr_word(address):
    return "0x" + "0" * 24 + address[2:].lower()


def string_word(text):
    raw = text.encode()
    return ("0x" + format(32, "064x") + format(len(raw), "064x")
            + raw.hex().ljust(64, "0"))


CALL_RESULTS = {
    er.selector("paused()"): word(0),
    er.selector("nonce()"): word(0),
    er.selector("admin()"): addr_word(ADMIN),
    er.selector("agentSigner()"): addr_word(SIGNER),
    er.selector("spendingCapPerDay()"): word(0),
    er.selector("dailySpent()"): word(0),
    er.selector("allowedTargets(address)"): word(1),
    er.selector("meteredTokenKnown(address)"): word(1),
    er.selector("tokenCapPerDay(address)"): word(10_000_000),
    er.selector("tokenSpentToday(address)"): word(0),
    er.selector("meteredTokenCount()"): word(1),
    er.selector("balanceOf(address)"): word(100_000_000),
    er.selector("decimals()"): word(6),
    er.selector("symbol()"): string_word("OAGD"),
}


def make_transport(chain_id=84532, executor_code=EXECUTOR_CODE,
                   token_code=TOKEN_CODE, fail_method=None):
    def transport(payload):
        method, params = payload["method"], payload["params"]
        if method == fail_method:
            return {"jsonrpc": "2.0", "id": payload["id"],
                    "error": {"code": -32000, "message": "boom"}}
        if method == "eth_chainId":
            result = hex(chain_id)
        elif method == "eth_blockNumber":
            result = hex(75_055_564)
        elif method == "eth_getBlockByNumber":
            result = {"number": params[0], "hash": "0x" + "ab" * 32,
                      "timestamp": hex(1_767_000_000)}
        elif method == "eth_getCode":
            code = executor_code if params[0] == EXECUTOR else token_code
            result = "0x" + code.hex() if code else "0x"
        elif method == "eth_getBalance":
            result = "0x0"
        elif method == "eth_call":
            result = CALL_RESULTS[params[0]["data"][2:10]]
        else:  # pragma: no cover
            raise AssertionError(method)
        return {"jsonrpc": "2.0", "id": payload["id"], "result": result}
    return transport


def settings(**overrides):
    base = {
        "rpc_url": "http://127.0.0.1:8545/SECRETKEY",
        "rpc_source": "test",
        "expected_chain_id": 84532,
        "executor": EXECUTOR,
        "token": TOKEN,
        "expected_executor_code_hash":
            "0x" + er.keccak256(EXECUTOR_CODE).hex(),
        "expected_token_code_hash": "0x" + er.keccak256(TOKEN_CODE).hex(),
        "expected_admin": ADMIN,
        "expected_agent_signer": SIGNER,
    }
    return base | overrides


class KeccakTest(unittest.TestCase):
    def test_known_vectors(self):
        self.assertEqual(
            er.keccak256(b"").hex(),
            "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(er.selector("transfer(address,uint256)"), "a9059cbb")
        self.assertEqual(er.selector("balanceOf(address)"), "70a08231")


class EvidenceReportTest(unittest.TestCase):
    def build(self, transport, **overrides):
        client = er.RpcClient("http://127.0.0.1:8545", transport=transport)
        return er.build_report(client, settings(**overrides))

    def test_success_snapshot_and_no_secret_leak(self):
        report = self.build(make_transport())
        self.assertEqual(report["schema"], er.SCHEMA)
        self.assertEqual(report["status"], "verified")
        self.assertEqual(report["snapshot"]["block_number"], 75_055_564)
        self.assertEqual(report["state"]["executor_token_balance"], 100.0)
        self.assertEqual(report["state"]["token_cap_per_day"], 10.0)
        self.assertFalse(report["state"]["paused"])
        self.assertTrue(report["state"]["token_allowed_target"])
        self.assertNotIn("SECRETKEY", str(report))
        self.assertIn("VERIFIED", er.human_summary(report))

    def test_rpc_error_exit_3(self):
        with self.assertRaises(er.RpcError) as ctx:
            self.build(make_transport(fail_method="eth_chainId"))
        self.assertEqual(ctx.exception.exit_code, 3)

    def test_wrong_chain_exit_4(self):
        with self.assertRaises(er.WrongChainError) as ctx:
            self.build(make_transport(chain_id=1))
        self.assertEqual(ctx.exception.exit_code, 4)

    def test_no_code_at_address_exit_5(self):
        with self.assertRaises(er.NoCodeError) as ctx:
            self.build(make_transport(executor_code=b""))
        self.assertEqual(ctx.exception.exit_code, 5)

    def test_code_hash_mismatch_exit_6(self):
        with self.assertRaises(er.CodeHashError) as ctx:
            self.build(make_transport(),
                       expected_executor_code_hash="0x" + "00" * 32)
        self.assertEqual(ctx.exception.exit_code, 6)


if __name__ == "__main__":
    unittest.main()
