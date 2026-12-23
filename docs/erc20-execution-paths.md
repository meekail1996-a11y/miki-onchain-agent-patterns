# ERC-20 and intermediary execution paths in Pattern 2

This document maps every common way tokens can move out of, into, or be
authorized from a `Pattern2_BoundedAutonomy` executor, and states exactly which
of those movements the contract accounts for. It describes the code as it is,
not a roadmap. The short version:

> Pattern 2 meters **one call shape** — a direct ERC-20 `transfer` on a
> registered token. Every other top-level call is **default-denied**: it runs
> only if the admin explicitly granted that exact `(target, selector)` pair,
> and known allowance/batch/authorization selectors are **hard-denied**
> (non-grantable even by the admin). A granted generic call is charged only
> its native `intent.value`; effects outside `execute` are charged to nothing. The per-token daily cap is
> therefore a bound on **declared direct transfers**, not a bound on the
> executor's total economic outflow of that token.

## How `execute` routes a call

`Pattern2_BoundedAutonomy.execute` applies, in order:

1. `paused` → revert `ContractPaused`.
2. `allowedTargets[intent.target]` is false → revert `TargetNotAllowed`.
3. Hard-denied selector (see list below) → revert `SelectorNotAllowed`,
   regardless of any grant; the admin cannot grant it (`SelectorHardDenied`).
4. Selector routing: the four token selectors go to the **metered path**
   (only `transfer` can succeed there). Any other selector — including empty
   calldata (native transfer, `NATIVE_SELECTOR` grant) — runs only with an
   explicit `allowedSelectors[target][selector]` grant, else
   `SelectorNotAllowed`; malformed 1–3 byte calldata is rejected. A granted
   generic call charges the native cap `intent.value` only.

The four metered-path selectors:

| Selector | Signature | Metered-path result |
|---|---|---|
| `0xa9059cbb` | `transfer(address,uint256)` | Accepted only under the conditions in the next section |
| `0x095ea7b3` | `approve(address,uint256)` | Always reverts `TokenCallForbidden` |
| `0x39509351` | `increaseAllowance(address,uint256)` | Always reverts `TokenCallForbidden` |
| `0x23b872dd` | `transferFrom(address,address,uint256)` | Always reverts `TokenCallForbidden` |

Routing is by selector alone, on **any** allowlisted target. A non-token
contract that happens to expose a function with one of these selectors is
treated as a token call: `approve`/`increaseAllowance`/`transferFrom` shapes
revert, and a `transfer` shape on an unregistered target reverts
`TokenNotRegistered`. A selector collision closes the call; it never opens a
generic path. The converse limit: a **granted** ordinary selector can still have nested
economic effects the caps do not observe (see matrix). Ungranted selectors
never execute.

## The matrix

"Charged" means counted against a cap before the call. "Native cap" is
`spendingCapPerDay`/`dailySpent`; "token cap" is
`tokenCapPerDay[token]`/`tokenSpentToday[token]`.

