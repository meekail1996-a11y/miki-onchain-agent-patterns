"""ERC-8021 Builder Code attribution for demo/agent transactions.

A Builder Code (for example ``bc_4ondkpg4``) is appended to the *outer*
transaction calldata as an ERC-8021 schema-0 data suffix so offchain
indexers can attribute the activity. Smart contracts ignore the suffix.

The suffix belongs on the transaction that calls the executor. It must
never be appended to ``Intent.data``: that field is inside the EIP-712
signed message, so changing it would change the signature and the call
the executor makes. This module only builds and parses suffix bytes; it
does not sign or send anything, in line with the read-only agent.

Schema 0 layout (ERC-8021), appended after the original calldata::

    codes (ASCII, comma-delimited) || codesLength (1 byte)
        || schemaId (0x00) || ercMarker (16 bytes, 0x8021 repeated)
"""

import os
import re

# The maintainer's public Builder Code, posted on X on 2026-11-03
# (https://x.com/Beshavard_eth/status/2117500188503974268). A Builder
# Code is a public identifier, not a secret. Override it with the
# BUILDER_CODE environment variable or `agent.builder_code` in the
# config file; set either to an empty string to disable attribution.
DEFAULT_BUILDER_CODE = "bc_4ondkpg4"

BUILDER_CODE_ENV_VAR = "BUILDER_CODE"

ERC_MARKER = bytes.fromhex("8021" * 8)
SCHEMA_ID = 0

# ERC-8021 codes are 7-bit ASCII and must not contain commas (the
# multi-code delimiter). Builder Codes additionally use a `bc_` prefix,
# but the suffix format itself accepts any code in this alphabet.
_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


def validate_builder_code(code):
    """Return `code` unchanged, or raise `ValueError` if it is unusable."""

    if not isinstance(code, str) or not code:
        raise ValueError("builder code must be a non-empty string")
    if len(code.encode("ascii", "ignore")) != len(code) or not code.isascii():
        raise ValueError(f"builder code must be ASCII: {code!r}")
    if "," in code:
        raise ValueError("builder code must not contain commas")
    if not _CODE_PATTERN.match(code):
        raise ValueError(
            "builder code may only contain letters, digits, '_' and '-': "
            f"{code!r}"
        )
    if len(code) > 255:
        raise ValueError("builder code must fit in the 1-byte codesLength")
    return code


def build_data_suffix(code):
    """Return the ERC-8021 schema-0 suffix bytes for one Builder Code."""

    validate_builder_code(code)
    codes = code.encode("ascii")
    return codes + bytes([len(codes), SCHEMA_ID]) + ERC_MARKER


def append_attribution(calldata, code):
    """Return hex `calldata` with the Builder Code suffix appended.

    `calldata` is the outer transaction calldata (for example the
    ABI-encoded ``execute(intent, signature)`` call), never the signed
    ``Intent.data``. A `code` of ``None`` returns the calldata unchanged,
    which is how a disabled configuration stays a no-op.
    """

    if not isinstance(calldata, str) or not calldata.startswith("0x"):
        raise ValueError("calldata must be hex data beginning with 0x")
    try:
        raw = bytes.fromhex(calldata[2:])
    except ValueError as exc:
        raise ValueError("calldata contains invalid hexadecimal characters") from exc
    if code is None:
        return calldata
    return "0x" + (raw + build_data_suffix(code)).hex()


def parse_attribution(calldata):
    """Return the list of codes in a schema-0 suffix, or ``None``.

    Accepts hex calldata (``0x...``) or raw bytes. Returns ``None`` when
    there is no ERC-8021 marker or the schema is not 0, mirroring the
    ERC-8021 parsing algorithm.
    """

    if isinstance(calldata, str):
        if not calldata.startswith("0x"):
            raise ValueError("calldata must be hex data beginning with 0x")
        raw = bytes.fromhex(calldata[2:])
    else:
        raw = bytes(calldata)

    if len(raw) < len(ERC_MARKER) + 2 or not raw.endswith(ERC_MARKER):
        return None
    body = raw[: -len(ERC_MARKER)]
    if body[-1] != SCHEMA_ID:
        return None
    codes_length = body[-2]
    if codes_length == 0 or codes_length > len(body) - 2:
        return None
    codes = body[-2 - codes_length : -2]
    try:
        return codes.decode("ascii").split(",")
    except UnicodeDecodeError:
        return None


def resolve_builder_code(config=None, environ=None):
    """Resolve the Builder Code: env var, then config file, then default.

    An explicitly empty value (env or config) disables attribution and
    returns ``None``. Anything else must pass `validate_builder_code`, so
    a typo fails at startup instead of producing unattributable or
    malformed calldata.
    """

    environ = os.environ if environ is None else environ

    if BUILDER_CODE_ENV_VAR in environ:
        raw = str(environ[BUILDER_CODE_ENV_VAR]).strip()
        return validate_builder_code(raw) if raw else None

    agent_section = (config or {}).get("agent") or {}
    if "builder_code" in agent_section:
        raw = agent_section["builder_code"]
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None
        return validate_builder_code(str(raw).strip())

    return DEFAULT_BUILDER_CODE
