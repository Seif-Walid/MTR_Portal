from typing import Literal
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, UploadFile, status
from fastapi import Request
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.core.config import settings
from app.domains.audit.models import AuditLog
from app.domains.audit.service import log as audit_log
from app.domains.access import service as access
from app.domains.auth.deps import DB, CurrentUser
from app.domains.events.models import EventCategory, EventTeam
from app.domains.events.service import sub_team_ids, team_member_user_ids
from app.domains.hierarchy.service import can_assign_task
from app.domains.notifications.models import NotificationType
from app.domains.notifications.service import notify
from app.domains.drive import service as drive
from app.domains.tasks.models import AttachmentKind, Task, TaskAttachment, TaskStatus
from app.domains.tasks.schemas import (
    AttachmentOut,
    BlockedChange,
    StatusChange,
    TaskCommentCreate,
    TaskCreate,
    TaskEdit,
    TaskHistoryEntryOut,
    TaskOut,
    TaskScopeOut,
    TeamOptionOut,
)
from app.domains.tasks.service import (
    MoveRules,
    add_comment,
    change_status,
    delete_task,
    get_task_or_404,
    set_blocked,
    shared_team_options,
    task_scopes,
    visible_tasks_query,
)
from app.domains.users.models import User

router = APIRouter(prefix="/tasks", tags=["tasks"])


def _outs(db: DB, user: User, tasks) -> list[TaskOut]:
    """Tasks as the person sees them, each saying which moves they may make."""
    rules = MoveRules(db, user)
    out = []
    for t in tasks:
        o = TaskOut.model_validate(t)
        o.allowed_moves = rules.allowed(t)
        out.append(o)
    return out


def _out(db: DB, user: User, task: Task) -> TaskOut:
    return _outs(db, user, [task])[0]


View = Literal["assigned", "created", "all"]


def _filtered(db: DB, user: User, view: View, status_filter: TaskStatus | None,
              assignee_id: int | None):
    query = visible_tasks_query(db, user)
    if view == "assigned":
        query = query.where(Task.assignee_id == user.id)
    elif view == "created":
        query = query.where(Task.assigner_id == user.id)
    if status_filter:
        query = query.where(Task.status == status_filter)
    if assignee_id is not None:
        query = query.where(Task.assignee_id == assignee_id)
    return query


@router.get("")
def list_tasks(
    db: DB,
    user: CurrentUser,
    view: View = "assigned",
    status_filter: TaskStatus | None = None,
    assignee_id: int | None = None,
    event_team_id: int | None = None,
    event_id: int | None = Query(default=None, description="Only tasks on this event's teams."),
    team_id: int | None = Query(default=None, description="Only tasks on this event team or any of its sub-teams."),
) -> list[TaskOut]:
    query = _filtered(db, user, view, status_filter, assignee_id)
    if event_team_id is not None:
        query = query.where(Task.event_team_id == event_team_id)
    if team_id is not None:
        query = query.where(Task.event_team_id.in_({team_id} | sub_team_ids(db, team_id)))
    if event_id is not None:
        teams = select(EventTeam.id).join(
            EventCategory, EventTeam.category_id == EventCategory.id
        ).where(EventCategory.event_id == event_id)
        query = query.where(Task.event_team_id.in_(teams))
    tasks = db.scalars(query.order_by(Task.updated_at.desc())).unique()
    return _outs(db, user, tasks)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_task(payload: TaskCreate, db: DB, user: CurrentUser) -> list[TaskOut]:
    tasks = do_create_tasks(db, user, payload)
    db.commit()
    for task in tasks:
        db.refresh(task)
    return _outs(db, user, tasks)


