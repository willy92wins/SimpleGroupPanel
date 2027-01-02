"""Configuración binaria (*.bin* con firma `\\0raP`) de los PBO.

El fichero lleva una cabecera de 16 bytes (firma, bandera de endianness y dos
enteros que aquí no se usan) y un cuerpo por clase con esta forma:

    parent:cstring  n:compressed-int  n * entrada

y cada entrada es una de:

    0 clase anidada   name:cstring  offset:u32 (absoluto del cuerpo)
    1 escalar         subtype:u8  name:cstring  valor
    2 array           name:cstring  array
    3 clase externa   name:cstring
    4 clase borrada   name:cstring
    5 array con `+=`  flags:u32  name:cstring  array

Los valores escalares son 0 cadena, 1 float32, 2 int32, 3 int64 y 4 token
suelto (enumeraciones). Los arrays guardan un byte de tipo por elemento y el
tipo 3 es un array anidado.

`config.bin` puede venir además comprimido entero con el LZSS relativo de
pboProject (como lo deja Mikero); en ese caso no empieza por la firma y se
prueba a expandir antes de rendirse.

El árbol que devuelve `parse_config` es **sin resolver**: cada clase guarda su
padre declarado y sus propiedades propias como lista ordenada de operaciones
(`set`, `append`, `delete`), para que la mezcla pueda imitar al motor.

Referencia de formato: CympakHardLife/DayZ-Override-Builder (`source/bin.go`,
MIT). Implementación propia sobre el formato documentado.
"""

from __future__ import annotations

import struct
from typing import Any

from .pbo import MAX_PACKED_INPUT, PboError, lzss_expand

MAGIC = b"\x00raP"

OP_SET = "set"
OP_APPEND = "append"
OP_DELETE = "delete"

MAX_DEPTH = 128
MAX_WORK = 4_000_000
MAX_STRING = 1 << 20
MAX_COUNT = 1 << 24
MAX_EXPANDED = 64 * 1024 * 1024

_SCALAR_STRING = 0
_SCALAR_FLOAT = 1
_SCALAR_INT = 2
_SCALAR_INT64 = 3
_SCALAR_TOKEN = 4


class RapError(Exception):
    """`config.bin` sin firma, truncado, corrupto u ofuscado."""


