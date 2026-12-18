"""The table fast path does not change standard csv.reader semantics."""
import csv

from sgpanel.catalog.strings import parse_table


def test_unquoted_table_keeps_language_order_and_duplicate_keys():
    data = (
        b"language,spanish,spanish,english,original\r\n"
        b"\nSTR_ONE,,ignored,First,Old\r"
        b"str_two, Segundo ,,Second,\n"
        b"str_one,,ignored,Replacement,Old"
    )
    assert list(parse_table(data).items()) == [
        ("str_one", "Replacement"), ("str_two", "Segundo")
    ]


def test_quoted_validation_and_field_limit_are_still_enforced():
    assert parse_table(b'language,spanish\r\nstr_a,"line one\r\nline two"') == {
        "str_a": "line one\r\nline two"
    }
    assert parse_table(b'language,spanish\nstr_a,word"word') is None
    previous = csv.field_size_limit(32)
    try:
        assert parse_table(b"language,spanish\nstr_a," + b"a" * 33) is None
        assert parse_table(b'language,spanish\nstr_a,"' + b"a" * 33 + b'"') is None
    finally:
        csv.field_size_limit(previous)
