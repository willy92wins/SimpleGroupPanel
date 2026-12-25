"""Rutas de tareas por servidor (kanban) del modo central.

Solo existen en modo central: en standalone y en el agente no se montan.

- Todas cuelgan de `/api/servers/{server_id}/` y resuelven el tablero con
  `_board_or_404`: un servidor del central o el tablero «Panel»
  (`PANEL_BOARD_ID`, tareas que no son de ningún servidor). Una tarea o un
  adjunto de otro tablero es un 404.
- Leer exige `tasks.view`; crear, editar, mover, asignar, comentar y adjuntar
  exigen `tasks.edit`. Borrar una tarea exige `tasks.edit` (sea o no su autor)
  o ser dueño. Borrar un comentario exige ser su autor con `tasks.edit` o
  ser dueño.
- Todo `POST` exige CSRF y lo que crea, edita, asigna, mueve o borra deja su
  evento en la auditoría `log_v3`.
- El límite de 20 escrituras por minuto y usuario es sobre crear, editar,
  asignar, mover y comentar; la respuesta es 429.
- `GET /api/tasks/mentions` devuelve las alertas de mención sin leer del que
  pregunta (máximo 20 en `items` y `unread` total), y
  `POST …/tasks/{task_id}/mentions/read` las marca leídas hasta el comentario
  `up_to_comment_id` inclusive (toda la tarea si se omite). Se omiten las de
  un tablero cuyo servidor ya no está en la config.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .. import audit
from ..deps import (
    Principal,
    form_or_json,
    get_config,
    now,
    require_csrf,
    require_perm,
)
from ..routes.orders import actor_text
from ..turns import ActionRoute
from .chat import mention_ids
from .routes import _server_or_404
from .tasks import (
    COLUMNS,
    LABELS,
    MAX_RECORD_ID,
    PANEL_BOARD_ID,
    TaskStore,
    TaskValidationError,
    validate_assignee,
    validate_attachments,
    validate_body,
    validate_column,
    validate_comment_text,
    validate_label,
    validate_title,
)

router = APIRouter(route_class=ActionRoute)

VIEW_PERM = "tasks.view"
EDIT_PERM = "tasks.edit"

TASKS_BASE = "/api/servers/{server_id}/tasks"
MENTIONS_PATH = "/api/tasks/mentions"
#: Tamaño máximo de `items` en `GET /api/tasks/mentions` y del extracto.
MENTIONS_LIMIT = 20
MENTIONS_EXCERPT_CHARS = 140


def _central(request: Request) -> Any:
    return request.app.state.central


def _store(request: Request) -> TaskStore:
    return _central(request).tasks


def _board_or_404(request: Request, server_id: str) -> str:
    """Id del tablero: el del tablero «Panel» o el de un servidor que existe.

    `PANEL_BOARD_ID` no puede ser el id de un servidor real (la config lo
    rechaza), así que nunca pisa ni lee las tareas de un servidor.
    """
    if server_id == PANEL_BOARD_ID:
        return PANEL_BOARD_ID
    return _server_or_404(request, server_id).id


def _account(principal: Principal) -> str:
    """Id del autor: el Steam64; en modo password, `password`."""
    return principal.steam64 or principal.kind or "password"


def _author_name(principal: Principal) -> str:
    """Sin nombre, los comentarios lo resuelven desde el directorio al leer."""
    return (principal.name or "").strip()


def _viewer(principal: Principal) -> tuple[str, bool, bool]:
    return (_account(principal), bool(principal.owner), principal.has(EDIT_PERM))


def _unprocessable(exc: TaskValidationError) -> HTTPException:
    return HTTPException(422, str(exc))


def _people(
    request: Request,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], set[str]]:
    """Lista de asignables, directorio de nombres/fotos y conjunto de Steam64.

    El directorio incluye perfiles no asignables (p. ej. quien perdió el
    acceso) para que su nombre y foto se sigan resolviendo al leer. Vive en
    `Central.task_directory` para que NexoBot lo reutilice sin FastAPI.
    """
    return _central(request).task_directory()


def _check_rate(request: Request, principal: Principal, moment: float) -> None:
    if not _store(request).allow_write(_account(principal), moment):
        raise HTTPException(429, "demasiadas escrituras (20 por minuto)")


def _attachments(body: dict[str, Any]) -> list[tuple[bytes, str]]:
    """Decodificar solo después de comprobar el límite de escrituras."""
    try:
        return validate_attachments(body.get("attachments"))
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None


def _board_exists(request: Request, server_id: str) -> bool:
    """¿Sigue existiendo el tablero? El «Panel» siempre; un servidor quitado no."""
    if server_id == PANEL_BOARD_ID:
        return True
    return _central(request).spec.server(server_id) is not None


def _unread_mentions(request: Request, account: str) -> list[dict[str, Any]]:
    """Alertas sin leer de esa cuenta, sin las de tableros que ya no existen."""
    return [
        row
        for row in _store(request).unread_mentions(account)
        if _board_exists(request, row["server_id"])
    ]


def _audit(
    request: Request,
    principal: Principal,
    server_id: str,
    action: str,
    *,
    target: str = "",
    detail: str = "",
    moment: float | None = None,
) -> None:
    cfg = get_config(request)
    audit.log_v3(
        cfg.db_path,
        action,
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target=target,
        result="ok",
        detail=detail,
        server_id=server_id,
        at=now(request) if moment is None else moment,
    )


# -- lectura ------------------------------------------------------------------


@router.get(MENTIONS_PATH)
def api_task_mentions(
    request: Request,
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Alertas de mención sin leer del que pregunta, más recientes primero."""
    rows = _unread_mentions(request, _account(principal))
    # Lo pide cada panel abierto, y casi siempre sin nada que enseñar.
    directory = _people(request)[1] if rows else {}
    items: list[dict[str, Any]] = []
    for row in rows[:MENTIONS_LIMIT]:
        author = row["author"]
        info = directory.get(author) or {}
        excerpt = row["text"]
        if len(excerpt) > MENTIONS_EXCERPT_CHARS:
            excerpt = excerpt[: MENTIONS_EXCERPT_CHARS - 1] + "…"
        items.append(
            {
                "comment_id": row["comment_id"],
                "server_id": row["server_id"],
                "task_id": row["task_id"],
                "task_title": row["task_title"],
                "author": {
                    "steam64": author,
                    "name": row["author_name"].strip()
                    or str(info.get("name") or author),
                    "avatar_url": str(info.get("avatar_url") or ""),
                },
                "excerpt": excerpt,
                "created_at": int(row["created_at"]),
            }
        )
    return JSONResponse({"unread": len(rows), "items": items})