| Path (top-level Intent calldata unless noted) | Selector | Current behavior in Pattern 2 | Accounting |
|---|---|---|---|
| ERC-20 `transfer(to, amount)` on a **registered** token | `0xa9059cbb` | Metered path. Requires `intent.value == 0`, exactly 68 bytes of calldata, valid deadline/nonce/signature. Charges `amount`, then calls the token and requires return data of exactly one word equal to `1` (`true`), else `TokenTransferFailed` and the whole transaction (including the charge and nonce) reverts. | **Token cap**, by declared `amount`. Native cap untouched. |
| ERC-20 `transfer` on an allowlisted but **unregistered** token | `0xa9059cbb` | Reverts `TokenNotRegistered`. There is no generic fallback for this selector. | Nothing moves. |
| ERC-20 `approve(spender, amount)` | `0x095ea7b3` | Reverts `TokenCallForbidden` on any allowlisted target, registered or not, whatever `intent.value` is. No allowance is created through `execute`. | Nothing moves; no allowance exists afterwards. |
| ERC-20 `increaseAllowance(spender, added)` | `0x39509351` | Same: reverts `TokenCallForbidden`. | Nothing moves. |
| ERC-20 `decreaseAllowance(spender, subtracted)` | `0xa457c2d7` | **Hard-denied** (non-grantable). Reverts `SelectorNotAllowed`. | Nothing moves. |
| ERC-20 `transferFrom(from, to, amount)` as Intent calldata | `0x23b872dd` | Reverts `TokenCallForbidden`, even if `from` is a third party who approved the executor. The executor cannot pull anyone's tokens directly. | Nothing moves. |
| ERC-2612 `permit(owner, spender, value, deadline, v, r, s)` | `0xd505accf` | **Hard-denied** (ERC-2612 and DAI-style permit selectors, non-grantable). Reverts `SelectorNotAllowed`; no allowance is created or relayed through `execute`. | Nothing moves through `execute`. |
| ERC-721/1155 `setApprovalForAll(operator, approved)` | `0xa22cb465` | **Hard-denied** (non-grantable). Reverts `SelectorNotAllowed`; no operator grant is created through `execute`. Pre-existing operator grants remain outside `execute`. | Nothing moves through `execute`. |
| ERC-721 `safeTransferFrom(from, to, tokenId[, data])` | `0x42842e0e`, `0xb88d4fde` | **Hard-denied** (both overloads, non-grantable). Reverts `SelectorNotAllowed`. | Nothing moves through `execute`. |
| ERC-1155 `safeTransferFrom` / `safeBatchTransferFrom` | `0xf242432a`, `0x2eb2c2d6` | **Hard-denied** (both selectors, non-grantable). Reverts `SelectorNotAllowed`. | Nothing moves through `execute`. |
| WETH `withdraw(amount)` | `0x2e1a7d4d` | **Default-denied** — runs only if admin granted this exact `(target, selector)`; if granted, generic call, even if WETH is a registered metered token (registration only affects the `transfer` selector). Generic call: burns the executor's WETH and sends the ETH to the executor itself. | Neither cap is charged for the unwrap. The ETH then sits in the executor; sending it onward is a generic call charged to the **native** cap, whose denomination and size are unrelated to the token cap. Unwrapping more than the token cap is possible in one call. |
| WETH `deposit()` | `0xd0e30db0` | **Default-denied** — only with explicit grant; if granted, generic payable call; mints WETH to the executor. | Native cap charged `intent.value`, which is the amount wrapped. |
| ERC-4626 `deposit(assets, receiver)` / `mint(shares, receiver)` | `0x6e553f65`, `0x94bf804d` | **Default-denied** — only with explicit `(target, selector)` grant; if granted, generic call to the vault. The vault pulls the underlying asset from the executor with `transferFrom`, which requires a pre-existing allowance from the executor to the vault (one cannot be created through `execute`, see `approve` above). Shares go to `receiver`, which need not be the executor. | Native cap on `intent.value` only. The underlying outflow is **not** charged to that asset's token cap, even if the asset is registered; shares minted to a third party are an uncharged economic outflow. |
| ERC-4626 `withdraw(assets, receiver, owner)` / `redeem(shares, receiver, owner)` | `0xb460af94`, `0xba087652` | **Default-denied** — runs only if admin granted this exact `(target, selector)`; if granted, generic call, even if the vault share token is registered as a metered token — registration meters only its `transfer` selector. With `owner == executor` and the executor as caller, no allowance is needed; underlying is sent to an arbitrary `receiver`. | Native cap on `intent.value` only. Neither the share burn nor the underlying payout is charged to any token cap. |
| ERC-777 `send(to, amount, data)` | `0x9bd9bbc6` | **Hard-denied** (non-grantable). Reverts `SelectorNotAllowed`; the metered `transfer` path is the only direct token exit. | Nothing moves through `execute`. |
| ERC-777 `authorizeOperator(operator)` / `operatorSend(...)` | `0x959b8c3f`, `0x62ad1b83` | **Hard-denied** (`authorizeOperator` and `operatorSend`, non-grantable). Reverts `SelectorNotAllowed`. Pre-existing operator rights remain outside `execute`. | Nothing moves through `execute`. |
| **Intermediary contract** (router, aggregator, vault, Permit2-style spender, any allowlisted contract) | any non-metered selector | **Default-denied**: only an explicitly granted `(target, selector)` runs; batch/multicall/`execute`/`forward` selectors are hard-denied. If granted, generic call. Inside its own frame the intermediary can do anything its code does, including calling `transferFrom(executor, ...)` on a token if it holds a pre-existing allowance, exercising an ERC-721/1155 operator grant, an ERC-777 operator right, or a Permit2 allowance. The executor observes only the outer call's success bit. | Native cap on the outer `intent.value` only. Token movement inside the call is **not** charged to the token cap, however large. Gross outflow and net loss can also differ (out-and-back within one call). |
| **Pre-existing allowance** spent directly by the spender — no Intent at all | n/a (not through `execute`) | The token contract enforces only the allowance. Pattern 2 is not involved: pause, allowlist, caps, nonce, and signature are all bypassed because `execute` is never called. This includes allowances granted before the policy was relied on, and any allowance created by a mechanism outside `execute`. | **Neither cap.** Not observed, not charged, not blocked by `emergencyStop`. Revoking such allowances on the token itself is a migration prerequisite, not an in-contract guarantee. |
| Metered `transfer` **to** an intermediary, which then forwards | `0xa9059cbb` | The first hop is a normal metered transfer and is charged. Once the intermediary owns the tokens, its onward movement is its own business and outside Pattern 2. | Token cap charged once, for the declared first-hop amount. |
| Token hooks / callbacks during a metered `transfer` (e.g. ERC-777/1363-style recipient hooks on a token that also answers `transfer`) | `0xa9059cbb` | The charge is recorded before the token call and `execute` is `nonReentrant`, so a hook cannot re-enter `execute`. A hook can still spend a pre-existing allowance or exercise operator rights directly against the token, because those paths never touch `execute`. | Declared transfer amount charged; any hook-driven movement is uncharged. |

