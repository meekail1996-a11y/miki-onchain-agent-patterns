# Grant draft — TheDAO Security Fund, ETHSecurity Initiatives

Working draft for https://initiatives.thedao.fund/submit.

> **Stale draft — do not submit without a full rewrite.** Release/test figures below
> were updated to v0.2.1 for accuracy, but the milestones, budget, eligibility and
> submission text have not been revalidated and are not submission-ready.

The current public release is v0.2.1, with 125 Solidity tests in 11 suites and 283 Python tests (historical, v0.2.1). See the README for verification results.

The project deliberately separates **what already exists** from **what the grant would fund**. The requested funding is for independent review, systematic mutation testing, further ERC-20 exposure controls, and administrative key-rotation hardening — not for work already completed.

**Ask:** $15,000, subject to confirmation of reviewer availability, scope, and the fund's eligibility requirements.

## Title

Hardening an executable security reference for AI-agent smart contracts

## One-line summary

The reference is public at `v0.2.1`, and a metered ERC-20 transfer path is
merged on `main`; this grant funds the three gaps the repository
documents about itself — an independent review, a mutation-testing campaign, and key
rotation — plus the second version of that ERC-20 work: allowance exposure, controlled
router support, the migration and revocation tooling, and an independent review of v2.
The point is that the evidence behind the reference stops depending on one author's
judgement.

## Category

Audits & Analysis (secondary: Fuzzing & Testing)

## What already exists

Shipped, tagged, and reproducible from a fresh clone. Nothing in this section is proposed work.

| Component | State |
|---|---|
| Three reference contracts (planner/executor, bounded autonomy, multi-agent arbitration) | Merged, `v0.2.1` |
| Solidity suite | 125 tests in 11 suites at v0.2.1 (historical, v0.2.1), including demo-token coverage |
| Metered ERC-20 transfer path (M3 v1) | Included in `v0.2.1`; 24 tests in `test/TokenControls.t.sol` cover it |
| Sequence-level invariants | 5 invariants, 256 runs, 128,000 handler calls in the recorded run |
| Python EIP-712 signer and digest-parity tests | 7 tests in `tests/test_sign_intent.py` |
| Mutation checks | 5 targeted mutations recorded (14, 6, 8, 1 and 2 failing tests), plus 2 on the invariants; measured locally, not in CI |
| Static analysis | Slither findings with an explicit disposition for each, including the unfixed ones |
| Architecture, threat model, limitations | [`docs/architecture.md`](../architecture.md), [`docs/security.md`](../security.md), [`docs/patterns.md`](../patterns.md) |
| CI | 4 jobs on pushes to `main` and on pull requests: Solidity, Python, release harness, documentation guard |
| Documentation guard | Rejects a test count or a test name in the docs that the suite does not have |

One test runs the same threat — the planner key is stolen, the attacker holds every
signature, the contract holds 5 ETH — against all three patterns and records the outcome as
an assertion: instant loss, loss bounded to one cap per day, or no execution without a
quorum.

## Problem

Teams are wiring LLM agents to on-chain permissions right now, and most of them design the
policy layer by intuition: a daily cap with no defined reset semantics, an allowlist that
is never reviewed, a signing key living in the same process as the model. There is plenty
of material about how to *call* a contract from an agent; there is very little that is
executable about how to *bound* one, and what bounded autonomy does and does not buy you
when the key is stolen.

The reusable knowledge mostly sits in audit reports and post-mortems written for auditors
and priced for teams that already have one.

## What the grant funds

Every item below is a gap the repository names about itself. None of it is built.

### M1 — Independent review of the three contracts ($6,000, 40%)

This is the item that matters most, because today every claim in the repository is
self-assessed. No amount of additional self-testing removes that.

**In scope, stated so the number is defensible.** `contracts/Pattern1_PlannerExecutor.sol`,
`contracts/Pattern2_BoundedAutonomy.sol` and `contracts/Pattern3_MultiAgentArbitration.sol`,
read at the commit the milestone starts from, with `test/SecurityReview.t.sol` supplied to
the reviewer as the map of what is already asserted — the reviewer's job is to find what
those tests miss, not to re-derive them. The review includes the existing ERC-20 v1 metering
implementation and the current ERC-2612 Permit test coverage. The reviewer reads against
the controls the repository claims (domain-separated signatures, nonce rules, allowlist,
native and token daily caps, pause precedence, quorum and arbiter paths) and says where a
claim is weaker than it reads.

