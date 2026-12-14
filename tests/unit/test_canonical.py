import pytest

from clausewall.canonical import CanonicalJsonError, canonical_json, sha256_hex, sha256_json


def test_keys_sorted_and_compact() -> None:
    assert canonical_json({"b": 1, "a": [True, None, "x"]}) == b'{"a":[true,null,"x"],"b":1}'


def test_nested_keys_sorted() -> None:
    assert canonical_json({"z": {"y": 1, "x": 2}}) == b'{"z":{"x":2,"y":1}}'


def test_unicode_is_ascii_escaped() -> None:
    assert canonical_json({"text": "שלום é"}) == b'{"text":"\\u05e9\\u05dc\\u05d5\\u05dd \\u00e9"}'


def test_equal_objects_hash_equal_regardless_of_insertion_order() -> None:
    assert sha256_json({"a": 1, "b": 2}) == sha256_json({"b": 2, "a": 1})


def test_sha256_of_empty_bytes() -> None:
    expected = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert sha256_hex(b"") == expected


@pytest.mark.parametrize(
    "value",
    [1.5, {"a": 0.0}, [1, [2.0]], {"cfg": {"ratio": float("nan")}}],
)
def test_floats_rejected(value: object) -> None:
    with pytest.raises(CanonicalJsonError, match="float"):
        canonical_json(value)


def test_non_string_key_rejected() -> None:
    with pytest.raises(CanonicalJsonError, match="non-string key"):
        canonical_json({1: "a"})


def test_non_json_type_rejected() -> None:
    with pytest.raises(CanonicalJsonError, match="unsupported type"):
        canonical_json({"s": {1, 2}})