## Selector analysis vs economic effect

The control is **syntactic**: Pattern 2 classifies calldata by its first four
bytes and by target address. It does not measure balance deltas, does not
inspect nested calls, and does not know what a generic call will do. Three
consequences follow.

1. **Same economic effect, different selector, different treatment.** Moving
   100 units of a registered token out of the executor is capped if done with
   `transfer`, refused if attempted with `approve` + a later pull or with
   top-level `transferFrom`, and hard-denied if attempted with ERC-777 `send`; uncapped only via a
   **granted** selector with nested effects (e.g. ERC-4626 `redeem`, WETH
   `withdraw`) or an intermediary pulling under a pre-existing allowance. The guarantee attaches to the call shape, not to
   the asset movement.
2. **Known authorization selectors are hard-denied.** `approve`,
   `increaseAllowance`, `decreaseAllowance`, `transferFrom`, `permit`
   (ERC-2612 and DAI-style), `setApprovalForAll`, `authorizeOperator`,
   `operatorSend`, `safeTransferFrom` (ERC-721/1155), `transferAndCall`,
   ERC-777 `send`, and batch/multicall/`execute`/`forward` selectors can
   never be granted. Unknown equivalent selectors are **not guaranteed**
   covered; they are default-denied until an admin grants them. Allowlisting a contract
   therefore trusts every function on it except the four metered selectors —
   the allowlist is an address decision, not a function decision.
3. **Declared amount, not balance delta.** On the metered path the charge is
   the `amount` decoded from calldata, recorded before the call. Fee-on-transfer
   tokens deliver less than declared; rebasing tokens change balances with no
   call at all; a transfer to the executor itself is charged gross despite zero
   net movement. Tokens whose `transfer` does not return exactly one `true`
   word (including no-return tokens) are refused with `TokenTransferFailed`
   rather than tolerated.

## What is actually guaranteed

For a signed Intent submitted to `Pattern2_BoundedAutonomy.execute`, assuming
the admin configured the allowlist and registry correctly:

- While `paused`, no Intent executes on either path. (Pause does not revoke
  allowances, operator grants, or outstanding signatures.)
- The Intent's target must be allowlisted and, for generic calls, the exact
  `(target, selector)` must be granted at execution time (default-deny);
  hard-denied selectors never execute.
- A direct `transfer` on a registered token is charged its declared amount
  against that token's per-calendar-day (UTC) cap before the call, and reverts
  if it would exceed the cap. Spending the full cap just before UTC midnight
  and again just after permits up to twice the cap within seconds; idle days
  do not accumulate.
- Hard-denied selectors (allowance, permit, operator, safe-transfer, batch/
  multicall family — full list in `_isHardDeniedSelector`) revert and cannot
  be granted even by the admin.