def do_create_tasks(db: DB, user: User, payload: TaskCreate) -> list[Task]:
    """Creates one task per assignee. With more than one assignee ("team
    assignment"), the resulting tasks share a batch_id so the assigner can
    track them together — each still moves through the workflow independently.

    With event_team_id and no assignee_ids, the task targets a whole event
    team: it fans out to the team's current members the assigner may task.
    With both, the named people are assigned and the team is the task's
    *context* — which team the work belongs to, since one person is often on
    several (see GET /tasks/team-options). Either way every resulting task is
    stamped with the team link + team_visible.

    Does not commit — shared by the HTTP route and AI-confirmed actions."""
    access.require_privilege(db, user, "tasks.assign")
    event_team_id: int | None = None
    assignee_ids = list(dict.fromkeys(payload.assignee_ids))  # de-dupe, keep order
    team: EventTeam | None = None
    if payload.event_team_id is not None:
        team = db.get(EventTeam, payload.event_team_id)
        if team is None or team.deleted_at is not None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Team not found")
        event_team_id = team.id

    if team is not None and not assignee_ids:
        assignees = []
        for uid in sorted(team_member_user_ids(db, team.id)):
            member = db.get(User, uid)
            if member is not None and can_assign_task(db, user, member):
                assignees.append(member)
        if not assignees:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "You are not connected above anyone on this team",
            )
    else:
        if not assignee_ids:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Pick at least one assignee")
        members = team_member_user_ids(db, team.id) if team is not None else set()
        assignees = []
        for assignee_id in assignee_ids:
            assignee = db.get(User, assignee_id)
            if assignee is None:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, f"Assignee {assignee_id} not found"
                )
            if not can_assign_task(db, user, assignee):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "You can only assign tasks to people connected below you in the "
                    "org — your reporting line, seats under yours, or a team you lead",
                )
            if team is not None and assignee.id not in members:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    f"{assignee.full_name} is not on that team — pick the team they "
                    "are actually on, or none at all",
                )
            assignees.append(assignee)

    batch_id = uuid.uuid4().hex if len(assignees) > 1 else None
    tasks: list[Task] = []
    for assignee in assignees:
        task = Task(
            title=payload.title,
            description=payload.description,
            assigner_id=user.id,
            assignee_id=assignee.id,
            due_date=payload.due_date,
            priority=payload.priority,
            category=payload.category,
            batch_id=batch_id,
            event_team_id=event_team_id,
            team_visible=payload.team_visible if event_team_id is not None else False,
        )
        db.add(task)
        db.flush()
        audit_log(
            db, user.id, "tasks", "created", "task", task.id,
            {"title": task.title, "assignee": assignee.full_name, "by": user.full_name},
        )
        notify(
            db,
            assignee.id,
            NotificationType.TASK_ASSIGNED,
            f"{user.full_name} assigned you a task: '{task.title}'",
            task_id=task.id,
        )
        tasks.append(task)
    return tasks


@router.get("/scopes")
def list_scopes(
    db: DB,
    user: CurrentUser,
    view: View = "assigned",
    status_filter: TaskStatus | None = None,
) -> list[TaskScopeOut]:
    """The events (and their teams) the person's tasks fall under, with task
    counts for the same view/status filter as GET /tasks — one tab per event
    on the Tasks page. Declared before /{task_id} so the literal path wins."""
    query = _filtered(db, user, view, status_filter, None)
    return [TaskScopeOut(**row) for row in task_scopes(db, user, query)]


@router.get("/team-options")
def team_options(db: DB, user: CurrentUser, assignee_ids: str = "") -> list[TeamOptionOut]:
    """Which teams a task to these people could belong to — the live teams
    every one of them is on. One option means the caller can select it
    automatically; several means the assigner has to say which team the work is
    for. Declared before /{task_id} so the literal path wins."""
    try:
        ids = [int(part) for part in assignee_ids.split(",") if part.strip()]
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "assignee_ids must be numeric")
    return [TeamOptionOut(**row) for row in shared_team_options(db, user, ids)]


@router.get("/{task_id}")
def get_task(task_id: int, db: DB, user: CurrentUser) -> TaskOut:
    return _out(db, user, get_task_or_404(db, user, task_id))


