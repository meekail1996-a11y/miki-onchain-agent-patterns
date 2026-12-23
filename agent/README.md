# On-chain Agent Demo (dry run only)

A small, readable agent loop that demonstrates the repository's core rule:

> **Planner proposes. Executor enforces.**

The planner here is a deterministic rule set, not a language model: it proposes one
fixed ERC-20 transfer. The executor is a deployed `Pattern2_BoundedAutonomy`
contract. The agent reads the executor's policy, evaluates the proposal against it,
journals the result, and writes a JSON report.

**It never signs, executes, or broadcasts a transaction.** There is no private key
in this package, no signature call, and no flag that sends anything.

## What one cycle does

1. Load `agent/config/agent.json` and refuse anything except `dry_run: true`.
2. Connect to `BASE_SEPOLIA_RPC_URL` if set, otherwise the config file's
   `network.rpc_url` (shipped as the public Base Sepolia endpoint), then verify the chain id
   is Base Sepolia (`84532`).
3. Check that both the executor and the token address hold contract code.
4. Verify contract identity at the same snapshot block: the executor's and the
   token's runtime bytecode hashes, the executor's `agentSigner()` and `admin()`
   values, and refusal of recognised proxy patterns.
5. Read the executor's token policy (`paused`, allowlist, metering, per-token daily
   cap, spent today, last reset day) and the executor's token balance.
6. Evaluate the proposed amount with `PolicyEngine.evaluate_transfer`.
7. Record the evaluation in SQLite (`agent/data/agent.db`).
8. Write a JSON report to `agent/reports/`.

Because the proposal is a metered ERC-20 transfer, it carries no native value
(`value == 0`). The native spending cap is still read, but only for the report.

## Setup

Use a virtual environment (on macOS/Linux the interpreter is usually `python3`,
not `python`; inside the activated environment `python` works everywhere):

macOS / Linux:

```bash
python3 -m venv .venv                        # first run only
source .venv/bin/activate
python -m pip install -r requirements.txt -r agent/requirements.txt
```

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r agent/requirements.txt
```

This calls the virtual environment's interpreter directly, so no activation
script runs and no PowerShell execution-policy change is needed. If `python`
is not recognised (or opens the Microsoft Store), create the environment with
the Python launcher instead: `py -3 -m venv .venv`, then use the same
`.\.venv\Scripts\python.exe` command above.

`agent/requirements.txt` pins `web3`. Run these commands from the repository root,
because the package is imported as `agent.main`.

Provide a hosted RPC endpoint through the environment — never commit an endpoint
that embeds an API key. The shipped config contains only the public Base Sepolia
endpoint:

```bash
export BASE_SEPOLIA_RPC_URL="https://your-base-sepolia-endpoint"
```

On Windows PowerShell:

```powershell
$env:BASE_SEPOLIA_RPC_URL = "https://your-base-sepolia-endpoint"
```

`BASE_SEPOLIA_RPC_URL` takes precedence over `network.rpc_url` in the config file.
The shipped config sets the public Base Sepolia endpoint; if both are empty the run
stops with an error naming the variable to set.

## Configure real addresses

`agent/config/agent.json` contains the current Base Sepolia demo configuration:
the public RPC endpoint, deployed executor and token addresses, and expected contract
identity values. These values belong to this test deployment; verify them independently
before running the agent. For another deployment, replace the addresses and identity
values with values you have independently verified:

```json
{
  "network": {
    "rpc_url": "https://sepolia.base.org",
    "expected_chain_id": 84532
  },
  "contracts": {
    "executor_address": "<deployed Pattern2_BoundedAutonomy address>",
    "token_address": "<ERC-20 address registered on that executor>"
  },
  "identity": {
    "expected_executor_code_hash": "<keccak256 of the executor runtime bytecode>",
    "expected_token_code_hash": "<keccak256 of the token runtime bytecode>",
    "expected_agent_signer": "<address returned by executor.agentSigner()>",
    "expected_admin": "<address returned by executor.admin()>",
    "allow_proxies": false
  },
  "agent": {
    "recipient_address": "<recipient of the proposed transfer>",
    "transfer_amount": "1000000",
    "interval_seconds": 86400,
    "dry_run": true,
    "builder_code": "bc_4ondkpg4"
  }
}
```

`builder_code` is the public ERC-8021 Builder Code used for attribution. The
dry-run proposal reports the schema-0 data suffix separately; a future sender
appends it to the outer `execute()` transaction calldata, never to the signed
Intent's `data`. The `BUILDER_CODE` environment variable overrides the file
value, and an empty value disables attribution. This agent still signs and
sends nothing.

To verify attribution on Base Sepolia once a sender exists: submit one
`execute()` transaction whose calldata ends with the reported `data_suffix`,
open it on Sepolia Basescan, and confirm the input data ends with the 16-byte
`8021` marker and decodes to the Builder Code (or use the Builder Code
Validation tool). Base Dashboard analytics cover Base Mainnet only, so keep
the Sepolia transaction hash as the evidence. This has not been run yet: the
agent is read-only and no funded test key is configured.

`transfer_amount` is in the token's base units, so `"1000000"` is 1.0 for a 6-decimal
token. The shipped addresses are the public Base Sepolia demo deployment; verify them on
a block explorer, or replace them with a deployment you control.

## Contract identity

Holding bytecode at the configured address is not the same thing as being the
contract you meant. Each cycle therefore verifies, at the same snapshot block it
reads policy from:

- the executor's runtime bytecode hash against `identity.expected_executor_code_hash`;
- the token's runtime bytecode hash against `identity.expected_token_code_hash`;
- the executor's `agentSigner()` against `identity.expected_agent_signer`;
- the executor's `admin()` against `identity.expected_admin`.

A mismatch, a missing key, or a malformed hash stops the cycle with
`Agent stopped: ...` before the SQLite journal and the reports directory are
written. Nothing is recorded for a run whose contracts could not be identified.

Hash the runtime bytecode exactly as the node returns it from `eth_getCode` at a
fixed block, and keep the block number in your own notes:

```python
from eth_utils import keccak