class RapClass:
    """Clase de configuración sin resolver.

    `ops` guarda, por nombre de propiedad en minúsculas, la lista ordenada de
    operaciones declaradas en esta clase. `classes` indexa las clases hijas en
    minúsculas y conserva el nombre canónico en cada nodo.
    """

    __slots__ = (
        "name",
        "parent",
        "ops",
        "classes",
        "extern",
        "deleted",
        "reset",
        "forward_parent",
        "mod",
    )

    def __init__(
        self,
        name: str = "",
        parent: str = "",
        extern: bool = False,
        deleted: bool = False,
        mod: str | None = None,
        reset: bool = False,
        forward_parent: bool = False,
    ):
        self.name = name
        self.parent = parent
        self.ops: dict[str, list[tuple[str, Any]]] = {}
        self.classes: dict[str, "RapClass"] = {}
        self.extern = extern
        self.deleted = deleted
        self.reset = reset
        self.forward_parent = forward_parent
        self.mod = mod

    # -- construcción ---------------------------------------------------
    def set(self, name: str, value: Any) -> None:
        self.ops[_key(name)] = [(OP_SET, value)]

    def append(self, name: str, value: Any) -> None:
        self.ops.setdefault(_key(name), []).append((OP_APPEND, value))

    def delete(self, name: str) -> None:
        self.ops.setdefault(_key(name), []).append((OP_DELETE, None))

    def add(self, child: "RapClass") -> "RapClass":
        """Añade o reabre una clase hija sin distinguir mayúsculas."""
        key = _key(child.name)
        current = self.classes.get(key)
        if current is None:
            self.classes[key] = child
            return child
        current.absorb(child)
        return current

    def child(self, name: str) -> "RapClass | None":
        return self.classes.get(_key(name))

    def own(self, name: str) -> Any:
        """Valor de la propiedad tal como la declara esta clase (sin herencia)."""
        ops = self.ops.get(_key(name))
        if not ops:
            return None
        value: Any = None
        owned = False
        for op, payload in ops:
            if op == OP_SET:
                value = payload
                owned = False
            elif op == OP_APPEND:
                if owned:
                    value.extend(list(payload))
                else:
                    value = list(value) + list(payload) if isinstance(value, list) else list(payload)
                    owned = True
            else:
                value = None
                owned = False
        return value

    def declares(self, name: str) -> bool:
        return _key(name) in self.ops

    def absorb(self, other: "RapClass", mod: str | None = None) -> None:
        """Funde `other` en esta clase, imitando una reapertura del motor.

        Las clases hijas se copian: los árboles parseados de un addon son
        inmutables y se pueden mezclar varias veces sin contaminarse.
        """
        if other.name and not self.name:
            self.name = other.name
        incoming_mod = mod if mod is not None else other.mod
        if other.deleted:
            self.parent = ""
            self.deleted = True
            self.reset = False
            self.forward_parent = False
            self.ops.clear()
            self.classes.clear()
            self.extern = False
            self.mod = incoming_mod
            return
        if self.deleted:
            if other.extern:
                return
            self.parent = ""
            self.ops.clear()
            self.classes.clear()
            self.deleted = False
            self.extern = False
            self.reset = True
            self.forward_parent = False
            self.mod = incoming_mod
            if other.parent and not other.forward_parent:
                self.parent = other.parent
        elif other.reset:
            self.parent = ""
            self.ops.clear()
            self.classes.clear()
            self.deleted = False
            self.extern = False
            self.reset = True
            self.forward_parent = False
            self.mod = incoming_mod
            if other.parent and not other.forward_parent:
                self.parent = other.parent
        else:
            was_extern = self.extern
            if other.parent:
                self.parent = other.parent
                self.forward_parent = (
                    was_extern and not other.extern and other.forward_parent
                )
            elif was_extern and not other.extern:
                self.forward_parent = bool(self.parent)
            elif was_extern:
                self.forward_parent = False
            self.deleted = False
            self.extern = was_extern and other.extern
            if incoming_mod is not None:
                self.mod = incoming_mod
        for key, ops in other.ops.items():
            current = self.ops.get(key)
            if current is None:
                self.ops[key] = list(ops)
                continue
            for op, payload in ops:
                if op == OP_SET:
                    current[:] = [(OP_SET, payload)]
                else:
                    current.append((op, payload))
        for key, node in other.classes.items():
            current = self.classes.get(key)
            if current is None:
                self.classes[key] = node.copy(mod)
            else:
                current.absorb(node, mod)

    def copy(self, mod: str | None = None) -> "RapClass":
        """Copia profunda; `mod` sustituye el origen si se indica."""
        node = RapClass(
            name=self.name,
            parent=self.parent,
            extern=self.extern,
            deleted=self.deleted,
            mod=self.mod if mod is None else mod,
            reset=self.reset,
            forward_parent=self.forward_parent,
        )
        node.ops = {key: list(ops) for key, ops in self.ops.items()}
        node.classes = {key: child.copy(mod) for key, child in self.classes.items()}
        return node

    # -- serialización --------------------------------------------------
    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "parent": self.parent,
            "extern": self.extern,
            "deleted": self.deleted,
            "reset": self.reset,
            "forward_parent": self.forward_parent,
            "ops": {key: [[op, value] for op, value in ops] for key, ops in self.ops.items()},
            "classes": {key: node.to_json() for key, node in self.classes.items()},
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "RapClass":
        node = cls(
            name=raw.get("name", ""),
            parent=raw.get("parent", ""),
            extern=bool(raw.get("extern", False)),
            deleted=bool(raw.get("deleted", False)),
            reset=bool(raw.get("reset", False)),
            forward_parent=bool(raw.get("forward_parent", False)),
        )
        for key, ops in raw.get("ops", {}).items():
            node.ops[key] = [(op, value) for op, value in ops]
        for key, child in raw.get("classes", {}).items():
            node.classes[key] = cls.from_json(child)
        return node


def _key(name: str) -> str:
    return name.lower()


class _Reader:
    __slots__ = ("data", "pos", "endian")

    def __init__(self, data: bytes, pos: int, endian: str = "<"):
        self.data = data
        self.pos = pos
        self.endian = endian

    def u8(self) -> int:
        if self.pos >= len(self.data):
            raise RapError("config.bin truncado")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def u32(self) -> int:
        if self.pos + 4 > len(self.data):
            raise RapError("config.bin truncado")
        value = struct.unpack_from(self.endian + "I", self.data, self.pos)[0]
        self.pos += 4
        return value

    def i32(self) -> int:
        if self.pos + 4 > len(self.data):
            raise RapError("config.bin truncado")
        value = struct.unpack_from(self.endian + "i", self.data, self.pos)[0]
        self.pos += 4
        return value

    def i64(self) -> int:
        if self.pos + 8 > len(self.data):
            raise RapError("config.bin truncado")
        value = struct.unpack_from(self.endian + "q", self.data, self.pos)[0]
        self.pos += 8
        return value

    def f32(self) -> float:
        if self.pos + 4 > len(self.data):
            raise RapError("config.bin truncado")
        value = struct.unpack_from(self.endian + "f", self.data, self.pos)[0]
        self.pos += 4
        return value

    def cstring(self, limit: int = MAX_STRING) -> str:
        start = self.pos
        end = self.data.find(b"\x00", start)
        if end < 0:
            raise RapError("cadena sin terminar en config.bin")
        if end - start > limit:
            raise RapError("cadena demasiado larga en config.bin")
        self.pos = end + 1
        return self.data[start:end].decode("latin-1")

    def count(self) -> int:
        value = 0
        shift = 0
        while True:
            byte = self.u8()
            value |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
            if shift > 35:
                raise RapError("entero comprimido no válido en config.bin")
        if value > MAX_COUNT:
            raise RapError("número de elementos excesivo en config.bin")
        return value


