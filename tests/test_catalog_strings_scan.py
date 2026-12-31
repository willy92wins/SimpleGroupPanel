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


def test_quoted_validation_matches_fieldwise_reference():
    import itertools
    import random
    import re
    from sgpanel.catalog import strings
    # Independent reference matching the original field-by-field RFC scan.
    field = re.compile(r'(?:"[^"]*+(?:""[^"]*+)*+"|[^",\r\n]*+)(?:,|\r\n|\r|\n|\Z)')
    def reference(text):
        pos = 0
        while pos < len(text):
            match = field.match(text, pos)
            if match is None or match.end() == pos:
                return False
            pos = match.end()
        return True
    alphabet = 'a,"\r\n'
    for size in range(6):
        for chars in itertools.product(alphabet, repeat=size):
            text = ''.join(chars)
            assert strings._has_valid_quotes(text) == reference(text), repr(text)
    rng = random.Random(138)
    for _ in range(1000):
        text = ''.join(rng.choices(alphabet + ' X\t\u00e9\u4e2d\x00', k=rng.randrange(200)))
        assert strings._has_valid_quotes(text) == reference(text), repr(text)


def test_quote_validation_late_malformed_and_mixed_fields():
    from sgpanel.catalog import strings
    valid = '"Language",english,spanish\r\nstr_a,"A, B","Line 1\r\nLine 2"\rstr_b,"Say ""hi""",\n'
    assert strings._has_valid_quotes(valid)
    assert parse_table(valid.encode()) == {'str_a': 'Line 1\r\nLine 2', 'str_b': 'Say "hi"'}
    for invalid in ('word"word', '"unterminated', '"closed"extra', 'a' * 100000 + '"'):
        text = valid + 'str_bad,' + invalid
        assert not strings._has_valid_quotes(text)
        assert parse_table(text.encode()) is None
    assert strings._has_valid_quotes('')
    assert strings._has_valid_quotes(',,\r\n,')
