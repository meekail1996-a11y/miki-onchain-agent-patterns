"""The advisory half of "Planner proposes. Executor enforces."

A field the engine did not receive is never replaced by a default: a missing
`paused` is not `paused: false`, and an absent `daily_cap` is not an unlimited
cap. A malformed policy is a `ValueError`, which the scheduler treats as fatal.
"""

REQUIRED_POLICY_FIELDS = (
    "paused",
    "allowed",
    "metered",
    "current_day",
    "last_reset_day",
    "spent_today",
    "daily_cap",
)

BOOLEAN_POLICY_FIELDS = ("paused", "allowed", "metered")
INTEGER_POLICY_FIELDS = ("current_day", "last_reset_day", "spent_today", "daily_cap")


class PolicyEngine:
    @staticmethod
    def _validate_policy(policy):
        """Raise unless every field the decision needs is present and typed."""

        if not isinstance(policy, dict):
            raise ValueError("policy must be a mapping of executor state")

        missing = [
            name for name in REQUIRED_POLICY_FIELDS if policy.get(name) is None
        ]

        if missing:
            raise ValueError(
                "policy is missing required field(s): " + ", ".join(missing)
            )

        for name in BOOLEAN_POLICY_FIELDS:
            if not isinstance(policy[name], bool):
                raise ValueError(f"policy field {name} must be a boolean")

        for name in INTEGER_POLICY_FIELDS:
            value = policy[name]

            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"policy field {name} must be an integer")

            if value < 0:
                raise ValueError(f"policy field {name} must not be negative")

    @staticmethod
    def _validate_balance(balance):
        """Return the executor's token balance as a base-unit `int`, or raise.

        A balance that could not be read is not a sufficient balance. `None` (the
        value is missing), a boolean, a float, or a numeric string is refused, so
        a caller cannot fall through to an approval by leaving the value out. The
        number is used exactly as the contract returned it: no decimals are
        guessed, and nothing is converted to or from floating point.
        """

        if isinstance(balance, bool) or not isinstance(balance, int):
            raise ValueError(
                "executor token balance must be an integer in base units, "
                f"got {balance!r}"
            )

        if balance < 0:
            raise ValueError(
                f"executor token balance must not be negative, got {balance!r}"
            )

        return balance

    def evaluate_transfer(
        self, policy: dict, amount: int, balance: int
    ) -> dict:
        """Decide one transfer against the executor policy *and* its balance.

        `balance` is the executor's token balance in base units, read at the same
        pinned block as `policy`. It is a required argument on purpose: a cycle
        that did not read a balance cannot reach an approval.
        """

        self._validate_policy(policy)
        balance = self._validate_balance(balance)

        reasons = []

        if policy["paused"]:
            reasons.append("Executor is paused")

        if not policy["allowed"]:
            reasons.append("Token is not an allowed target")

        if not policy["metered"]:
            reasons.append("Token is not registered for metering")

        if amount <= 0:
            reasons.append("Transfer amount must be positive")

        # Equality is a sufficiency: a transfer of exactly the whole balance is
        # still valid. Only a strictly smaller balance is a rejection.
        if balance < amount:
            reasons.append(
                "Insufficient token balance: "
                f"{balance} available, {amount} requested (base units)"
            )

        current_day = policy["current_day"]
        last_reset_day = policy["last_reset_day"]

        effective_spent = (
            0 if current_day > last_reset_day
            else policy["spent_today"]
        )

        daily_cap = policy["daily_cap"]
        remaining = max(0, daily_cap - effective_spent)

        if amount > remaining:
            reasons.append("Daily token spending cap exceeded")

        return {
            "approved": not reasons,
            "amount": amount,
            "executor_balance": balance,
            "balance_sufficient": balance >= amount,
            "balance_shortfall": max(0, amount - balance),
            "daily_cap": daily_cap,
            "effective_spent": effective_spent,
            "remaining_before": remaining,
            "remaining_after": max(0, remaining - amount),
            "reasons": reasons,
        }