@router.get(TASKS_BASE)
def api_tasks_list(
    server_id: str,
    request: Request,
    assignee: str | None = None,
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Tablero del servidor: columnas, etiquetas, asignables y tareas ordenadas."""
    board = _board_or_404(request, server_id)
    if assignee is not None:
        if assignee == "none":
            filter_value: str | None = "none"
        elif assignee == "me":
            filter_value = _account(principal)
        else:
            raise HTTPException(400, "filtro assignee inválido")
    else:
        filter_value = None
    assignees, directory, assignables = _people(request)
    tasks = _store(request).list_tasks(
        board,
        _viewer(principal),
        assignee=filter_value,
        directory=directory,
        assignables=assignables,
    )
    return JSONResponse(
        {
            "columns": [{"id": item_id, "label": label} for item_id, label in COLUMNS],
            "labels": [{"id": item_id, "label": label} for item_id, label in LABELS],
            "assignees": assignees,
            "tasks": tasks,
        }
    )


# Va antes que `GET …/tasks/{task_id}`: si no, «attachments» entraría por el
# parámetro de la ruta de la tarea.
@router.get(TASKS_BASE + "/attachments/{attachment_id}")
def api_task_attachment(
    server_id: str,
    attachment_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> Response:
    """Bytes del adjunto con su tipo detectado y cabeceras seguras."""
    board = _board_or_404(request, server_id)
    attachment = _store(request).get_attachment(board, attachment_id)
    if attachment is None:
        raise HTTPException(404, "adjunto no encontrado")
    return Response(
        content=attachment["data"],
        media_type=attachment["mime"],
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
            "Cache-Control": "private, max-age=86400",
        },
    )


@router.get(TASKS_BASE + "/{task_id}")
def api_task_detail(
    server_id: str,
    task_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Tarea y sus comentarios, del más antiguo al más nuevo."""
    board = _board_or_404(request, server_id)
    _, directory, assignables = _people(request)
    detail = _store(request).task_detail(
        board,
        task_id,
        _viewer(principal),
        directory=directory,
        assignables=assignables,
    )
    if detail is None:
        raise HTTPException(404, "tarea no encontrada")
    return JSONResponse(detail)


# -- escritura ----------------------------------------------------------------


@router.post(TASKS_BASE)
def api_task_create(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm(EDIT_PERM)),
) -> JSONResponse:
    """Crea la tarea y, si hay imágenes, su primer comentario."""
    require_csrf(request)
    board = _board_or_404(request, server_id)
    body = form_or_json(request)
    _, directory, assignables = _people(request)
    try:
        title = validate_title(body.get("title"))
        description = validate_body(body.get("body"))
        label = validate_label(body.get("label"))
        column = validate_column(body.get("column"), default="pendiente")
        assignee = (
            validate_assignee(body.get("assignee"), assignables=assignables)
            if "assignee" in body
            else ""
        )
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None
    moment = now(request)
    _check_rate(request, principal, moment)
    account = _account(principal)
    task = _store(request).create_task(
        board,
        title=title,
        body=description,
        label=label,
        column=column,
        assignee=assignee,
        assignables=assignables,
        author=account,
        author_name=_author_name(principal),
        attachments=_attachments(body),
        viewer=_viewer(principal),
        directory=directory,
        at=moment,
    )
    detail = f"task_id={task['id']} column={task['column']}"
    if task["assignee"] is not None:
        detail += f" assignee={task['assignee']['steam64']}"
    _audit(
        request,
        principal,
        board,
        "task_create",
        target=str(task["id"]),
        detail=detail,
        moment=moment,
    )
    return JSONResponse(task, status_code=201)


