"""Stage 4 / F4: contract identity verification for the dry-run agent.

A contract that holds bytecode at the configured address is not, by itself, the
contract the operator meant. This module pins what "the right contract" means:

- the executor's runtime bytecode hash,
- the token's runtime bytecode hash,
- the executor's ``agentSigner()`` value,
- the executor's ``admin()`` value,

all read at the same snapshot block as the rest of the cycle. Both getters
belong to ``Pattern2_BoundedAutonomy``; they are in the ABI this package already
reads policy through, not assumed from a name.

Recognised proxy patterns are refused. A proxy's runtime bytecode can stay
identical across upgrades, so a code hash taken through a proxy pins the
wrapper rather than the logic that holds the funds and enforces the policy.
Only EIP-1967 (implementation and beacon slots) and EIP-1167 minimal proxies
are recognised here. Arbitrary, hand-written proxy designs cannot be detected
from bytecode and storage alone; see the "Contract identity" section of
``agent/README.md``.
"""

from eth_utils import keccak

from agent.agent.chain_reader import normalize_address

IDENTITY_SECTION = "identity"

REQUIRED_IDENTITY_KEYS = (
    "expected_executor_code_hash",
    "expected_token_code_hash",
    "expected_agent_signer",
    "expected_admin",
)

CODE_HASH_HEX_LENGTH = 64
HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

# EIP-1167 minimal proxy: 10-byte prefix, 20-byte address, 15-byte suffix.
EIP1167_PREFIX = bytes.fromhex("363d3d373d3d3d363d73")
EIP1167_SUFFIX = bytes.fromhex("5af43d82803e903d91602b57fd5bf3")
EIP1167_LENGTH = 45

# (label, code field, EIP-1967 implementation field, EIP-1967 beacon field,
#  configured hash field) for every contract whose identity is pinned.
PINNED_CONTRACTS = (
    (
        "executor",
        "executor_code",
        "executor_implementation_slot",
        "executor_beacon_slot",
        "expected_executor_code_hash",
    ),
    (
        "token",
        "token_code",
        "token_implementation_slot",
        "token_beacon_slot",
        "expected_token_code_hash",
    ),
)


class IdentityError(ValueError):
    """Raised when a configured or observed contract identity does not match.

    A mismatch is a `ValueError`, which the scheduler treats as fatal: waiting
    for the next interval cannot turn a different contract into the expected
    one.
    """


class ProxyNotSupportedError(IdentityError):
    """Raised when a recognised proxy pattern is found.

    Proxy execution is not implemented in this stage, so a proxy is refused
    even when `identity.allow_proxies` is true. Accepting a proxy while
    comparing only its wrapper bytecode would report a verified identity that
    says nothing about the logic contract.
    """


def code_hash(runtime_code):
    """Return `keccak256(runtime_code)` as a lowercase `0x` hex string."""

    if not isinstance(runtime_code, (bytes, bytearray)):
        raise IdentityError(
            "runtime bytecode must be bytes to hash, "
            f"got {type(runtime_code).__name__}"
        )

    return "0x" + keccak(bytes(runtime_code)).hex()


def normalize_code_hash(value, label):
    """Return a configured code hash as a lowercase, `0x`-prefixed digest.

    The value must be written in the file as a 32-byte hex string. A hash is
    never inferred, truncated, or padded: a near-miss is a configuration error,
    not a hash to compare against.
    """

    if not isinstance(value, str):
        raise IdentityError(
            f"{label} must be a 0x-prefixed 32-byte hex string, "
            f"got {type(value).__name__}"
        )

    text = value.strip()

    if not text[:2].lower() == "0x":
        raise IdentityError(
            f"{label} must be a 0x-prefixed 32-byte hex string, got {value!r}"
        )

    body = text[2:]

    if len(body) != CODE_HASH_HEX_LENGTH:
        raise IdentityError(
            f"{label} must be exactly {CODE_HASH_HEX_LENGTH} hex characters "
            f"after 0x, got {len(body)}"
        )

    for character in body:
        if character not in HEX_DIGITS:
            raise IdentityError(
                f"{label} contains a non-hex character: {character!r}"
            )

    return "0x" + body.lower()


def _normalize_signer(value, label):
    try:
        return normalize_address(value, label)
    except ValueError as error:
        raise IdentityError(str(error)) from error


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _resolve_allow_proxies(section):
    """Return `False`, refusing an enabled flag that this stage cannot honour."""

    raw = section.get("allow_proxies", False)

    if not isinstance(raw, bool):
        raise IdentityError(
            f"identity.allow_proxies must be a boolean, got {raw!r}"
        )

    if raw:
        raise IdentityError(
            "identity.allow_proxies is true, but proxy support is not "
            "implemented. The agent pins runtime bytecode and cannot vouch for "
            "logic behind a proxy, so this configuration is refused. Set "
            "identity.allow_proxies to false."
        )

    return False