**Explicitly out of scope:** the Python signer, the CI workflows, deployment and operational
security, gas, and formal verification. This is one independent reviewer over three files,
**not** a protocol audit, and no milestone in this application should be read as one.

**Definition of done.** The review is delivered when every finding carries one of four
outcomes: fixed in this milestone, fixed in a named later milestone, accepted as a risk with
a written justification added to `docs/security.md`, or rejected as not-a-finding with the
reason stated. A finding closed as "won't fix" without that sentence is an undelivered
finding, and the milestone stays open. The report is published in the repository with the
reviewer's name attached.

If quotes for this exact scope come back higher, the milestone is re-scoped — fewer
contracts, or a narrower question — rather than padded to match a quote.

### M2 — Mutation-testing campaign ($3,000, 20%)

The README records five targeted contract-level mutations, plus two
invariant-focused mutations. These are explicitly described as targeted
checks, not as a systematic mutation-testing campaign. This milestone
funds a reproducible campaign with a defined mutant set and per-mutant
outcomes.

**Fixed count and classes.** At least 30 mutants across at least six classes: delete a
guard, invert a boolean condition, move an inequality boundary (`>` to `>=` and back), drop
a state update, reorder two checks whose ordering is documented (the pause-before-allowlist
order is the known case), and remove an event emission. For each mutant, apply a single-line edit to a scratch copy, run the full suite
(including all five invariant properties), and record whether it was killed — by which
tests and invariant — or survived.

**Deliverable.** The script that applies and reverts each mutant, and a report table with
one row per mutant. Every survivor resolves one of two ways: a new test that kills it, or a
row under a new "mutation survivors" heading in `docs/security.md` stating whether the
mutant is behaviourally equivalent (and why) or a real uncovered behaviour. Survivors left
unexplained do not count as delivered.

**Honest bound.** These are hand-written contract-level mutants; the deliverable is not a
mutation score. A percentage over a chosen mutant list measures the list as much as the
suite, so the report gives the table, not a headline number.

### M3 — ERC-20 exposure: v2, migration tooling and review of v2 ($4,000, 27%)

The repository shipped with a documented gap: `dailySpent` tracks native value only, so a
token movement through an allowlisted target bypassed the native cap. **Version 1 of the
metered path closes one call shape inside that gap, and it is merged to `main`.**
It is evidence of what the author can deliver, not work this milestone charges for.

**What v1 does, at the width of the guarantee.** A token registered with `addMeteredToken`
can be paid only by a direct, standard ERC-20 `transfer` issued by the executor, and the
declared amount is charged against that token's own daily cap before the call is made.
`approve`, `increaseAllowance` and `transferFrom` are refused when they are the
top-level selectors of an Intent passed through `execute`, on any target; a `transfer` on
a token that was never registered is refused; calldata that is not exactly two words is
refused; and a return value that is not a single `true` word is a failure rather than a
success. The bound is on **declared amounts of direct transfers of standard tokens**;
fee-on-transfer and rebasing behaviour, and any movement outside this path, are outside it.
The registry is append-only, and a zero cap stops the metered direct-transfer path
for that token
(`test/SecurityReview.t.sol:test_TokenTransfersAreBoundedByTheirOwnCap` records the shape).

**What v1 does not do, and what this milestone funds.** Three things stay open, and none of
them is claimed as delivered:

- **Allowance exposure.** The executor cannot enumerate or revoke the allowances granted to
  it, and an allowance that already existed when the policy was first relied on can still be
  spent outside any Intent. Today that is a migration prerequisite, not a control.
- **Routers and aggregators.** `transferFrom` is never executed, so the common pull-payment
  shape is not supported at all. Supporting it safely needs an exposure ledger, not a
  selector allowlist.
- **Migration and revocation tooling.** An operator has no supported way to find and revoke
  the allowances an executor has granted, which is exactly the step the guarantee depends on.

**Why v1's shape was chosen, and why it is not the whole answer.** The executor forwards
calldata and does not know what the target does with it, so a token limit cannot simply
increment from `intent.value`. Declared-amount accounting is cheap and honest about its
width; a measured-delta design would see pull payments but makes correctness depend on what
the token does to balances. v1 ships the first, refuses the selector that would make the
second invisible, and leaves the ledger design to v2 rather than implying it is covered.