@router.post(TASKS_BASE + "/{task_id}")
def api_task_update(
    server_id: str,
    task_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(EDIT_PERM)),
) -> JSONResponse:
    """Edita la tarea y añade las imágenes nuevas como comentario del editor."""
    require_csrf(request)
    board = _board_or_404(request, server_id)
    body = form_or_json(request)
    store = _store(request)
    _, directory, assignables = _people(request)
    existing = store.get_task(
        board,
        task_id,
        _viewer(principal),
        directory=directory,
        assignables=assignables,
    )
    if existing is None:
        raise HTTPException(404, "tarea no encontrada")
    old_assignee = existing["assignee"]["steam64"] if existing["assignee"] else ""
    changes: dict[str, Any] = {}
    try:
        if "title" in body:
            changes["title"] = validate_title(body.get("title"))
        if "body" in body:
            changes["body"] = validate_body(body.get("body"))
        if "label" in body:
            changes["label"] = validate_label(body.get("label"))
        if "assignee" in body:
            changes["assignee"] = validate_assignee(
                body.get("assignee"),
                current=old_assignee,
                assignables=assignables,
            )
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None
    moment = now(request)
    _check_rate(request, principal, moment)
    account = _account(principal)
    try:
        task = store.update_task(
            board,
            task_id,
            changes=changes,
            attachments=_attachments(body),
            author=account,
            author_name=_author_name(principal),
            assignables=assignables,
            viewer=_viewer(principal),
            directory=directory,
            at=moment,
        )
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None
    if task is None:  # borrada entre la comprobación y la escritura
        raise HTTPException(404, "tarea no encontrada")
    _audit(
        request,
        principal,
        board,
        "task_edit",
        target=str(task_id),
        detail=f"task_id={task_id}",
        moment=moment,
    )
    if "assignee" in body:
        new_assignee = task["assignee"]["steam64"] if task["assignee"] else ""
        if new_assignee != old_assignee:
            _audit(
                request,
                principal,
                board,
                "task_assign",
                target=str(task_id),
                detail=f"task_id={task_id} assignee={new_assignee or 'none'}",
                moment=moment,
            )
    return JSONResponse(task)