def require_identity_config(config):
    """Return the normalised identity configuration, or raise `IdentityError`.

    Every value is required and explicit. There is no default hash, no default
    signer, and no "skip verification" switch: a missing key fails before the
    cycle reads any chain state.
    """

    if not isinstance(config, dict):
        raise IdentityError("configuration must be a JSON object")

    section = config.get(IDENTITY_SECTION)

    if not isinstance(section, dict):
        raise IdentityError(
            "Missing configuration section: identity. Contract identity "
            "verification is required before a cycle can run."
        )

    missing = [
        f"identity.{key}"
        for key in REQUIRED_IDENTITY_KEYS
        if _is_blank(section.get(key))
    ]

    if missing:
        raise IdentityError(
            "Missing required configuration key(s): " + ", ".join(missing)
        )

    return {
        "expected_executor_code_hash": normalize_code_hash(
            section["expected_executor_code_hash"],
            "identity.expected_executor_code_hash",
        ),
        "expected_token_code_hash": normalize_code_hash(
            section["expected_token_code_hash"],
            "identity.expected_token_code_hash",
        ),
        "expected_agent_signer": _normalize_signer(
            section["expected_agent_signer"], "identity.expected_agent_signer"
        ),
        "expected_admin": _normalize_signer(
            section["expected_admin"], "identity.expected_admin"
        ),
        "allow_proxies": _resolve_allow_proxies(section),
    }


def is_eip1167(runtime_code):
    """Return `True` for the exact EIP-1167 minimal proxy bytecode.

    The standard clone is 45 bytes and has no metadata appendix. A clone that
    wrapped extra bytecode around the pattern is not matched here, which is one
    of the documented limits rather than a silent pass: its code hash would
    still have to be configured, and its storage slots are still checked.
    """

    data = bytes(runtime_code or b"")

    return (
        len(data) == EIP1167_LENGTH
        and data.startswith(EIP1167_PREFIX)
        and data.endswith(EIP1167_SUFFIX)
    )


def _word_is_set(word):
    """Return `True` when a 32-byte storage word is non-zero."""

    if word is None:
        return False

    if isinstance(word, bool):
        raise IdentityError("a storage slot value must not be a boolean")

    if isinstance(word, int):
        return word != 0

    if isinstance(word, (bytes, bytearray)):
        return any(bytes(word))

    if isinstance(word, str):
        text = word.strip()

        if text[:2].lower() == "0x":
            text = text[2:]

        if not text:
            return False

        try:
            return int(text, 16) != 0
        except ValueError as error:
            raise IdentityError(
                f"a storage slot value is not hex: {word!r}"
            ) from error

    raise IdentityError(
        "a storage slot value must be bytes, hex text or an integer, "
        f"got {type(word).__name__}"
    )


def verify_contract_identity(observations, identity):
    """Verify one snapshot's observations against the pinned identity.

    Returns a summary of the verified values, or raises `ProxyNotSupportedError`
    for a recognised proxy and `IdentityError` for any mismatch. Proxies are
    diagnosed before hashes, because a proxy's own bytecode can match a
    configured hash while the logic behind it is something else entirely.
    """

    if not isinstance(observations, dict):
        raise IdentityError("contract identity observations must be a mapping")

    if not isinstance(identity, dict):
        raise IdentityError("identity configuration must be a mapping")

    summary = {}

    for (
        label,
        code_field,
        implementation_field,
        beacon_field,
        hash_field,
    ) in PINNED_CONTRACTS:
        code = observations.get(code_field)

        if not isinstance(code, (bytes, bytearray)) or not code:
            raise IdentityError(
                f"{label} has no runtime bytecode at the snapshot block; "
                "identity cannot be verified against an address with no code"
            )

        code = bytes(code)

        if is_eip1167(code):
            raise ProxyNotSupportedError(
                f"{label} is an EIP-1167 minimal proxy; proxy execution is not "
                "supported, so its logic contract cannot be pinned"
            )

        for pattern, field in (
            ("EIP-1967 implementation", implementation_field),
            ("EIP-1967 beacon", beacon_field),
        ):
            if _word_is_set(observations.get(field)):
                raise ProxyNotSupportedError(
                    f"{label} has a non-zero {pattern} storage slot at the "
                    "snapshot block, which identifies a proxy; proxy execution "
                    "is not supported"
                )

        actual = code_hash(code)
        expected = identity.get(hash_field)

        if actual != expected:
            raise IdentityError(
                f"{label} runtime code hash mismatch at the snapshot block: "
                f"expected {expected}, found {actual}. The deployed bytecode is "
                "not the one this configuration pins."
            )

        summary[hash_field] = actual

    try:
        signer = normalize_address(
            observations.get("agent_signer"), "executor agentSigner()"
        )
    except ValueError as error:
        raise IdentityError(str(error)) from error

    expected_signer = identity.get("expected_agent_signer")

    if signer != expected_signer:
        raise IdentityError(
            "executor agentSigner() mismatch at the snapshot block: "
            f"expected {expected_signer}, found {signer}"
        )

    summary["agent_signer"] = signer

    try:
        admin = normalize_address(
            observations.get("executor_admin"), "executor admin()"
        )
    except ValueError as error:
        raise IdentityError(str(error)) from error

    expected_admin = identity.get("expected_admin")

    if admin != expected_admin:
        raise IdentityError(
            "executor admin() mismatch at the snapshot block: "
            f"expected {expected_admin}, found {admin}. The account that can "
            "change the cap and the allowlist is not the one this configuration "
            "pins."
        )

    summary["admin"] = admin

    return summary
