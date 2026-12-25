# Agent ↔ central protocol (Panel 2.0, F1)

Status: **contract v1**. The agent (`[role] mode = "agent"`) and the central (`mode = "central"`) both implement
it. Example bodies live in `tests/fixtures/agent/`. If this document and the code disagree, the code is wrong.

## Roles

- **agent**: runs on each game machine.
  - Reads the DayZ profile, `.ADM`, `players.db` and RCon exactly like the 1.x panel.
  - Has no UI and no users, and does not listen on the network (only `/healthz` on loopback).
  - Opens every connection **outbound** to the central.
- **central**: runs on the VPS. Never reads DayZ files and never speaks RCon. It holds:
  - users, permissions, sessions and audit;
  - the last snapshot of each server.

## Transport and authentication

- HTTPS with the certificate verified (`http://` is accepted only when `central_url` is a loopback host).
- Every request carries `Authorization: Bearer <token>`. Each agent has its own token: 32+ random bytes,
  URL-safe base64.
- The central stores only `sha256(token)` as lowercase hex (`[[agents]] token_sha256`) and compares it in constant
  time.
  - Unknown or missing token → **401**, no body detail.
  - A `server_id` not in that agent's `servers` list → **403** plus an audit row `agent_server_denied` (agent id,
    server id). Fail-closed.
- Request bodies are JSON (UTF-8), at most **4 MiB** (**32 MiB** for `POST /agent/v1/snapshot`); over that → **413** (checked before parsing).
- Times are ISO-8601 UTC with `Z`. Ids are opaque strings.

## Endpoints (prefix `/agent/v1`)

### `POST /agent/v1/snapshot`

Sent every `publish_seconds` (default 5) per server. Body (`tests/fixtures/agent/snapshot.json`):

| Key | Type | Meaning |
|---|---|---|
| `server_id` | str | One of the agent's servers |
| `agent_id` | str | The agent's id (informative; identity comes from the token) |
| `agent_version` | str | `sgpanel.__version__` |
| `sent_at` | str | Agent clock, UTC |
| `seq` | int | Increments by 1 per snapshot since the agent process started (restart → 1) |
| `state` | object | `Panel.build_state()` minus `players[].steam_name` / `players[].avatar_url` (central fills them) and minus `incidents` (see `incidents`) |
| `map` | object | `sources.mapdata.build_map(...)` result, without the image |
| `events` | object | `{"after": <cursor sent last time or null>, "items": [...], "cursor": <new cursor>}`: ServerLog entries newer than `after`, at most 500 per snapshot, oldest first. **Each item carries its own `cursor`** (stable, monotonic per agent process); the batch `cursor` equals the last item's |
| `mod_events` | object | **Only when the central asks for it** (see the response). `{"after": <cursor the central returned>, "items": [...], "cursor": <new cursor>}`: the lines of the mod's event log about groups and flags (`docs/SPEC-V2.md` §3), as the mod wrote them, oldest first, at most 500 per snapshot. `cursor` also moves past lines of other types, which are not sent |
| `incidents` | list | Open incidents from the agent's local engine (rules read_only, save_failed, build_blocked, drop_blocked, flag_expiring), each `{id, kind, severity, title, opened_at, details}` |

Response 200: `{"ok": true, "events_cursor": "<last cursor the central stored>"}`. The agent sends the next
`events.after` from this value, so lost responses never drop events. The central de-duplicates **per item**
by `(server_id, item.cursor)`, so a resent batch that overlaps stored events never stores them twice. A
cursor the central does not recognise (agent restarted) is accepted as a new sequence. A restarted agent
reads its log again and sends it all, so an item with the same `t` and `raw` as a stored one is skipped.

The response also carries `"mod_events_cursor"`, which asks for `mod_events` in the next snapshot:

- A string is where the central left off (`""` = nothing stored yet). The agent sends what comes after it.
- `null` or a missing key (an older central) means "do not send them", and the body goes without `mod_events`.
- The central takes a batch only if its `after` is the cursor it has stored, and saves the new cursor
  together with the events. A lost response or a restart on either side neither repeats nor loses events.
- An agent that does not send `mod_events` is fine: the group history then comes only from the snapshots.

