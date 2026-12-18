"""Textos de idioma de los `stringtable.csv` de los PBO.

El juego trae los textos en `dta/languagecore.pbo` y un mod puede traer el suyo
para redefinir una clave. La primera columna del CSV es la clave, en minúsculas
y con prefijo `str_` (p. ej. `str_cfgvehicles_tshirt_dyed1`); el config la
referencia como `$STR_cfgvehicles_...`, que es la misma clave con un `$` delante
y sin distinguir mayúsculas.

De cada fila se queda un solo texto, el de la primera columna presente de
`LANGUAGES` que no esté vacía. Un CSV que no se entiende (bytes que no son
texto, cabecera sin ninguna de esas columnas) devuelve None y el catálogo lo
ignora: un mod con los textos rotos no puede tumbar el catálogo.
"""

from __future__ import annotations

import csv
import io
import re

#: Cabecera obligatoria de la columna de claves en el formato BIS.
KEY_COLUMN = "language"

#: Columnas de texto, en orden de preferencia.
LANGUAGES = ("spanish", "english", "original")

#: Prefijo de las referencias del config, que no forma parte de la clave.
REFERENCE = "$str_"


def key_of(value: str) -> str:
    """Clave de tabla de una celda o de una referencia `$STR_...` del config."""
    return value.strip().lstrip("$").lower()


def is_reference(value: str) -> bool:
    """¿El `displayName` apunta a la tabla de textos en vez de ser literal?"""
    return value.strip().lower().startswith(REFERENCE)


def _decode(data: bytes) -> str | None:
    """Texto del CSV: UTF-8 (con BOM si lo trae) y, si no, la página 1252."""
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


#: Campo RFC 4180 (entrecomillado con `""` escapado, o sin comillas) + separador.
_CSV_FIELD = re.compile(
    r'(?:"[^"]*+(?:""[^"]*+)*+"|[^",\r\n]*+)(?:,|\r\n|\r|\n|\Z)'
)


def _has_valid_quotes(text: str) -> bool:
    """Comprueba comillas RFC 4180: ningún campo sin entrecomillar lleva `"`."""
    pos = 0
    end = len(text)
    while pos < end:
        match = _CSV_FIELD.match(text, pos)
        if match is None:
            return False
        next_pos = match.end()
        if next_pos == pos:
            return False
        pos = next_pos
    return True


def parse_table(data: bytes) -> dict[str, str] | None:
    """Tabla `clave en minúsculas -> texto` de un `stringtable.csv`, o None."""
    text = _decode(data)
    if text is None or ('"' in text and not _has_valid_quotes(text)):
        return None
    rows = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(rows, None)
        if not header:
            return None
        columns = [column.strip().lower() for column in header]
        if columns[0] != KEY_COLUMN:
            return None
        value_columns = columns[1:]
        wanted = [
            value_columns.index(language) + 1
            for language in LANGUAGES
            if language in value_columns
        ]
        if not wanted:
            return None
        table: dict[str, str] = {}
        for row in rows:
            if not row:
                continue
            key = key_of(row[0])
            if not key:
                continue
            for index in wanted:
                cell = row[index].strip() if index < len(row) else ""
                if cell:
                    table[key] = cell
                    break
        return table
    except csv.Error:
        return None
