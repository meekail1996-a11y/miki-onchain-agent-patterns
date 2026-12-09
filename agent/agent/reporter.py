import json
from pathlib import Path
from datetime import datetime, timezone


class Reporter:
    def __init__(self, reports_dir="agent/reports"):
        self.reports_dir = Path(reports_dir)
        self.reports_dir.mkdir(parents=True, exist_ok=True)

    def generate(
        self,
        token_address,
        recipient,
        result,
        *,
        network=None,
        policy=None,
        proposal=None,
        market_context=None,
    ):
        now = datetime.now(timezone.utc)

        report = {
            "created_at": now.isoformat(),
            "mode": "DRY_RUN",
            "token_address": token_address,
            "recipient": recipient,
            "evaluation": result,
            "transaction_sent": False,
            "signature_created": False,
        }

        # Context is optional so a caller can still record a bare evaluation.
        if network is not None:
            report["network"] = network
        if policy is not None:
            report["policy"] = policy
        if proposal is not None:
            report["proposal"] = proposal
        if market_context is not None:
            report["market_context"] = market_context

        filename = now.strftime("report_%Y%m%d_%H%M%S_%f.json")
        path = self.reports_dir / filename

        path.write_text(
            json.dumps(report, indent=2),
            encoding="utf-8",
        )

        return path
