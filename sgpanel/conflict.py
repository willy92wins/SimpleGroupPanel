"""Solape «conectado al panel y jugando» (SPEC-V3 §10; firma EXACT de §13).

Módulo puro: no lee el reloj, ni la red, ni la base de datos. Decide el
llamador qué sesiones están vivas, quién está online y a quién alcanza la
regla; aquí solo se cruzan esos tres conjuntos.

Contrato de entrada (`SessionInfoLike`)
---------------------------------------
`overlaps` **no** importa `sgpanel.sessions` (lo escribe otro carril a la vez).
Acepta cualquier objeto con dos atributos de solo lectura, ambos `str`:

- `session_id`: id público de la sesión (`user_sessions.session_id`, §5).
- `steam64`: dueño de la sesión; `''` identifica la sesión de emergencia
  (§12) y se ignora siempre, aunque `''` apareciera en una fuente.

`SessionInfo` de `sgpanel/sessions.py` cumple el contrato con holgura. Las
sesiones deben llegar **ya filtradas** por lo que §10 llama «sesión viva en el
panel»: `ended_at IS NULL` y `now - last_seen <= LIVE_SEEN_WITHIN_S`. Es el
llamador quien tiene el reloj: normalmente
`sessions.active(db, now, seen_within_s=LIVE_SEEN_WITHIN_S)`.

Fuentes y salud
---------------
`online_rcon`: Steam64 online según RCon. El llamador traduce los GUID de la
lista `players` con `identity.steam64_to_guid` (`sgpanel/identity.py:42`), tal
como ya se hace en `app.py:661-662`. `online_adm`: Steam64 cuyo último evento
ADM de la generación vigente es `connected`. En ambos, `None` significa
«fuente caída o no disponible» (§10: «fuente caída» no es «desconectado»).

Si las dos son `None`, la regla no se evalúa y se devuelve `None`. Con una
sola fuente viva se evalúa con ella: una lista vacía es «nadie juega», no
«no se sabe». Si una fuente está caída, `sources` simplemente no la nombra.

Alcance
-------
`in_scope(steam64)` aplica `[conflict] scope` (§2, §10). Solo se consulta
para Steam64 online, de sesiones vivas y no anónimas; nunca con `''`.

Orden determinista
------------------
`overlaps` devuelve un `Overlap` por Steam64, en el orden de primera aparición
en `sessions`; `session_ids`, en orden de aparición y sin repetidos (una
entrada duplicada en `sessions` no duplica el id); `sources`, siempre en el
orden fijo de `SOURCES` (`rcon` antes que `adm`), sin depender del orden de
iteración de un `set`.

Cuentas alternativas (BRIEF H5 §3)
----------------------------------
`linked(steam64)` da las **demás** cuentas del grupo de esa cuenta (las
alternativas que declaró y la cuenta que la declaró; ver
`users.linked_accounts`). Con él, la sesión del panel de A cuenta como A o como
cualquiera de su grupo: el solape salta tanto con «panel con la principal y
juego con la alternativa» como al revés. `Overlap.steam64` sigue siendo la
cuenta de la sesión del panel (a la que se asocia la incidencia) y
`Overlap.accounts` dice qué cuenta del grupo está online, en orden
determinista: primero la del panel, luego las demás ordenadas. Sin `linked`, el
grupo es la propia cuenta y `accounts` es `(steam64,)`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

#: Ventana de §10 para considerar viva una sesión del panel: cualquier petición
#: autenticada (`last_seen`) en los últimos 90 s. La usa el llamador.
LIVE_SEEN_WITHIN_S = 90.0

#: Nombres de fuente que aparecen en `Overlap.sources`, en orden fijo.
SOURCE_RCON = "rcon"
SOURCE_ADM = "adm"
SOURCES: tuple[str, ...] = (SOURCE_RCON, SOURCE_ADM)


class SessionInfoLike(Protocol):
    """Lo único que `overlaps` necesita de una sesión del panel.

    Es un Protocol estructural: `sgpanel.sessions.SessionInfo` lo cumple sin
    registrarse ni heredar. Se declara aquí (y no se importa) porque
    `sessions.py` lo escribe otro carril; este módulo no depende de su
    existencia, solo de estos dos atributos.
    """

    @property
    def session_id(self) -> str: ...

    @property
    def steam64(self) -> str: ...


@dataclass(frozen=True)
class Overlap:
    """Un Steam64 conectado al panel y jugando a la vez (§10).

    - `steam64`: cuenta de la sesión del panel; es la que identifica la
      incidencia, aunque quien esté jugando sea una alternativa (BRIEF H5 §3).
    - `session_ids`: sesiones del panel implicadas (puede haber varias abiertas
      a la vez, p. ej. dos navegadores).
    - `sources`: fuentes que lo ven jugando, en el orden de `SOURCES`; al menos
      una.
    - `accounts`: cuentas del grupo que están online, con la del panel primero y
      el resto ordenadas. Con `(steam64,)` es el caso de siempre; con más de
      una, o con un elemento distinto de `steam64`, está jugando una alternativa.
    """

    steam64: str
    session_ids: tuple[str, ...]
    sources: tuple[str, ...]
    accounts: tuple[str, ...] = ()


def account_group(
    steam64: str, linked: Callable[[str], frozenset[str]] | None
) -> tuple[str, ...]:
    """Cuenta del panel y su grupo de alternativas, en orden determinista.

    El orden es la cuenta primero y el resto ordenadas: de ahí sale el orden de
    `Overlap.accounts`. `linked is None` = sin alternativas: el grupo es la
    cuenta sola.
    """
    if linked is None:
        return (steam64,)
    try:
        others = {str(item) for item in linked(steam64) if str(item)}
    except Exception:  # noqa: BLE001 - un lector roto no debe tumbar la regla
        return (steam64,)
    return (steam64, *sorted(others - {steam64}))


def overlaps(
    sessions: Sequence[SessionInfoLike],
    online_rcon: set[str] | None,
    online_adm: set[str] | None,
    in_scope: Callable[[str], bool],
    linked: Callable[[str], frozenset[str]] | None = None,
) -> list[Overlap] | None:
    """Solapes de §10; `None` si ninguna fuente está disponible.

    `sessions` ya viene filtrado (ver el docstring del módulo). El resultado
    nunca contiene a la sesión de emergencia, ni cuentas fuera de alcance.
    `linked` (opcional) amplía cada sesión a su grupo de alternativas (BRIEF
    H5 §3): `in_scope` se consulta con la cuenta del panel, no con la que juega.
    """
    if online_rcon is None and online_adm is None:
        return None

    # dict conserva el orden de inserción: da el orden de la lista de salida.
    ids: dict[str, list[str]] = {}
    sources_by: dict[str, tuple[str, ...]] = {}
    accounts_by: dict[str, list[str]] = {}

    for session in sessions:
        steam64 = session.steam64
        if not steam64:
            # Sesión de emergencia (§12): sin persona detrás, no hay solape.
            continue
        group = account_group(steam64, linked)
        sources: list[str] = []
        matched: set[str] = set()
        for name, source in ((SOURCE_RCON, online_rcon), (SOURCE_ADM, online_adm)):
            if source is None:
                continue
            hit = {account for account in group if account in source}
            if not hit:
                continue
            sources.append(name)
            matched |= hit
        if not sources:
            continue
        # Orden del grupo (la cuenta del panel primero), no el de las fuentes:
        # RCon y ADM pueden ver cuentas distintas del mismo grupo.
        online = [account for account in group if account in matched]
        if steam64 not in ids:
            if not in_scope(steam64):
                continue
            ids[steam64] = []
            sources_by[steam64] = tuple(sources)
            accounts_by[steam64] = []
        if session.session_id not in ids[steam64]:
            ids[steam64].append(session.session_id)
        for account in online:
            if account not in accounts_by[steam64]:
                accounts_by[steam64].append(account)

    return [
        Overlap(
            steam64=steam64,
            session_ids=tuple(session_ids),
            sources=sources_by[steam64],
            accounts=tuple(accounts_by[steam64]),
        )
        for steam64, session_ids in ids.items()
    ]