@router.patch("/{task_id}")
def edit_task(task_id: int, payload: TaskEdit, db: DB, user: CurrentUser) -> TaskOut:
    task = get_task_or_404(db, user, task_id)
    if user.id != task.assigner_id and not access.is_top(db, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the assigner can edit a task")
    changed: dict[str, str] = {}
    summary: list[str] = []  # short phrases for the headline
    lines: list[str] = []  # the specifics, for the email
    fmt = lambda d: f"{d:%a %d %b %Y}" if d else "none"  # noqa: E731
    if payload.title is not None and payload.title != task.title:
        changed["title"] = task.title
        summary.append("renamed")
        lines.append(f'Renamed from "{task.title}" to "{payload.title}"')
        task.title = payload.title
    if payload.description is not None and payload.description != task.description:
        changed["description"] = "updated"
        new_desc = payload.description.strip()
        summary.append("description updated" if new_desc else "description removed")
        lines.append(f"New description:\n{new_desc}" if new_desc else "The description was removed.")
        task.description = payload.description
    new_due = None if payload.clear_due_date else payload.due_date
    if (payload.clear_due_date or payload.due_date is not None) and new_due != task.due_date:
        old_due = task.due_date
        changed["due_date"] = str(old_due) if new_due else "cleared"
        if new_due is None:
            phrase = "due date removed"
        elif old_due is None:
            phrase = "due date set"
        else:
            phrase = "due date moved earlier" if new_due < old_due else "due date moved later"
        summary.append(phrase)
        lines.append(f"{phrase[0].upper()}{phrase[1:]}: {fmt(old_due)} → {fmt(new_due)}")
        task.due_date = new_due
    if payload.priority is not None and payload.priority != task.priority:
        changed["priority"] = task.priority
        summary.append("priority changed")
        lines.append(f"Priority: {str(task.priority).title()} → {str(payload.priority).title()}")
        task.priority = payload.priority
    if payload.category is not None and payload.category != task.category:
        changed["category"] = task.category or ""
        summary.append("category changed")
        lines.append(f"Category: {task.category or 'none'} → {payload.category or 'none'}")
        task.category = payload.category
    if changed:
        audit_log(
            db, user.id, "tasks", "edited", "task", task.id,
            {"changed_fields": list(changed.keys()), "by": user.full_name},
        )
        for recipient_id in {task.assigner_id, task.assignee_id} - {user.id}:
            notify(
                db, recipient_id, NotificationType.TASK_UPDATED,
                f"{user.full_name} changed '{task.title}': {', '.join(summary)}",
                task_id=task.id, email_lines=lines,
            )
    db.commit()
    db.refresh(task)
    return _out(db, user, task)


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_task(task_id: int, db: DB, user: CurrentUser) -> None:
    """Delete a task for good — needs the `tasks.delete` privilege. Its
    comments and attachments go with it; the audit log keeps a record."""
    task = get_task_or_404(db, user, task_id)
    delete_task(db, user, task)
    db.commit()


@router.patch("/{task_id}/blocked")
def set_task_blocked(task_id: int, payload: BlockedChange, db: DB, user: CurrentUser) -> TaskOut:
    task = get_task_or_404(db, user, task_id)
    return _out(db, user, 
        set_blocked(db, user, task, payload.is_blocked, payload.reason)
    )


@router.post("/{task_id}/comments", status_code=status.HTTP_201_CREATED)
def post_comment(task_id: int, payload: TaskCommentCreate, db: DB, user: CurrentUser) -> TaskOut:
    task = get_task_or_404(db, user, task_id)
    return _out(db, user, add_comment(db, user, task, payload.body))


@router.get("/{task_id}/history")
def task_history(task_id: int, db: DB, user: CurrentUser) -> list[TaskHistoryEntryOut]:
    """Visible to anyone who can see the task (not admin-only, unlike the
    general /audit endpoint) — this is scoped to a single task's own trail."""
    get_task_or_404(db, user, task_id)
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.entity_type == "task", AuditLog.entity_id == task_id)
        .order_by(AuditLog.created_at.desc())
    )
    out = []
    for r in rows:
        actor = db.get(User, r.actor_id) if r.actor_id else None
        out.append(
            TaskHistoryEntryOut(
                actor=actor.full_name if actor else "—",
                action=r.action,
                detail=r.detail,
                created_at=r.created_at,
            )
        )
    return out