@router.post(TASKS_BASE + "/{task_id}/assign")
def api_task_assign(
    server_id: str,
    task_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(EDIT_PERM)),
) -> JSONResponse:
    """Asigna o desasigna la tarea (`assignee`: Steam64 o `null`)."""
    require_csrf(request)
    board = _board_or_404(request, server_id)
    body = form_or_json(request)
    store = _store(request)
    _, directory, assignables = _people(request)
    existing = store.get_task(
        board,
        task_id,
        _viewer(principal),
        directory=directory,
        assignables=assignables,
    )
    if existing is None:
        raise HTTPException(404, "tarea no encontrada")
    old_assignee = existing["assignee"]["steam64"] if existing["assignee"] else ""
    try:
        assignee = validate_assignee(
            body.get("assignee"),
            current=old_assignee,
            assignables=assignables,
        )
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None
    moment = now(request)
    _check_rate(request, principal, moment)
    try:
        task = store.assign_task(
            board,
            task_id,
            assignee=assignee,
            assignables=assignables,
            viewer=_viewer(principal),
            directory=directory,
            at=moment,
        )
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None
    if task is None:
        raise HTTPException(404, "tarea no encontrada")
    new_assignee = task["assignee"]["steam64"] if task["assignee"] else ""
    if new_assignee != old_assignee:
        _audit(
            request,
            principal,
            board,
            "task_assign",
            target=str(task_id),
            detail=f"task_id={task_id} assignee={new_assignee or 'none'}",
            moment=moment,
        )
    return JSONResponse(task)


@router.post(TASKS_BASE + "/{task_id}/move")
def api_task_move(
    server_id: str,
    task_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(EDIT_PERM)),
) -> JSONResponse:
    """Mueve la tarea a una columna (antes de `before_id` o al final)."""
    require_csrf(request)
    board = _board_or_404(request, server_id)
    body = form_or_json(request)
    store = _store(request)
    _, directory, assignables = _people(request)
    if (
        store.get_task(
            board,
            task_id,
            _viewer(principal),
            directory=directory,
            assignables=assignables,
        )
        is None
    ):
        raise HTTPException(404, "tarea no encontrada")
    try:
        column = validate_column(body.get("column"))
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None
    before_id = body.get("before_id")
    if before_id is not None and (
        isinstance(before_id, bool) or not isinstance(before_id, int) or before_id < 0
    ):
        raise HTTPException(422, "before_id inválido")
    if before_id is not None:
        before_task = store.get_task(
            board,
            before_id,
            _viewer(principal),
            directory=directory,
            assignables=assignables,
        )
        if before_task is None or before_task["column"] != column:
            raise HTTPException(422, "before_id no está en esa columna")
    moment = now(request)
    _check_rate(request, principal, moment)
    try:
        task = store.move_task(
            board,
            task_id,
            column=column,
            before_id=before_id,
            viewer=_viewer(principal),
            directory=directory,
            assignables=assignables,
            at=moment,
        )
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None
    if task is None:
        raise HTTPException(404, "tarea no encontrada")
    _audit(
        request,
        principal,
        board,
        "task_move",
        target=str(task_id),
        detail=f"task_id={task_id} column={task['column']}",
        moment=moment,
    )
    return JSONResponse(task)


