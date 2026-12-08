"""The typed JSON encoding (format 1)."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal
from uuid import UUID

import _support  # noqa: F401
from sinmonto import FrozenContext
from sinmonto_conformance import assert_typed_equal, rich_values, unsupported_values

from sinmonto_sqlite import SUPPORTED_TYPES, UnsupportedValueError
from sinmonto_sqlite._codec import CodecError, decode, encode


class CodecTest(unittest.TestCase):
    def test_roundtrip_of_every_supported_type(self) -> None:
        values = rich_values()
        assert_typed_equal(self, decode(encode(values, "values")), values)

    def test_roundtrip_of_values_frozen_by_the_core(self) -> None:
        frozen = FrozenContext(entity_id="e", version=1, values=rich_values(),
                               causality=(), timestamp=Decimal(0)).values
        assert_typed_equal(self, decode(encode(frozen, "values")), frozen)

    def test_documented_format(self) -> None:
        self.assertEqual(
            json.loads(encode({"a": (1, Decimal("1.20")), "b": [b"\x00"]}, "v")),
            {"t": "dict", "v": [
                ["a", {"t": "tuple", "v": [1, {"t": "decimal", "v": "1.20"}]}],
                ["b", [{"t": "bytes", "v": "AA=="}]],
            ]},
        )
        self.assertEqual(json.loads(encode(UUID(int=1), "v")),
                         {"t": "uuid", "v": "00000000-0000-0000-0000-000000000001"})
        self.assertEqual(json.loads(encode(float("-inf"), "v")),
                         {"t": "float", "v": "-inf"})

    def test_sets_are_encoded_deterministically(self) -> None:
        a = {3, 1, 2, "x", Decimal("1.5")}
        b = {"x", Decimal("1.5"), 2, 1, 3}
        self.assertEqual(encode(a, "v"), encode(b, "v"))

    def test_user_dict_with_a_t_key_is_not_a_tag(self) -> None:
        value = {"t": "uuid", "v": "not-a-uuid"}
        self.assertEqual(decode(encode(value, "v")), value)

    def test_output_is_ascii(self) -> None:
        text = encode({"s": "é\ud800\U0001f600"}, "v")
        self.assertTrue(text.isascii())

    def test_unsupported_types_are_refused_with_path_and_without_value(self) -> None:
        for label, value in unsupported_values().items():
            with self.subTest(label):
                with self.assertRaises(UnsupportedValueError) as caught:
                    encode({"outer": [{"inner": value}]}, "values")
                message = str(caught.exception)
                self.assertTrue(message.startswith("values['outer'][0]['inner']"), message)
                self.assertIn("supported types:", message)
                self.assertNotIn("SECRET", message)
                self.assertIsInstance(caught.exception, TypeError)

    def test_supported_types_list_is_complete(self) -> None:
        self.assertEqual(len(SUPPORTED_TYPES), 13)

    def test_corrupted_text_raises_codec_error(self) -> None:
        bad = [
            "{", '{"t":"nope","v":1}', '{"t":"decimal","v":1}', '{"t":"uuid","v":"x"}',
            '{"t":"bytes","v":"!!"}', '{"x":1}', "NaN", '{"t":"dict","v":[[1]]}',
            '{"t":"dict","v":[[[1],2]]}',  # unhashable key
        ]
        for text in bad:
            with self.subTest(text):
                with self.assertRaises(CodecError):
                    decode(text)


if __name__ == "__main__":
    unittest.main()
