import unittest

from agent.agent.adapter import AgentAdapter, UINT256_MAX
from agent.agent.chain_reader import normalize_address


RECIPIENT = "0x4444444444444444444444444444444444444444"


def make_payload(**overrides):
    payload = {
        "agent_id": "agent-001",
        "request_id": "req-001",
        "recipient": RECIPIENT,
        "amount": "1000",
    }
    payload.update(overrides)
    return payload


class TestAgentAdapter(unittest.TestCase):
    def setUp(self):
        self.adapter = AgentAdapter(normalize_address)

    def test_accepts_valid_request(self):
        request = self.adapter.parse(make_payload())

        self.assertEqual(request.agent_id, "agent-001")
        self.assertEqual(request.request_id, "req-001")
        self.assertEqual(request.recipient, normalize_address(RECIPIENT))
        self.assertEqual(request.amount, 1000)

    def test_accepts_integer_amount(self):
        request = self.adapter.parse(make_payload(amount=1000))
        self.assertEqual(request.amount, 1000)

    def test_rejects_missing_fields(self):
        payload = make_payload()
        del payload["request_id"]

        with self.assertRaisesRegex(ValueError, "missing required fields"):
            self.adapter.parse(payload)

    def test_rejects_unexpected_fields(self):
        payload = make_payload(executor_address=RECIPIENT)

        with self.assertRaisesRegex(ValueError, "unexpected fields"):
            self.adapter.parse(payload)

    def test_rejects_invalid_identifiers(self):
        for field in ("agent_id", "request_id"):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.adapter.parse(make_payload(**{field: "bad id"}))

    def test_rejects_invalid_recipient(self):
        with self.assertRaises(ValueError):
            self.adapter.parse(make_payload(recipient="not-an-address"))

    def test_rejects_non_positive_amounts(self):
        for amount in (0, -1, "0", "-1"):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    self.adapter.parse(make_payload(amount=amount))

    def test_rejects_bool_float_and_non_ascii_amounts(self):
        for amount in (True, False, 1.5, "۱۲۳"):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    self.adapter.parse(make_payload(amount=amount))

    def test_rejects_amount_above_uint256(self):
        with self.assertRaisesRegex(ValueError, "uint256"):
            self.adapter.parse(make_payload(amount=str(UINT256_MAX + 1)))

    def test_accepts_uint256_maximum(self):
        request = self.adapter.parse(
            make_payload(amount=str(UINT256_MAX))
        )
        self.assertEqual(request.amount, UINT256_MAX)


if __name__ == "__main__":
    unittest.main()
