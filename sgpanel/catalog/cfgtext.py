"""Parser mínimo de `config.cpp` (texto) para los PBO de mods.

No hay preprocesador: si aparece `#include`, `#define` o cualquier otra
directiva `#`, el addon se marca `partial` y se sigue analizando lo que haya.
Se entienden clases con herencia, reaperturas, declaraciones adelantadas
(`class X;`), `delete`, escalares, arrays (también anidados) y `+=`.

El árbol resultante es el mismo `RapClass` sin resolver que produce `rap.py`,
así que la mezcla no distingue de dónde vino cada clase.
"""

from __future__ import annotations

import re
from typing import Any

from .rap import RapClass

_NUMBER = re.compile(r"[-+]?(?:0[xX][0-9a-fA-F]+|(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?)")
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")

_PUNCT_PAIRS = ("+=", "&&", "||", "==")


class CfgTextError(Exception):
    """`config.cpp` que no se puede analizar en absoluto."""


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens = tokens
        self.pos = 0

    # -- utilidades -----------------------------------------------------
    def peek(self, offset: int = 0) -> tuple[str, str] | None:
        index = self.pos + offset
        if index >= len(self.tokens):
            return None
        return self.tokens[index]

    def next(self) -> tuple[str, str] | None:
        token = self.peek()
        if token is not None:
            self.pos += 1
        return token

    def accept(self, value: str) -> bool:
        token = self.peek()
        if token is not None and token[1] == value:
            self.pos += 1
            return True
        return False

    def expect(self, value: str) -> bool:
        return self.accept(value)

    def skip_statement(self) -> None:
        """Salta hasta el `;` de nivel actual o hasta cerrar el bloque."""
        depth = 0
        while True:
            token = self.next()
            if token is None:
                return
            kind, value = token
            if kind != "punct":
                continue
            if value in ("{", "(", "["):
                depth += 1
            elif value in ("}", ")", "]"):
                if depth == 0:
                    if value == "}":
                        self.pos -= 1
                        return
                    raise CfgTextError(f'cierre inesperado: {value}')
                depth -= 1
            elif value == ";" and depth == 0:
                return

    # -- gramática ------------------------------------------------------
    def parse_body(self) -> RapClass:
        body = RapClass()
        while True:
            token = self.peek()
            if token is None:
                return body
            kind, value = token
            if kind == "punct" and value == "}":
                return body
            if kind == "punct" and value == ";":
                self.pos += 1
                continue
            if kind == "ident":
                keyword = value.lower()
                if keyword == "class":
                    self._parse_class(body)
                    continue
                if keyword in ("enum", "enums"):
                    self._parse_enum(body)
                    continue
                if keyword == "delete":
                    self.pos += 1
                    name = self.next()
                    if name is not None and name[0] == "ident":
                        body.add(RapClass(name=name[1], deleted=True))
                    self.accept(";")
                    continue
                self._parse_property(body)
                continue
            # Cualquier otra cosa: se ignora hasta el siguiente separador.
            self.skip_statement()

    def _parse_class(self, parent: RapClass) -> None:
        self.pos += 1  # 'class'
        name_token = self.next()
        if name_token is None or name_token[0] != "ident":
            self.skip_statement()
            return
        name = name_token[1]
        base = ""
        if self.accept(":"):
            base_token = self.next()
            if base_token is not None and base_token[0] == "ident":
                base = base_token[1]
            else:
                self.skip_statement()
                return
        if self.accept(";"):
            parent.add(RapClass(name=name, parent=base, extern=True))
            return
        if not self.accept("{"):
            self.skip_statement()
            return
        body = self.parse_body()
        self.expect("}")
        self.accept(";")
        node = RapClass(name=name, parent=base)
        node.ops = body.ops
        node.classes = body.classes
        parent.add(node)

    def _parse_enum(self, parent: RapClass) -> None:
        # Un `enum` se trata como una clase: sus valores son propiedades.
        self.pos += 1
        name_token = self.next()
        if name_token is None or name_token[0] != "ident":
            self.skip_statement()
            return
        if self.accept(";"):
            return
        if not self.accept("{"):
            self.skip_statement()
            return
        body = self.parse_body()
        self.expect("}")
        self.accept(";")
        node = RapClass(name=name_token[1])
        node.ops = body.ops
        node.classes = body.classes
        parent.add(node)

    def _parse_property(self, body: RapClass) -> None:
        name_token = self.next()
        if name_token is None:
            return
        name = name_token[1]
        if self.accept("["):
            self.accept("]")
        token = self.peek()
        if token is None or token[0] != "punct" or token[1] not in ("=", "+="):
            self.skip_statement()
            return
        operator_token = self.next()
        operator = operator_token[1] if operator_token is not None else "="
        value = self._parse_value()
        # Consume lo que sobre hasta el `;` (expresiones que no interpretamos).
        while True:
            extra = self.peek()
            if extra is None:
                break
            if extra[0] == "punct" and extra[1] in (";", "}"):
                break
            self.pos += 1
        self.accept(";")
        if operator == "+=":
            body.append(name, value if isinstance(value, list) else [value])
        else:
            body.set(name, value)

    def _parse_value(self) -> Any:
        token = self.peek()
        if token is None:
            return None
        kind, value = token
        if kind == "punct" and value == "{":
            return self._parse_array()
        self.pos += 1
        if kind == "string":
            return value
        if kind == "number":
            return _number(value)
        return value

    def _parse_array(self) -> list[Any]:
        self.pos += 1  # '{'
        out: list[Any] = []
        while True:
            token = self.peek()
            if token is None:
                return out
            kind, value = token
            if kind == "punct" and value == "}":
                self.pos += 1
                return out
            if kind == "punct" and value == ",":
                self.pos += 1
                continue
            out.append(self._parse_value())


