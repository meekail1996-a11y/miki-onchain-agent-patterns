#!/usr/bin/env python3
"""Read-only Base Sepolia evidence report for On-chain Agent Guard.

Reads deployed-contract state at one fixed block via JSON-RPC `eth_call`,
`eth_getCode`, `eth_getBalance` and `eth_getBlockByNumber` only. It never
signs, never sends a transaction and needs no private key. Standard library
only, so it runs in a fresh clone without installing web3.

RPC URL resolution, in order: `--rpc-url`, `$BASE_SEPOLIA_RPC_URL`, then
`network.rpc_url` in `agent/config/agent.json`. The URL itself is never
printed (it may embed an API key); only its source is reported.

Exit codes: 0 verified, 2 usage/config error, 3 RPC transport/protocol
error, 4 wrong chain id, 5 contract missing (no code at address),
6 runtime code-hash mismatch, 7 eth_call/decode failure.
"""

import argparse
import http.client
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "oag.evidence-report/v1"
EXPECTED_CHAIN_ID = 84532
DEFAULT_TOKEN = "0x73890C1484DA5a81e199c6Cf63073d360B82c500"
DEFAULT_EXECUTOR = "0x3D71e4B23DDb2076a839C6B56b8e2157010EbD90"

EXIT_OK, EXIT_USAGE, EXIT_RPC, EXIT_CHAIN = 0, 2, 3, 4
EXIT_NO_CODE, EXIT_HASH, EXIT_CALL = 5, 6, 7

# --- Keccak-256 (Ethereum variant, not NIST SHA3) ---------------------------
_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A,
       0x8000000080008000, 0x000000000000808B, 0x0000000080000001,
       0x8000000080008081, 0x8000000000008009, 0x000000000000008A,
       0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
       0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
       0x8000000000008003, 0x8000000000008002, 0x8000000000000080,
       0x000000000000800A, 0x800000008000000A, 0x8000000080008081,
       0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61],
        [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_MASK = (1 << 64) - 1


def _rol(x, n):
    return ((x << n) | (x >> (64 - n))) & _MASK if n else x


def keccak256(data: bytes) -> bytes:
    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    while len(padded) % rate != rate - 1:
        padded.append(0x00)
    padded.append(0x80)
    state = [0] * 25
    for off in range(0, len(padded), rate):
        block = padded[off:off + rate]
        for i in range(rate // 8):
            state[i] ^= int.from_bytes(block[i * 8:(i + 1) * 8], "little")
        for rnd in range(24):
            c = [state[x] ^ state[x + 5] ^ state[x + 10] ^ state[x + 15]
                 ^ state[x + 20] for x in range(5)]
            d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
            for x in range(5):
                for y in range(5):
                    state[x + 5 * y] ^= d[x]
            b = [0] * 25
            for x in range(5):
                for y in range(5):
                    b[y + 5 * ((2 * x + 3 * y) % 5)] = _rol(
                        state[x + 5 * y], _ROT[x][y])
            for x in range(5):
                for y in range(5):
                    state[x + 5 * y] = b[x + 5 * y] ^ (
                        (~b[(x + 1) % 5 + 5 * y] & _MASK)
                        & b[(x + 2) % 5 + 5 * y])
            state[0] ^= _RC[rnd]
    out = b"".join(state[i].to_bytes(8, "little") for i in range(4))
    return out[:32]


# --- Errors ------------------------------------------------------------------
class EvidenceError(Exception):
    exit_code = EXIT_RPC


class ConfigError(EvidenceError):
    exit_code = EXIT_USAGE


class RpcError(EvidenceError):
    exit_code = EXIT_RPC


class WrongChainError(EvidenceError):
    exit_code = EXIT_CHAIN


class NoCodeError(EvidenceError):
    exit_code = EXIT_NO_CODE


class CodeHashError(EvidenceError):
    exit_code = EXIT_HASH


class CallError(EvidenceError):
    exit_code = EXIT_CALL


# --- RPC client (transport injectable for tests) -----------------------------
class RpcClient:
    def __init__(self, url, timeout=15, transport=None):
        self.url = url
        self.timeout = timeout
        self.transport = transport or self._http_transport
        self._id = 0

    def _http_transport(self, payload):
        try:
            import requests  # optional; stdlib fallback below
        except ImportError:
            requests = None
        if requests is not None:
            try:
                resp = requests.post(self.url, json=payload,
                                     timeout=self.timeout)
                return resp.json()
            except Exception as exc:  # never echo URL (may carry a key)
                raise RpcError(
                    f"RPC request failed: {type(exc).__name__}") from None
        req = urllib.request.Request(
            self.url, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Accept-Encoding": "identity",
                     "Connection": "close",
                     "User-Agent": "oag-evidence-report/1"})
        for attempt in (1, 2):  # one retry: public RPCs drop reads
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode())
            except (http.client.HTTPException, ConnectionError):
                if attempt == 2:
                    raise RpcError("RPC connection dropped mid-response") \
                        from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                # Never echo the URL: it may carry an API key.
                raise RpcError(
                    f"RPC request failed: {type(exc).__name__}") from None
            except (ValueError, UnicodeDecodeError):
                raise RpcError("RPC returned a non-JSON response") from None

    def call(self, method, params):
        self._id += 1
        resp = self.transport({"jsonrpc": "2.0", "id": self._id,
                               "method": method, "params": params})
        if not isinstance(resp, dict):
            raise RpcError(f"{method}: malformed JSON-RPC response")
        if resp.get("error"):
            err = resp["error"]
            msg = err.get("message", "unknown") if isinstance(err, dict) else "unknown"
            raise RpcError(f"{method}: RPC error: {msg}")
        if "result" not in resp:
            raise RpcError(f"{method}: response missing result")
        return resp["result"]


