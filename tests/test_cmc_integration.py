import os
import unittest
from types import SimpleNamespace
from unittest import mock

import agent.main as main_module


class TestOptionalMarketContext(unittest.TestCase):

    def test_missing_api_key_disables_market_context_without_request(self):
        with mock.patch.dict(os.environ, {"CMC_API_KEY": ""}):
            with mock.patch.object(main_module, "CmcClient") as client:
                result = main_module._get_market_context()

        self.assertEqual(result["provider"], "CoinMarketCap")
        self.assertEqual(result["status"], "disabled")
        self.assertEqual(result["quotes"], [])
        self.assertEqual(result["reason"], "api_key_not_configured")
        client.assert_not_called()

    def test_cmc_error_does_not_interrupt_agent(self):
        with mock.patch.dict(os.environ, {"CMC_API_KEY": "test-key"}):
            with mock.patch.object(
                main_module,
                "CmcClient",
                side_effect=main_module.CmcError("test failure"),
            ):
                result = main_module._get_market_context()

        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["quotes"], [])
        self.assertEqual(result["reason"], "CmcError")

    def test_success_returns_only_btc_and_eth_quotes(self):
        quotes = {
            1: SimpleNamespace(
                id=1,
                symbol="BTC",
                price_usd=90000.0,
                percent_change_24h=1.5,
                last_updated="2026-12-09T12:00:00Z",
            ),
            1027: SimpleNamespace(
                id=1027,
                symbol="ETH",
                price_usd=3000.0,
                percent_change_24h=-0.5,
                last_updated="2026-12-09T12:00:00Z",
            ),
        }

        client = mock.Mock()
        client.get_quotes.return_value = quotes

        with mock.patch.dict(os.environ, {"CMC_API_KEY": "test-key"}):
            with mock.patch.object(
                main_module,
                "CmcClient",
                return_value=client,
            ):
                result = main_module._get_market_context()

        self.assertEqual(result["status"], "available")
        self.assertEqual(
            [quote["id"] for quote in result["quotes"]],
            [1, 1027],
        )
        self.assertEqual(
            [quote["symbol"] for quote in result["quotes"]],
            ["BTC", "ETH"],
        )
        client.get_quotes.assert_called_once_with([1, 1027])

    def test_unexpected_error_is_contained(self):
        with mock.patch.dict(os.environ, {"CMC_API_KEY": "test-key"}):
            with mock.patch.object(
                main_module,
                "CmcClient",
                side_effect=RuntimeError("unexpected test failure"),
            ):
                result = main_module._get_market_context()

        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["quotes"], [])
        self.assertEqual(result["reason"], "unexpected_error")


    def test_cmc_context_never_changes_policy_decision(self):
        policy = {
            "paused": False,
            "allowed": True,
            "metered": True,
            "current_day": 10,
            "last_reset_day": 10,
            "spent_today": 40,
            "daily_cap": 100,
        }

        network = {
            "block_number": 123,
            "block_hash": "0xabc",
        }

        class FakeReader:
            def get_network_info(self):
                return network.copy()

            def require_contract(self, *args, **kwargs):
                return None

            def read_contract_identity(self, *args, **kwargs):
                return {}

            def get_token_balance(self, *args, **kwargs):
                return 1000

            def read_executor_policy(self, *args, **kwargs):
                return policy.copy()

            def get_block_hash(self, block_number):
                return "0xabc"

        config = {
            "agent": {
                "dry_run": True,
            },
            "contracts": {
                "executor_address": (
                    "0x3D71e4B23DDb2076a839C6B56b8e2157010EbD90"
                ),
                "token_address": (
                    "0x73890C1484DA5a81e199c6Cf63073d360B82c500"
                ),
            },
        }

        request = main_module.TransferRequest(
            agent_id="test-agent",
            request_id="cmc-separation-test",
            recipient="0x307D0379045B055e0b1Fe58AFebeE6070559fa0F",
            amount=10,
        )

        contexts = [
            {
                "provider": "CoinMarketCap",
                "status": "disabled",
                "quotes": [],
                "reason": "api_key_not_configured",
            },
            {
                "provider": "CoinMarketCap",
                "status": "available",
                "quotes": [
                    {"id": 1, "symbol": "BTC", "price_usd": 90000.0},
                    {"id": 1027, "symbol": "ETH", "price_usd": 3000.0},
                ],
            },
            {
                "provider": "CoinMarketCap",
                "status": "unavailable",
                "quotes": [],
                "reason": "CmcError",
            },
        ]

        evaluations = []
        proposals = []

        for context in contexts:
            journal = mock.Mock()
            reporter = mock.Mock()
            reporter.generate.return_value = "report.json"

            with self.subTest(cmc_status=context["status"]):
                with mock.patch.object(
                    main_module,
                    "require_config_keys",
                ), mock.patch.object(
                    main_module,
                    "require_identity_config",
                    return_value={},
                ), mock.patch.object(
                    main_module,
                    "verify_contract_identity",
                ), mock.patch.object(
                    main_module,
                    "_get_market_context",
                    return_value=context,
                ):
                    result = main_module.run_once(
                        config=config,
                        journal=journal,
                        reporter=reporter,
                        policy_engine=main_module.PolicyEngine(),
                        reader=FakeReader(),
                        request=request,
                    )

                evaluations.append(result["evaluation"])
                proposals.append(result["proposal"])

                self.assertEqual(
                    reporter.generate.call_args.kwargs["market_context"],
                    context,
                )
                journal.save_evaluation.assert_called_once()

        self.assertEqual(evaluations[0], evaluations[1])
        self.assertEqual(evaluations[1], evaluations[2])

        self.assertEqual(proposals[0], proposals[1])
        self.assertEqual(proposals[1], proposals[2])

        self.assertTrue(evaluations[0]["approved"])
        self.assertEqual(evaluations[0]["remaining_before"], 60)
        self.assertEqual(evaluations[0]["remaining_after"], 50)
        self.assertEqual(evaluations[0]["reasons"], [])

if __name__ == "__main__":
    unittest.main()