- Generic calls are charged `intent.value` against the native daily cap.
- Each Intent nonce is consumed at most once, and the EIP-712 signature binds
  target, value, calldata, nonce, and deadline to this contract and chain.

## What is not guaranteed

- **Total token outflow per day.** Pre-existing allowances/operator grants,
  and nested effects of a granted selector (intermediary pulls, ERC-4626
  flows, WETH unwrap), can move more than the token cap uncharged. The token
  cap bounds direct declared `transfer`s only — not total asset movement.
- **Unknown equivalent selectors** and proxy implementation changes: a grant
  binds `(target, selector)`, not code identity; an upgraded proxy can change
  what a granted selector does.
- **Safety of a granted selector.** Its nested calls are unobserved; bounded
  only by the native cap on `intent.value` and pre-existing allowances.
- **Allowance hygiene.** The executor cannot enumerate or revoke allowances
  granted from its address. Zeroing a token cap (`setTokenCap(token, 0)`)
  stops the metered `transfer` path for that token; it does not revoke
  allowances, operator grants, or any path in the matrix above.
- **Non-standard tokens.** Fee-on-transfer, rebasing, hook-heavy, pausable,
  blacklist, or upgradeable tokens keep their own semantics; the metered path
  additionally refuses non-`true` return shapes. Standard ERC-2612 `permit`
  cannot authorize the executor's balance (no ERC-1271), but alternative
  permit/authorization schemes need their own review.
- **Admin and signer trust.** The admin is a single immutable address that
  controls pause, allowlist, and caps; a compromised agent signer can sign any
  Intent the policy admits, including generic calls to allowlisted targets.

Operationally: before relying on a token cap, revoke pre-existing allowances
from the executor address on that token, grant only selectors whose nested effects you accept, and treat granted
4626/WETH/intermediary selectors as unmetered — registration meters only
the `transfer` selector. Fee-on-transfer/rebasing tokens: the meter charges
the declared amount, not the balance delta.

## Tests that pin this behavior

In `test/TokenControls.t.sol`: `test_ApproveOnMeteredTokenReverts`,
`test_IncreaseAllowanceOnMeteredTokenReverts`,
`test_TransferFromOnMeteredTokenReverts`,
`test_TransferOfUnregisteredTokenReverts`,
`test_MeteredTransferChargesDeclaredAmount`,
`test_OverCapTokenTransferRevertsAndRollsBack`,
`test_MalformedTokenCallReverts`, and the three return-shape tests.

In `test/SecurityReview.t.sol`:
`test_ApproveIsRefusedAndCreatesNoAllowance`,
`test_PreExistingAllowanceIsPulledWithoutAnyExecution`,
`test_PreExistingAllowanceCanBePulledWhileExecutorIsPaused`,
`test_IndirectPullDuringExecutionIsNotCharged`,
`test_OutAndBackLeavesTenUnitLossWithinOneExecution`,
`test_ExecutorDoesNotImplementERC1271`,
`test_PermitCannotBeSignedForExecutorContract`, and
`test_PermitThroughExecutorOnlyAuthorizesEOBOwnedTokens`.

Hard-deny and default-deny behavior is pinned by `test/SelectorPolicy.t.sol`,
`test/SelectorPolicyAdversarial.t.sol`, `test/Mission62Hardening.t.sol` and
`test/IndirectAssetPaths.t.sol` (including the 500-token multicall attack).
WETH/ERC-4626 granted-selector rows follow from generic-call semantics and
are documented limits, not tested guarantees.

## Hard-denied selectors (summary)

Batch/delegatecall-style and authorization selectors are non-grantable, even
by the admin (`SelectorHardDenied`): multicall variants, Multicall3
aggregate family, `batch`/`batchCall`, generic `execute`/`forward`, ERC-2612
and DAI-style `permit`, `safeTransferFrom`, `transferAndCall`,
`authorizeOperator`, and ERC-777 `send`/`operatorSend`. Executing any of
them reverts `SelectorNotAllowed`. This cannot enumerate unknown equivalent
selectors on arbitrary contracts: the guarantee remains default-deny plus
these known dangerous surfaces, and a granted ordinary selector can still
have nested economic effects outside the caps. Pre-existing allowances
remain outside executor control, including while paused.