# --- ABI helpers -------------------------------------------------------------
def selector(signature):
    return keccak256(signature.encode())[:4].hex()


def encode_address(address):
    return address.lower().removeprefix("0x").rjust(64, "0")


def eth_call(client, to, signature, args_hex, block_hex):
    data = "0x" + selector(signature) + args_hex
    try:
        result = client.call("eth_call", [{"to": to, "data": data}, block_hex])
    except RpcError as exc:
        raise CallError(str(exc)) from None
    if not isinstance(result, str) or not result.startswith("0x") \
            or len(result) < 66:
        raise CallError(f"{signature}: empty or malformed return data")
    return result[2:]


def as_uint(hexword):
    return int(hexword[:64], 16)


def as_bool(hexword):
    return as_uint(hexword) != 0


def as_address(hexword):
    return "0x" + hexword[24:64].lower()


def as_string(hexdata):
    try:
        offset = int(hexdata[:64], 16) * 2
        length = int(hexdata[offset:offset + 64], 16)
        raw = bytes.fromhex(hexdata[offset + 64:offset + 64 + length * 2])
        return raw.decode()
    except (ValueError, UnicodeDecodeError, IndexError):
        raise CallError("could not decode string return value") from None


def parse_hex_int(value, what):
    if not isinstance(value, str):
        raise RpcError(f"{what}: expected hex string, got {type(value).__name__}")
    try:
        return int(value, 16)
    except ValueError:
        raise RpcError(f"{what}: invalid hex value") from None


# --- Config ------------------------------------------------------------------
def load_config(config_path):
    path = Path(config_path)
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from None


def resolve_settings(args):
    repo_root = Path(__file__).resolve().parent.parent
    config_path = args.config or repo_root / "agent" / "config" / "agent.json"
    config = load_config(config_path)
    network = config.get("network", {})
    contracts = config.get("contracts", {})
    identity = config.get("identity", {})

    if args.rpc_url:
        rpc_url, rpc_source = args.rpc_url, "cli"
    elif os.environ.get("BASE_SEPOLIA_RPC_URL"):
        rpc_url, rpc_source = os.environ["BASE_SEPOLIA_RPC_URL"], "env:BASE_SEPOLIA_RPC_URL"
    elif network.get("rpc_url"):
        rpc_url, rpc_source = network["rpc_url"], "agent/config/agent.json"
    else:
        raise ConfigError("no RPC URL: pass --rpc-url, set "
                          "BASE_SEPOLIA_RPC_URL, or configure agent.json")

    return {
        "rpc_url": rpc_url,
        "rpc_source": rpc_source,
        "expected_chain_id": int(network.get("expected_chain_id",
                                             EXPECTED_CHAIN_ID)),
        "executor": contracts.get("executor_address", DEFAULT_EXECUTOR),
        "token": contracts.get("token_address", DEFAULT_TOKEN),
        "expected_executor_code_hash":
            identity.get("expected_executor_code_hash"),
        "expected_token_code_hash": identity.get("expected_token_code_hash"),
        "expected_admin": identity.get("expected_admin"),
        "expected_agent_signer": identity.get("expected_agent_signer"),
    }


