"""Dry-run entry point for the On-chain Agent Demo.

One cycle:

1. load the configuration, and refuse anything but `dry_run: true`;
2. connect, verify the chain id, and check that both addresses hold contract code;
3. verify contract identity at the same snapshot block: the executor's and the
   token's runtime bytecode hashes against the configured values, the executor's
   `agentSigner()` against the configured signer, and refusal of recognised
   proxy patterns;
4. read the executor's policy and the executor's token balance;
5. evaluate the proposed transfer against that policy and the balance;
6. record the evaluation in the SQLite journal;
7. write a JSON report.

Nothing here signs, sends, or broadcasts. There is no key, no signature, and no
CLI flag that turns dry-run off; `agent.dry_run` must be `true` for a run to
start at all.

Run it from the repository root:

    python -m agent.main
"""

import argparse
import json
import logging
import os
import sys
from agent.agent.attribution import build_data_suffix, resolve_builder_code
from agent.agent.cmc_client import CmcClient, CmcError
from agent.agent.adapter import TransferRequest
from agent.agent.chain_reader import (
    ChainReader,
    build_transfer_calldata,
    normalize_address,
    redact_exception,
    redact_url,
)
from agent.agent.config import (
    DEFAULT_CONFIG_PATH,
    load_config,
    require_config_keys,
)
from agent.agent.identity import (
    require_identity_config,
    verify_contract_identity,
)
from agent.agent.journal import Journal
from agent.agent.policy_engine import PolicyEngine
from agent.agent.reporter import Reporter
from agent.agent.scheduler import AgentScheduler

DEFAULT_DB_PATH = "agent/data/agent.db"
DEFAULT_REPORTS_DIR = "agent/reports"


def _get_market_context():
    """Fetch optional BTC/ETH market data for reporting only."""

    if not os.getenv("CMC_API_KEY", "").strip():
        return {
            "provider": "CoinMarketCap",
            "status": "disabled",
            "quotes": [],
            "reason": "api_key_not_configured",
        }

    try:
        quotes = CmcClient().get_quotes([1, 1027])
    except CmcError as exc:
        logging.warning(
            "Optional CoinMarketCap context unavailable (%s)",
            type(exc).__name__,
        )
        return {
            "provider": "CoinMarketCap",
            "status": "unavailable",
            "quotes": [],
            "reason": type(exc).__name__,
        }
    except Exception as exc:
        logging.warning(
            "Optional CoinMarketCap context failed unexpectedly (%s)",
            type(exc).__name__,
        )
        return {
            "provider": "CoinMarketCap",
            "status": "unavailable",
            "quotes": [],
            "reason": "unexpected_error",
        }

    return {
        "provider": "CoinMarketCap",
        "status": "available",
        "quotes": [
            {
                "id": quote.id,
                "symbol": quote.symbol,
                "price_usd": quote.price_usd,
                "percent_change_24h": quote.percent_change_24h,
                "last_updated": quote.last_updated,
            }
            for asset_id in (1, 1027)
            if (quote := quotes.get(asset_id)) is not None
        ],
    }


def _require_dry_run(agent_config):
    """Raise unless `agent.dry_run` is exactly `true`."""

    if agent_config.get("dry_run") is not True:
        raise RuntimeError(
            "Refusing to run: agent.dry_run must be true. This demo never signs "
            "or broadcasts a transaction."
        )


def parse_amount(value):
    """Return a positive uint256 amount in base units."""

    if isinstance(value, bool):
        raise ValueError(
            "transfer amount must be a positive uint256 integer"
        )

    if isinstance(value, int):
        amount = value
    elif isinstance(value, str) and value.isascii() and value.isdigit():
        amount = int(value, 10)
    else:
        raise ValueError(
            "transfer amount must be a positive uint256 integer"
        )

    if amount <= 0 or amount >= 2**256:
        raise ValueError(
            "transfer amount must be between 1 and uint256 max"
        )

    return amount