**Deliverable.** A second version of the metered path with an allowance-exposure ledger and
a documented, tested answer for router-mediated transfers; a migration tool that enumerates
and revokes outstanding allowances; adversarial tests in the same style as v1's 24,
including the two cases that record the current hole
(`test_PreExistingAllowanceIsPulledWithoutAnyExecution` and
`test_IndirectPullDuringExecutionIsNotCharged`); and an independent review of the
newly implemented v2 functionality. The existing v1 implementation is part of M1's
baseline review and is not charged again under M3. The branch this milestone does not
build is written into Future Work rather than implied.

**Why the milestone survived the gap partly closing.** v1 shows the shape of the solution and
its ceiling. v2 is the part that needs the ledger design, the tooling and a second pair of
eyes — which is what a single author cannot produce alone. The $4,000 buys that, not a path
that already exists.

### M4 — Key rotation and administrative hardening ($2,000, 13%)

Rotation is not one problem here, and the milestone is scoped by which key it is:

| Key | Where it is immutable | What it can do | Deliverable |
|---|---|---|---|
| `agentSigner` | `Pattern1`, inherited by patterns 2 and 3 | Authorise every intent | Code and tests |
| `admin` | `Pattern2` | Widen the allowlist, raise the cap, pause | Code and tests |
| `arbiter` | `Pattern3` | Add and remove agents, resolve proposals | Code, or a documented procedure if code would disturb pending proposals |

The Pattern 3 agent set is already mutable through `addAgent` and `removeAgent`; this
milestone does not re-open that, except where rotation changes its interaction with
`agentEpoch` and quorum.

**Required tests for whichever paths ship as code:** an intent signed by the previous
`agentSigner` does not execute after rotation; a queued future nonce — behaviour currently
pinned by `test_QueuedFutureNonceExecutesAfterEarlierIntent` — has its post-rotation
treatment decided explicitly and tested rather than left to fall out of the implementation;
rotation while paused does not strand the contract; and the event trail identifies who
rotated, to what, and on whose authority.

**Arbiter path:** if rotation is delivered as a procedure rather than code, the design
document must argue why — the pending-proposal and reserved-nonce rules (`test_SquattedNonceStallsPipelineUntilArbiterRejects`) are the reason this is not free — and the procedure
must state the order: pause, rotate, confirm, resume, plus what each step guarantees if it
fails halfway.

**Deliverable:** the design document with that ordering, the implementation for at least
`agentSigner` and `admin`, and the tests above. If the honest conclusion is that some key
should be rotated by redeploying and migrating instead, the deliverable is the documented
procedure and the argument for it — the same standard the Risks section already sets.

## Future Work

Recorded here so that a proposal is never mistaken for a shipped capability.

- **Branch 2 — allowance exposure ledger.** Charge an Intent for the lifetime exposure an
  allowance represents, instead of for the transfer that happens inside the call. It is the
  only design that can see a pull, and it is what M3 v2 evaluates. It is not implemented
  today.
- **Router and aggregator support.** Deliberately absent from v1: a router calls
  `transferFrom` from inside its own frame, so the executor observes neither the token nor
  the amount. Adding it means bounding exposure, not allowing a selector.
- **Token-specific authorization mechanisms.** The repository includes targeted tests
  using an OpenZeppelin ERC20Permit mock: one checks that a permit cannot be signed to make
  the executor contract the spender, and another checks the ownership boundary for tokens
  used through the executor. These tests do not establish coverage of every ERC-2612
  implementation, signature-based transfer authorization, or token-specific extension.
  Those mechanisms require separate compatibility and security review; the current tests
  must not be read as a universal guarantee.
- **Non-standard token behaviour.** Fee-on-transfer, rebasing, and tokens that do not return
  a single `true` word remain outside the guarantee. v1 refuses the last category rather than
  tolerating it.
- **Allowance revocation as a contract feature.** Today it is an operational step during
  migration. Making it a control needs a way to enumerate spenders, which the ERC-20
  interface does not offer.

## Why this scope

The reference exists. Asking a fund to pay for it again would be dishonest, and a reviewer
who reads the repository would see that immediately. What a single author cannot produce
alone is exactly what is listed: an outside opinion, a systematic instead of anecdotal
mutation record, the second version of a value path the code bounds for one call shape
today, and a rotation design that trades away `immutable`'s simplicity.

