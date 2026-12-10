"""Contrato compartido de auditoría transaccional (SPEC-V3 §6 y §13).

Un ``AuditWriter`` escribe una entrada con la conexión del llamador y NO hace commit: el cambio de estado y su
auditoría se confirman en la misma transacción. Los módulos que cambian estado reciben el escritor como
parámetro; ``audit.writer`` es el real.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Actor:
    """Quién hace algo. ``steam64`` vacío solo para la sesión de emergencia o para el sistema."""

    steam64: str
    session_id: str
    ip: str
    label: str = ""


SYSTEM = Actor(steam64="", session_id="", ip="", label="system")


@dataclass(frozen=True)
class AuditEntry:
    action: str
    actor: Actor
    target: str = ""
    result: str = "ok"
    detail: str = ""
    at: float | None = None  # None = hora de escritura; el barrido pasa la de vencimiento


AuditWriter = Callable[[sqlite3.Connection, AuditEntry], None]


def null_writer(conn: sqlite3.Connection, entry: AuditEntry) -> None:
    """Escritor que no escribe nada (tests que no miran la auditoría)."""


def memory_writer() -> tuple[AuditWriter, list[AuditEntry]]:
    """Escritor que guarda las entradas en una lista (tests que sí la miran)."""
    entries: list[AuditEntry] = []

    def write(conn: sqlite3.Connection, entry: AuditEntry) -> None:
        entries.append(entry)

    return write, entries
