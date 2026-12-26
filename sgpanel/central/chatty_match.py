"""Alerta anti stream sniping: coincidencia aproximada de nicks (PLAN-FINAL §4.B).

Cuando un jugador **conectado** del servidor tiene un nick (actual o pasado, de
Steam, DayZ o CFTools) que se parece al de una cuenta **presente en el chat** de
un canal seguido, se abre la incidencia `stream_sniping_suspect` (severidad
`warning`) en el servidor donde juega ese jugador, si ese servidor es el mismo
en el que está conectado el streamer (su Steam64 del canal). Si está en otro
servidor, el streamer no está conectado o el canal no tiene Steam64, la
coincidencia se guarda igualmente como `possible` y abre (o toca) la incidencia
silenciosa `stream_sniping_possible` (severidad `info`), con el motivo en la
evidencia (`reason` y, si se conoce, `streamer_server_id`).

**Es un indicio, no una prueba.** Solo pilla al sniper descuidado: quien mire sin
sesión iniciada o con otra cuenta es invisible. De ahí la severidad `warning`,
la lista de exclusión (bots y nombres comunes como «Survivor») y la clave diaria
con `reopen=False` (un admin que la cierra no la ve resucitar ese día).

Rendimiento (PLAN-FINAL §4.B): no es un producto cruzado. La igualdad
normalizada se acepta directamente (score 1.0); para el resto se filtran
candidatos por índices invertidos de pares de caracteres contados **con
multiplicidad**: bigramas (cota `(1,5t - 1)(la+lb) - 1`) y, donde esa cota no
pasa de 0, pares a distancia 1 o 2 (cota `(t - 0,5)(la+lb) - 1`); ningún par
que alcance el umbral las incumple (demostración en `_Matcher.best`),
por ventana de longitudes (`2·min/(la+lb) >= t`) y por `quick_ratio` de
`SequenceMatcher`; solo los que pasan llegan a `ratio()`.

Dos nombres iguales salvo que uno acaba en número («Carlos» y «carlos1988»)
puntúan `NUMBER_SCORE`. Se buscan aparte, por igualdad (`_Matcher.number_apart`).
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from difflib import SequenceMatcher
from itertools import chain
from typing import Any, Callable, Iterable

from .. import audit, incidents
from ..config import Config
from .chatty import (
    ChattyStore,
    day_suffix,
    name_score,
    normalize_exact,
    normalize_loose,
)
from .config import ChattyConfig

#: Reglas de la bandeja de incidencias: mismo servidor y posible (silenciosa).
RULE = "stream_sniping_suspect"
RULE_POSSIBLE = "stream_sniping_possible"

#: Motivos de una coincidencia `possible` (van en `evidence.reason`).
REASON_OTHER_SERVER = "other_server"
REASON_STREAMER_OFFLINE = "streamer_offline"
REASON_NO_STREAMER_STEAM64 = "no_streamer_steam64"

#: Etiqueta humana del origen del nick (va al título).
SOURCE_LABELS: dict[str, str] = {
    "steam_current": "nombre de Steam",
    "steam_past": "nombre anterior de Steam",
    "dayz": "nombre de DayZ",
    "cftools": "nombre de CFTools",
}

#: Tope de pares que se copian a la evidencia.
MAX_EVIDENCE_MATCHES = 10

#: Parecido de dos nombres iguales salvo que uno acaba en número.
NUMBER_SCORE = 0.95

#: El número del final, con los signos que lleve («_1988», «(13)»).
_END_NUMBER = re.compile(r"\d[\d\W_]*$")


def without_number(name: str) -> str:
    """El nombre normalizado sin el número del final, o "" si no acaba en número.

    `normalize_loose` lee antes casi todas las cifras como letras («carlos1988» es
    «carlosi9bb»), y así tiene que ser: el 10 de «Anton10» son letras.
    """
    cut = _END_NUMBER.sub("", name)
    return normalize_loose(cut) if cut != name else ""


def _pair_keys(text: str, reach: int) -> list[str]:
    """Pares `text[i] + text[j]` con `1 <= j - i <= reach`, uno por aparición.

    Con `reach=1` son los bigramas; con `reach=2` se suman los pares que saltan
    un carácter (`abc` da `ab`, `ac` y `bc`). La `k`-ésima repetición de un par
    lleva sufijo (`ab`, `ab\\x001`, `ab\\x002`…): así dos textos comparten
    exactamente `min(apariciones en uno, apariciones en otro)` claves por par, y
    contar claves comunes distintas es contar pares comunes **con multiplicidad**
    (un nick repetitivo como `lalalalala` comparte 9 bigramas consigo mismo
    aunque solo tenga 2 distintos). El par ocupa siempre los dos primeros
    caracteres, de modo que las claves no chocan entre sí.
    """
    seen: dict[str, int] = {}
    keys: list[str] = []
    size = len(text)
    for start in range(size - 1):
        for end in range(start + 1, min(start + reach, size - 1) + 1):
            pair = text[start] + text[end]
            repeat = seen.get(pair, 0)
            seen[pair] = repeat + 1
            keys.append(pair if not repeat else f"{pair}\x00{repeat}")
    return keys


class _PairIndex:
    """Índice invertido de pares de caracteres (ver `_pair_keys`)."""

    def __init__(self, reach: int) -> None:
        self.reach = reach
        self.index: dict[str, set[int]] = {}

    def add(self, position: int, norm: str) -> None:
        for key in _pair_keys(norm, self.reach):
            self.index.setdefault(key, set()).add(position)

    def candidates(self, needle: str, needs: dict[int, int], lengths: list[int]) -> list[int]:
        """Posiciones cuyos pares comunes con `needle` llegan al mínimo de su longitud.

        `needs` da el mínimo por longitud del nombre (todos >= 1); las longitudes
        que no están se ignoran.
        """
        index = self.index
        # Pares comunes con multiplicidad por posición (el recuento va en C).
        shared = Counter(chain.from_iterable(index.get(key, ()) for key in _pair_keys(needle, self.reach)))
        floor = min(needs.values())
        out: list[int] = []
        for position, count in shared.items():
            if count < floor:
                continue
            need = needs.get(lengths[position])
            # `None`: otra vía o la ventana de longitudes.
            if need is not None and count >= need:
                out.append(position)
        return out


class _Matcher:
    """Índices de pares de caracteres sobre los nombres de los jugadores, reutilizable."""

    def __init__(self, threshold: float) -> None:
        self.threshold = float(threshold)
        self.entries: list[tuple[str, str, str, str]] = []  # steam64, norm, name, source
        self.exact: dict[str, set[int]] = {}
        #: Nombre sin el número del final -> los que acaban en número.
        self.numbered: dict[str, list[int]] = {}
        self.lengths: list[int] = []
        self.counters: list[dict[str, int]] = []
        self.by_length: dict[int, list[int]] = {}
        self.bigrams = _PairIndex(reach=1)
        self.skips = _PairIndex(reach=2)
        # Por longitud del needle, qué vía filtra cada longitud de nombre y con
        # qué mínimo (ver `best`). Solo depende de las dos longitudes, así que
        # se calcula una vez y no por candidato.
        self._plans: dict[int, tuple[dict[int, int], dict[int, int], list[int]]] = {}

    def add(self, steam64: str, norm: str, name: str, source: str) -> None:
        if len(norm) < 2:
            return
        position = len(self.entries)
        self._plans.clear()
        self.entries.append((steam64, norm, name, source))
        self.lengths.append(len(norm))
        self.by_length.setdefault(len(norm), []).append(position)
        counter: dict[str, int] = {}
        for char in norm:
            counter[char] = counter.get(char, 0) + 1
        self.counters.append(counter)
        self.bigrams.add(position, norm)
        self.skips.add(position, norm)
        self.exact.setdefault(norm, set()).add(position)
        bare = without_number(name)
        if bare:
            self.numbered.setdefault(bare, []).append(position)

    def number_apart(self, name: str, norm: str) -> list[tuple[str, str, str, str]]:
        """Los nombres iguales a este salvo que uno de los dos acaba en número.

        Con un número en cada uno no vale: «carlos88» y «Carlos77» son otros.
        """
        bare = without_number(name)
        if not bare:
            return [self.entries[position] for position in self.numbered.get(norm, ())]
        same = [self.entries[position] for position in self.exact.get(bare, ())]
        return [entry for entry in same if not without_number(entry[2])]

    def _window_ok(self, left: int, right: int) -> bool:
        total = left + right
        if total <= 0:
            return False
        return 2.0 * min(left, right) / total >= self.threshold

    def _plan_for(self, left: int) -> tuple[dict[int, int], dict[int, int], list[int]]:
        """Para un needle de `left`, reparte las longitudes de nombre entre las vías.

        Devuelve `(bigramas, saltos, todas)`: las longitudes que filtra el
        índice de bigramas y su mínimo, las que filtra el de pares con salto y
        su mínimo, y las que no admiten ninguna cota positiva y se recorren
        enteras. Las que la ventana de longitudes descarta no aparecen.
        """
        cached = self._plans.get(left)
        if cached is not None:
            return cached
        bigram_needs: dict[int, int] = {}
        skip_needs: dict[int, int] = {}
        scan: list[int] = []
        t = self.threshold
        for right in sorted(set(self.lengths)):
            if not self._window_ok(left, right):
                continue
            total = left + right
            # Los conteos son enteros: basta con el techo de la cota. El margen
            # evita que un error de coma flotante la suba un entero.
            bigram_need = math.ceil((1.5 * t - 1.0) * total - 1.0 - 1e-9)
            skip_need = math.ceil((t - 0.5) * total - 1.0 - 1e-9)
            if bigram_need >= 1:
                bigram_needs[right] = bigram_need
            elif skip_need >= 1:
                skip_needs[right] = skip_need
            else:
                scan.append(right)
        result = (bigram_needs, skip_needs, scan)
        self._plans[left] = result
        return result

    def _quick_bound(self, needle: str, needle_counter: dict[str, int], position: int) -> float:
        """Cota superior del ratio por multiconjunto de caracteres (`quick_ratio`).

        Es la misma cota que usa `SequenceMatcher.quick_ratio` pero sin construir
        el objeto: en un ciclo con 20 000 presentes eso ahorra decenas de miles
        de `__chain_b`.
        """
        other = self.counters[position]
        common = 0
        small, big = (needle_counter, other) if len(needle_counter) <= len(other) else (other, needle_counter)
        for char, count in small.items():
            found = big.get(char, 0)
            common += count if count < found else found
        return 2.0 * common / (len(needle) + self.lengths[position])

    def best(self, needle: str) -> list[tuple[float, tuple[str, str, str, str]]]:
        """Candidatos que llegan al umbral, con su puntuación (mejor primero).

        Orden: primero la **igualdad normalizada** (score 1.0, sin prefiltro),
        después los candidatos de los índices de pares con estos filtros, de más
        barato a más caro: pares comunes con multiplicidad (con la ventana de
        longitudes ya aplicada), cota de `quick_ratio` y por último `ratio()`.

        Las cotas son demostrables. Sea `T = la + lb`, `M` los caracteres casados
        por `get_matching_blocks` y `B` sus bloques (`ratio = 2M/T >= t`, luego
        `M >= tT/2`). Entre dos casados consecutivos hay `ga` caracteres sin
        casar en una cadena y `gb` en la otra; en total `ga + gb` suma como mucho
        `T - 2M`. `get_matching_blocks` fusiona los bloques adyacentes en las dos
        cadenas a la vez, así que entre dos bloques `ga + gb >= 1`, pero puede
        ser `0` en una de ellas (`aaab0` / `a0a0a0` puntúa 0,727 sin un solo
        bigrama común).

        - **Bigramas** (`ga = gb = 0`, dentro de un bloque): cada bloque de `n`
          aporta `n - 1` bigramas iguales en posiciones distintas de las dos
          cadenas, así que se comparten al menos `M - B`. Como `T - 2M >= B - 1`,
          `M - B >= 3M - T - 1 >= (1,5t - 1)·T - 1`.
        - **Pares con salto** (`s[i]s[i+1]` y `s[i]s[i+2]`): cada par de casados
          consecutivos con `ga <= 1` y `gb <= 1` da el mismo par en las dos
          cadenas; los demás gastan al menos 2 sin casar cada uno, y como mucho
          hay `(T - 2M)/2`. Se comparten al menos `M - 1 - (T - 2M)/2 = 2M - 1 -
          T/2 >= (t - 0,5)·T - 1`.

        Las dos cotas son ajustadas (hay pares que las tocan). Se usa la de
        bigramas, la más selectiva, donde es positiva; donde no (nombres cortos y
        umbral bajo: con t=0,70, `T <= 20`) un par sin bigramas comunes puede
        llegar al umbral y se usa la de pares con salto; si tampoco es positiva
        (`T <= 5` con t=0,70) los nombres de esa longitud se recorren enteros.
        Se cuenta **con multiplicidad** (un nick repetitivo como `lalalalala`
        comparte 9 bigramas aunque solo tenga 2 distintos) para que ningún par
        que alcance el umbral se caiga.
        """
        if len(needle) < 2:
            return []
        needle_counter: dict[str, int] = {}
        for char in needle:
            needle_counter[char] = needle_counter.get(char, 0) + 1
        scored: list[tuple[float, tuple[str, str, str, str]]] = []
        exact_positions = self.exact.get(needle, set())
        for position in exact_positions:
            scored.append((1.0, self.entries[position]))
        bigram_needs, skip_needs, scan = self._plan_for(len(needle))
        lengths = self.lengths
        candidates: list[int] = []
        if bigram_needs:
            candidates += self.bigrams.candidates(needle, bigram_needs, lengths)
        if skip_needs:
            candidates += self.skips.candidates(needle, skip_needs, lengths)
        for right in scan:
            candidates += self.by_length.get(right, ())
        for position in candidates:
            if position in exact_positions:
                continue
            if self._quick_bound(needle, needle_counter, position) < self.threshold:
                continue
            entry = self.entries[position]
            score = SequenceMatcher(None, needle, entry[1], autojunk=False).ratio()
            if score >= self.threshold:
                scored.append((float(score), entry))
        scored.sort(key=lambda item: (-item[0], item[1][0]))
        return scored


def viewer_names(viewer: dict[str, Any]) -> list[tuple[str, str]]:
    """Los nombres de una cuenta presente (login y display), cada uno con su forma normalizada."""
    login = str(viewer.get("user_login") or "")
    display = str(viewer.get("user_name") or "")
    out: list[tuple[str, str]] = []
    norm = normalize_loose(login)
    if norm:
        out.append((login, norm))
    # El display casi siempre repite el login: no se normaliza dos veces.
    if display and display.casefold() != login.casefold():
        other = normalize_loose(display)
        if other and other != norm:
            out.append((display, other))
    return out


def build_matcher(
    player_names: dict[str, list[tuple[str, str, str]]],
    *,
    threshold: float,
    min_name_length: int,
    ignore_names: Iterable[str] = (),
) -> _Matcher:
    """Índice de los nombres de los jugadores (se reutiliza en todos los canales)."""
    ignored = {normalize_loose(item) for item in ignore_names if str(item).strip()}
    matcher = _Matcher(threshold)
    for steam64, names in player_names.items():
        for norm, name, source in names:
            if len(norm) < max(1, int(min_name_length)):
                continue
            # Sin «Survivor» tampoco cuenta «Survivor (13)».
            if norm in ignored or (without_number(name) or norm) in ignored:
                continue
            matcher.add(str(steam64), norm, name, source)
    return matcher


def find_matches(
    player_names: dict[str, list[tuple[str, str, str]]],
    viewers: Iterable[dict[str, Any]],
    *,
    threshold: float,
    min_name_length: int,
    ignore_names: Iterable[str] = (),
    matcher: _Matcher | None = None,
) -> list[dict[str, Any]]:
    """Coincidencias aproximadas entre jugadores y presentes de un canal.

    `player_names`: `steam64 -> [(norm, name, source)]`. Devuelve una entrada por
    `(steam64, viewer_login)` con la mejor puntuación y hasta
    `MAX_EVIDENCE_MATCHES` pares de nombre. `matcher` permite reutilizar el índice
    entre canales con los mismos jugadores (lo hace `evaluate_alert`).
    """
    if matcher is None:
        matcher = build_matcher(
            player_names,
            threshold=threshold,
            min_name_length=min_name_length,
            ignore_names=ignore_names,
        )
    if not matcher.entries:
        return []
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for viewer in viewers:
        login = str(viewer.get("user_login") or "").strip().lower()
        if not login:
            continue
        for viewer_name, needle in viewer_names(viewer):
            if len(needle) < max(1, int(min_name_length)):
                continue
            hits = matcher.best(needle)
            if threshold <= NUMBER_SCORE:
                hits += [(NUMBER_SCORE, entry) for entry in matcher.number_apart(viewer_name, needle)]
            for score, entry in hits:
                steam64, _norm, name, source = entry
                key = (steam64, login)
                current = found.get(key)
                pair = {"player_name": name, "name_source": source, "score": score, "name_norm": _norm}
                if current is None or score > float(current["score"]):
                    found[key] = {
                        "steam64": steam64,
                        "viewer_login": login,
                        "viewer_name": str(viewer.get("user_name") or ""),
                        "viewer_since": float(viewer.get("first_seen") or 0.0),
                        "player_name": name,
                        "name_source": source,
                        "score": float(score),
                        "matches": [pair],
                    }
                elif all(
                    item["player_name"] != name or item["name_source"] != source
                    for item in current["matches"]
                ):
                    if len(current["matches"]) < MAX_EVIDENCE_MATCHES:
                        current["matches"].append(pair)
    return list(found.values())


def build_player_names(
    store: ChattyStore,
    steam64s: Iterable[str],
    *,
    steam_profiles: dict[str, dict[str, str]] | None = None,
    dayz: dict[str, str] | None = None,
) -> dict[str, list[tuple[str, str, str]]]:
    """Los cuatro orígenes del plan, normalizados, por jugador.

    `steam_current` (perfil de Steam, o el DayZ de la foto si no hay perfil),
    `steam_past` y `dayz` y `cftools` del histórico. Nunca se llama a la red.
    """
    ids = [str(item) for item in steam64s if str(item)]
    history = store.names_map(ids)
    profiles = steam_profiles or {}
    dayz_names = dayz or {}
    out: dict[str, list[tuple[str, str, str]]] = {}
    for steam64 in ids:
        seen: set[tuple[str, str]] = set()
        entries: list[tuple[str, str, str]] = []

        def add(name: str, source: str) -> None:
            cleaned = str(name or "").strip()
            if not cleaned:
                return
            norm = normalize_loose(cleaned)
            if not norm or (norm, source) in seen:
                return
            seen.add((norm, source))
            entries.append((norm, cleaned, source))

        profile_name = str((profiles.get(steam64) or {}).get("name") or "")
        add(profile_name, "steam_current")
        # El nombre de DayZ de la foto es su propio origen: es el que más se
        # repite entre plataformas (PLAN-BASE §0.2).
        add(str(dayz_names.get(steam64) or ""), "dayz")
        current_norm = normalize_exact(profile_name)
        for item in history.get(steam64, []):
            source = str(item.get("source") or "")
            if source == "steam":
                if normalize_exact(str(item.get("name") or "")) == current_norm:
                    continue
                add(str(item.get("name") or ""), "steam_past")
            elif source == "dayz":
                add(str(item.get("name") or ""), "dayz")
            elif source == "cftools":
                add(str(item.get("name") or ""), "cftools")
        if entries:
            out[steam64] = entries
    return out


def evidence_title(
    *, player_name: str, name_source: str, viewer_login: str, channel_login: str, score: float
) -> str:
    """Título de la incidencia: dice el parecido, nunca un Steam64 ajeno."""
    label = SOURCE_LABELS.get(str(name_source), "nombre")
    percent = int(round(float(score) * 100))
    if float(score) >= 0.999:
        similar = "es idéntico a"
    else:
        similar = f"es parecido al {percent} % a"
    return (
        f"Posible stream sniping: el {label} de {player_name} {similar} "
        f"«{viewer_login}», presente en el chat de {channel_login}"
    )


def evaluate_alert(
    cfg: Config,
    spec: ChattyConfig,
    store: ChattyStore,
    *,
    now: float,
    online: dict[str, str],
    central_store: Any = None,
    steam_profiles: dict[str, dict[str, str]] | None = None,
    dayz: dict[str, str] | None = None,
    live_of: Callable[[int], bool | None] | None = None,
    mode_of: Callable[[int], str] | None = None,
    close_after: float | None = None,
) -> dict[str, Any]:
    """Un ciclo de la regla. Devuelve el resumen (abiertas, tocadas, cerradas).

    `online` es `steam64 -> server_id` de los jugadores conectados; `live_of`
    dice si el canal está en directo (None = desconocido, no excluye). La
    incidencia se asocia al servidor donde juega el jugador con
    `central_store.set_incident_server` (`audit.create_incident` no escribe
    `server_id` y la bandeja filtra por él).
    """
    moment = float(now)
    window = float(
        spec.alert_close_after_seconds if close_after is None else close_after
    )
    ignore_viewers = {str(item).strip().lower() for item in spec.ignore_viewers}
    summary: dict[str, Any] = {
        "at": moment,
        "opened": 0,
        "updated": 0,
        "closed": 0,
        "matches": 0,
        "channels": 0,
    }
    keep: dict[str, set[str]] = {RULE: set(), RULE_POSSIBLE: set()}
    pending_matches: list[dict[str, Any]] = []
    presence_by_channel: dict[int, list[dict[str, Any]]] = {}
    for row in store.open_presences():
        presence_by_channel.setdefault(int(row["channel_id"]), []).append(row)

    candidates = {
        str(steam64): str(server_id)
        for steam64, server_id in (online or {}).items()
        if str(steam64).strip()
    }
    # El índice de nicks se construye **una vez** por ciclo (200 jugadores × 4
    # nombres) y se reutiliza en todos los canales; el streamer se descarta
    # canal a canal, que es lo único que cambia.
    names = (
        build_player_names(store, candidates, steam_profiles=steam_profiles, dayz=dayz)
        if candidates
        else {}
    )
    matcher = build_matcher(
        names,
        threshold=float(spec.match_threshold),
        min_name_length=int(spec.min_name_length),
        ignore_names=spec.ignore_names,
    )

    for channel in store.enabled_channels_light():
        channel_id = int(channel["id"])
        if live_of is not None and live_of(channel_id) is False:
            continue
        viewers = [
            row
            for row in presence_by_channel.get(channel_id, [])
            if str(row["user_login"]) != str(channel["login"])
            and str(row["user_login"]) not in ignore_viewers
        ]
        if not viewers:
            continue
        # Mismo servidor que el streamer: `sniping`. Cualquier otro jugador
        # conectado (menos el propio streamer) deja historial como `possible`,
        # también si no se sabe dónde juega el streamer.
        streamer = str(channel["streamer_steam64"] or "").strip()
        streamer_server = candidates.get(streamer, "") if streamer else ""
        if not streamer:
            reason = REASON_NO_STREAMER_STEAM64
        elif not streamer_server:
            reason = REASON_STREAMER_OFFLINE
        else:
            reason = REASON_OTHER_SERVER
        found = [
            match
            for match in find_matches(
                names,
                viewers,
                threshold=float(spec.match_threshold),
                min_name_length=int(spec.min_name_length),
                ignore_names=spec.ignore_names,
                matcher=matcher,
            )
            if match["steam64"] != streamer
        ]
        if not found:
            continue
        summary["channels"] += 1
        # Un aviso por jugador, canal y día: si varias cuentas presentes se
        # parecen a sus nicks, se agregan en la misma incidencia (la clave del
        # plan no lleva al espectador); la mejor coincidencia manda en el título.
        grouped: dict[str, list[dict[str, Any]]] = {}
        for match in found:
            grouped.setdefault(str(match["steam64"]), []).append(match)
        for steam64, group in grouped.items():
            server_id = candidates.get(steam64, "")
            sniping = bool(streamer_server) and server_id == streamer_server
            rule = RULE if sniping else RULE_POSSIBLE
            match_kind = "sniping" if sniping else "possible"
            key = incidents.entity_key(
                "player", steam64, suffix=f"{channel['login']}:{day_suffix(moment)}"
            )
            keep[rule].add(key)
            summary["matches"] += len(group)
            best = max(group, key=lambda item: float(item["score"]))
            mode = "irc" if mode_of is None else str(mode_of(channel_id) or "irc")
            evidence = {
                "channel": str(channel["login"]),
                "viewer_login": str(best["viewer_login"]),
                "viewer_name": str(best.get("viewer_name") or ""),
                "viewer_since": best["viewer_since"],
                "presence_mode": mode,
                "live": None if live_of is None else live_of(channel_id),
                "player_name": str(best["player_name"]),
                "name_source": str(best["name_source"]),
                "match_rule": "approx",
                "score": float(best["score"]),
                "server_id": server_id,
                "matches": [
                    {
                        "viewer_login": str(item["viewer_login"]),
                        "player_name": str(item["player_name"]),
                        "name_source": str(item["name_source"]),
                        "score": float(item["score"]),
                    }
                    for item in sorted(group, key=lambda match: -float(match["score"]))[
                        :MAX_EVIDENCE_MATCHES
                    ]
                ],
            }
            if not sniping:
                evidence["reason"] = reason
                if streamer_server:
                    evidence["streamer_server_id"] = streamer_server
            title = evidence_title(
                player_name=str(best["player_name"]),
                name_source=str(best["name_source"]),
                viewer_login=str(best["viewer_login"]),
                channel_login=str(channel["login"]),
                score=float(best["score"]),
            )
            try:
                opened = incidents._open_or_touch_incident(  # noqa: SLF001 - pieza compartida
                    cfg.db_path,
                    rule=rule,
                    kind="player",
                    key=key,
                    title=title,
                    evidence=evidence,
                    now=moment,
                    reopen=False,
                    first_event_at=float(best["viewer_since"] or moment),
                    last_event_at=moment,
                )
            except (sqlite3.Error, KeyError):
                continue
            summary["opened" if opened else "updated"] += 1
            if server_id and central_store is not None:
                central_store.set_incident_server(
                    key, server_id, accounts=[steam64], now=moment
                )
            active = audit.find_active_incident(cfg.db_path, rule, key)
            for match in group:
                pending_matches.append(
                    {
                        "channel_id": channel_id,
                        "steam64": steam64,
                        "viewer_login": str(match["viewer_login"]),
                        "player_name": str(match["player_name"]),
                        "name_source": str(match["name_source"]),
                        "score": float(match["score"]),
                        "kind": match_kind,
                        "at": moment,
                        "server_id": server_id,
                        "incident_id": None if active is None else int(active["id"]),
                    }
                )

    if pending_matches:
        # Una sola transacción para todas las coincidencias del ciclo.
        store.upsert_matches(pending_matches)

    # Cierre automático: la condición lleva `close_after` segundos sin cumplirse.
    for rule in (RULE, RULE_POSSIBLE):
        for incident in audit.active_incidents(cfg.db_path, rule):
            key = str(incident["entity_key"])
            if key in keep[rule]:
                continue
            last = incident.get("last_event_at") or incident.get("updated_at") or incident.get("opened_at")
            try:
                last_at = float(last)
            except (TypeError, ValueError):
                last_at = moment
            if moment - last_at < window:
                continue
            incidents._close_incident(  # noqa: SLF001 - misma pieza que las demás reglas
                cfg.db_path,
                incident,
                moment,
                note="el espectador ya no está o el jugador se desconectó",
            )
            summary["closed"] += 1
    return summary


def present_now(store: ChattyStore, viewer_login: str, channel_id: int | None = None) -> bool:
    """¿Esa cuenta tiene una presencia abierta (en ese canal o en cualquiera)?"""
    for row in store.open_presence_rows(channel_id):
        if str(row["user_login"]) == str(viewer_login):
            return True
    return False
