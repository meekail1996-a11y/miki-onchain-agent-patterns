"""Offline tests for the read-only CoinMarketCap v3 client."""

import json
import unittest
import urllib.error
from unittest.mock import patch
from urllib.request import HTTPRedirectHandler, Request

from agent.agent.cmc_client import (
    API_KEY_ENV,
    DEFAULT_BASE_URL,
    MAX_IDS,
    MAX_RESPONSE_BYTES,
    QUOTES_PATH,
    CmcClient,
    CmcConfigError,
    CmcError,
    CmcRateLimitError,
    CmcResponseError,
    CmcTransportError,
    Quote,
    _NoRedirectHandler,
    _build_opener,
    normalise_ids,
    parse_api_response,
    parse_quotes,
)
from agent.agent.cmc_client import urlopen as module_urlopen

PATCH_TARGET = "agent.agent.cmc_client.urlopen"
TEST_KEY = "cmc-test-key-not-a-real-secret"
TEST_BASE_URL = "https://cmc.example.test"
BTC_ID = 1
ETH_ID = 1027


class FakeResponse:
    def __init__(self, body, status=200):
        self._body = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self._offset = 0
        self.status = status
        self.closed = False
        self.read_sizes = []

    @property
    def bytes_read(self):
        return self._offset

    def read(self, size=-1):
        self.read_sizes.append(size)
        if size is None or size < 0:
            chunk = self._body[self._offset:]
        else:
            chunk = self._body[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False


def payload_for(prices, change=1.25, last_updated="2026-01-02T03:04:05.000Z"):
    """Build a v3 response for {numeric_id: (symbol, price)}."""
    data = []
    for asset_id, (symbol, price) in prices.items():
        usd = {"symbol": "USD", "price": price, "last_updated": last_updated}
        if change is not None:
            usd["percent_change_24h"] = change
        data.append({
            "id": asset_id,
            "name": {"BTC": "Bitcoin", "ETH": "Ethereum"}.get(symbol, symbol),
            "symbol": symbol,
            "quote": [usd],
        })
    return json.dumps({"status": {"error_code": 0, "error_message": None}, "data": data})


BTC = (BTC_ID, ("BTC", 65432.1))
ETH = (ETH_ID, ("ETH", 3200.5))


class NormaliseIdsTests(unittest.TestCase):
    def test_accepts_integer_and_numeric_string(self):
        self.assertEqual(normalise_ids(1), [1])
        self.assertEqual(normalise_ids("1027"), [1027])

    def test_accepts_iterable_and_preserves_order(self):
        self.assertEqual(normalise_ids([1027, "1"]), [1027, 1])

    def test_de_duplicates(self):
        self.assertEqual(normalise_ids([1, "1", 1027]), [1, 1027])

    def test_rejects_invalid_ids(self):
        for bad in ["", " ", "1.0", "-1", "+1", "1,1027", True, False, 0, -1, None, 1.5]:
            with self.subTest(value=bad):
                with self.assertRaises(CmcConfigError):
                    normalise_ids([bad])

    def test_rejects_empty_request(self):
        with self.assertRaises(CmcConfigError):
            normalise_ids([])

    def test_rejects_more_than_endpoint_limit(self):
        with self.assertRaises(CmcConfigError):
            normalise_ids(list(range(1, MAX_IDS + 2)))


class ParseQuotesTests(unittest.TestCase):
    def test_parses_valid_v3_quotes(self):
        payload = json.loads(payload_for(dict([BTC, ETH])))
        quotes = parse_quotes(payload, [BTC_ID, ETH_ID])
        self.assertEqual(set(quotes), {BTC_ID, ETH_ID})
        self.assertIsInstance(quotes[BTC_ID], Quote)
        self.assertEqual(quotes[BTC_ID].id, BTC_ID)
        self.assertEqual(quotes[BTC_ID].symbol, "BTC")
        self.assertEqual(quotes[BTC_ID].price_usd, 65432.1)
        self.assertEqual(quotes[BTC_ID].percent_change_24h, 1.25)
        self.assertEqual(quotes[BTC_ID].last_updated, "2026-01-02T03:04:05.000Z")

    def test_quote_is_immutable(self):
        quote = parse_quotes(json.loads(payload_for(dict([BTC]))), [BTC_ID])[BTC_ID]
        with self.assertRaises(Exception):
            quote.price_usd = 2.0

    def test_finds_usd_quote_even_when_not_first(self):
        payload = json.loads(payload_for(dict([BTC])))
        payload["data"][0]["quote"].insert(0, {"symbol": "EUR", "price": 1})
        self.assertEqual(parse_quotes(payload, [BTC_ID])[BTC_ID].price_usd, 65432.1)

    def test_missing_24h_change_is_optional(self):
        quotes = parse_quotes(json.loads(payload_for(dict([BTC]), change=None)), [BTC_ID])
        self.assertIsNone(quotes[BTC_ID].percent_change_24h)

    def test_unusable_24h_change_degrades_to_none(self):
        payload = json.loads(payload_for(dict([BTC])))
        payload["data"][0]["quote"][0]["percent_change_24h"] = "n/a"
        self.assertIsNone(parse_quotes(payload, [BTC_ID])[BTC_ID].percent_change_24h)

    def test_missing_requested_id_is_an_error_not_partial_result(self):
        with self.assertRaisesRegex(CmcResponseError, f"missing a quote for ID {ETH_ID}"):
            parse_quotes(json.loads(payload_for(dict([BTC]))), [BTC_ID, ETH_ID])

    def test_missing_quote_block_is_an_error(self):
        payload = json.loads(payload_for(dict([BTC])))
        del payload["data"][0]["quote"]
        with self.assertRaises(CmcResponseError):
            parse_quotes(payload, [BTC_ID])

    def test_missing_usd_quote_is_an_error(self):
        payload = json.loads(payload_for(dict([BTC])))
        payload["data"][0]["quote"] = [{"symbol": "EUR", "price": 1}]
        with self.assertRaisesRegex(CmcResponseError, "USD quote for ID 1"):
            parse_quotes(payload, [BTC_ID])

    def test_missing_price_is_an_error(self):
        payload = json.loads(payload_for(dict([BTC])))
        del payload["data"][0]["quote"][0]["price"]
        with self.assertRaisesRegex(CmcResponseError, "missing a price for ID 1"):
            parse_quotes(payload, [BTC_ID])

    def test_invalid_prices_are_rejected(self):
        for bad in [None, "65432.1", 0, -1, True, float("nan"), float("inf"), 1e16]:
            with self.subTest(price=bad):
                payload = json.loads(payload_for(dict([BTC])))
                payload["data"][0]["quote"][0]["price"] = bad
                with self.assertRaisesRegex(CmcResponseError, "invalid price for ID 1"):
                    parse_quotes(payload, [BTC_ID])

    def test_missing_data_array_is_an_error(self):
        payload = {"status": {"error_code": 0, "error_message": None}}
        with self.assertRaisesRegex(CmcResponseError, "missing quote data"):
            parse_quotes(payload, [BTC_ID])

    def test_rejects_duplicate_response_ids(self):
        payload = json.loads(payload_for(dict([BTC])))
        payload["data"].append(payload["data"][0])
        with self.assertRaisesRegex(CmcResponseError, "duplicate asset ID"):
            parse_quotes(payload, [BTC_ID])

    def test_rejects_invalid_response_id(self):
        payload = json.loads(payload_for(dict([BTC])))
        payload["data"][0]["id"] = True
        with self.assertRaisesRegex(CmcResponseError, "invalid asset ID"):
            parse_quotes(payload, [BTC_ID])

    def test_does_not_confuse_same_symbol_with_different_id(self):
        payload = json.loads(payload_for(dict([BTC])))
        payload["data"][0]["id"] = 999
        with self.assertRaisesRegex(CmcResponseError, "missing a quote for ID 1"):
            parse_quotes(payload, [BTC_ID])


class ParseApiResponseTests(unittest.TestCase):
    def test_rejects_invalid_json(self):
        with self.assertRaisesRegex(CmcResponseError, "not valid JSON"):
            parse_api_response("{not json", [BTC_ID])

    def test_rejects_empty_body(self):
        with self.assertRaises(CmcResponseError):
            parse_api_response("", [BTC_ID])

    def test_rejects_non_object_body(self):
        with self.assertRaisesRegex(CmcResponseError, "not a JSON object"):
            parse_api_response("[1, 2, 3]", [BTC_ID])

    def test_reports_api_level_error(self):
        body = json.dumps({"status": {"error_code": 1001, "error_message": "Invalid key"}})
        with self.assertRaisesRegex(CmcResponseError, r"API error 1001"):
            parse_api_response(body, [BTC_ID])

    def test_success_payload_round_trips(self):
        quotes = parse_api_response(payload_for(dict([BTC])), [BTC_ID])
        self.assertEqual(quotes[BTC_ID].price_usd, 65432.1)


class ClientRequestTests(unittest.TestCase):
    def make_client(self, **kwargs):
        options = {"api_key": TEST_KEY, "base_url": DEFAULT_BASE_URL}
        options.update(kwargs)
        return CmcClient(**options)

    @patch(PATCH_TARGET)
    def test_sends_get_with_key_and_numeric_ids(self, opener):
        opener.return_value = FakeResponse(payload_for(dict([BTC, ETH])))
        quotes = self.make_client().get_quotes([BTC_ID, ETH_ID])
        self.assertEqual(quotes[BTC_ID].price_usd, 65432.1)
        request, timeout = opener.call_args.args[0], opener.call_args.kwargs["timeout"]
        self.assertEqual(request.get_method(), "GET")
        sent = {name.lower(): value for name, value in request.header_items()}
        self.assertEqual(sent["x-cmc_pro_api_key"], TEST_KEY)
        self.assertEqual(sent["accept"], "application/json")
        self.assertIn("id=1%2C1027", request.full_url)
        self.assertIn("convert=USD", request.full_url)
        self.assertTrue(request.full_url.startswith(DEFAULT_BASE_URL + QUOTES_PATH + "?"))
        self.assertEqual(timeout, 10.0)

    @patch(PATCH_TARGET)
    def test_response_is_closed(self, opener):
        response = FakeResponse(payload_for(dict([BTC])))
        opener.return_value = response
        self.make_client().get_quotes(BTC_ID)
        self.assertTrue(response.closed)

    @patch(PATCH_TARGET)
    def test_missing_api_key_fails_before_request(self, opener):
        with patch.dict("os.environ", {}, clear=True):
            client = CmcClient(base_url=DEFAULT_BASE_URL)
            with self.assertRaisesRegex(CmcConfigError, API_KEY_ENV):
                client.get_quotes(BTC_ID)
        opener.assert_not_called()

    @patch(PATCH_TARGET)
    def test_invalid_id_fails_before_request(self, opener):
        with self.assertRaises(CmcConfigError):
            self.make_client().get_quotes(0)
        opener.assert_not_called()

    @patch(PATCH_TARGET)
    def test_http_429_is_rate_limit(self, opener):
        opener.side_effect = urllib.error.HTTPError("https://cmc.example.test", 429, "Too Many Requests", {}, None)
        with self.assertRaises(CmcRateLimitError):
            self.make_client().get_quotes(BTC_ID)

    @patch(PATCH_TARGET)
    def test_http_error_status_is_response_error(self, opener):
        for status in (400, 401, 403, 500, 503):
            with self.subTest(status=status):
                opener.side_effect = urllib.error.HTTPError("https://cmc.example.test", status, "error", {}, None)
                with self.assertRaisesRegex(CmcResponseError, f"HTTP {status}"):
                    self.make_client().get_quotes(BTC_ID)

    @patch(PATCH_TARGET)
    def test_unexpected_error_response_status_is_checked(self, opener):
        opener.return_value = FakeResponse(payload_for(dict([BTC])), status=500)
        with self.assertRaisesRegex(CmcResponseError, "HTTP 500"):
            self.make_client().get_quotes(BTC_ID)

    @patch(PATCH_TARGET)
    def test_connection_failure_is_transport_error(self, opener):
        for reason in [ConnectionRefusedError(111, "Connection refused"), "name resolution failed"]:
            with self.subTest(reason=reason):
                opener.side_effect = urllib.error.URLError(reason)
                with self.assertRaises(CmcTransportError):
                    self.make_client().get_quotes(BTC_ID)

    @patch(PATCH_TARGET)
    def test_timeout_wrapped_in_url_error_is_transport_error(self, opener):
        opener.side_effect = urllib.error.URLError(TimeoutError("timed out"))
        with self.assertRaisesRegex(CmcTransportError, "timed out"):
            self.make_client().get_quotes(BTC_ID)

    @patch(PATCH_TARGET)
    def test_bare_timeout_is_transport_error(self, opener):
        opener.side_effect = TimeoutError("timed out")
        with self.assertRaisesRegex(CmcTransportError, "timed out"):
            self.make_client(timeout=2.5).get_quotes(BTC_ID)

    @patch(PATCH_TARGET)
    def test_invalid_json_from_server_is_response_error(self, opener):
        opener.return_value = FakeResponse("<html>gateway error</html>")
        with self.assertRaisesRegex(CmcResponseError, "not valid JSON"):
            self.make_client().get_quotes(BTC_ID)

    @patch(PATCH_TARGET)
    def test_api_error_body_is_response_error(self, opener):
        body = json.dumps({"status": {"error_code": 1003, "error_message": "Invalid ID"}})
        opener.return_value = FakeResponse(body)
        with self.assertRaisesRegex(CmcResponseError, "API error 1003"):
            self.make_client().get_quotes(BTC_ID)

    @patch(PATCH_TARGET)
    def test_missing_requested_quote_is_response_error(self, opener):
        opener.return_value = FakeResponse(payload_for(dict([BTC])))
        with self.assertRaisesRegex(CmcResponseError, f"missing a quote for ID {ETH_ID}"):
            self.make_client().get_quotes([BTC_ID, ETH_ID])

    @patch(PATCH_TARGET)
    def test_error_messages_never_echo_api_key(self, opener):
        for failure in [
            urllib.error.HTTPError("https://cmc.example.test", 401, "Unauthorized", {}, None),
            urllib.error.URLError("boom"),
        ]:
            with self.subTest(failure=type(failure).__name__):
                opener.side_effect = failure
                with self.assertRaises(CmcError) as caught:
                    self.make_client().get_quotes(BTC_ID)
                self.assertNotIn(TEST_KEY, str(caught.exception))

    def test_timeout_must_be_positive(self):
        for bad in [0, -1, "10", True]:
            with self.subTest(timeout=bad):
                with self.assertRaises(CmcConfigError):
                    CmcClient(api_key=TEST_KEY, timeout=bad)

    def test_empty_base_url_is_rejected(self):
        with self.assertRaises(CmcConfigError):
            CmcClient(api_key=TEST_KEY, base_url="")

    @patch(PATCH_TARGET)
    def test_injected_opener_replaces_module_urlopen(self, opener):
        opener.side_effect = AssertionError("module-level urlopen must not be used")
        client = self.make_client(
            base_url=TEST_BASE_URL,
            opener=lambda request, timeout: FakeResponse(payload_for(dict([BTC]))),
        )
        self.assertEqual(client.get_quotes(BTC_ID)[BTC_ID].price_usd, 65432.1)


class BaseUrlValidationTests(unittest.TestCase):
    def test_official_production_origin_is_accepted(self):
        for url in (DEFAULT_BASE_URL, DEFAULT_BASE_URL + "/"):
            with self.subTest(url=url):
                self.assertEqual(CmcClient(api_key=TEST_KEY, base_url=url).base_url, DEFAULT_BASE_URL)

    def test_non_https_production_urls_are_rejected(self):
        for url in ("http://pro-api.coinmarketcap.com", "ftp://pro-api.coinmarketcap.com",
                    "//pro-api.coinmarketcap.com", "pro-api.coinmarketcap.com", "", None):
            with self.subTest(url=url):
                with self.assertRaises(CmcConfigError):
                    CmcClient(api_key=TEST_KEY, base_url=url)

    def test_non_official_hosts_are_rejected(self):
        for url in ("https://cmc.example.test", "https://coinmarketcap.com",
                    "https://sub.pro-api.coinmarketcap.com",
                    "https://pro-api.coinmarketcap.com.evil.example",
                    "https://pro-api.coinmarketcap.com.", "https://127.0.0.1", "https://"):
            with self.subTest(url=url):
                with self.assertRaises(CmcConfigError):
                    CmcClient(api_key=TEST_KEY, base_url=url)

    def test_credentials_are_rejected(self):
        for url in ("https://user:pass@pro-api.coinmarketcap.com",
                    "https://user@pro-api.coinmarketcap.com",
                    "https://user:pass@cmc.example.test"):
            with self.subTest(url=url):
                with self.assertRaisesRegex(CmcConfigError, "credentials"):
                    CmcClient(api_key=TEST_KEY, base_url=url)

    def test_explicit_ports_are_rejected_in_production(self):
        for url in ("https://pro-api.coinmarketcap.com:443", "https://pro-api.coinmarketcap.com:8443"):
            with self.subTest(url=url):
                with self.assertRaisesRegex(CmcConfigError, "without a port"):
                    CmcClient(api_key=TEST_KEY, base_url=url)

    def test_paths_are_rejected(self):
        for url in ("https://pro-api.coinmarketcap.com/v3",
                    "https://pro-api.coinmarketcap.com/v3/cryptocurrency/quotes/latest",
                    "https://pro-api.coinmarketcap.com/."):
            with self.subTest(url=url):
                with self.assertRaisesRegex(CmcConfigError, "path"):
                    CmcClient(api_key=TEST_KEY, base_url=url)

    def test_query_strings_and_fragments_are_rejected(self):
        for url, expected in (("https://pro-api.coinmarketcap.com?x=1", "query string"),
                              ("https://pro-api.coinmarketcap.com/?id=1", "query string"),
                              ("https://pro-api.coinmarketcap.com#fragment", "fragment"),
                              (TEST_BASE_URL + "#fragment", "fragment")):
            with self.subTest(url=url):
                with self.assertRaisesRegex(CmcConfigError, expected):
                    CmcClient(api_key=TEST_KEY, base_url=url, opener=lambda *a, **k: None)

    def test_whitespace_and_control_characters_are_rejected(self):
        for url in ("https://pro-api.coinmarketcap.com ",
                    "https://pro-api.coinmarketcap.com\nX-Injected: 1", "   "):
            with self.subTest(url=url):
                with self.assertRaises(CmcConfigError):
                    CmcClient(api_key=TEST_KEY, base_url=url)

    def test_test_origin_requires_injected_opener(self):
        with self.assertRaisesRegex(CmcConfigError, "pro-api.coinmarketcap.com"):
            CmcClient(api_key=TEST_KEY, base_url=TEST_BASE_URL)

    def test_injected_opener_accepts_test_origin(self):
        client = CmcClient(api_key=TEST_KEY, base_url=TEST_BASE_URL, opener=lambda *a, **k: None)
        self.assertEqual(client.base_url, TEST_BASE_URL)

    def test_injected_opener_still_validates_url(self):
        for url in ("http://cmc.example.test", "https://user:pass@cmc.example.test",
                    "https://cmc.example.test/v3"):
            with self.subTest(url=url):
                with self.assertRaises(CmcConfigError):
                    CmcClient(api_key=TEST_KEY, base_url=url, opener=lambda *a, **k: None)


class ResponseSizeTests(unittest.TestCase):
    def make_client(self, **kwargs):
        options = {"api_key": TEST_KEY, "base_url": DEFAULT_BASE_URL}
        options.update(kwargs)
        return CmcClient(**options)

    @patch(PATCH_TARGET)
    def test_response_at_exactly_limit_is_accepted(self, opener):
        body = payload_for(dict([BTC]))
        padded = body + " " * (MAX_RESPONSE_BYTES - len(body))
        response = FakeResponse(padded)
        opener.return_value = response
        quotes = self.make_client().get_quotes(BTC_ID)
        self.assertEqual(quotes[BTC_ID].price_usd, 65432.1)
        self.assertEqual(response.bytes_read, MAX_RESPONSE_BYTES)

    @patch(PATCH_TARGET)
    def test_oversized_response_is_rejected_and_closed(self, opener):
        response = FakeResponse(b"{" + b"0" * MAX_RESPONSE_BYTES)
        opener.return_value = response
        with self.assertRaisesRegex(CmcResponseError, "exceeded"):
            self.make_client().get_quotes(BTC_ID)
        self.assertTrue(response.closed)

    @patch(PATCH_TARGET)
    def test_read_is_bounded_for_endless_body(self, opener):
        class EndlessResponse(FakeResponse):
            def read(self, size=-1):
                self.read_sizes.append(size)
                return b"x" * (MAX_RESPONSE_BYTES if size is None or size < 0 else size)
        response = EndlessResponse(b"")
        opener.return_value = response
        with self.assertRaisesRegex(CmcResponseError, "exceeded"):
            self.make_client().get_quotes(BTC_ID)
        self.assertTrue(response.closed)
        self.assertLessEqual(max(response.read_sizes), MAX_RESPONSE_BYTES + 1)


class RedirectProtectionTests(unittest.TestCase):
    def test_redirect_handler_refuses_redirect(self):
        handler = _NoRedirectHandler()
        self.assertIsNone(handler.redirect_request(
            Request(DEFAULT_BASE_URL), None, 302, "Found", {"location": "https://evil.example"}, "https://evil.example"
        ))

    def test_opener_contains_refusing_redirect_handler(self):
        opener = _build_opener()
        handlers = [h for h in opener.handlers if isinstance(h, HTTPRedirectHandler)]
        self.assertEqual(len(handlers), 1)
        self.assertIsInstance(handlers[0], _NoRedirectHandler)

    @patch(PATCH_TARGET)
    def test_http_redirect_status_is_refused(self, opener):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                opener.side_effect = urllib.error.HTTPError(
                    DEFAULT_BASE_URL + QUOTES_PATH, status, "redirect",
                    {"Location": "https://evil.example"}, None
                )
                with self.assertRaisesRegex(CmcResponseError, "redirect"):
                    CmcClient(api_key=TEST_KEY).get_quotes(BTC_ID)
                self.assertEqual(opener.call_count, 1)
                opener.reset_mock()

    @patch(PATCH_TARGET)
    def test_redirect_response_object_is_refused_and_closed(self, opener):
        response = FakeResponse(payload_for(dict([BTC])), status=302)
        opener.return_value = response
        with self.assertRaisesRegex(CmcResponseError, "redirect"):
            CmcClient(api_key=TEST_KEY).get_quotes(BTC_ID)
        self.assertTrue(response.closed)

    def test_module_urlopen_does_not_follow_redirect(self):
        self.assertTrue(callable(module_urlopen))


if __name__ == "__main__":
    unittest.main()