def _number(text: str) -> int | float:
    lowered = text.lower()
    try:
        if lowered.lstrip("+-").startswith("0x"):
            return int(text, 16)
        if any(mark in lowered for mark in (".", "e")):
            return float(text)
        return int(text, 10)
    except ValueError:  # pragma: no cover - el tokenizador ya lo acota
        return 0


def _tokenize(text: str) -> tuple[list[tuple[str, str]], bool]:
    tokens: list[tuple[str, str]] = []
    partial = False
    index = 0
    size = len(text)
    plain = type(text) is str
    find = text.find if plain else None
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
            if plain and index < size:
                first = text[index]
                if first == '"':
                    tokens.append(("string", ""))
                    index += 1
                    continue
                if first != "\\":
                    close = find('"', index + 1)
                    end = size if close < 0 else close
                    if close == index + 1:
                        tokens.append(("string", first))
                        index = close + 1
                        continue
                    escape = find("\\", index + 1, end)
                    if escape < 0:
                        tokens.append(("string", text[index:end]))
                        index = size if close < 0 else close + 1
                        continue
                    chunk = [text[index:escape]]
                    index = escape
                    if index + 1 < size:
                        chunk.append(text[index + 1])
                        index += 2
                    else:
                        chunk.append("\\")
                        index = size
                    if index <= end and find("\\", index, end) < 0:
                        chunk.append(text[index:end])
                        tokens.append(("string", "".join(chunk)))
                        index = size if close < 0 else close + 1
                        continue
                else:
                    chunk = []
            else:
                chunk = []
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
            char == "."
            and index + 1 < size
            and text[index + 1].isdigit()
        ) or (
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


def parse_cpp(text: str) -> tuple[RapClass, bool]:
    """Analiza `config.cpp` y devuelve (árbol, `partial`)."""
    if not isinstance(text, str):
        raise CfgTextError("config.cpp debe ser texto")
    tokens, partial = _tokenize(text)
    root = _Parser(tokens).parse_body()
    root.name = ""
    return root, partial