code = w3.eth.get_code(checksummed_address, block_identifier=block_number)
print("0x" + keccak(code).hex())
```

A working `balanceOf()` is deliberately **not** accepted as token identity: an
address can answer `balanceOf` and still be a different token.

`agentSigner()` and `admin()` are both read from the executor. `admin()` exists
because the documented executor is `Pattern2_BoundedAutonomy`, which declares
`address public immutable admin`. A Pattern 1 executor has no `admin()` getter,
so pointing this agent at one stops the cycle instead of silently skipping the
check.

### Proxies are refused

`identity.allow_proxies` defaults to `false`, and this stage accepts only
`false`. The agent checks the EIP-1967 implementation and beacon storage slots of
both contracts and the EIP-1167 minimal-proxy bytecode shape, and stops the cycle
on any match. A proxy's own runtime bytecode can stay identical across upgrades,
so hashing it pins the wrapper rather than the logic that holds the funds and
enforces the caps. General proxy verification (implementation hash pinning,
beacon resolution, admin-slot checks) is not implemented, which is why an enabled
`allow_proxies` is refused rather than silently ignored.

The detection is not universal. A hand-written proxy whose implementation lives
somewhere other than the EIP-1967 slots, a clone with extra wrapper bytecode
around the EIP-1167 pattern, or a metamorphic contract can pass these shape
checks. This agent cannot prove that an arbitrary contract is not a proxy; it
refuses the recognised patterns and otherwise pins the exact runtime bytecode.

## Run

```bash
python -m agent.main                       # one cycle
python -m agent.main --loop                # repeat every interval_seconds
python -m agent.main --config other.json --db other.db --reports other/reports
```

A successful cycle prints the decision and exits `0`. Illustrative output for the
shipped demo values (10,000,000 base-unit daily cap, 0 spent, 1,000,000 proposed;
the report filename is generated from the run time):

```json
{
  "approved": true,
  "reasons": [],
  "remaining_before": 10000000,
  "remaining_after": 9000000,
  "report": "agent/reports/report_20260101_000000_000000.json"
}
```

A configuration or connection problem prints `Agent stopped: <reason>` on stderr and
exits `1`. If the reason is `Could not connect to the configured RPC endpoint`,
it is usually transient: wait a few seconds and run the same command once more
before changing configuration. A rejected transfer is not an error: it is recorded as a normal outcome
with `approved: false` and a list of reasons.

## Proposal CLI (one question, one JSON answer)

`agent/cli.py` answers "would the executor's policy allow this transfer?"
without the journal/report cycle. It reads the same config, performs the same
snapshot-consistent, identity-verified read-only checks, and prints one JSON
decision with the exact rejection reasons. It never signs or sends.

```bash
python -m agent.cli --amount 1        # 1 OAGD to the configured recipient
python -m agent.cli --amount 11 --to 0x307D0379045B055e0b1Fe58AFebeE6070559fa0F
python -m agent.cli --amount-base-units 1000000
python -m agent.cli --amount 1 --offline   # labelled mock, no network read
```

`--amount` is in whole-token units converted with `--decimals` (default 6,
the OAGD demo token); excess precision is refused, never rounded. `--to`
defaults to `agent.recipient_address`. The token (the Intent target) always
comes from `contracts.token_address`, because identity is pinned for it.
`--offline` evaluates against a clearly labelled mock of the documented demo
state (10 OAGD daily cap, 0 spent, 100 OAGD balance) and is never selected
automatically when a connection fails. Exit codes: `0` allowed, `2` rejected
by policy (the JSON carries the exact reasons, e.g.
`Daily token spending cap exceeded` for 11 OAGD against a 10 OAGD cap), `1`
validation/configuration/identity/connection error (JSON error on stderr).

## What the report contains

| Field | Meaning |
|---|---|
| `mode` | always `"DRY_RUN"` |
| `transaction_sent` | always `false` |
| `signature_created` | always `false` |
| `network` | chain id, block number, block hash, block timestamp, `current_day` |
| `policy` | every value read from the executor, as returned by the chain |
| `proposal` | token, recipient, amount, `value_wei: "0"`, selector-correct calldata, executor token balance |
| `evaluation` | `approved`, `amount`, `executor_balance`, `balance_sufficient`, `balance_shortfall`, `daily_cap`, `effective_spent`, `remaining_before`, `remaining_after`, `reasons` |
| `proposal.attribution` | ERC-8021 Builder Code suffix reported separately; never signed or sent by this agent |
| `market_context` | informational CoinMarketCap status/quotes, `disabled` without `CMC_API_KEY`; never passed to policy evaluation |

The calldata is built only so the report shows what a signed Intent would have
carried in the next phase. Building a hex string is not signing.

### Optional CoinMarketCap context

If `CMC_API_KEY` is configured, the agent can add BTC and ETH quotes to the JSON
report. This data is strictly informational and is not passed to `PolicyEngine`;
it cannot change the approval decision, allowlist, or spending caps. If the key is
not configured, market context is disabled. If CoinMarketCap is unavailable, the
agent continues its normal security evaluation and report generation. No market
price is assigned to OAGD.

## The policy check

`PolicyEngine` collects every reason a transfer would be refused instead of stopping
at the first one:

- `Insufficient token balance: <available> available, <requested> requested (base units)`
- `Executor is paused`
- `Token is not an allowed target`
- `Token is not registered for metering`
- `Transfer amount must be positive`
- `Daily token spending cap exceeded`

The day boundary is lazy: when `current_day > last_reset_day` the engine treats
`effective_spent` as `0` without writing anything, which is what the contract does on
its next execution.

## Try a documented rejection (dry run)

The default proposal is `"transfer_amount": "1000000"` (1 OAGD) in
`agent/config/agent.json`. To evaluate a proposal that crosses the demo's
10 OAGD daily cap, temporarily change only that local value:

1. In `agent/config/agent.json`, change `"transfer_amount": "1000000"` to
   `"transfer_amount": "11000000"` (11 OAGD). Leave `"dry_run": true` unchanged.
2. Run one cycle:

   ```bash
   python -m agent.main
   ```

3. Check the printed decision and the JSON report written under
   `agent/reports/`. The expected outcome is:

   ```json
   {
     "approved": false,
     "reasons": ["Daily token spending cap exceeded"],
     "transaction_sent": false
   }
   ```

   `approved` and `reasons` are the policy evaluation; `transaction_sent` is a
   report field and remains `false`. Additional reasons can appear if another
   policy condition also fails at the time of the run.
4. Restore `"transfer_amount": "1000000"` in `agent/config/agent.json`. This is a
   local, reversible experiment; do not commit the temporary config change.

This demonstrates the project's boundary: **Planner proposes. Executor
enforces.** Proposing 11 OAGD does not grant authority to spend 11 OAGD. The
rejection in this scenario is produced by the local dry-run policy evaluation,
before any signing or broadcast; it is not evidence of an on-chain rejection,
and this demo sends no transaction. The on-chain Executor contract is the final
authority for any real execution because it re-checks its own limits when an
authorized execution is attempted.

## Tests

```bash
python -m unittest discover -s tests -v
```

`tests/test_agent_dry_run.py` covers address validation, calldata encoding, config
precedence, and the full cycle against a fake reader, so the suite needs no node and
no network. `tests/test_agent.py` covers the policy engine, journal, and reporter
directly.

## Limits

- **Read-only.** Nothing in this package can move funds. That is the point of the
  demo, and it also means the demo does not exercise a real execution.
- **The proposal is fixed.** The agent does not decide amounts or recipients; they
  come from the config. `PolicyEngine` is the only thing that judges them.
- **The local read is not the final authority.** The contract re-checks its own caps
  during execution, so the two can disagree around a block boundary. The contract
  decides.
- **Identity detection is not universal.** Proxy refusal covers EIP-1967 and
  EIP-1167 only, and the code hash pins bytecode at one block. A custom proxy
  shape, a metamorphic deployment, or a later `SELFDESTRUCT`/redeploy needs its
  own review; this agent cannot prove that an arbitrary contract is not a proxy.
- **Educational, not audited.** The repository is a reference implementation, not a
  production deployment.
