import re
from dataclasses import dataclass


_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
UINT256_MAX = (1 << 256) - 1


@dataclass(frozen=True)
class TransferRequest:
    agent_id: str
    request_id: str
    recipient: str
    amount: int


class AgentAdapter:
    """
    Validates transfer proposals received from an external Python agent.

    This adapter does not connect to a wallet, sign transactions,
    broadcast transactions, or make policy decisions.
    """

    REQUIRED_FIELDS = frozenset({
        "agent_id",
        "request_id",
        "recipient",
        "amount",
    })

    def __init__(self, address_normalizer):
        if not callable(address_normalizer):
            raise TypeError("address_normalizer must be callable")

        self._normalize_address = address_normalizer

    @staticmethod
    def _validate_identifier(value, field_name):
        if not isinstance(value, str):
            raise ValueError(f"{field_name} must be a string")

        if not _REQUEST_ID_PATTERN.fullmatch(value):
            raise ValueError(f"{field_name} has an invalid format")

        return value

    @staticmethod
    def _parse_amount(value):
        if isinstance(value, bool):
            raise ValueError("amount must be a positive uint256")

        if isinstance(value, int):
            amount = value
        elif isinstance(value, str) and value.isascii() and value.isdigit():
            amount = int(value)
        else:
            raise ValueError("amount must be a positive uint256")

        if amount <= 0 or amount > UINT256_MAX:
            raise ValueError("amount must be a positive uint256")

        return amount

    def parse(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("request must be a dictionary")

        supplied_fields = set(payload)
        missing = self.REQUIRED_FIELDS - supplied_fields
        unexpected = supplied_fields - self.REQUIRED_FIELDS

        if missing:
            raise ValueError(
                "request is missing required fields: "
                + ", ".join(sorted(missing))
            )

        if unexpected:
            raise ValueError(
                "request contains unexpected fields: "
                + ", ".join(sorted(unexpected))
            )

        agent_id = self._validate_identifier(
            payload["agent_id"], "agent_id"
        )
        request_id = self._validate_identifier(
            payload["request_id"], "request_id"
        )
        recipient = self._normalize_address(
            payload["recipient"], "recipient"
        )
        amount = self._parse_amount(payload["amount"])

        return TransferRequest(
            agent_id=agent_id,
            request_id=request_id,
            recipient=recipient,
            amount=amount,
        )
