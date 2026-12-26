"""Comparar textos sin mirar mayúsculas ni tildes: la búsqueda del chat y la de eventos."""

from __future__ import annotations

import unicodedata


class _Letters(dict[int, str]):
    """Cada letra sin su tilde. Recordarlas cuesta la tercera parte que normalizar cada texto entero."""

    def __missing__(self, code: int) -> str:
        plain = "".join(char for char in unicodedata.normalize("NFKD", chr(code)) if not unicodedata.combining(char))
        self[code] = plain
        return plain


_LETTERS = _Letters()


def plain(text: str) -> str:
    """Sin mayúsculas ni tildes: `camion` encuentra «Camión» y `nandu`, «Ñandú»."""
    return text.lower() if text.isascii() else text.translate(_LETTERS).casefold()
