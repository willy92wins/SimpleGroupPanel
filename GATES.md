# Gates V1 (SPEC §7) — cómo se verifican

| Gate | Qué exige | Dónde se prueba |
|---|---|---|
| 1 | `pytest -q` en 0 con ≥1 test por módulo de `sources/`, `identity.py`, `rcon.py` (UDP falso) y `auth.py` | `tests/test_*.py` (uno por módulo) |
| 2 | `groups.json`: fixture real verifica; 1 byte cambiado → error; corrupto sin `.bak` → «ilegible» | `tests/test_groups.py` |
| 3 | Fail-closed: `password_hash=""` → exit ≠ 0; sin cookie `/api/state` → 401; ninguna ruta fuera de la lista blanca sin auth | `tests/test_gates.py`, `tests/test_auth.py` |
| 4 | 5 logins fallidos por IP → el 6º (aun correcto) → 429 | `tests/test_auth.py::test_lockout_429_on_sixth_attempt_even_if_correct` |
| 5 | Arranque real HTTPS: `/login` → 200 y huella impresa == huella del certificado | `tests/test_gates.py::test_real_https_startup_and_fingerprint` |
| 6 | Reset: `pending` → 409; online (RCon falso) → 409; RCon caído → 503; la BD nunca se toca en esos casos | `tests/test_actions.py` |

Notas: la identidad Steam64→UID está verificada con pares reales (`tests/test_identity.py`, sin `xfail`). El GUID BattlEye sigue siendo hipótesis y se autoverifica en runtime (banner «identidades BE: n/n cuadran»).