# --- Report ------------------------------------------------------------------
def build_report(client, settings, block_arg="latest"):
    report = {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "read_only": True,
        "transaction_sent": False,
        "signature_created": False,
        "rpc_source": settings["rpc_source"],
        "expected_chain_id": settings["expected_chain_id"],
        "status": "failed",
        "checks": [],
    }

    def check(name, ok, detail):
        report["checks"].append({"name": name, "ok": bool(ok),
                                 "detail": detail})
        return ok

    chain_id = parse_hex_int(client.call("eth_chainId", []), "eth_chainId")
    report["chain_id"] = chain_id
    if not check("chain_id", chain_id == settings["expected_chain_id"],
                 f"expected {settings['expected_chain_id']}, got {chain_id}"):
        raise WrongChainError(
            f"wrong chain id: expected {settings['expected_chain_id']}, "
            f"got {chain_id}; refusing to read state")

    if block_arg == "latest":
        block_number = parse_hex_int(client.call("eth_blockNumber", []),
                                     "eth_blockNumber")
    else:
        block_number = int(block_arg)
    block_hex = hex(block_number)
    block = client.call("eth_getBlockByNumber", [block_hex, False])
    if not isinstance(block, dict) or not block.get("hash"):
        raise RpcError(f"block {block_number} not found")
    report["snapshot"] = {
        "block_number": block_number,
        "block_hash": block["hash"],
        "block_timestamp": parse_hex_int(block.get("timestamp", "0x0"),
                                         "block timestamp"),
    }

    contracts = {}
    for label, address, pin in (
            ("executor", settings["executor"],
             settings["expected_executor_code_hash"]),
            ("token", settings["token"],
             settings["expected_token_code_hash"])):
        code = client.call("eth_getCode", [address, block_hex])
        if not isinstance(code, str) or code in ("0x", "0x0", ""):
            check(f"{label}_code_present", False, f"no code at {address}")
            raise NoCodeError(f"no contract code at {label} address {address} "
                              f"at block {block_number}")
        code_bytes = bytes.fromhex(code.removeprefix("0x"))
        code_hash = "0x" + keccak256(code_bytes).hex()
        entry = {"address": address, "code_length_bytes": len(code_bytes),
                 "code_hash": code_hash, "expected_code_hash": pin}
        check(f"{label}_code_present", True,
              f"{len(code_bytes)} bytes at {address}")
        if pin:
            match = code_hash.lower() == pin.lower()
            entry["code_hash_match"] = match
            if not check(f"{label}_code_hash", match,
                         f"expected {pin}, got {code_hash}"):
                report["contracts"] = contracts | {label: entry}
                raise CodeHashError(
                    f"{label} code hash mismatch: expected {pin}, "
                    f"got {code_hash}")
        contracts[label] = entry
    report["contracts"] = contracts

    ex, tok = settings["executor"], settings["token"]
    tok_arg = encode_address(tok)
    state = {
        "paused": as_bool(eth_call(client, ex, "paused()", "", block_hex)),
        "nonce": as_uint(eth_call(client, ex, "nonce()", "", block_hex)),
        "admin": as_address(eth_call(client, ex, "admin()", "", block_hex)),
        "agent_signer": as_address(
            eth_call(client, ex, "agentSigner()", "", block_hex)),
        "native_spending_cap_per_day_wei": as_uint(eth_call(
            client, ex, "spendingCapPerDay()", "", block_hex)),
        "native_daily_spent_wei": as_uint(eth_call(
            client, ex, "dailySpent()", "", block_hex)),
        "token_allowed_target": as_bool(eth_call(
            client, ex, "allowedTargets(address)", tok_arg, block_hex)),
        "token_metered": as_bool(eth_call(
            client, ex, "meteredTokenKnown(address)", tok_arg, block_hex)),
        "token_cap_per_day_base_units": as_uint(eth_call(
            client, ex, "tokenCapPerDay(address)", tok_arg, block_hex)),
        "token_spent_today_base_units": as_uint(eth_call(
            client, ex, "tokenSpentToday(address)", tok_arg, block_hex)),
        "metered_token_count": as_uint(eth_call(
            client, ex, "meteredTokenCount()", "", block_hex)),
        "executor_token_balance_base_units": as_uint(eth_call(
            client, tok, "balanceOf(address)", encode_address(ex),
            block_hex)),
        "token_decimals": as_uint(eth_call(
            client, tok, "decimals()", "", block_hex)),
        "token_symbol": as_string(eth_call(
            client, tok, "symbol()", "", block_hex)),
        "executor_native_balance_wei": parse_hex_int(
            client.call("eth_getBalance", [ex, block_hex]), "eth_getBalance"),
    }
    decimals = state["token_decimals"]
    state["executor_token_balance"] = (
        state["executor_token_balance_base_units"] / 10 ** decimals)
    state["token_cap_per_day"] = (
        state["token_cap_per_day_base_units"] / 10 ** decimals)
    state["token_spent_today"] = (
        state["token_spent_today_base_units"] / 10 ** decimals)
    report["state"] = state

    if settings["expected_admin"]:
        check("admin", state["admin"] == settings["expected_admin"].lower(),
              f"expected {settings['expected_admin']}, got {state['admin']}")
    if settings["expected_agent_signer"]:
        check("agent_signer",
              state["agent_signer"]
              == settings["expected_agent_signer"].lower(),
              f"expected {settings['expected_agent_signer']}, "
              f"got {state['agent_signer']}")
    check("token_allowed_target", state["token_allowed_target"],
          "DemoToken must be an allowed target")
    check("token_metered", state["token_metered"],
          "DemoToken must be a registered metered token")

    report["status"] = ("verified" if all(c["ok"] for c in report["checks"])
                        else "failed")
    return report


