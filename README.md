# On-chain Agent Patterns

[![Tests](https://github.com/meekail1996-a11y/miki-onchain-agent-patterns/actions/workflows/tests.yml/badge.svg)](https://github.com/meekail1996-a11y/miki-onchain-agent-patterns/actions/workflows/tests.yml) [![Latest Release](https://img.shields.io/github/v/release/meekail1996-a11y/miki-onchain-agent-patterns)](https://github.com/meekail1996-a11y/miki-onchain-agent-patterns/releases)

**A learning-oriented reference project for constrained AI-agent interactions with smart contracts.**

This repository explores how to separate off-chain AI decision-making from on-chain execution authority.

An AI agent may propose an action, but it should not receive unrestricted permission to execute arbitrary transactions. Instead, a dedicated signer authorizes a structured `Intent`, and an on-chain Executor validates that authorization before making an external call.

> **Core principle:** The Planner proposes. The Executor enforces.

[X / Updates](https://x.com/Beshavard_eth) · [Architecture](#architecture) · [Patterns](#patterns) · [Security Model](#security-model) · [Quick Start](#quick-start) · [Testing](#testing) · [Roadmap](#roadmap) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md)

---

## Why this project exists

Connecting an AI agent directly to a wallet can create dangerous security assumptions.

An agent may misunderstand a request, generate unexpected calldata, or be influenced by malicious input. Even when its reasoning appears correct, its proposed action should not automatically become an authorized blockchain transaction.

This project demonstrates a more constrained workflow:

1. **Planner:** prepares a structured action off-chain.
2. **Signer:** authorizes the exact `Intent` using a dedicated signing key.
3. **Executor:** verifies the signature and enforces on-chain rules.
4. **Target:** receives the authorized external call.

The goal is not to prove that an AI agent always makes safe decisions. The goal is to demonstrate how smart contracts can enforce explicit execution constraints independently of the agent's reasoning.

## Architecture

```text
User / Application
       |
       v
    Planner
 (AI / Off-chain logic)
       |
       v
 Optional Policy /
  Review Layer
       |
       v
    Signer
(Intent authorization)
       |
       v
 On-chain Executor
       |
       v
  Target Contract
```

The optional policy or review layer is an architectural possibility, not a claim that every pattern in this repository implements such a layer.

## Patterns

### Pattern 1 — Planner / Executor

**Contract:** `contracts/Pattern1_PlannerExecutor.sol`

Demonstrates a signed `Intent` execution model using EIP-712 typed-data signatures.

An Intent contains:

- `target`: destination contract.
- `value`: native currency amount in wei.
- `data`: encoded call data.
- `nonce`: replay-protection value.
- `deadline`: expiration timestamp.

The Executor validates the signature, checks the expected nonce and deadline, and executes the authorized call.

**Security properties demonstrated:**

- Typed-data signature verification.
- Signer authorization.
- Nonce-based replay protection.
- Deadline enforcement.

**Limitations:**

- A valid signed Intent may be submitted by someone other than the signer.
- The pattern does not implement a target allowlist or daily spending cap.
- It does not independently establish that the target contract or calldata is safe.
- A compromised signer key can authorize malicious Intents.
- The signer authorizes the exact Intent, but signature verification does not establish that the intended action is safe.

### Pattern 2 — Bounded Autonomy

**Contract:** `contracts/Pattern2_BoundedAutonomy.sol`

Extends Pattern 1 with additional execution constraints.

**Implemented controls:**

- Admin-managed target allowlist.
- Daily spending cap based on `intent.value`.
- A separate daily cap per registered token, applied to direct, standard ERC-20 `transfer`
  calls from the executor; `approve`, `increaseAllowance` and `transferFrom` are refused on
  that path.
- Selector policy (**`main` only, unreleased, not in `v0.2.1`, not deployed
  on the live demo**): default-deny. An allowlisted target alone no longer
  authorizes a call; the exact `(target, selector)` pair must be granted by
  the admin via `setSelectorAllowed`. The 30 hard-denied selectors listed in
  `docs/security.md` cannot be granted, even by the admin. This is a breaking
  change: existing deployments need a fresh deployment and explicit selector
  grants. `transfer` is hard-denied for the generic path only: a direct
  ERC-20 transfer instead takes the metered path above, only for a
  registered token and charged against that token's daily cap; the
  recipient is not separately allowlisted.
- Emergency stop and resume controls.
- Spending accounting before the external execution call.

The contract checks whether the target is allowlisted, resets the daily accounting period when necessary, verifies the spending cap, records the proposed spending, and then delegates execution to Pattern 1.

**Reentrancy consideration:**

Spending is recorded before the external call. This ensures that a reentrant execution attempt encounters the updated spending amount.

A targeted adversarial test checks an attempt to bypass the daily cap through reentrancy.

**Limitations:**

- The native daily cap tracks `intent.value` only. A separate per-token cap bounds a direct `transfer` of a registered token by its declared amount; token movement outside that path — a pre-existing allowance, or a target that pulls with `transferFrom` — is bounded by neither cap.
- Administration is centralized in a single `immutable` admin address; there is no transfer or renounce path, so losing the key permanently loses administrative control.
- Multisig administration and timelocked changes are not implemented.
- On `v0.2.1` and the deployed demo, the allowlist restricts destination
  addresses but does not validate individual functions or calldata. On
  `main`, the selector policy additionally restricts which function
  selectors may be called on each target, but it still does not validate
  call arguments.
- The reentrancy test covers specific attack scenarios, not every possible vulnerability.

### Pattern 3 — Multi-Agent Arbitration

**Contract:** `contracts/Pattern3_MultiAgentArbitration.sol`

Demonstrates a multi-agent proposal and arbiter-controlled approval workflow.

**Implemented controls:**

- Arbiter-managed agent registration and removal.
- Proposals submitted by registered agents.
- One vote per registered agent per proposal.
- A proposal-specific quorum calculated when the proposal is created.
- Arbiter-controlled approval or rejection.
- Nonce reservation to prevent multiple proposals from using the same nonce.
- Execution through the inherited Planner / Executor mechanism.
- Reentrancy protection during arbitration resolution.

**Voting and quorum behavior:**

- The quorum is calculated as `(agentCount / 2) + 1` when a proposal is created.
- An approval requires the number of affirmative votes to reach the proposal's stored quorum.
- The quorum is a snapshot and does not change when agents are subsequently removed.
- Agents registered after a proposal is created cannot vote on that older proposal.
- Rejection votes do not automatically reject a proposal. The arbiter makes the final rejection decision.
- The arbiter cannot approve a proposal unless its affirmative votes satisfy the stored quorum.

**Nonce behavior:**

- A proposal reserves its Intent nonce when created.
- Two proposals cannot reserve the same nonce simultaneously.
- A proposal with a future nonce can be created before earlier nonces are executed.
- A future-nonce proposal cannot be executed until its nonce matches the Executor's current nonce.
- Rejecting a proposal releases its reserved nonce.

**Roles:**

The signing authority (`agentSigner`) and the registered voting agents serve different purposes.

The signer authorizes the Intent using an EIP-712 signature. Registered agents participate in proposal voting. Registration as a voting agent does not, by itself, grant signing authority.

**Limitations:**

- The arbiter is a centralized authority and makes the final approval or rejection decision.
- The arbiter cannot bypass the proposal's affirmative-vote quorum when approving it.
- Rejection votes do not trigger automatic rejection.
- The quorum is fixed at proposal creation; removing agents does not lower it.
- A proposal may become difficult or impossible to approve if its quorum can no longer be reached.
- The `arbiter` is `immutable`: it is fixed at deployment and cannot be rotated, so a lost arbiter key freezes governance until redeployment.
- Multisig arbitration and timelocked arbitration are not implemented.
- There is no target allowlist or daily spending cap in Pattern 3.
- The pattern demonstrates controlled arbitration, not decentralized consensus.

## Case Study — Constrained Treasury Payment

### Scenario

Imagine a treasury application that uses an AI agent to prepare a payment of 0.2 ETH to an approved service provider.

The AI agent analyzes the request and proposes the payment. However, the application must not treat the agent's recommendation as sufficient authorization to move funds.

The project’s three patterns demonstrate different ways to constrain this workflow.

### Pattern 1 — Signed Execution

1. The Planner prepares an Intent containing the destination, amount, calldata, nonce, and deadline.
2. The authorized signer signs the exact Intent using EIP-712.
3. The Executor verifies the signature, nonce, and deadline.
4. The Executor performs the external call.

**What this provides:** Explicit signer authorization, typed-data verification, replay protection, and expiration.

**Remaining risk:** Pattern 1 does not restrict destination addresses or impose a daily spending cap. A compromised signer key could authorize an unsafe payment.

### Pattern 2 — Bounded Execution

The same payment is processed through Pattern 2.

Before execution, the contract additionally checks:

- Is the destination included in the admin-managed allowlist?
- Would the payment exceed the configured daily native-currency spending cap?
- Is the contract currently paused?

If these checks pass, spending is recorded before the external call and execution proceeds.

**What this adds:** Destination restrictions, daily native-currency spending limits, and emergency stop/resume controls.

**Remaining risk:** The native cap tracks `intent.value`. A separate per-token cap bounds direct `transfer` calls for registered tokens by their declared amount. Neither cap covers token movement through pre-existing allowances or indirect `transferFrom` calls by approved targets. On `v0.2.1` and the deployed demo, the allowlist also does not establish that every function or calldata sent to an approved target is safe; on `main`, the selector policy restricts callable selectors per target but does not validate call arguments.

### Pattern 3 — Multi-Agent Arbitration

In a governance-oriented workflow, a registered agent can submit a payment proposal backed by a valid signed Intent.

1. Registered agents review and vote on the proposal.
2. The proposal must satisfy its quorum snapshot to be eligible for approval.
3. The arbiter makes the final approval or rejection decision.
4. If approved, the contract checks the nonce and executes the Intent.
5. If rejected, the reserved nonce is released.

**What this adds:** Agent participation, one vote per agent per proposal, proposal-specific quorum, nonce reservation, and arbiter-controlled resolution.

**Remaining risk:** The arbiter remains a centralized authority. Pattern 3 does not implement a target allowlist or daily spending cap.

### Key Security Tests

| Test | What it catches | Test file |
|---|---|---|
| `test_ReentrancyCannotExceedDailySpendingCap` | Reentrancy attempts to bypass the daily spending cap | `test/Pattern2.t.sol` |
| `test_MultipleTransactionsCannotExceedDailySpendingCap` | Multiple transactions attempting to exceed the daily cap | `test/Pattern2.t.sol` |
| `test_RevertWhenTargetNotAllowed` | Execution targeting an address outside the allowlist | `test/Pattern2.t.sol` |

### Lessons

This scenario illustrates three distinct security boundaries:

| Pattern | Main protection | Important limitation |
|---|---|---|
| Pattern 1 | Signed authorization and replay protection | No target allowlist or spending cap |
| Pattern 2 | Allowlist, daily native-currency cap, per-token cap for direct transfers, and (`main` only) per-target selector policy | Centralized admin; pre-existing allowances and indirect `transferFrom` calls are outside the token cap; selector policy is unreleased and undeployed |
| Pattern 3 | Agent voting and quorum-based approval | Centralized arbiter; no target allowlist or spending cap |

The patterns are educational reference designs, not interchangeable production-ready payment systems.

**Key takeaway:** An AI agent may propose a payment, but authorization and execution constraints must be enforced independently of the agent's reasoning.

This case study is illustrative. It does not claim that a live treasury integration or production payment deployment has been implemented or tested.
## What a Signature Does — and Does Not — Prove

An EIP-712 signature binds authorization to the specified typed-data fields and signing domain.

It allows the Executor to verify that the authorized signer approved the particular Intent being submitted.

However, a valid signature does **not** prove:

- That the AI agent reasoned correctly.
- That the proposed action is economically safe.
- That the target contract is trustworthy.
- That the calldata has harmless effects.
- That the wider application or off-chain environment is secure.

Signature verification is one security boundary, not a complete security guarantee.

## Security Model

The project explores several complementary controls:

| Area | Implemented mechanism |
|---|---|
| Authorization | EIP-712 signed Intents |
| Replay protection | Nonce validation |
| Expiration | Intent deadline |
| Target restriction | Pattern 2 allowlist |
| Spending restriction | Pattern 2 daily native-asset cap |
| Token spending restriction | Pattern 2 per-token daily cap on direct transfers of registered tokens |
| Emergency control | Pattern 2 stop/resume |
| Agent participation | Pattern 3 registration and voting |
| Proposal quorum | Pattern 3 proposal-specific quorum |
| Nonce reservation | Pattern 3 proposal nonce reservation |
| Arbitration | Pattern 3 arbiter approval/rejection |
| Reentrancy protection | Pattern 2 spending-order protection and Pattern 3 ReentrancyGuard |
| Off-chain signing | Python Intent signer |

Every privileged address (`agentSigner`, Pattern 2's `admin`, Pattern 3's `arbiter`) is `immutable`, so key rotation is a migration rather than a transaction. `docs/security.md` records what each key can do, what losing it costs, and the order in which to migrate; it also states plainly that the controls here are safety controls and that liveness depends on the arbiter.

The Python signer includes input validation and a mainnet signing guard. Mainnet signing is blocked by default unless `ALLOW_MAINNET_SIGNING=1` is explicitly configured.

### Important risks

- Compromise of the agent signing key can allow unauthorized Intents.
- A valid signed Intent may be submitted by another party.
- Long deadlines increase the period during which an Intent can be submitted.
- Pattern 1 permits arbitrary targets unless additional restrictions are implemented.
- Pattern 2's native daily cap only tracks `intent.value`; its per-token cap covers direct transfers of registered tokens only, and is a declared-amount bound rather than a balance guarantee.
- Pattern 2 uses centralized administration.
- Pattern 3 relies on an authoritative arbiter.
- Pattern 3 does not implement target allowlisting or spending limits.
- Environment variables are not a complete key-management solution.
- Passing tests does not prove the absence of vulnerabilities.

### Safer development practices

- Use test-only private keys.
- Never commit private keys, seed phrases, or populated `.env` files.
- Use short Intent deadlines where practical.
- Verify the chain ID, signer, executor, target, nonce, value, and calldata.
- Review target contracts before allowlisting them.
- Monitor administrative actions and execution events.
- Do not use real funds without independent security review and additional hardening.

## Scope and Guarantees

This repository is an educational reference for the patterns that connect an AI agent to smart contracts: a signed planner/executor, a bounded executor with an allowlist and a daily cap, and multi-agent arbitration.

It is not an independently audited codebase and it is not ready for production use. The tests and the static-analysis results in `docs/security.md` show that specific, named scenarios behave as documented. They do not prove the absence of vulnerabilities, and no such guarantee is made — passing tests and a curated Slither report are evidence about the scenarios that were exercised, not a statement about every reachable state.

Using these patterns with real funds requires, at minimum: an independent security review, stronger access control than a single `immutable` admin, a multisig and/or timelock for administrative actions, and coverage for the transfer of ERC-20 assets: the per-token cap covers a direct `transfer` of a registered token only, and an allowance that already exists bypasses it.

## Live Base Sepolia Demo

A read-only deployment of Pattern 2 and the agent dry-run workflow is available
on Base Sepolia (chain ID `84532`).

| Component | Address |
|---|---|
| DemoToken (OAGD, 6 decimals) | `0x73890C1484DA5a81e199c6Cf63073d360B82c500` |
| Pattern 2 Executor | `0x3D71e4B23DDb2076a839C6B56b8e2157010EbD90` |
| Admin | `0x307D0379045B055e0b1Fe58AFebeE6070559fa0F` |
| Agent signer | `0xB8A38aa0f8446bA6FF392a9d295a8ec62b65821d` |

The deployed executor has the DemoToken registered as an allowed, metered target.
Its token daily cap is 10 OAGD, and its initial executor balance was 100 OAGD.
The native-asset daily cap is zero.

### Verified read-only run

The agent successfully connected to Base Sepolia, verified the configured contract
identity, read the executor policy and token balance at a consistent block snapshot,
and evaluated a proposed transfer of 1 OAGD.

The recorded result was:

- Decision: `approved: true`
- Proposed amount: 1 OAGD
- Executor token balance: 100 OAGD
- Daily token cap: 10 OAGD
- Remaining cap after the proposal: 9 OAGD
- `transaction_sent: false`
- `signature_created: false`
- Report mode: `DRY_RUN`

**Approval means the proposal passed the local policy evaluation. It does not mean
that a token transfer was signed, submitted, or executed.** The agent is strictly
read-only and does not send transactions.

See [Base Sepolia deployment and agent evidence](docs/base-sepolia-evidence.md)
for deployment transaction hashes, independent RPC verification, report details,
and reproducibility notes.

This is a testnet demonstration, not a mainnet deployment or an audited production
system.

### Optional CoinMarketCap report context

The agent can optionally add BTC and ETH market quotes from CoinMarketCap to its JSON
report when `CMC_API_KEY` is configured. This context is report-only: it does not
influence `PolicyEngine`, allowlists, spending caps, or approval decisions. If the key
is absent or the service is unavailable, the normal security evaluation and report
continue without market quotes. OAGD is not assigned a CoinMarketCap price.

---
## Repository Status

| Component | Implementation | Tests |
|---|---|---|
| Pattern 1 — Planner / Executor | Present | Present |
| Pattern 2 — Bounded Autonomy | Present | Present |
| Pattern 3 — Multi-Agent Arbitration | Present | Present |
| Python Intent signer | Present | Present |
| Persistent agent (dry run) | Present | Present |

The presence of test files does not, by itself, establish that tests have passed. Run the commands in the Testing section or inspect the GitHub Actions results to verify the current status.

## Quick Start

### Requirements

- Git
- [Foundry](https://book.getfoundry.sh/getting-started/installation) — install it
  first, then confirm `forge` is on your PATH. The suites were verified with
  forge 1.11.0:

  ```bash
  forge --version
  ```

- Python 3.10 or newer. On macOS and most Linux systems the command is
  `python3`, not `python`; the examples below use `python3`. On Windows, use
  `python` (or the `py` launcher) instead.
- Python dependencies listed in `requirements.txt` and `agent/requirements.txt`,
  installed into a virtual environment (see below). Installing into the system
  Python fails on many current Linux distributions with an
  `externally-managed-environment` error; the virtual environment avoids that.

### Clone the repository

Two different trees are documented in this README, and they do not behave
identically. Pick one deliberately:

- **Tagged release `v0.2.1`** (commit `060290d`): the latest published
  release. It does **not** contain the selector policy described above.
- **`main`** (commit `840fb3a` at the time of writing): unreleased
  development. It contains the selector policy, which is a breaking change
  relative to `v0.2.1` and is not deployed on the live Base Sepolia demo.

For the tagged release:

```bash
git clone --branch v0.2.1 https://github.com/meekail1996-a11y/miki-onchain-agent-patterns.git
cd miki-onchain-agent-patterns
git submodule update --init --recursive
```

To follow `main` instead, clone without `--branch`.

The test counts in the next section (241 Solidity, 306 Python) are the
`main` counts. The `v0.2.1` tree reports 125 Solidity and 283 Python tests;
if you cloned the tag, expect those numbers, not the ones below.

### Run it yourself

From a fresh clone, this is everything needed to reproduce both suites. No keys and
no deployment are required; only the first dependency install needs network access.
The submodule step above only needs to run once per clone:

macOS / Linux:

```bash
forge test                                   # 241 Solidity tests
python3 -m venv .venv                        # first run only
source .venv/bin/activate
python -m pip install -r requirements.txt -r agent/requirements.txt   # first run only
python -m unittest discover -s tests -v      # 306 Python tests
```

Windows PowerShell:

```powershell
forge test
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r agent/requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The Windows commands call the virtual environment's interpreter directly, so
no activation script runs and no PowerShell execution-policy change is needed.
If `python` is not recognised (or opens the Microsoft Store), use the Python
launcher instead for the first command: `py -3 -m venv .venv`, then continue
with the same `.\.venv\Scripts\python.exe` commands.

Both requirements files are installed together here so the agent demo below
works without a second install step. On macOS/Linux the activated environment
makes `python` refer to that environment's interpreter; on Windows the
explicit `.\.venv\Scripts\python.exe` path does the same without activation.

Expected tail of the Solidity run:

```text
Ran 15 test suites: 241 tests passed, 0 failed, 0 skipped (241 total tests)
```

Expected tail of the Python run:

```text
Ran 306 tests

OK
```

What each suite is worth running for:

| Command | What it pins |
|---|---|
| `forge test` | all three patterns, quorum, nonce and reentrancy behaviour |
| `forge test --match-path test/SecurityReview.t.sol` | malleable (high-`s`) signatures, cross-chain replay, the inclusive deadline, expired proposals, nonce squatting, removed-agent voting, the ERC-20 transfer bound, the refused `approve`, a pre-existing allowance, an indirect pull through an allowlisted target, net-versus-gross outflow, the absent ERC-1271, quorum with a dissenting vote, queued future nonces, replay after execution, and the daily-cap day boundary (one second before, exact reset, idle days, midnight straddle), standard ERC-2612 permit behavior (executor-owned versus EOA-owned tokens) |
| `forge test --match-path test/TokenControls.t.sol` | the metered-token path: `approve`, `increaseAllowance` and `transferFrom` refused on a registered token, an unregistered token refused, the declared amount charged to a per-token daily cap, the charge rolled back with the transfer, malformed calldata, the three failing return shapes (`false`, empty, non-boolean), a zero cap stopping a token, a cap that survives target removal, and the duplicated deadline and nonce rules |
| `forge test --match-path test/Pattern2Fuzz.t.sol` | daily spending-cap accounting under random inputs (256 runs per property) |
| `forge test --match-path test/Pattern2Invariant.t.sol` | sequence-level invariants over random days, values, cap changes, pause/resume and token transfers: no execution leaves the recorded spend above the cap in force at that moment, none succeeds while paused, the nonce advances once per successful execution, the balance matches the outflow the target actually received, and today's token spend never exceeds a non-zero token cap (256 runs, 128k calls) |
| `forge test --match-path test/AttackComparison.t.sol` | the same stolen-key attack against all three patterns: Pattern 1 drains at once, Pattern 2 is held to the cap and then drained over days, Pattern 3 needs a second agent |
| `python -m unittest discover -s tests -v` | EIP-712 digest parity between the Python signer and the Solidity contract, plus the dry-run agent's address validation, calldata encoding, config precedence and policy loop |

The signing script is interactive with the environment, not with a wallet prompt. If
you run it unconfigured it fails fast instead of guessing:

```text
Configuration error: Missing required environment variable: PRIVATE_KEY
```

Set `PRIVATE_KEY`, `CHAIN_ID`, `CONTRACT_ADDRESS`, `TARGET_ADDRESS` and
`INTENT_NONCE` (from the executor's public getter) to sign a test Intent.

### Run Solidity tests

```bash
forge test
```

### Install Python dependencies

Inside the activated virtual environment created above:

```bash
python -m pip install -r requirements.txt -r agent/requirements.txt
```

### Run Python tests

```bash
python -m unittest discover -s tests -v
```

### Run the agent demo (dry run)

`agent/` is a read-only agent loop over a deployed Pattern 2 executor. It proposes a
metered ERC-20 transfer, reads the executor's policy, evaluates the proposal, records
it in SQLite and writes a JSON report. It never signs, sends or broadcasts a
transaction: `agent/config/agent.json` must keep `"dry_run": true` for a run to start
at all, and there is no flag that turns that off.

```bash
python -m agent.main                              # one cycle
python -m agent.main --loop                       # repeat every interval_seconds
```

(If you skipped the combined install above, run
`python -m pip install -r agent/requirements.txt` once first.)

A successful cycle prints the decision and exits `0`, for example:

```json
{
  "approved": true,
  "reasons": [],
  "remaining_before": 10000000,
  "remaining_after": 9000000,
  "report": "agent/reports/report_20261222_000000_000000.json"
}
```

The full JSON report is written under `agent/reports/`. If the first run stops
with `Agent stopped: Could not connect to the configured RPC endpoint`, that is
usually a transient network or public-endpoint problem, not a configuration
error: wait a few seconds and run the same command once more before changing
anything. A rejected proposal (`approved: false` with reasons) is a normal
recorded outcome, not a failure.

The demo config contains the verified Base Sepolia RPC endpoint, deployed contract
addresses, expected runtime code hashes, signer and admin addresses, and a fixed
read-only transfer proposal. Set `BASE_SEPOLIA_RPC_URL` in the environment to
override the configured RPC endpoint when needed; environment configuration takes
precedence. No private key or signing credential is included in the agent package.

A rejected transfer is a normal recorded outcome, not a connection or execution
failure. The agent remains read-only regardless of the RPC endpoint. See
[agent/README.md](agent/README.md) for configuration, report fields and limits.

#### Try a documented rejection (dry run)

To see the policy boundary reject a proposal without sending anything, make one
temporary, local change in `agent/config/agent.json`: set
`"transfer_amount": "11000000"` (11 OAGD), above the demo's 10 OAGD daily cap,
while leaving `"dry_run": true` unchanged. Then run one cycle:

```bash
python -m agent.main
```

The expected result is a recorded rejection: the printed decision has
`"approved": false`, its `reasons` include
`"Daily token spending cap exceeded"`, and the written JSON report has
`"transaction_sent": false`. Restore `"transfer_amount": "1000000"` afterwards
and do not commit the temporary config change.

This is the boundary in miniature: **Planner proposes. Executor enforces.** The
planner may propose 11 OAGD, but the proposal does not become authority to spend.
This particular rejection happens during the local dry-run policy evaluation; it
is not an on-chain rejection and no transaction is signed or sent. For any real
execution, the on-chain Executor contract remains the final authority and
re-checks its limits itself. See
[agent/README.md](agent/README.md#try-a-documented-rejection-dry-run) for the
step-by-step version.

### Sign a test Intent

Refer to the Python signer documentation and example configuration before running the signing script.

Use test-only private keys and never expose real private keys or seed phrases.

## Testing

Run the complete Solidity test suite:

```bash
forge test -vv
```

Run the Python test suite:

```bash
python -m unittest discover -s tests -v
```

Or run all four checks CI runs — Solidity, Python, the release-workflow harness and the
documentation guard — with one command:

```bash
bash scripts/verify_all.sh
```

On Windows this script needs Git Bash or WSL; it does not run in native
PowerShell. The `forge test` and Python commands above run in PowerShell
directly.

Prerequisites: submodules initialized, `forge` on PATH (or `FORGE` pointing at
the binary), and the Python dependencies installed in the activated virtual
environment (`PYTHON` can point at a specific interpreter). Expect it to take
about a minute, most of it the Solidity suite.

The test suites cover signature validation, nonce handling, execution constraints, agent voting, arbitration, and selected adversarial scenarios.

Passing tests demonstrate that the tested scenarios behave as expected. They do not constitute a formal verification or a complete security audit.

### Mutation Checks

Five targeted mutations were applied to `contracts/Pattern2_BoundedAutonomy.sol` to check that the tests fail when the accounting they depend on is removed.

| Mutation | Temporary change | Failing tests |
|---|---|---|
| M1 | removed `dailySpent += intent.value` | 14 |
| M2 | removed `dailySpent = 0` in the daily reset | 6 |
| M3 | removed `tokenSpentToday[token] += amount` | 8 |
| M4 | removed the `intent.data.length != 68` check | 1 |
| M5 | removed the `returned != 1` check on the token's return value | 2 |

- **M1** showed that recording spend is what the accounting assertions actually guard. With the line gone, 14 tests failed — including the fuzz cases that compare `dailySpent` against the value actually transferred — while the tests that only assert a revert above the cap stayed green. The two layers are independent: bounding a single transaction does not prove that spend is recorded.
- **M2** showed that the daily reset is what makes the cap available again. Six tests failed; five of them reverted with `SpendingCapExceeded()` before any assertion ran, because yesterday's spend was still counted. A reset that forgets to clear the counter is a functional bug, not a cosmetic one.
- **M3** showed that the charge line *is* the token bound: with it gone, eight tests failed, including the shared-budget case, the moved-token cases and the recorded event, and none of the revert assertions caught it — they only bound a single call.
- **M4** left exactly one failure, `test_MalformedTokenCallReverts`. That is the only test pinning the length rule, which is the right shape: one line, one assertion.
- **M5** left two failures, the `false` and non-boolean returns. The empty-return case still failed on the length check, so it is pinned by a different line and the two mutations are independent.
- After each mutation the original file was restored, its checksum matched the pre-mutation copy, and the then-current suite (110 tests at that time) passed with no failures.

These are five targeted mutations, not a mutation-testing campaign. They show that these lines are covered by tests; they do not show that every reachable defect would be caught.

### One Attack, Three Patterns

`test/AttackComparison.t.sol` runs the same threat against all three patterns: the planner key is stolen, the attacker holds every signature, and the contract holds 5 ETH.

| Pattern | What the stolen key achieves | Assertion in the test |
|---|---|---|
| 1 — Planner / Executor | Drains the whole 5 ETH in one Intent | `attacker.balance == 5 ether` |
| 2 — Bounded Autonomy | Cannot target a non-allowlisted address and cannot exceed the 1 ETH daily cap, but draining 3 ETH still takes only three days | `treasury.balance == 1 ether`, contract keeps `4 ether` |
| 3 — Multi-Agent Arbitration | Cannot execute alone: one agent's approval is below quorum, and direct execution is disabled | `balance == 5 ether`, `nonce == 0` |

The third row is the honest boundary of the second: a daily cap is a rate limit, not a barrier. It converts an instant total loss into a predictable, slow loss, which is exactly the trade-off a bounded-autonomy design is asked to make — and why the patterns compose rather than replace each other.

## Roadmap

### Completed

- [x] Pattern 1, 2 and 3 reference contracts.
- [x] EIP-712 Intent signing with a Python reference signer.
- [x] Reentrancy-focused adversarial test for Pattern 2's daily spending cap.
- [x] Governance-only execution, per-proposal quorum snapshots and voter eligibility snapshots in Pattern 3.
- [x] Nonce reservation policy and terminal rejection for Pattern 3 proposals.
- [x] Zero-address and invalid-configuration coverage.
- [x] Fuzz tests for the daily spending cap and its accounting invariants.
- [x] Threat model, known limitations and deployment assumptions documented in [Security Model](docs/security.md).
- [x] CI running both the Solidity and Python suites on every push to `main`.

### Planned

- [ ] Multisig or timelocked administrative controls.
- [ ] An arbiter-transfer mechanism, so a lost arbiter key cannot freeze governance; this needs a redesign because `arbiter` is `immutable` today.
- [ ] A separate agent-admission role for Pattern 3.
- [ ] More flexible policy configuration beyond the current per-target function-selector policy.
- [x] Per-target function-selector policy with hard-denied selectors
  (`main` only, unreleased, undeployed).
- [ ] Broader ERC-20 outflow controls covering pre-existing allowances and indirect transferFrom flows.
- [ ] Formal verification of critical execution properties.
- [ ] Improved monitoring guidance.

These are potential future directions, not currently implemented features.

---

## Disclaimer

This repository is an educational reference project. It is not intended for production use or the management of real funds without further development, independent security review, and appropriate operational safeguards.