@router.get("/batch/{batch_id}")
def get_batch(batch_id: str, db: DB, user: CurrentUser) -> list[TaskOut]:
    """The sibling tasks created together in one team assignment. Limited to
    the assigner (or admin) — it surfaces every assignee's status at once,
    which is a manager's view, not a general task-visibility one."""
    tasks = list(db.scalars(select(Task).where(Task.batch_id == batch_id)))
    if not tasks:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Batch not found")
    if not access.is_top(db, user) and user.id != tasks[0].assigner_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the assigner can view the batch")
    return _outs(db, user, tasks)


class BoardOrder(BaseModel):
    ids: list[int] = Field(max_length=500, description=(
        "EVERY task id in ONE board column (all with the same status), in the "
        "new order top to bottom. Each id gets its position as its rank, so a "
        "partial list (e.g. just the task to move) ties with the cards already "
        "there: read the column first with GET /api/tasks and send it whole."
    ))


@router.put("/board-order", status_code=status.HTTP_204_NO_CONTENT)
def set_board_order(payload: BoardOrder, db: DB, user: CurrentUser) -> None:
    """Remember how one board column (one status) is arranged, top to bottom.
    Only tasks the person can see are touched; arranging cards is not an
    edit, so `updated_at` stays put."""
    rows = db.execute(
        visible_tasks_query(db, user)
        .where(Task.id.in_(payload.ids))
        .with_only_columns(Task.id, Task.status)
    ).all()
    if len({row.status for row in rows}) > 1:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Order one column at a time: these tasks have different statuses.",
        )
    visible = {row.id for row in rows}
    for rank, task_id in enumerate(payload.ids):
        if task_id in visible:
            db.execute(
                update(Task)
                .where(Task.id == task_id)
                .values(board_rank=float(rank), updated_at=Task.updated_at)
            )
    db.commit()


@router.patch("/{task_id}/status")
def set_status(task_id: int, payload: StatusChange, db: DB, user: CurrentUser) -> TaskOut:
    task = get_task_or_404(db, user, task_id)
    return _out(db, user, change_status(db, user, task, payload.status))


def _attachable_task(db: DB, user: User, task_id: int) -> Task:
    task = get_task_or_404(db, user, task_id)
    if user.id not in (task.assigner_id, task.assignee_id) and not access.is_top(db, user):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the assigner or assignee can attach files"
        )
    return task


def _record(db: DB, task: Task, user: User, **fields) -> AttachmentOut:
    attachment = TaskAttachment(task_id=task.id, uploaded_by_id=user.id, **fields)
    db.add(attachment)
    audit_log(db, user.id, "tasks", "attached", "task", task.id,
              {"kind": fields.get("kind"), "name": fields.get("filename")})
    db.commit()
    db.refresh(attachment)
    return AttachmentOut.model_validate(attachment)


class LinkIn(BaseModel):
    url: str = Field(min_length=8, max_length=1000)
    title: str | None = Field(default=None, max_length=255)


@router.post("/{task_id}/links", status_code=status.HTTP_201_CREATED)
def add_link(task_id: int, payload: LinkIn, db: DB, user: CurrentUser) -> AttachmentOut:
    """A submission that lives elsewhere — a GitHub repo or PR, an EasyEDA
    project, an Onshape/Fusion share link. Nothing is stored but the URL."""
    task = _attachable_task(db, user, task_id)
    url = payload.url.strip()
    if not url.lower().startswith(("https://", "http://")):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Links must start with https://")
    title = (payload.title or "").strip() or url.split("://", 1)[1].split("?")[0][:255]
    return _record(db, task, user, kind=AttachmentKind.LINK, filename=title, url=url,
                   content_type="text/uri-list", size=0)


class DriveUploadIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=1)
    content_type: str = Field(default="application/octet-stream", max_length=120)


def _drive_folder(task: Task) -> list[str]:
    """Where a task's files land: Courses/<course>/<week>/<person> for a
    course task sheet, Tasks/<person> otherwise."""
    person = task.assignee.full_name
    if task.course_material is not None:
        m = task.course_material
        return ["Courses", m.course.title, m.unit_label or m.title, person]
    return ["Tasks", person]