def human_summary(report):
    lines = [f"On-chain Agent Guard — Base Sepolia evidence "
             f"({report['schema']})",
             f"Status: {report['status'].upper()}  "
             f"(read-only; no transaction sent, no signature created)",
             f"Chain ID: {report.get('chain_id')} "
             f"(expected {report['expected_chain_id']})",
             f"RPC source: {report['rpc_source']}"]
    snap = report.get("snapshot")
    if snap:
        ts = datetime.fromtimestamp(snap["block_timestamp"],
                                    timezone.utc).isoformat()
        lines += [f"Snapshot block: {snap['block_number']}  {snap['block_hash']}",
                  f"Block time (UTC): {ts}"]
    for label, entry in report.get("contracts", {}).items():
        match = entry.get("code_hash_match")
        lines.append(f"{label}: {entry['address']}  "
                     f"code {entry['code_length_bytes']} bytes  "
                     f"hash {entry['code_hash']}"
                     + ("" if match is None else
                        f"  pin {'MATCH' if match else 'MISMATCH'}"))
    state = report.get("state")
    if state:
        sym = state["token_symbol"]
        lines += [
            f"Paused: {state['paused']}   Nonce: {state['nonce']}",
            f"Admin: {state['admin']}",
            f"Agent signer: {state['agent_signer']}",
            f"Executor balance: {state['executor_token_balance']:g} {sym} "
            f"({state['executor_token_balance_base_units']} base units), "
            f"{state['executor_native_balance_wei']} wei native",
            f"Token daily cap: {state['token_cap_per_day']:g} {sym}, "
            f"spent today: {state['token_spent_today']:g} {sym}",
            f"Native daily cap: {state['native_spending_cap_per_day_wei']} wei, "
            f"spent today: {state['native_daily_spent_wei']} wei",
            f"Allowlist: token allowed={state['token_allowed_target']}, "
            f"metered={state['token_metered']}, "
            f"metered token count={state['metered_token_count']}",
        ]
    failed = [c for c in report["checks"] if not c["ok"]]
    lines.append(f"Checks: {len(report['checks']) - len(failed)}/"
                 f"{len(report['checks'])} passed")
    for c in failed:
        lines.append(f"  FAIL {c['name']}: {c['detail']}")
    return "\n".join(lines)


def main(argv=None, transport=None):
    parser = argparse.ArgumentParser(
        description="Read-only Base Sepolia evidence report (no signing, "
                    "no transactions).")
    parser.add_argument("--rpc-url", help="override RPC URL "
                        "(default: $BASE_SEPOLIA_RPC_URL or agent.json)")
    parser.add_argument("--config", help="path to agent.json")
    parser.add_argument("--block", default="latest",
                        help="block number to snapshot (default: latest, "
                             "pinned once and used for every read)")
    parser.add_argument("--json", action="store_true",
                        help="print JSON instead of the human summary")
    parser.add_argument("--output", help="also write the JSON report here")
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args(argv)

    try:
        settings = resolve_settings(args)
        client = RpcClient(settings["rpc_url"], timeout=args.timeout,
                           transport=transport)
        report = build_report(client, settings, block_arg=args.block)
    except EvidenceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except ValueError as exc:  # e.g. non-numeric --block
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2) if args.json
          else human_summary(report))
    return EXIT_OK if report["status"] == "verified" else EXIT_CALL


if __name__ == "__main__":
    sys.exit(main())
