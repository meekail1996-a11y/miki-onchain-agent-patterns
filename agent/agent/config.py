"""Configuration loading for the dry-run agent demo.

The RPC URL comes from the environment (`BASE_SEPOLIA_RPC_URL`) so that a hosted
endpoint and its API key never live in a committed file. The JSON file keeps
everything else, including the addresses the runner must not invent.
"""

import json
import os
from pathlib import Path

from agent.agent.attribution import resolve_builder_code

DEFAULT_CONFIG_PATH = "agent/config/agent.json"

RPC_URL_ENV_VAR = "BASE_SEPOLIA_RPC_URL"
BASE_SEPOLIA_CHAIN_ID = 84532
DEFAULT_INTERVAL_SECONDS = 86400

REQUIRED_SECTIONS = ("network", "contracts", "agent")

# Checked when the file is loaded: a run must know what it is pointed at.
CONTRACT_KEYS = ("executor_address", "token_address")

# `transfer_amount` is checked at the execution boundary instead: the RPC
# precedence fixture loads a config whose only meaningful part is the network
# section, so requiring the amount at load time would break it.
AGENT_KEYS = ("recipient_address", "transfer_amount")


def require_keys(section, keys, label):
    """Raise unless `section` holds a non-null value for every name in `keys`.

    A `null` counts as missing: `"recipient_address": null` is not a configured
    address, and accepting it would hide the mistake until the ABI layer.
    """

    if not isinstance(section, dict):
        raise ValueError(f"{label} must be a JSON object")

    missing = [f"{label}.{key}" for key in keys if section.get(key) is None]

    if missing:
        raise ValueError(
            "Missing required configuration key(s): " + ", ".join(missing)
        )



def require_config_keys(config, *, require_transfer_config=True):
    """Raise unless the sections the runner reads are present and filled.

    When transfer details come from a validated Adapter request, the static
    recipient and amount may be omitted. Contract configuration remains required.
    """

    for section in REQUIRED_SECTIONS:
        if section not in config:
            raise ValueError(f"Missing configuration section: {section}")

    require_keys(config["contracts"], CONTRACT_KEYS, "contracts")

    if require_transfer_config:
        require_keys(config["agent"], AGENT_KEYS, "agent")
    else:
        # The agent section must still be an object. Transfer details are
        # supplied by the validated request, not by this static configuration.
        if not isinstance(config["agent"], dict):
            raise ValueError("agent must be a JSON object")



def _positive_int(value, label):
    """Return `value` as a positive `int`, or raise `ValueError`.

    Booleans are rejected even though `bool` subclasses `int`, because `true` in
    JSON is not a chain id or an interval. Numeric strings are accepted so a value
    quoted in the config file still works.
    """

    if isinstance(value, bool) or value is None:
        raise ValueError(f"{label} must be a positive integer, got {value!r}")

    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = value.strip().lstrip("+")
        # `str.isdigit()` alone would accept non-ASCII digits and "1_000".
        if not text or not text.isascii() or not text.isdigit():
            raise ValueError(
                f"{label} must be a positive integer, got {value!r}"
            )
        number = int(text, 10)
    else:
        raise ValueError(f"{label} must be a positive integer, got {value!r}")

    if number <= 0:
        raise ValueError(f"{label} must be positive, got {number!r}")

    return number


def _resolve_expected_chain_id(network):
    """Require an explicit chain id; there is no default network.

    A missing or `null` value used to become Base Sepolia. That made a trimmed or
    hand-written config target a chain the operator never chose, and it routed
    around the `ChainReader` guard through normalisation. The value must now be a
    positive integer written in the file: a numeric string is rejected rather than
    coerced, so `"84532"` cannot stand in for a number.
    """

    raw = network.get("expected_chain_id")

    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ValueError(
            "network.expected_chain_id is required and must be positive; "
            f"got {raw!r}"
        )

    network["expected_chain_id"] = raw


def _resolve_interval_seconds(agent_section):
    """Validate the loop interval here, so `--loop` cannot fail with a `TypeError`.

    A missing interval keeps the documented daily default instead of raising a
    `KeyError` later in the scheduler.
    """

    raw = agent_section.get("interval_seconds", DEFAULT_INTERVAL_SECONDS)

    agent_section["interval_seconds"] = _positive_int(
        raw,
        "agent.interval_seconds",
    )


def load_config(config_path=DEFAULT_CONFIG_PATH, environ=None):
    """Return the configuration dict with a resolved `network.rpc_url`.

    Precedence: `BASE_SEPOLIA_RPC_URL` wins when set; otherwise the file's
    `network.rpc_url` is used. An empty result is an error with instructions,
    not a silent default, because a default would point at the wrong chain.
    """

    environ = os.environ if environ is None else environ

    path = Path(config_path)

    if not path.exists():
        raise FileNotFoundError(
            f"Configuration file not found: {path}"
        )

    with path.open("r", encoding="utf-8") as file:
        config = json.load(file)

    for section in REQUIRED_SECTIONS:
        if section not in config:
            raise ValueError(
                f"Missing configuration section: {section}"
            )

    require_keys(config["contracts"], CONTRACT_KEYS, "contracts")
    require_keys(config["agent"], ("recipient_address",), "agent")

    network = config["network"]
    env_rpc_url = str(environ.get(RPC_URL_ENV_VAR, "")).strip()
    file_rpc_url = str(network.get("rpc_url", "")).strip()

    rpc_url = env_rpc_url or file_rpc_url

    if not rpc_url:
        raise ValueError(
            "No RPC URL configured. Set "
            f"{RPC_URL_ENV_VAR} (for example: "
            f"export {RPC_URL_ENV_VAR}=https://your-base-sepolia-endpoint) "
            "or fill network.rpc_url in the config file."
        )

    network["rpc_url"] = rpc_url

    _resolve_expected_chain_id(network)
    _resolve_interval_seconds(config["agent"])

    # Builder Code attribution: BUILDER_CODE env var wins, then
    # `agent.builder_code`, then the documented default. An empty value
    # disables it. Validation happens here so a malformed code fails at
    # load time, not when calldata is built.
    config["agent"]["builder_code"] = resolve_builder_code(config, environ)

    return config
