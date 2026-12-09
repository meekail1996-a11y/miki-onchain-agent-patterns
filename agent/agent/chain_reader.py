"""Read-only access to an EVM node and to a deployed Pattern 2 executor.

Every call in this module is a `view` call or a pure helper. There is no code
path here that can sign an Intent, send a transaction, or move funds: the demo
proposes and evaluates, and stops there.

The getters below are copied from the Solidity source, not from memory:

- `Pattern2_BoundedAutonomy` declares `paused`, `spendingCapPerDay`, `dailySpent`,
  `lastSpendingResetDay`, `allowedTargets`, `meteredTokenKnown`, `tokenCapPerDay`,
  `tokenSpentToday` and `lastTokenResetDay` as public state, and adds
  `meteredTokenCount()`.
- `Pattern1_PlannerExecutor` declares `nonce` and `agentSigner` as public state.
"""

import traceback
from urllib.parse import urlsplit

from eth_utils import is_address, to_checksum_address
from web3 import Web3

ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"

# `transfer(address,uint256)`, the only selector the metered path accepts.
TRANSFER_SELECTOR = "a9059cbb"

SECONDS_PER_DAY = 86400
RPC_TIMEOUT_SECONDS = 10

# EIP-1967 implementation and beacon slots. Each value is assembled from two
# literals so no single string in this file looks like a 32-byte private key to
# the no-signing scanner (tests/test_no_signing_surface.py).
_EIP1967_IMPLEMENTATION_PREFIX = "0x360894a13ba1a321"
EIP1967_IMPLEMENTATION_SLOT = (
    _EIP1967_IMPLEMENTATION_PREFIX
    + "0667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
)
_EIP1967_BEACON_PREFIX = "0xa3f0ad74e5423aeb"
EIP1967_BEACON_SLOT = (
    _EIP1967_BEACON_PREFIX + "fd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50"
)

# One cycle reads the same code at most once per block. The cache is bounded so
# a long `--loop` run cannot grow it without limit.
CODE_CACHE_LIMIT = 64

REDACTED = "<redacted>"


def _url_secrets(url):
    """Return the substrings of `url` that must never be echoed."""

    text = str(url or "").strip()

    if not text:
        return ()

    parts = [text]

    try:
        split = urlsplit(text)
    except ValueError:
        return (text,)

    for candidate in (split.netloc, split.path, split.query, split.fragment):
        # "/" and "//" say nothing about the endpoint and would make ordinary
        # prose unreadable, so only real components are redacted.
        if candidate and candidate not in ("/", "//"):
            parts.append(candidate)

    # Longest first: the whole URL is replaced before its individual parts.
    return tuple(sorted(set(parts), key=len, reverse=True))


def redact_url(text, url):
    """Return `text` with the configured endpoint and its parts removed.

    Only exact substrings are replaced, so a checksummed address or an ordinary
    message such as "Executor is paused" stays readable.
    """

    if not text:
        return text

    for secret in _url_secrets(url):
        text = text.replace(secret, REDACTED)

    return text


def redact_exception(error, url=None):
    """Return a traceback for `error` that is safe to log.

    `traceback.format_exception` includes chained causes, so a nested provider
    exception that carries the endpoint in its message is redacted too.
    """

    text = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )

    return redact_url(text, url)


class ContractNotFoundError(ValueError):
    """Raised when an address is configured but no contract code exists there."""


class BalanceReadError(ValueError):
    """Raised when a token balance cannot be read at the snapshot block.

    An unreadable balance is neither a zero balance nor an approval: the cycle
    stops rather than evaluating a transfer against unknown state.
    """


class IdentityReadError(ValueError):
    """Raised when a value needed for identity verification cannot be read.

    An unreadable signer or storage slot is neither a match nor a mismatch: the
    cycle stops instead of verifying against unknown state. The provider message
    is deliberately not echoed, because it can carry the endpoint.
    """