### `GET /agent/v1/commands?server_id=<id>&wait=<s>`

Long poll for orders, with `wait` ≤ 25 (default 25). The central answers as soon as there is at least one pending
command, or at `wait` with an empty list. Response 200 (`tests/fixtures/agent/commands.json`):

```json
{"commands": [{"id": "c_01J…", "kind": "kick", "args": {"steam64": "76561190000000002", "reason": "…"},
  "issued_by": "76561190000000001", "issued_at": "2026-12-11T18:00:00Z", "expires_at": "2026-12-11T18:01:00Z"}]}
```

Allowed `kind` values and their `args`, closed list:

| kind | args | Agent action (1.x code) |
|---|---|---|
| `kick` | `steam64`, `reason` | `actions.kick_player` (`sgpanel/actions.py:63`) |
| `ban` | `steam64`, `minutes` (0 = permanent), `reason` | `actions.ban_player` (`:126`) |
| `unban` | `guid` | `actions.unban_guid` (`:229`) |
| `bans_list` | — | `actions.list_bans` (`:188`) |

- The agent **rejects** any other `kind`, any missing or extra arg, and any command whose `expires_at` has
  passed. It answers those with `ok: false` and does not execute them.
- A command is delivered until a result for it arrives. If the same id comes back, the agent reuses the
  stored result and does not execute again (it keeps the last 1000 ids).

### `POST /agent/v1/results`

```json
{"server_id": "nexo-1", "results": [{"id": "c_01J…", "ok": true, "detail": "kicked", "data": {}}]}
```

- For `bans_list`, `data` is `{"guid_bans": [...], "ip_bans": [...]}`, exactly what `actions.list_bans`
  returns (`sgpanel/actions.py:226`), the same body as today's `GET /api/bans`.
- The `detail` values the agent uses for refusals: `expired`, `unknown_kind`, `bad_args`, `rcon_error: …`.
- Response 200 `{"ok": true}`. The central ignores results for unknown or already-finished ids (idempotent).

## Server status (central)

| Status | Rule |
|---|---|
| `unknown` | No snapshot since the central started (and none persisted) |
| `agent_down` | Last snapshot older than `agent_stale_seconds` (default 30) |
| `server_down` | Agent fresh, and `state.health.server.status` is `stopped` or `stale` |
| `online` | Agent fresh, and the server heartbeat is `online` (or `unknown`: StorageLogger not installed) |

## Agent behaviour

- Two loops per server: publish and command poll. On network or 5xx errors: exponential backoff from 1 s up to
  60 s, then retry forever. On 401 or 403: log an error and retry every 60 s (a bad token never hammers the
  central).
- Token from `SGPANEL_AGENT_TOKEN` or `[agent] token_file`, never from `panel.toml` itself. Do not log it.
- The agent keeps its local `panel.db` for offsets (`kv`), mod events and incidents. It has no users or sessions.

## Config

Agent:

```toml
[role]
mode = "agent"
[agent]
id = "machine-a"
central_url = "https://central.example.org"
token_file = "agent.token"
server_id = "nexo-1"          # F1: one server per agent process
publish_seconds = 5
```

Central:

```toml
[role]
mode = "central"
[central]
agent_stale_seconds = 30
command_wait_seconds = 15
command_ttl_seconds = 60
events_retention_days = 30
[[servers]]
id = "nexo-1"
name = "Nexo Chernarus"
map = "chernarusplus"
[[agents]]
id = "machine-a"
token_sha256 = "<64 hex>"
servers = ["nexo-1"]
```

Both validate at start and refuse to run when anything is wrong (fail-closed):
- unique ids;
- each server owned by exactly one agent;
- a hash of 64 hex characters;
- `central_url` uses https unless it points at loopback.

`events_retention_days` also limits how long the players' routes (their live positions) are kept: about 34 MB per million
points, so 60 players always on the move take about 180 MB in 30 days.

The heat map keeps its own hourly counts per map cell, plus trips and deaths with their place, for 61 days: a few MB per
server. Who each count belongs to is dropped once `events_retention_days` have passed. The agent sends nothing new for it.

`python -m sgpanel agent-token` prints a new token and its sha256.