## Evidence a reviewer can rerun

Run these commands against the `v0.2.1` tag (historical release). They require
no private keys or deployment. Expected on that tag: 125 Solidity tests in 11 suites (historical, v0.2.1)
and 283 Python tests (historical, v0.2.1).

```bash
git checkout v0.2.1
git submodule update --init --recursive
forge test                                   # 125 Solidity tests, 11 suites (historical, v0.2.1)
python -m unittest discover -s tests -v      # 283 Python tests (historical, v0.2.1)
```

The current working tree (unreleased, not the v0.2.1 tag) has 241 Solidity
tests in 15 suites and 306 Python tests; do not attribute those counts to
v0.2.1.

The repository's documentation guard is part of CI: a README that quotes a stale test count,
or a document that names a test the suite does not have, fails the build. That guard was
added after the README was found quoting a figure from before the invariant suite.

## What this grant will not claim

- No audit of any third-party protocol, and no claim that these patterns make a specific
  deployment safe.
- No production readiness. The repository says so in `Scope and Guarantees` and repeats it in
  every document.
- No users, integrations, or partnerships: there are none to point at, and inventing them
  would be the fastest way to fail review.
- No claim that M3 v1 protects ERC-20 holdings in general. It bounds one call shape, and the
  allowance and router paths listed under Future Work are open.

## Team

TODO: full name, location, and jurisdiction eligibility. A solo applicant is acceptable for
this size of ask; the point below is what has been shipped.

- GitHub: [@meekail1996-a11y](https://github.com/meekail1996-a11y) — owner and sole author of
  this repository: three pattern contracts and the demo token, 125 Foundry tests in 11 suites (historical, v0.2.1)
  and 283 Python tests at v0.2.1 (historical, v0.2.1), the Python signer, both CI workflows,
  and the documentation set.
- Twelve years running a school. Relevant as evidence of long-horizon delivery and
  documentation discipline, **not** as security experience — remove this line if you would
  rather not include personal background at all.

TODO: wallet address (only on the official form, never in this repository).

## Budget

| Item | Amount | Share |
|---|---|---|
| M1 — Independent review of the three contracts | $6,000 | 40% |
| M2 — Mutation-testing campaign and report | $3,000 | 20% |
| M3 — ERC-20 exposure v2, migration tooling and review of v2 | $4,000 | 27% |
| M4 — Rotation design and admin hardening | $2,000 | 13% |
| **Total** | **$15,000** | |

Payment in ETH to a wallet the applicant controls. The tranche is released after review of
each milestone's diff and test output; a slipped milestone is not paid, and the repository
stays MIT-licensed and public either way.

## Sustainability

The repository is not a product and needs no ongoing revenue: the output is a reference that
stays useful as long as agents hold keys. Maintenance is limited to keeping the Foundry suite
green on new compiler versions, which the existing CI already does.

## Risks and honesty

- This is educational material, not an audit. It will not claim to make any specific
  protocol safe, and the repository states that scope in `Scope and Guarantees`.
- M3 v1's bound covers declared amounts of direct transfers of standard tokens only.
  Fee-on-transfer and rebasing behaviour, an allowance that predates the policy, and
  router-mediated pulls are outside it, and are documented as such rather than claimed as
  solved.
- M4 may conclude that the safest rotation design is "redeploy and migrate"; if so, the
  deliverable is the documented procedure, not new code.
- If a milestone slips, the tranche is not released.

---

## Before submitting

- [ ] Replace every `TODO` (name, location, wallet, jurisdiction).
- [ ] Confirm eligibility for the applicant's jurisdiction and the fund's terms; several
      Ethereum-ecosystem programs exclude sanctioned jurisdictions and require KYC on the
      recipient. Ask info@thedao.fund before spending time on the form.
- [ ] Point the application at the `v0.2.1` tag, not `main`: tags do not move. Note
      the v0.2.0/v0.2.1 `CHANGELOG` sections were added after that tag and are not
      contained in it.
- [ ] Pledge the minimum needed for TheDAO's vote; the platform shows that threshold per
      initiative.
- [ ] Decide whether a second application (Ethereum Foundation ESP, tooling and education)
      is worth writing separately. The same text must not be sent to both: ESP funds public
      tooling, this round funds hardening, and a reviewer who sees one text twice discounts
      both.
