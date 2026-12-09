# Pattern 2 Token Bucket design

Status: implementation in progress on `feature/token-bucket-caps`. This is a new,
unaudited contract and is not the deployed Base Sepolia Pattern 2 contract.

## Configuration vocabulary

Each asset has three independent limits:

- `capacity`: the maximum balance of execution credit that can be stored in its bucket.
- `ratePerDay`: the amount of credit replenished over 24 hours, at a constant linear rate.
- `perTxCap`: the maximum amount that one execution may spend.

Native currency and every registered ERC-20 token have independent configurations and
independent buckets. They are never added together.

The configuration validator requires:

- `capacity > 0`
- `ratePerDay > 0`
- `capacity <= ratePerDay`
- `perTxCap > 0`
- `perTxCap <= capacity`

A suggested policy when the product owner starts from a reference daily amount `D` is
`capacity = D / 4`, `ratePerDay = D`, with `perTxCap` selected at or below capacity.
The values are configuration choices, not hard-coded defaults.

## What the bucket guarantees

The bucket starts full. Spending decreases `available`; time replenishes it linearly at
`ratePerDay / 1 days`, up to `capacity`. The contract uses fixed storage per asset:
there is no transaction-history array or iteration over prior spends.

For any 24-hour interval, the standard Token Bucket bound is:

`maximum spend <= capacity + ratePerDay`

For the suggested `capacity = D / 4` and `ratePerDay = D`, this is `1.25 * D`.
This is **not** a hard maximum-spend guarantee over every rolling 24-hour window.
The separate `perTxCap` limits the size of one burst; `capacity` limits the total
immediately available burst; `ratePerDay` limits the sustained replenishment rate.

This is a Token Bucket rate-and-burst policy, not a calendar-day cap and not a promise
that no arbitrary 24-hour period can exceed a particular daily amount.

## Rounding and timestamp accounting

- Replenished credit is rounded down using full-precision `Math.mulDiv`.
- If no whole unit is replenished, `lastUpdate` is not advanced. Fractional elapsed time
  remains available to the next call.
- When credit is replenished without filling the bucket, `lastUpdate` advances by the
  time needed to produce those whole units, rounded up. Rounding time up prevents the
  same fractional interval from being credited twice; it can only delay credit slightly.
- When the bucket reaches capacity, `lastUpdate` is set to the current timestamp so
  elapsed time beyond a full bucket does not accumulate.
- On a configuration change, the old configuration is first accrued, available credit is
  clamped to the new capacity, and the time baseline is reset to the update timestamp.

## Execution and reentrancy

The execution path checks the per-transaction limit, refills the relevant bucket, checks
available credit, and deducts credit before an external call. The entry point is protected
by OpenZeppelin `ReentrancyGuard`. A failed external call reverts the entire transaction,
including the bucket deduction and nonce update.

The read methods `remainingNative()` and `remainingToken(address)` preview the same
linear refill without modifying state. They are intended as the source for demo/UI values.

## Allowance threat boundary

The executor blocks direct `approve`, `increaseAllowance`, and `transferFrom` calls
through its metered-token execution path. This does not revoke or detect an allowance that
already exists, nor does it stop a spender from using a pre-existing allowance directly
against the token contract. That transfer bypasses the executor, its bucket, its pause
switch, and its nonce accounting.

Deployment policy: the executor should itself hold the assets being controlled, and users
must not approve the executor to spend assets from their own wallets. Before relying on
this policy for an existing executor address, outstanding allowances must be independently
enumerated and revoked where possible. This contract cannot perform that migration check
on-chain.

## Audit and deployment status

The existing Auron PDF in this repository is a separate review artifact for an earlier
codebase snapshot. Its exact reviewed source commit is **not yet verified from the report
metadata in the repository documentation**; do not infer that this new contract or this
branch was included. Record the report's exact reviewed commit here only after verifying
it against the report itself.

The new `Pattern2_TokenBucket` implementation on `feature/token-bucket-caps` has not
been independently audited. It is not deployed, is not an upgrade to the existing
Base Sepolia executor, and must not be described as covered by the earlier review.
A fresh review is required for this implementation before production use.