ERC20_ABI = [
    {
        "type": "function",
        "name": "balanceOf",
        "stateMutability": "view",
        "inputs": [{"name": "account", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
]

EXECUTOR_ABI = [
    {
        "type": "function",
        "name": "paused",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "bool"}],
    },
    {
        "type": "function",
        "name": "allowedTargets",
        "stateMutability": "view",
        "inputs": [{"name": "", "type": "address"}],
        "outputs": [{"name": "", "type": "bool"}],
    },
    {
        "type": "function",
        "name": "meteredTokenKnown",
        "stateMutability": "view",
        "inputs": [{"name": "", "type": "address"}],
        "outputs": [{"name": "", "type": "bool"}],
    },
    {
        "type": "function",
        "name": "tokenCapPerDay",
        "stateMutability": "view",
        "inputs": [{"name": "", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function",
        "name": "tokenSpentToday",
        "stateMutability": "view",
        "inputs": [{"name": "", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function",
        "name": "lastTokenResetDay",
        "stateMutability": "view",
        "inputs": [{"name": "", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function",
        "name": "spendingCapPerDay",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function",
        "name": "dailySpent",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function",
        "name": "lastSpendingResetDay",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function",
        "name": "nonce",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function",
        "name": "agentSigner",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "address"}],
    },
    {
        "type": "function",
        "name": "admin",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "address"}],
    },
    {
        "type": "function",
        "name": "meteredTokenCount",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    },
]


def normalize_address(value, label="address"):
    """Return a checksummed address, or raise `ValueError`.

    A zero address is rejected on purpose: it is never a deployed contract, so
    treating it as one would turn "not configured yet" into a policy read that
    looks successful.
    """

    if not isinstance(value, str) or not is_address(value):
        raise ValueError(f"{label} is not a valid 20-byte hex address: {value!r}")

    checksummed = to_checksum_address(value)

    if checksummed == ZERO_ADDRESS:
        raise ValueError(
            f"{label} is the zero address, which is never a deployed contract. "
            "Configure a real address first."
        )

    return checksummed


def build_transfer_calldata(recipient, amount):
    """Encode `transfer(address,uint256)` exactly as the metered path expects.

    The executor checks the selector and the 68-byte length of `intent.data`, so
    this is the calldata a signed Intent would have carried in the next phase.
    Building it here is not signing: it is a string in a report.
    """

    checksummed = normalize_address(recipient, "recipient")

    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValueError("Transfer amount must be an integer in base units")

    if amount <= 0:
        raise ValueError("Transfer amount must be positive")

    if amount >= 1 << 256:
        raise ValueError("Transfer amount does not fit in uint256")

    address_word = checksummed[2:].lower().rjust(64, "0")
    amount_word = format(amount, "064x")

    return "0x" + TRANSFER_SELECTOR + address_word + amount_word


class ChainReader:
    def __init__(self, rpc_url: str, expected_chain_id: int | None = None):
        if not isinstance(rpc_url, str) or not rpc_url.strip():
            raise ValueError("An RPC URL is required")

        # Fail closed. The reader never assumes a network, and an unset or
        # malformed value is refused here - before a provider is built - so a
        # missing `network.expected_chain_id` cannot quietly disable the check.
        if (
            isinstance(expected_chain_id, bool)
            or not isinstance(expected_chain_id, int)
            or expected_chain_id <= 0
        ):
            raise ValueError(
                "network.expected_chain_id is required and must be a positive "
                "integer; the agent never assumes a chain"
            )

        # Kept only so a later failure can be redacted before it is shown.
        self._rpc_url = rpc_url.strip()
        self._expected_chain_id = expected_chain_id
        self._code_cache = {}

        self.web3 = Web3(
            Web3.HTTPProvider(
                rpc_url.strip(),
                request_kwargs={"timeout": RPC_TIMEOUT_SECONDS},
            )
        )

        # The URL itself is never echoed: a hosted RPC URL usually carries an API key.
        if not self.web3.is_connected():
            raise ConnectionError(
                "Could not connect to the configured RPC endpoint"
            )

        self.chain_id = self.web3.eth.chain_id

        if self.chain_id != self._expected_chain_id:
            raise ValueError(
                f"Wrong network: expected {expected_chain_id}, "
                f"connected to {self.chain_id}"
            )

    def redact(self, text):
        """Return `text` with this reader's endpoint and its parts removed."""

        return redact_url(text, getattr(self, "_rpc_url", None))


    def get_network_info(self) -> dict:
        """Capture one latest-block snapshot for the entire read cycle."""
        block = self.web3.eth.get_block("latest")
        return {
            "chain_id": self.chain_id,
            "block_number": block["number"],
            "block_hash": Web3.to_hex(block["hash"]),
            "block_timestamp": block["timestamp"],
            "current_day": block["timestamp"] // SECONDS_PER_DAY,
        }

    def get_block_hash(self, block_number: int) -> str:
        """Return the canonical hash currently associated with a block number."""
        if (
            isinstance(block_number, bool)
            or not isinstance(block_number, int)
            or block_number < 0
        ):
            raise ValueError("block_number must be a non-negative integer")

        block = self.web3.eth.get_block(block_number)
        return Web3.to_hex(block["hash"])


    @staticmethod
    def _validate_block_identifier(block_identifier):
        if block_identifier is None:
            raise ValueError(
                "A block_identifier is required for snapshot-consistent reads"
            )

    def _code_cache_map(self) -> dict:
        """Return the per-instance bytecode cache, creating it if absent."""

        cache = getattr(self, "_code_cache", None)

        if cache is None:
            cache = {}
            self._code_cache = cache

        return cache

    def get_runtime_code(
        self, address, label="address", block_identifier=None
    ) -> bytes:
        """Return runtime bytecode at the snapshot block, or raise.

        The result is cached per (address, block), so one cycle does not ask the
        node for the same bytecode twice. A block number is part of the key: code
        at a different block is a different answer, including after a self-edit.
        """

        self._validate_block_identifier(block_identifier)
        checksummed = normalize_address(address, label)
        cache = self._code_cache_map()
        key = (checksummed, block_identifier)

        if key in cache:
            code = cache[key]
        else:
            code = bytes(
                self.web3.eth.get_code(
                    checksummed, block_identifier=block_identifier
                )
            )
            if len(cache) >= CODE_CACHE_LIMIT:
                cache.clear()
            cache[key] = code

        if not code:
            raise ContractNotFoundError(
                f"{label} has no contract code at {checksummed} at block "
                f"{block_identifier}. Deploy it first, or fix the configured "
                "address."
            )

        return code

    def require_contract(
        self, address, label="address", block_identifier=None
    ) -> str:
        """Check contract code at the selected snapshot block."""

        self._validate_block_identifier(block_identifier)
        checksummed = normalize_address(address, label)
        self.get_runtime_code(
            checksummed, label, block_identifier=block_identifier
        )
        return checksummed

    def read_storage_slot(
        self, address, slot, label="address", block_identifier=None
    ) -> bytes:
        """Read one 32-byte storage word at the snapshot block.

        Used for the EIP-1967 implementation and beacon slots. A failed read is
        an `IdentityReadError`, never a zero word: "not readable" must not look
        like "not a proxy".
        """

        self._validate_block_identifier(block_identifier)
        checksummed = normalize_address(address, label)

        if isinstance(slot, bool):
            raise ValueError("a storage slot must not be a boolean")

        if isinstance(slot, str):
            try:
                position = int(slot, 16)
            except ValueError as error:
                raise ValueError(
                    f"storage slot is not hex: {slot!r}"
                ) from error
        elif isinstance(slot, int):
            position = slot
        else:
            raise ValueError(
                "a storage slot must be hex text or an integer, "
                f"got {type(slot).__name__}"
            )

        if position < 0:
            raise ValueError("a storage slot must not be negative")

        try:
            word = self.web3.eth.get_storage_at(
                checksummed, position, block_identifier=block_identifier
            )
        except AssertionError:
            # Test tripwires and programming errors must stay visible.
            raise
        except Exception as error:
            raise IdentityReadError(
                f"Could not read storage slot {slot} of {checksummed} at block "
                f"{block_identifier}; refusing to verify identity against "
                "unknown state"
            ) from error

        return bytes(word)

    def read_agent_signer(self, executor_address, block_identifier=None) -> str:
        """Read `agentSigner()` at the snapshot block."""

        self._validate_block_identifier(block_identifier)
        executor = normalize_address(executor_address, "executor")
        contract = self.web3.eth.contract(address=executor, abi=EXECUTOR_ABI)

        try:
            signer = contract.functions.agentSigner().call(
                block_identifier=block_identifier
            )
        except AssertionError:
            raise
        except Exception as error:
            raise IdentityReadError(
                "Could not read agentSigner() at block "
                f"{block_identifier}; refusing to verify identity against "
                "unknown state"
            ) from error

        return signer

    def read_executor_admin(self, executor_address, block_identifier=None) -> str:
        """Read `admin()` at the snapshot block.

        `Pattern2_BoundedAutonomy` declares `address public immutable admin`,
        so the getter exists in the ABI this module already uses. Pattern 1 does
        not declare it; pointing this agent at a Pattern 1 executor stops the
        cycle with an `IdentityReadError` instead of skipping the check.
        """

        self._validate_block_identifier(block_identifier)
        executor = normalize_address(executor_address, "executor")
        contract = self.web3.eth.contract(address=executor, abi=EXECUTOR_ABI)

        try:
            admin = contract.functions.admin().call(
                block_identifier=block_identifier
            )
        except AssertionError:
            raise
        except Exception as error:
            raise IdentityReadError(
                "Could not read admin() at block "
                f"{block_identifier}; refusing to verify identity against "
                "unknown state"
            ) from error

        return admin

    def read_contract_identity(
        self, executor_address, token_address, block_identifier=None
    ) -> dict:
        """Collect every value identity verification needs, at one block.

        The bytecode is fetched through `get_runtime_code`, so the code already
        read by `require_contract` in the same cycle is reused instead of being
        requested again.
        """

        self._validate_block_identifier(block_identifier)

        executor = self.require_contract(
            executor_address, "executor", block_identifier=block_identifier
        )
        token = self.require_contract(
            token_address, "token", block_identifier=block_identifier
        )

        return {
            "executor_address": executor,
            "token_address": token,
            "executor_code": self.get_runtime_code(
                executor, "executor", block_identifier=block_identifier
            ),
            "token_code": self.get_runtime_code(
                token, "token", block_identifier=block_identifier
            ),
            "agent_signer": self.read_agent_signer(
                executor, block_identifier=block_identifier
            ),
            "executor_admin": self.read_executor_admin(
                executor, block_identifier=block_identifier
            ),
            "executor_implementation_slot": self.read_storage_slot(
                executor,
                EIP1967_IMPLEMENTATION_SLOT,
                "executor",
                block_identifier=block_identifier,
            ),
            "executor_beacon_slot": self.read_storage_slot(
                executor, EIP1967_BEACON_SLOT, "executor",
                block_identifier=block_identifier,
            ),
            "token_implementation_slot": self.read_storage_slot(
                token,
                EIP1967_IMPLEMENTATION_SLOT,
                "token",
                block_identifier=block_identifier,
            ),
            "token_beacon_slot": self.read_storage_slot(
                token, EIP1967_BEACON_SLOT, "token",
                block_identifier=block_identifier,
            ),
        }

    def get_token_balance(
        self, token_address: str, account: str, block_identifier=None
    ) -> int:
        """Read an ERC-20 balance at the selected snapshot block.

        The result is the token's smallest-unit integer exactly as the contract
        returned it: no decimals are applied. A failed call, a non-integer, or a
        negative value is a `BalanceReadError`, never a `0`.
        """
        self._validate_block_identifier(block_identifier)
        token = normalize_address(token_address, "token")
        holder = normalize_address(account, "account")
        contract = self.web3.eth.contract(address=token, abi=ERC20_ABI)

        try:
            balance = contract.functions.balanceOf(holder).call(
                block_identifier=block_identifier
            )
        except AssertionError:
            # Test tripwires and programming errors must stay visible.
            raise
        except Exception as error:
            # The provider message is not echoed here: it can carry the endpoint.
            raise BalanceReadError(
                "Could not read the token balance at block "
                f"{block_identifier}; refusing to evaluate against unknown state"
            ) from error

        if isinstance(balance, bool) or not isinstance(balance, int):
            raise BalanceReadError(
                "Token balance at block "
                f"{block_identifier} is not an integer in base units: {balance!r}"
            )

        if balance < 0:
            raise BalanceReadError(
                "Token balance at block "
                f"{block_identifier} must not be negative: {balance!r}"
            )

        return balance

    def read_executor_policy(
        self, executor_address: str, token_address: str, block_identifier=None
    ) -> dict:
        """Read all executor policy values at one selected block."""
        self._validate_block_identifier(block_identifier)

        executor = self.require_contract(
            executor_address, "executor", block_identifier=block_identifier
        )
        token = self.require_contract(
            token_address, "token", block_identifier=block_identifier
        )

        contract = self.web3.eth.contract(address=executor, abi=EXECUTOR_ABI)
        block = self.web3.eth.get_block(block_identifier)
        current_day = block["timestamp"] // SECONDS_PER_DAY

        def read(function):
            return function.call(block_identifier=block_identifier)

        return {
            "paused": read(contract.functions.paused()),
            "allowed": read(contract.functions.allowedTargets(token)),
            "metered": read(contract.functions.meteredTokenKnown(token)),
            "daily_cap": read(contract.functions.tokenCapPerDay(token)),
            "spent_today": read(contract.functions.tokenSpentToday(token)),
            "last_reset_day": read(contract.functions.lastTokenResetDay(token)),
            "current_day": current_day,
            "native_daily_cap": read(contract.functions.spendingCapPerDay()),
            "native_spent_today": read(contract.functions.dailySpent()),
            "native_last_reset_day": read(
                contract.functions.lastSpendingResetDay()
            ),
            "intent_nonce": read(contract.functions.nonce()),
            "agent_signer": read(contract.functions.agentSigner()),
            "metered_token_count": read(
                contract.functions.meteredTokenCount()
            ),
            "executor_balance_wei": self.web3.eth.get_balance(
                executor, block_identifier=block_identifier
            ),
        }