def _scalar(reader: _Reader, subtype: int) -> Any:
    if subtype == _SCALAR_STRING or subtype == _SCALAR_TOKEN:
        return reader.cstring()
    if subtype == _SCALAR_FLOAT:
        return reader.f32()
    if subtype == _SCALAR_INT:
        return reader.i32()
    if subtype == _SCALAR_INT64:
        return reader.i64()
    raise RapError(f"tipo de valor desconocido {subtype}")


def _array(reader: _Reader, depth: int, work: list[int]) -> list[Any]:
    if depth > MAX_DEPTH:
        raise RapError("arrays anidados demasiado profundos")
    total = reader.count()
    out: list[Any] = []
    for _ in range(total):
        work[0] += 1
        if work[0] > MAX_WORK:
            raise RapError("config.bin demasiado grande para analizarlo")
        kind = reader.u8()
        if kind == 3:
            out.append(_array(reader, depth + 1, work))
        else:
            out.append(_scalar(reader, kind))
    return out


def _body(reader: _Reader, depth: int, work: list[int]) -> RapClass:
    if depth > MAX_DEPTH:
        raise RapError("clases anidadas demasiado profundas")
    node = RapClass(parent=reader.cstring())
    total = reader.count()
    for _ in range(total):
        work[0] += 1
        if work[0] > MAX_WORK:
            raise RapError("config.bin demasiado grande para analizarlo")
        kind = reader.u8()
        if kind == 0:
            name = reader.cstring()
            offset = reader.u32()
            if offset >= len(reader.data):
                raise RapError(f"cuerpo de la clase {name} fuera del fichero")
            child = _body(_Reader(reader.data, offset, reader.endian), depth + 1, work)
            child.name = name
            node.add(child)
        elif kind == 1:
            subtype = reader.u8()
            name = reader.cstring()
            node.set(name, _scalar(reader, subtype))
        elif kind == 2:
            name = reader.cstring()
            node.set(name, _array(reader, 0, work))
        elif kind == 3:
            node.add(RapClass(name=reader.cstring(), extern=True))
        elif kind == 4:
            node.add(RapClass(name=reader.cstring(), deleted=True))
        elif kind == 5:
            _flags = reader.u32()
            name = reader.cstring()
            node.append(name, _array(reader, 0, work))
        else:
            raise RapError(f"tipo de entrada desconocido {kind}")
    return node


def parse_bin(data: bytes) -> RapClass:
    """Analiza un `config.bin` ya descomprimido."""
    if not data.startswith(MAGIC):
        raise RapError("config.bin sin firma raP")
    if len(data) < 16:
        raise RapError("cabecera raP truncada")
    endian = ">" if data[5] == 1 else "<"
    error: RapError | None = None
    for start in (16, 12):
        if start >= len(data):
            continue
        work = [0]
        try:
            root = _body(_Reader(data, start, endian), 0, work)
        except RapError as exc:
            error = exc
            continue
        root.name = ""
        return root
    raise error or RapError("config.bin sin cuerpo")


def parse_config(data: bytes) -> RapClass:
    """Devuelve el árbol de un config binario, con o sin compresión global."""
    if data.startswith(MAGIC):
        return parse_bin(data)
    if not 8 <= len(data) <= MAX_PACKED_INPUT:
        raise RapError("config.bin comprimido de tamaño no válido")
    try:
        expanded = lzss_expand(data, MAX_EXPANDED)
    except PboError as exc:  # pragma: no cover - lzss_expand no lanza hoy
        raise RapError(str(exc)) from exc
    if not expanded.startswith(MAGIC):
        raise RapError("config.bin sin firma raP")
    return parse_bin(expanded)