@router.post(TASKS_BASE + "/{task_id}/delete")
def api_task_delete(
    server_id: str,
    task_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(EDIT_PERM)),
) -> JSONResponse:
    """Borra la tarea (`tasks.edit` o dueño), con sus comentarios y adjuntos."""
    require_csrf(request)
    board = _board_or_404(request, server_id)
    store = _store(request)
    task = store.get_task(board, task_id, _viewer(principal))
    if task is None:
        raise HTTPException(404, "tarea no encontrada")
    if not task["can_delete"]:
        raise HTTPException(403, "borrar la tarea exige tasks.edit")
    if not store.delete_task(board, task_id):
        raise HTTPException(404, "tarea no encontrada")
    _audit(
        request,
        principal,
        board,
        "task_delete",
        target=str(task_id),
        detail=f"task_id={task_id}",
    )
    return JSONResponse({"ok": True})


@router.post(TASKS_BASE + "/{task_id}/comments")
def api_task_comment_create(
    server_id: str,
    task_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(EDIT_PERM)),
) -> JSONResponse:
    """Añade un comentario con texto, adjuntos o los dos."""
    require_csrf(request)
    board = _board_or_404(request, server_id)
    body = form_or_json(request)
    store = _store(request)
    if store.get_task(board, task_id, _viewer(principal)) is None:
        raise HTTPException(404, "tarea no encontrada")
    try:
        text = validate_comment_text(body.get("text"))
    except TaskValidationError as exc:
        raise _unprocessable(exc) from None
    raw_attachments = body.get("attachments")
    if not text and (raw_attachments is None or raw_attachments == []):
        raise HTTPException(422, "el comentario está vacío")
    moment = now(request)
    _check_rate(request, principal, moment)
    attachments = _attachments(body)
    if not text and not attachments:
        raise HTTPException(422, "el comentario está vacío")
    account = _account(principal)
    assignees, directory, _ = _people(request)
    mentions = mention_ids(
        text,
        [(str(item["steam64"]), str(item.get("name") or "")) for item in assignees],
    )
    comment = store.add_comment(
        board,
        task_id,
        author=account,
        author_name=_author_name(principal),
        text=text,
        mentions=mentions,
        attachments=attachments,
        viewer=_viewer(principal),
        directory=directory,
        at=moment,
    )
    if comment is None:
        raise HTTPException(404, "tarea no encontrada")
    return JSONResponse(comment, status_code=201)


@router.post(TASKS_BASE + "/{task_id}/comments/{comment_id}/delete")
def api_task_comment_delete(
    server_id: str,
    task_id: int,
    comment_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(EDIT_PERM)),
) -> JSONResponse:
    """Borra un comentario (autor o dueño, con `tasks.edit`) y sus adjuntos."""
    require_csrf(request)
    board = _board_or_404(request, server_id)
    store = _store(request)
    comment = store.comment_row(board, task_id, comment_id)
    if comment is None:
        raise HTTPException(404, "comentario no encontrado")
    account = _account(principal)
    if not (principal.owner or comment["author"] == account):
        raise HTTPException(403, "solo el autor o un dueño puede borrar el comentario")
    if not store.delete_comment(board, task_id, comment_id):
        raise HTTPException(404, "comentario no encontrado")
    _audit(
        request,
        principal,
        board,
        "task_comment_delete",
        target=str(task_id),
        detail=f"task_id={task_id} comment_id={comment_id}",
    )
    return JSONResponse({"ok": True})


@router.post(TASKS_BASE + "/{task_id}/mentions/read")
def api_task_mentions_read(
    server_id: str,
    task_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Marca leídas las alertas del que llama en esa tarea (idempotente)."""
    require_csrf(request)
    board = _board_or_404(request, server_id)
    store = _store(request)
    if store.get_task(board, task_id) is None:
        raise HTTPException(404, "tarea no encontrada")
    body = form_or_json(request)
    limit = body.get("up_to_comment_id", MAX_RECORD_ID)
    if type(limit) is not int or not 0 <= limit <= MAX_RECORD_ID:
        raise HTTPException(422, "up_to_comment_id inválido")
    account = _account(principal)
    store.mark_task_mentions_read(
        board, task_id, account, at=now(request), up_to_comment_id=limit
    )
    return JSONResponse({"unread": len(_unread_mentions(request, account))})
