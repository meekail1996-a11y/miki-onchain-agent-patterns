# Base Sepolia Deployment and Agent Evidence

Date: 2026-12-22
Project: On-chain Agent Guard
Repository branch: main
Release tag: v0.2.1 (commit `060290d2081db36f93d6ca12a3468b95a7dc23a2`)
Baseline document merged to main at: de2a313683fbc51cf4c3752c2b4bdd3de8c4c4b8
(this working revision corrects that baseline and is not yet merged)

## 1. Network

- Network: Base Sepolia
- Chain ID: 84532
- RPC: https://sepolia.base.org
- Mainnet deployment: Not performed

## 2. Deployed Contracts

### DemoToken

- Address: [`0x73890C1484DA5a81e199c6Cf63073d360B82c500`](https://sepolia.basescan.org/address/0x73890C1484DA5a81e199c6Cf63073d360B82c500)
- Name: On-chain Agent Guard Demo Token
- Symbol: OAGD
- Decimals: 6
- Total supply: 1,000,000 OAGD
- Deployment transaction:
  [`0xf6fbd6bf2c81da84998b34ebb52bb863295eaf261e086e8f730a3f18d86119fb`](https://sepolia.basescan.org/tx/0xf6fbd6bf2c81da84998b34ebb52bb863295eaf261e086e8f730a3f18d86119fb)

### Pattern2 Executor

- Address: [`0x3D71e4B23DDb2076a839C6B56b8e2157010EbD90`](https://sepolia.basescan.org/address/0x3D71e4B23DDb2076a839C6B56b8e2157010EbD90)
- Deployment transaction:
  [`0x316c8178408ad7ec6cb755f1eaa2a6dd1e05c88bc83d82cf9e9a84232647e881`](https://sepolia.basescan.org/tx/0x316c8178408ad7ec6cb755f1eaa2a6dd1e05c88bc83d82cf9e9a84232647e881)
- Admin: [`0x307D0379045B055e0b1Fe58AFebeE6070559fa0F`](https://sepolia.basescan.org/address/0x307D0379045B055e0b1Fe58AFebeE6070559fa0F)
- Agent signer: [`0xB8A38aa0f8446bA6FF392a9d295a8ec62b65821d`](https://sepolia.basescan.org/address/0xB8A38aa0f8446bA6FF392a9d295a8ec62b65821d)

## 3. On-chain Configuration Transactions

| Operation | Transaction hash |
|---|---|
| Allow DemoToken as target | [`0x5bd1a884fb553226e57be37053c2198e728c5cd649b2142b1e89deb8a2a80eb9`](https://sepolia.basescan.org/tx/0x5bd1a884fb553226e57be37053c2198e728c5cd649b2142b1e89deb8a2a80eb9) |
| Register metered token | [`0x9fe2f4d90f123a4a28c052149d4c3bbda95371d0bd745bcc6ac9a580e5d962a3`](https://sepolia.basescan.org/tx/0x9fe2f4d90f123a4a28c052149d4c3bbda95371d0bd745bcc6ac9a580e5d962a3) |
| Fund executor with 100 OAGD | [`0x7c1e707b55aab2c63301582bbbd3f28e764f6e67de53b5310959cd37e5526ba9`](https://sepolia.basescan.org/tx/0x7c1e707b55aab2c63301582bbbd3f28e764f6e67de53b5310959cd37e5526ba9) |

Verified configuration:

- Executor balance: 100 OAGD
- Token daily cap: 10 OAGD
- Native daily cap: 0 ETH
- DemoToken is an allowed target.
- DemoToken is registered as a metered token.
- Admin and agent signer match the expected addresses.

## 3.1 Independent Re-verification

A subsequent read-only RPC verification was performed on Base Sepolia.

- Verification block: 67851593
- Chain ID: 84532
- DemoToken runtime code length: 3572 hex characters
- Pattern2 runtime code length: 13590 hex characters
- Admin: 0x307D0379045B055e0b1Fe58AFebeE6070559fa0F
- Agent signer: 0xB8A38aa0f8446bA6FF392a9d295a8ec62b65821d
- Executor token balance: 100000000 base units (100 OAGD)
- Token daily cap: 10000000 base units (10 OAGD)
- Target allowed: true
- Token metered: true

All queried values matched the expected deployment configuration.

## 4. Runtime Identity Pins

- Executor runtime code hash:
  `0x3cf4718154878fcf819706de202139dc5776d324f20afe9e83a0262e2474fb0d`
- Token runtime code hash:
  `0x1c26969753af954d5404fa6710707023e5d35eb1b1dc93cd1509c6fc08f6cce6`

Expected identity:

- Chain ID: 84532
- Expected admin: Wallet A
- Expected agent signer: Wallet B
- Proxy allowance: false

The identity checks recognize EIP-1967 implementation/beacon slots and EIP-1167 minimal proxies. They do not claim universal detection of every custom proxy or clone.

## 5. Read-only Agent Execution

Command:

```powershell
python -m agent.main
```

Recorded result:

- Mode: `DRY_RUN`
- Chain ID: 84532
- Snapshot block: 67846864
- Approved: true
- Proposed transfer: 1 OAGD
- Executor balance: 100 OAGD
- Daily cap: 10 OAGD
- Spent before evaluation: 0 OAGD
- Remaining cap after proposal: 9 OAGD
- Policy paused: false
- Target allowed: true
- Token metered: true
- Transaction sent: false
- Signature created: false
- Evaluation reasons: none

Approval means the proposal passed policy evaluation. It does not mean a token transfer was executed.

## 6. Local Evidence Artifacts

The run generated:

- A JSON report under `agent/reports/`
- A SQLite journal at `agent/data/agent.db`

These generated local files are intentionally excluded from Git.

The JSON report stores the full dry-run result. The SQLite journal stores the policy evaluation record.

## 7. Snapshot Consistency

The Agent reads contract state using a common snapshot block identifier.

Before writing the journal and report, it checks that the snapshot block hash still matches the canonical hash returned by the RPC.

This detects a block that is no longer canonical at the time of the final check. It cannot prevent a reorganization immediately after that check.

## 8. Scope and Limitations

This evidence demonstrates:

- Deployment and configuration of DemoToken and Pattern2 on Base Sepolia.
- Independent read-back of important on-chain values.
- Runtime bytecode identity pinning.
- A successful read-only policy evaluation using live testnet state.
- JSON reporting and SQLite journaling.

This evidence does not demonstrate:

- Mainnet readiness or production deployment.
- Agent signing or transaction submission.
- Execution of a real ERC-20 transfer by the Agent.
- Universal proxy detection.
- Protection against every possible token, router, relayer, or external-contract behavior.

Pattern2's pause mechanism does not revoke pre-existing token allowances. Previously granted allowances may remain usable by their approved spenders while the executor is paused.

## 9. Reproducibility

Relevant files:

- `script/DeployBaseSepolia.s.sol`
- `agent/config/agent.json`
- `agent/main.py`
- `agent/agent/chain_reader.py`
- `agent/agent/identity.py`
- `agent/agent/policy_engine.py`

Keep `dry_run` set to `true`.

---

**Planner proposes. Executor enforces.**

## 10. Subsequent Read-only Verification — 2026-12-09

A further read-only Agent execution was completed against Base Sepolia.

Run:
`python -m agent.main`

Verified execution details:

- Network: Base Sepolia
- Chain ID: 84532
- Snapshot block: 69583142
- Snapshot block hash: `0x13707951327ac1553eb5049d88124c3f2b2928f51d90fd6f7209fb81c53ec403`
- Mode: `DRY_RUN`
- Proposed transfer: 1 OAGD (1,000,000 base units)
- Evaluation approved: true
- Evaluation reasons: none
- Executor token balance: 100 OAGD
- Token daily cap: 10 OAGD
- Spent before evaluation: 0 OAGD
- Remaining cap before proposal: 10 OAGD
- Remaining cap after proposal: 9 OAGD
- Policy paused: false
- Target allowed: true
- Token metered: true
- Transaction sent: false
- Signature created: false

The approval represents a successful policy evaluation only. No token transfer was executed, and on-chain spending was not changed by this dry-run.

### Optional CoinMarketCap Reporting Context

The Agent supports optional BTC and ETH market context in its JSON report.

For this execution:

- Provider: CoinMarketCap
- Status: `disabled`
- Reason: `api_key_not_configured`
- Quotes: none

No CoinMarketCap data was used in the policy evaluation or execution decision. The OAGD token was not assigned a market price.

The optional market context is report-only. If the provider is unavailable, the Agent records an unavailable status rather than using market data to change policy decisions.

### Generated Local Report

- Report: `agent/reports/report_20261209_174846_092530.json`
- The report records the network snapshot, policy, proposal, evaluation, and market context.
- Local report and SQLite journal files remain excluded from Git.

This run provides additional evidence of a successful live-testnet policy evaluation and report generation. It does not demonstrate transaction signing, transaction submission, or actual token execution.

## 11. Fresh Read-only Verification — 2026-12-22 (v0.2.1)

Release state at verification time:

- tag `v0.2.1`: commit `060290d2081db36f93d6ca12a3468b95a7dc23a2`; an earlier
  version of this evidence document was subsequently merged to `main` at
  `de2a313683fbc51cf4c3752c2b4bdd3de8c4c4b8` (the baseline this working
  revision corrects; this revision itself is not yet merged)
  (https://github.com/meekail1996-a11y/miki-onchain-agent-patterns/releases/tag/v0.2.1)
- Token Bucket PR #2 remains open, draft and unmerged; it is not part of v0.2.1.

A read-only RPC verification was performed against Base Sepolia
(chain ID 84532) at block 75055564
(block hash `0xfcba0521566d0102d5c5b37efffa1dae84fc98cbb9010b691e742dfe8b96f52b`).
No transaction was sent and nothing was signed.

Verified values, all matching the expected deployment configuration:

- DemoToken: [`0x73890C1484DA5a81e199c6Cf63073d360B82c500`](https://sepolia.basescan.org/address/0x73890C1484DA5a81e199c6Cf63073d360B82c500), symbol OAGD, 6 decimals
- Pattern2 Executor: [`0x3D71e4B23DDb2076a839C6B56b8e2157010EbD90`](https://sepolia.basescan.org/address/0x3D71e4B23DDb2076a839C6B56b8e2157010EbD90)
- Admin: [`0x307D0379045B055e0b1Fe58AFebeE6070559fa0F`](https://sepolia.basescan.org/address/0x307D0379045B055e0b1Fe58AFebeE6070559fa0F)
- Agent signer: [`0xB8A38aa0f8446bA6FF392a9d295a8ec62b65821d`](https://sepolia.basescan.org/address/0xB8A38aa0f8446bA6FF392a9d295a8ec62b65821d)
- Executor token balance: 100000000 base units (100 OAGD)
- Token daily cap: 10000000 base units (10 OAGD); token spent today: 0
- Native daily cap: 0; native daily spent: 0
- Policy paused: false
- DemoToken allowed target: true; metered token known: true
- Executor nonce: 0
- Runtime code hashes match the pins in section 4.

At the time of this 2026-12-22 verification, no real attributed
transaction, successful on-chain `execute()`, or on-chain rejection had
been recorded yet; see section 12 for the later recorded proof pair.
The system remains an unaudited Base Sepolia
demonstration, not production-ready and not intended for real funds.

## 12. Cap Enforcement Proof Pair — 2026-12-24 (recorded)

Two signed Intents were submitted to the deployed Pattern2 Executor on
Base Sepolia on 2026-12-24, after the verification in section 11. Values
below are from the project's recorded evidence logs, not from a fresh
independent check in this revision. Live explorer verification: NOT VERIFIED.

### Rejected intent (above cap)

- Amount: 11 OAGD (daily cap: 10 OAGD)
- Transaction: [`0xb25a63f9c251fd25604497fa40f20f1dce9e0e31fa27ea46aa0f6b75a16f804a`](https://sepolia.basescan.org/tx/0xb25a63f9c251fd25604497fa40f20f1dce9e0e31fa27ea46aa0f6b75a16f804a)
- Block: 76058047
- Status: 0 (reverted)
- Recorded revert reason: `TokenCapExceeded` (replayed with `eth_call` at
  the parent block in the recorded log)
- Recorded post-state (checked at block 76058202 in the recorded log):
  executor balance 100 OAGD, executor nonce 0, daily spend 0. Independent
  live verification of this post-state: NOT VERIFIED.

### Executed intent (within cap)

- Amount: 1 OAGD
- Transaction: [`0x18e0340c60d52dc3bc8b0d37b581da90dcef44c6a044e7921597a81fb78327e7`](https://sepolia.basescan.org/tx/0x18e0340c60d52dc3bc8b0d37b581da90dcef44c6a044e7921597a81fb78327e7)
- Block: 76060355
- Status: 1 (success)
- Recorded executor balance after: 99 OAGD
- Recorded daily spend after: 1 of 10 OAGD
- Recorded executor nonce after: 1

### Scope of this proof

- Testnet only (Base Sepolia, chain ID 84532); no real funds.
- The contracts are unaudited; this is not production evidence.
- The deployed executor predates the selector policy that exists on
  `main`; this proof says nothing about selector-policy behavior.
- Neither transaction carried an ERC-8021 attribution suffix in the
  recorded logs; attributed transactions remain 0.
- These transactions demonstrate execution and cap enforcement by the deployed Executor; they do not demonstrate transaction signing, submission, or broadcasting by the Agent. The Agent remains read-only ("dry_run").

**Planner proposes. Executor enforces.**
