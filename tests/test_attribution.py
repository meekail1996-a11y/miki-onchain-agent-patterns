"""ERC-8021 Builder Code attribution: encoding, parsing, configuration.

The suffix must land on the outer transaction calldata only. These tests
pin the exact schema-0 byte layout, prove the signed Intent fields are
untouched by attribution, and prove configuration precedence.
"""

import unittest

from agent.agent.attribution import (
    DEFAULT_BUILDER_CODE,
    ERC_MARKER,
    append_attribution,
    build_data_suffix,
    parse_attribution,
    resolve_builder_code,
    validate_builder_code,
)
from agent.agent.chain_reader import build_transfer_calldata

RECIPIENT = "0x307D0379045B055e0b1Fe58AFebeE6070559fa0F"


class TestSuffixEncoding(unittest.TestCase):
    def test_default_code_suffix_layout_is_exact(self):
        suffix = build_data_suffix(DEFAULT_BUILDER_CODE)

        # codes || codesLength || schemaId(0) || 16-byte 8021 marker
        self.assertEqual(
            suffix,
            b"bc_4ondkpg4" + bytes([11, 0]) + bytes.fromhex("8021" * 8),
        )
        self.assertEqual(len(suffix), 11 + 2 + 16)
        self.assertTrue(suffix.endswith(ERC_MARKER))

    def test_append_preserves_original_calldata_prefix(self):
        calldata = build_transfer_calldata(RECIPIENT, 1000)
        attributed = append_attribution(calldata, DEFAULT_BUILDER_CODE)

        self.assertTrue(attributed.startswith(calldata))
        self.assertEqual(
            bytes.fromhex(attributed[2:]),
            bytes.fromhex(calldata[2:]) + build_data_suffix(DEFAULT_BUILDER_CODE),
        )

    def test_append_to_empty_calldata(self):
        attributed = append_attribution("0x", DEFAULT_BUILDER_CODE)
        self.assertEqual(parse_attribution(attributed), [DEFAULT_BUILDER_CODE])

    def test_disabled_code_is_a_no_op(self):
        calldata = build_transfer_calldata(RECIPIENT, 1000)
        self.assertEqual(append_attribution(calldata, None), calldata)

    def test_invalid_calldata_rejected(self):
        for bad in ("", "1234", "0xzz", None):
            with self.subTest(calldata=bad):
                with self.assertRaises(ValueError):
                    append_attribution(bad, DEFAULT_BUILDER_CODE)


class TestSuffixParsing(unittest.TestCase):
    def test_round_trip(self):
        calldata = append_attribution("0xa9059cbb", "bc_4ondkpg4")
        self.assertEqual(parse_attribution(calldata), ["bc_4ondkpg4"])
        self.assertEqual(
            parse_attribution(bytes.fromhex(calldata[2:])), ["bc_4ondkpg4"]
        )

    def test_no_marker_means_no_attribution(self):
        self.assertIsNone(parse_attribution("0xa9059cbb"))
        self.assertIsNone(parse_attribution("0x"))
        self.assertIsNone(
            parse_attribution(build_transfer_calldata(RECIPIENT, 1000))
        )

    def test_unknown_schema_is_not_parsed_as_schema_0(self):
        raw = b"bc_4ondkpg4" + bytes([11, 1]) + ERC_MARKER
        self.assertIsNone(parse_attribution("0x" + raw.hex()))

    def test_truncated_codes_length_is_rejected(self):
        raw = bytes([200, 0]) + ERC_MARKER
        self.assertIsNone(parse_attribution("0x" + raw.hex()))


class TestCodeValidation(unittest.TestCase):
    def test_valid_codes(self):
        for code in ("bc_4ondkpg4", "baseapp", "a", "A-1_2"):
            with self.subTest(code=code):
                self.assertEqual(validate_builder_code(code), code)

    def test_invalid_codes(self):
        for code in ("", "bc_x,y", "bc x", "کد", "bc.x", None, 42, "a" * 256):
            with self.subTest(code=code):
                with self.assertRaises(ValueError):
                    validate_builder_code(code)


class TestResolutionPrecedence(unittest.TestCase):
    def test_default_when_nothing_configured(self):
        self.assertEqual(resolve_builder_code({}, environ={}), DEFAULT_BUILDER_CODE)
        self.assertEqual(resolve_builder_code(None, environ={}), DEFAULT_BUILDER_CODE)

    def test_config_file_value(self):
        config = {"agent": {"builder_code": "bc_fromfile1"}}
        self.assertEqual(resolve_builder_code(config, environ={}), "bc_fromfile1")

    def test_env_wins_over_config_file(self):
        config = {"agent": {"builder_code": "bc_fromfile1"}}
        environ = {"BUILDER_CODE": "bc_fromenv12"}
        self.assertEqual(resolve_builder_code(config, environ=environ), "bc_fromenv12")

    def test_empty_env_disables(self):
        config = {"agent": {"builder_code": "bc_fromfile1"}}
        self.assertIsNone(resolve_builder_code(config, environ={"BUILDER_CODE": ""}))
        self.assertIsNone(resolve_builder_code(config, environ={"BUILDER_CODE": "  "}))

    def test_empty_config_disables(self):
        for value in ("", None):
            with self.subTest(value=value):
                config = {"agent": {"builder_code": value}}
                self.assertIsNone(resolve_builder_code(config, environ={}))

    def test_malformed_configured_code_fails_loudly(self):
        config = {"agent": {"builder_code": "bc_bad,code"}}
        with self.assertRaises(ValueError):
            resolve_builder_code(config, environ={})
        with self.assertRaises(ValueError):
            resolve_builder_code({}, environ={"BUILDER_CODE": "not a code"})


class TestIntentIsUntouched(unittest.TestCase):
    """Attribution never enters the signed Intent or its inner calldata."""

    def test_inner_transfer_calldata_has_no_suffix(self):
        calldata = build_transfer_calldata(RECIPIENT, 1000)
        self.assertIsNone(parse_attribution(calldata))
        self.assertNotIn(b"bc_4ondkpg4", bytes.fromhex(calldata[2:]))

    def test_suffix_applies_to_outer_calldata_only(self):
        # The outer execute(intent, signature) calldata is what a future
        # sender would attribute; the intent's own data stays byte-equal.
        inner = build_transfer_calldata(RECIPIENT, 1000)
        outer = "0x12345678" + "00" * 64
        attributed_outer = append_attribution(outer, DEFAULT_BUILDER_CODE)

        self.assertEqual(parse_attribution(attributed_outer), [DEFAULT_BUILDER_CODE])
        self.assertIsNone(parse_attribution(inner))


if __name__ == "__main__":
    unittest.main()