@router.post("/{task_id}/drive-uploads")
def start_drive_upload(task_id: int, payload: DriveUploadIn, request: Request,
                       db: DB, user: CurrentUser) -> dict:
    """Opens an upload straight from the browser to the connected Google
    Drive; the file never passes through this server. The browser PUTs the
    bytes to `upload_url`, then calls .../drive-uploads/complete."""
    task = _attachable_task(db, user, task_id)
    limit = settings.drive_max_upload_mb
    if payload.size > limit * 1024 * 1024:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            f"Files can be up to {limit // 1024 if limit >= 1024 else limit} "
                            f"{'GB' if limit >= 1024 else 'MB'}")
    conn = drive.require_connection(db)
    folder = drive.folder_path(db, conn, _drive_folder(task))
    url = drive.start_upload(
        conn, folder_id=folder, name=payload.filename, content_type=payload.content_type,
        size=payload.size, origin=request.headers.get("origin"),
        app_properties={"task_id": str(task.id), "user_id": str(user.id)},
    )
    return {"upload_url": url}


class DriveCompleteIn(BaseModel):
    file_id: str = Field(min_length=5, max_length=128)


@router.post("/{task_id}/drive-uploads/complete", status_code=status.HTTP_201_CREATED)
def complete_drive_upload(task_id: int, payload: DriveCompleteIn, db: DB, user: CurrentUser) -> AttachmentOut:
    """Records a finished Drive upload against the task. The file must be one
    this portal opened for this task and person (its appProperties say so)."""
    task = _attachable_task(db, user, task_id)
    conn = drive.require_connection(db)
    meta = drive.file_meta(conn, payload.file_id)
    props = meta.get("appProperties") or {}
    if props.get("task_id") != str(task.id) or props.get("user_id") != str(user.id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That upload doesn't belong to this task")
    return _record(db, task, user, kind=AttachmentKind.DRIVE, filename=meta.get("name", "file")[:255],
                   drive_file_id=meta["id"], content_type=meta.get("mimeType") or "application/octet-stream",
                   size=int(meta.get("size") or 0))


@router.post("/{task_id}/attachments", status_code=status.HTTP_201_CREATED)
def upload_attachment(task_id: int, file: UploadFile, db: DB, user: CurrentUser) -> AttachmentOut:
    """A small file kept by the portal itself — the fallback while no Drive
    is connected (capped at max_upload_mb)."""
    task = _attachable_task(db, user, task_id)
    data = file.file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"File exceeds {settings.max_upload_mb} MB limit",
        )
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or "file").suffix[:20]
    stored_name = f"{uuid.uuid4().hex}{suffix}"
    (settings.upload_dir / stored_name).write_bytes(data)

    attachment = TaskAttachment(
        task_id=task.id,
        filename=file.filename or "file",
        stored_name=stored_name,
        content_type=file.content_type or "application/octet-stream",
        size=len(data),
        uploaded_by_id=user.id,
    )
    db.add(attachment)
    db.commit()
    db.refresh(attachment)
    return AttachmentOut.model_validate(attachment)


@router.get("/attachments/{attachment_id}", response_model=None)
def download_attachment(attachment_id: int, db: DB, user: CurrentUser):
    attachment = db.get(TaskAttachment, attachment_id)
    if attachment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found")
    get_task_or_404(db, user, attachment.task_id)  # visibility check
    if attachment.kind == AttachmentKind.LINK:
        return RedirectResponse(attachment.url or "/")
    if attachment.kind == AttachmentKind.DRIVE:
        # streamed through the portal so the Drive file itself stays private
        conn = drive.require_connection(db)
        quoted = attachment.filename.replace('"', "")
        return StreamingResponse(
            drive.stream(conn, attachment.drive_file_id or ""),
            media_type=attachment.content_type,
            headers={"Content-Disposition": f'attachment; filename="{quoted}"',
                     **({"Content-Length": str(attachment.size)} if attachment.size else {})},
        )
    path = settings.upload_dir / (attachment.stored_name or "")
    if not attachment.stored_name or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File missing from storage")
    return FileResponse(path, filename=attachment.filename, media_type=attachment.content_type)
