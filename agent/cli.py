"""Developer-friendly, read-only proposal CLI for the On-chain Agent Demo.

Ask one question — "would the executor's policy allow this transfer?" — and get
one JSON answer, without the journal/report cycle of `agent.main`:

    python -m agent.cli --amount 1 --to 0x307D0379045B055e0b1Fe58AFebeE6070559fa0F
    python -m agent.cli --amount 11
    python -m agent.cli --amount-base-units 1000000 --offline

`--amount` is in whole-token units, converted with `--decimals` (default 6,
the OAGD demo token). `--to` defaults to `agent.recipient_address` in the
config. The token (the Intent target) always comes from
`contracts.token_address`, because contract identity is pinned for that token.

Live mode reads the configured network exactly like `agent.main`: one snapshot
block, contract-code checks, identity verification (code hashes, signer,
admin, proxy refusal), then policy and balance at that block. `--offline`
skips the network entirely and evaluates against a clearly labelled mock of
the documented demo state (10 OAGD daily cap, 0 spent, 100 OAGD balance); it
is never selected automatically when a connection fails.

Nothing here signs or sends. There is no flag that turns dry-run off, and
`agent.dry_run` must be `true` in the config for a run to start.

Exit codes: 0 = proposal allowed, 2 = proposal rejected by policy (a normal
answer, with the exact reasons in the JSON), 1 = validation, configuration,
identity, or connection error (JSON error on stderr).
"""

import argparse
import json
import re
import sys

from agent.agent.chain_reader import (
    ChainReader,
    build_transfer_calldata,
    normalize_address,
    redact_url,
)
from agent.agent.config import DEFAULT_CONFIG_PATH, load_config, require_config_keys
from agent.agent.identity import require_identity_config, verify_contract_identity
from agent.agent.policy_engine import PolicyEngine

UINT256_MAX = (1 << 256) - 1
DEFAULT_DECIMALS = 6
MAX_DECIMALS = 36

# Documented Base Sepolia demo state, used only for explicit `--offline` runs
# and always labelled as a mock in the output. See docs/base-sepolia-evidence.md.
OFFLINE_MOCK_POLICY = {
    "paused": False,
    "allowed": True,
    "metered": True,
    "current_day": 0,
    "last_reset_day": 0,
    "spent_today": 0,
    "daily_cap": 10_000_000,
}
OFFLINE_MOCK_BALANCE = 100_000_000

_AMOUNT_PATTERN = re.compile(r"^([0-9]+)(?:\.([0-9]+))?$")


class CliError(ValueError):
    """A validation or configuration problem the user can fix."""


def parse_token_amount(text, decimals=DEFAULT_DECIMALS):
    """Convert a whole-token amount string to base units, exactly.

    Accepts plain decimal notation only (`"1"`, `"11"`, `"1.5"`). Exponents,
    signs, thousands separators, and fractions finer than `decimals` are
    refused rather than rounded: a rounded proposal is a different proposal.
    """

    if isinstance(decimals, bool) or not isinstance(decimals, int):
        raise CliError(f"--decimals must be an integer, got {decimals!r}")
    if decimals < 0 or decimals > MAX_DECIMALS:
        raise CliError(f"--decimals must be between 0 and {MAX_DECIMALS}")

    if not isinstance(text, str):
        raise CliError(f"amount must be a decimal string, got {text!r}")

    match = _AMOUNT_PATTERN.match(text.strip())
    if not match:
        raise CliError(
            f"amount {text!r} is not a plain positive decimal "
            "(examples: 1, 11, 1.5)"
        )

    whole, fraction = match.group(1), match.group(2) or ""
    if len(fraction) > decimals:
        raise CliError(
            f"amount {text!r} has more than {decimals} fractional digits; "
            "refusing to round it"
        )

    amount = int(whole) * 10**decimals
    if fraction:
        amount += int(fraction.ljust(decimals, "0"))

    if amount <= 0:
        raise CliError("amount must be positive")
    if amount > UINT256_MAX:
        raise CliError("amount does not fit in uint256")

    return amount


def parse_base_units(text):
    """Return a positive uint256 amount already expressed in base units."""

    if not isinstance(text, str) or not text.isascii() or not text.isdigit():
        raise CliError(
            f"--amount-base-units must be a positive integer, got {text!r}"
        )

    amount = int(text, 10)
    if amount <= 0:
        raise CliError("--amount-base-units must be positive")
    if amount > UINT256_MAX:
        raise CliError("--amount-base-units does not fit in uint256")

    return amount


def _require_dry_run(config):
    if config.get("agent", {}).get("dry_run") is not True:
        raise CliError(
            "Refusing to run: agent.dry_run must be true. This CLI never "
            "signs or broadcasts a transaction."
        )


def _explain(evaluation, amount):
    """One human sentence carrying the exact decision and its numbers."""

    if evaluation["approved"]:
        return (
            f"Allowed: {amount} base units is within the remaining daily "
            f"token budget of {evaluation['remaining_before']} base units "
            f"and the executor balance of "
            f"{evaluation['executor_balance']} base units; "
            f"{evaluation['remaining_after']} base units of budget would "
            "remain. Dry run only: nothing was signed or sent."
        )

    return (
        "Rejected: "
        + "; ".join(evaluation["reasons"])
        + f" (requested {amount} base units, remaining daily token budget "
        f"{evaluation['remaining_before']} base units, executor balance "
        f"{evaluation['executor_balance']} base units). "
        "Dry run only: nothing was signed or sent."
    )


