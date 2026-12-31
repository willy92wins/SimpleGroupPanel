"""Differential check against the pre-change config tokenizer; synthetic text only."""
import random
from sgpanel.catalog.cfgtext import _tokenize, parse_cpp, _NUMBER, _IDENT, _PUNCT_PAIRS

def reference_tokenize(text: str) -> tuple[list[tuple[str, str]], bool]:
    tokens: list[tuple[str, str]] = []
    partial = False
    index = 0
    size = len(text)
    while index < size:
        char = text[index]
        if char in " \t\r\n":
            index += 1
            continue
        if char == "/" and index + 1 < size and text[index + 1] in "/*":
            if text[index + 1] == "/":
                end = text.find("\n", index)
                index = size if end < 0 else end + 1
            else:
                end = text.find("*/", index + 2)
                index = size if end < 0 else end + 2
            continue
        if char == "#":
            end = text.find("\n", index)
            index = size if end < 0 else end + 1
            partial = True
            continue
        if char == '"':
            index += 1
            chunk: list[str] = []
            while index < size:
                current = text[index]
                if current == "\\" and index + 1 < size:
                    chunk.append(text[index + 1])
                    index += 2
                    continue
                if current == '"':
                    index += 1
                    break
                chunk.append(current)
                index += 1
            tokens.append(("string", "".join(chunk)))
            continue
        if char.isdigit() or (
            char in "+-"
            and index + 1 < size
            and (text[index + 1].isdigit() or text[index + 1] == ".")
        ):
            match = _NUMBER.match(text, index)
            if match is not None:
                tokens.append(("number", match.group(0)))
                index = match.end()
                continue
        if char.isalpha() or char in "_$":
            match = _IDENT.match(text, index)
            if match is not None:
                tokens.append(("ident", match.group(0)))
                index = match.end()
                continue
        pair = text[index : index + 2]
        if pair in _PUNCT_PAIRS:
            tokens.append(("punct", pair))
            index += 2
            continue
        tokens.append(("punct", char))
        index += 1
    return tokens, partial


def test_quoted_tokenizer_differential():
    rng = random.Random(142)
    alphabet = 'ab"\\ ;\n\r\t/*#=012+-_é中🙂'
    for _ in range(4000):
        text = ''.join(rng.choice(alphabet) for _ in range(rng.randrange(100)))
        assert _tokenize(text) == reference_tokenize(text), repr(text)
    for n in [0, 1, 7, 12, 16, 31, 32, 63, 64, 150, 1000]:
        for suffix in ['', '"', '\\', '\\"', '\\"\\', '\n" /* trailing */']:
            text = '"' + ('é中🙂a' * n) + suffix
            assert _tokenize(text) == reference_tokenize(text), repr(text)


def test_full_parse_preserves_values_and_partial():
    text = '#define IGNORED\nclass CfgPatches { class Generic { title="' + 'Long Unicode é中🙂 ' * 35 + '"; escaped="a\\\"b\\\\c"; aliases[]={"A","B","C"}; value=12; }; };'
    root, partial = parse_cpp(text)
    node = root.child('CfgPatches').child('Generic')
    assert partial and node.own('title') == 'Long Unicode é中🙂 ' * 35
    assert node.own('escaped') == 'a"b\\c'
    assert node.own('aliases') == ['A', 'B', 'C']
    assert node.own('value') == 12


def test_str_subclass_observable_index_behavior():
    class Observable(str):
        def __getitem__(self, key):
            value = super().__getitem__(key)
            if isinstance(key, int) and value == 'a':
                return 'z'
            return value
    text = Observable('"' + 'a' * 100 + '"')
    assert _tokenize(text) == reference_tokenize(text)


def test_mid_string_escape_tail_differential():
    slash = chr(92)
    quote = chr(34)
    prefixes = ('a', 'path', 'long' * 40, chr(0x65e5))
    tails = ('', 'tail', 'x' * 200, chr(0x732b), slash + 'z', slash + quote + 'ending')
    for prefix in prefixes:
        for escaped in ('a', quote, slash, chr(0x65e5)):
            for tail in tails:
                for ending in ('', quote, slash, quote + '; next=2;'):
                    text = quote + prefix + slash + escaped + tail + ending
                    assert _tokenize(text) == reference_tokenize(text), repr(text)
