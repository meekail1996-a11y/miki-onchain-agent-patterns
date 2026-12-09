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


if __name__ == "__main__":
    unittest.main()