def evaluate_proposal(config, amount, recipient, reader=None, offline=False):
    """Evaluate one transfer proposal and return the JSON-ready result dict.

    Live mode (`offline=False`) performs the same snapshot-consistent,
    identity-verified reads as `agent.main`. Offline mode evaluates against
    `OFFLINE_MOCK_POLICY` and says so in the result. `reader` is injectable
    for tests; when omitted in live mode a `ChainReader` is built from the
    config, which verifies the chain id before any policy is read.
    """

    _require_dry_run(config)
    # Recipient and amount come from the caller, so the static transfer
    # config is not required; contract configuration still is.
    require_config_keys(config, require_transfer_config=False)
    identity = require_identity_config(config)

    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise CliError("amount must be a positive integer in base units")
    if amount > UINT256_MAX:
        raise CliError("amount does not fit in uint256")

    executor_address = normalize_address(
        config["contracts"]["executor_address"], "contracts.executor_address"
    )
    token_address = normalize_address(
        config["contracts"]["token_address"], "contracts.token_address"
    )
    recipient_address = normalize_address(recipient, "--to recipient")

    network_info = None
    if offline:
        policy = dict(OFFLINE_MOCK_POLICY)
        executor_balance = OFFLINE_MOCK_BALANCE
        source = "offline_mock"
    else:
        if reader is None:
            network = config["network"]
            reader = ChainReader(
                network["rpc_url"], network.get("expected_chain_id")
            )

        network_info = reader.get_network_info()
        snapshot_block = network_info["block_number"]

        reader.require_contract(
            executor_address, "executor", block_identifier=snapshot_block
        )
        reader.require_contract(
            token_address, "token", block_identifier=snapshot_block
        )
        observations = reader.read_contract_identity(
            executor_address, token_address, block_identifier=snapshot_block
        )
        verify_contract_identity(observations, identity)

        executor_balance = reader.get_token_balance(
            token_address, executor_address, block_identifier=snapshot_block
        )
        policy = reader.read_executor_policy(
            executor_address, token_address, block_identifier=snapshot_block
        )

        if reader.get_block_hash(snapshot_block).lower() != (
            network_info["block_hash"].lower()
        ):
            raise CliError(
                "Snapshot block is no longer canonical; refusing to report "
                "a decision from mixed state"
            )
        source = "live_rpc"

    evaluation = PolicyEngine().evaluate_transfer(
        policy, amount, executor_balance
    )

    result = {
        "ok": True,
        "mode": "DRY_RUN",
        "source": source,
        "transaction_sent": False,
        "signature_created": False,
        "executor_address": executor_address,
        "intent_target_token_address": token_address,
        "recipient": recipient_address,
        "amount_base_units": str(amount),
        "calldata": build_transfer_calldata(recipient_address, amount),
        "policy": {
            key: policy[key]
            for key in (
                "paused",
                "allowed",
                "metered",
                "daily_cap",
                "spent_today",
                "last_reset_day",
                "current_day",
            )
        },
        "evaluation": evaluation,
        "decision": "allowed" if evaluation["approved"] else "rejected",
        "rejection_reasons": evaluation["reasons"],
        "explanation": _explain(evaluation, amount),
    }
    if network_info is not None:
        result["network"] = network_info
    else:
        result["warning"] = (
            "Offline mock of the documented demo state (10 OAGD daily cap, "
            "0 spent, 100 OAGD executor balance at 6 decimals). No network "
            "was read; this is not current chain state."
        )
    return result


class _Parser(argparse.ArgumentParser):
    """Argparse that reports usage errors as CliError, keeping exit 2 free
    for its documented meaning here: policy rejection."""

    def error(self, message):
        raise CliError(message)


def build_parser():
    parser = _Parser(
        prog="python -m agent.cli",
        description=(
            "Read-only proposal check: would the executor policy allow this "
            "token transfer? Prints one JSON decision. Never signs or sends."
        ),
    )
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    amount = parser.add_mutually_exclusive_group(required=True)
    amount.add_argument(
        "--amount",
        help="proposal amount in whole-token units, e.g. 1 or 11",
    )
    amount.add_argument(
        "--amount-base-units",
        help="proposal amount in token base units, e.g. 1000000",
    )
    parser.add_argument(
        "--decimals",
        type=int,
        default=DEFAULT_DECIMALS,
        help="token decimals for --amount (default: 6, the OAGD demo token)",
    )
    parser.add_argument(
        "--to",
        "--recipient",
        dest="recipient",
        default=None,
        help="recipient address (default: agent.recipient_address in config)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help=(
            "evaluate against the labelled mock demo state instead of "
            "reading the network"
        ),
    )
    return parser


def main(argv=None, reader=None):
    rpc_url = None
    try:
        args = build_parser().parse_args(argv)

        if args.amount is not None:
            amount = parse_token_amount(args.amount, args.decimals)
        else:
            amount = parse_base_units(args.amount_base_units)

        config = load_config(args.config)
        rpc_url = config["network"]["rpc_url"]
        _require_dry_run(config)

        recipient = args.recipient or config["agent"].get("recipient_address")
        if not recipient:
            raise CliError(
                "no recipient: pass --to or set agent.recipient_address"
            )

        result = evaluate_proposal(
            config, amount, recipient, reader=reader, offline=args.offline
        )
    except (
        CliError,
        ValueError,
        RuntimeError,
        FileNotFoundError,
        ConnectionError,
        OSError,
    ) as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "mode": "DRY_RUN",
                    "transaction_sent": False,
                    "signature_created": False,
                    "error": redact_url(str(error), rpc_url),
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1

    print(json.dumps(result, indent=2))
    return 0 if result["evaluation"]["approved"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