def run_once(
    config,
    journal,
    reporter,
    policy_engine=None,
    reader=None,
    request=None,
):
    """Run one read-only cycle and return the proposal, policy and evaluation."""

    agent_config = config["agent"]

    # Also checked in `main()` before anything is created on disk; kept here so a
    # direct call to `run_once` cannot skip the guard either.
    _require_dry_run(agent_config)

    # A missing key is a `ValueError`, which the scheduler treats as fatal: a
    # typo cannot be fixed by sleeping for `interval_seconds`.
    if request is None:
        require_config_keys(config)
    else:
        if not isinstance(request, TransferRequest):
            raise TypeError("request must be a TransferRequest")

        require_config_keys(config, require_transfer_config=False)

    # Explicit code hashes and an explicit agent signer are required before the
    # cycle reads any chain state. There is no "verify nothing" switch.
    identity = require_identity_config(config)

    contracts = config["contracts"]

    executor_address = normalize_address(
        contracts["executor_address"],
        "contracts.executor_address",
    )
    token_address = normalize_address(
        contracts["token_address"],
        "contracts.token_address",
    )
    if request is None:
        recipient_address = normalize_address(
            agent_config["recipient_address"],
            "agent.recipient_address",
        )
        amount = parse_amount(agent_config["transfer_amount"])
    else:
        recipient_address = normalize_address(
            request.recipient,
            "request.recipient",
        )
        amount = parse_amount(request.amount)

    if reader is None:
        network = config["network"]
        reader = ChainReader(
            network["rpc_url"],
            network.get("expected_chain_id"),
        )

    # Capture one block snapshot before reading any contract state.
    network = reader.get_network_info()
    snapshot_block = network["block_number"]

    reader.require_contract(
        executor_address,
        "executor",
        block_identifier=snapshot_block,
    )
    reader.require_contract(
        token_address,
        "token",
        block_identifier=snapshot_block,
    )

    # Identity is checked before any policy or balance read: a different
    # contract, a different signer, or a proxy must stop the cycle instead of
    # producing an evaluation, a journal row, or a report.
    identity_observations = reader.read_contract_identity(
        executor_address,
        token_address,
        block_identifier=snapshot_block,
    )
    verify_contract_identity(identity_observations, identity)

    executor_balance = reader.get_token_balance(
        token_address,
        executor_address,
        block_identifier=snapshot_block,
    )
    policy = reader.read_executor_policy(
        executor_address,
        token_address,
        block_identifier=snapshot_block,
    )

    engine = policy_engine or PolicyEngine()
    evaluation = engine.evaluate_transfer(policy, amount, executor_balance)

    # ERC-8021 attribution for the eventual outer execute() transaction.
    # The suffix is reported separately and is NOT appended to the
    # proposal calldata: that calldata becomes Intent.data inside the
    # EIP-712 signed message, so appending there would change the
    # signature and the executor's inner call.
    # load_config already applied the env override; environ={} keeps a
    # directly-constructed config deterministic in tests.
    builder_code = resolve_builder_code(config, environ={})
    proposal = {
        "mode": "DRY_RUN",
        "token_address": token_address,
        "recipient": recipient_address,
        "amount": str(amount),
        "value_wei": "0",
        "calldata": build_transfer_calldata(recipient_address, amount),
        "executor_token_balance": str(executor_balance),
        "attribution": {
            "builder_code": builder_code,
            "data_suffix": (
                "0x" + build_data_suffix(builder_code).hex()
                if builder_code
                else None
            ),
            "applies_to": "outer execute() transaction calldata",
        },
    }
    canonical_block_hash = reader.get_block_hash(snapshot_block)
    if canonical_block_hash.lower() != network["block_hash"].lower():
        raise RuntimeError(
            "Snapshot block is no longer canonical; "
            "refusing to write journal or report"
        )
    journal.save_evaluation(
        token_address,
        recipient_address,
        amount,
        evaluation,
    )

    report_path = reporter.generate(
        token_address,
        recipient_address,
        evaluation,
        network=network,
        policy=policy,
        proposal=proposal,
        market_context=_get_market_context(),
    )

    return {
        "proposal": proposal,
        "policy": policy,
        "evaluation": evaluation,
        "report_path": str(report_path),
    }


def _print_outcome(outcome):
    evaluation = outcome["evaluation"]

    print(
        json.dumps(
            {
                "approved": evaluation["approved"],
                "reasons": evaluation["reasons"],
                "remaining_before": evaluation["remaining_before"],
                "remaining_after": evaluation["remaining_after"],
                "report": outcome["report_path"],
            },
            indent=2,
        )
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Dry-run on-chain agent demo: reads state and policies, evaluates a "
            "proposed token transfer, journals it, and writes a JSON report. "
            "It never signs or sends a transaction."
        )
    )
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--reports", default=DEFAULT_REPORTS_DIR)
    parser.add_argument(
        "--loop",
        action="store_true",
        help="repeat every agent.interval_seconds instead of running once",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    rpc_url = None

    try:
        config = load_config(args.config)
        # Captured first, so a failure inside `ChainReader.__init__` - or in any
        # later call - can still be redacted before it reaches stderr.
        rpc_url = config["network"]["rpc_url"]
        # The guard runs before the journal and the reporter: a refused run must
        # not create a database file, a reports directory, or anything else.
        _require_dry_run(config["agent"])

        # Same reason: a configuration the runner cannot read is refused before
        # the journal and the reporter create anything on disk.
        require_config_keys(config)

        # Also checked before the journal and the reporter: an unverifiable
        # contract identity must not leave a database file or a report behind.
        require_identity_config(config)

        journal = Journal(args.db)
        reporter = Reporter(args.reports)

        def task():
            _print_outcome(run_once(config, journal, reporter))

        if args.loop:
            AgentScheduler(
                task,
                config["agent"]["interval_seconds"],
                redactor=lambda text: redact_url(text, rpc_url),
            ).run_forever()
            return 0

        task()
        return 0

    except (
        ValueError,
        RuntimeError,
        FileNotFoundError,
        ConnectionError,
        OSError,
    ) as error:
        print(
            f"Agent stopped: {redact_url(str(error), rpc_url)}",
            file=sys.stderr,
        )
        return 1
    except AssertionError:
        # Test tripwires and programming errors must stay visible.
        raise
    except Exception as error:
        # Anything unclassified still must not echo the endpoint in a traceback.
        print(
            "Agent stopped: unexpected error: "
            f"{redact_exception(error, rpc_url)}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
