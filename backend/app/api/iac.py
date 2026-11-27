"""Cloud accounts, infrastructure stacks and Terraform runs (Phase 13)."""

import json
import time
import uuid

from fastapi import APIRouter, Body, HTTPException, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from sqlalchemy import select

from app.api.clients import get_client_or_404
from app.core.deps import CurrentUser, DbSession
from app.db import SessionLocal
from app.models import Intake
from app.models.iac import CloudAccount, InfraRun, InfraStack
from app.services import audit, iac
from app.services.audit import AuditAction

router = APIRouter(tags=["infrastructure"])


def _err(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, detail=str(exc))


def _issues(exc: iac.SpecError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": "The stack has errors",
                                                  "errors": [i.model_dump() for i in exc.issues]})


@router.get("/infra/meta")
def meta(_: CurrentUser):
    v = iac.versions()
    return {"providers": [{"key": k, "label": p["label"], "secret_label": iac.SECRET_LABEL[k],
                           "auth_fields": list(iac.AUTH[k].model_fields), "state_fields": list(iac.STATE[k].model_fields),
                           "env": iac.ENV_NAMES[k], "provider_version": v["providers"][k]["version"]} for k, p in iac.PROVIDERS.items()],
            "terraform_version": v["terraform"], "always_ssh_cidrs": iac.default_ssh_cidrs(), "default_network": iac.DEFAULT_NETWORK}


# --------------------------------------------------------------------------- cloud accounts


@router.get("/clients/{client_id}/cloud-accounts")
def list_accounts(client_id: uuid.UUID, _: CurrentUser, db: DbSession):
    get_client_or_404(db, client_id)
    rows = db.scalars(select(CloudAccount).where(CloudAccount.client_id == client_id).order_by(CloudAccount.name)).all()
    return [iac.account_out(db, a) for a in rows]


@router.post("/clients/{client_id}/cloud-accounts", status_code=status.HTTP_201_CREATED)
def create_account(client_id: uuid.UUID, body: iac.AccountIn, user: CurrentUser, request: Request, db: DbSession):
    client = get_client_or_404(db, client_id)
    try:
        acc = iac.create_account(db, client, body, user, request)
    except iac.IacError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    db.commit()
    return iac.account_out(db, acc)


def _account(db, account_id: uuid.UUID) -> CloudAccount:
    acc = db.get(CloudAccount, account_id)
    if acc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Cloud account not found")
    return acc


@router.put("/cloud-accounts/{account_id}")
def update_account(account_id: uuid.UUID, body: iac.AccountIn, user: CurrentUser, request: Request, db: DbSession):
    acc = _account(db, account_id)
    try:
        iac.update_account(db, acc, body, user, request)
    except iac.IacError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    db.commit()
    return iac.account_out(db, acc)


@router.delete("/cloud-accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(account_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    try:
        iac.delete_account(db, _account(db, account_id), user, request)
    except iac.IacError as exc:
        raise _err(exc) from None
    db.commit()


# --------------------------------------------------------------------------- stacks


def _stack(db, stack_id: uuid.UUID) -> InfraStack:
    st = db.get(InfraStack, stack_id)
    if st is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Stack not found")
    return st


@router.get("/infra/stacks")
def list_stacks(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    q = select(InfraStack)
    if client_id:
        q = q.where(InfraStack.client_id == client_id)
    return [iac.stack_out(db, s) for s in db.scalars(q.order_by(InfraStack.created_at.desc()))]


@router.post("/infra/stacks/validate")
def validate_stack(_: CurrentUser, db: DbSession, body: dict = Body(...)):
    client = get_client_or_404(db, uuid.UUID(str(body.pop("client_id", None) or uuid.UUID(int=0))))
    stack_id = body.pop("stack_id", None)
    stack = db.get(InfraStack, uuid.UUID(stack_id)) if stack_id else None
    _, issues = iac.validate_spec(db, client, body, stack)
    return {"valid": not issues, "errors": [i.model_dump() for i in issues]}


@router.get("/infra/stacks/from-intake")
def stack_from_intake(intake: uuid.UUID, account: uuid.UUID, _: CurrentUser, db: DbSession,
                      region: str | None = None, tier: int | None = None):
    """Stack form data from a sizing intake, with instance types from the cached price catalog."""
    i = db.get(Intake, intake)
    acc = _account(db, account)
    if i is None or i.client_id != acc.client_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Intake not found for this account's client")
    if tier is not None and tier not in (1, 2, 3):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="tier must be 1, 2 or 3")
    return iac.from_intake(db, i, acc, region or acc.default_region, tier)


@router.post("/infra/stacks", status_code=status.HTTP_201_CREATED)
def create_stack(user: CurrentUser, request: Request, db: DbSession, body: dict = Body(...)):
    body = dict(body)
    try:
        client = get_client_or_404(db, uuid.UUID(str(body.pop("client_id", ""))))
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Pick a client") from None
    try:
        st = iac.save_stack(db, client, body, user, request=request)
    except iac.SpecError as exc:
        db.rollback()
        return _issues(exc)
    db.commit()
    return iac.stack_out(db, st, detail=True)


@router.get("/infra/stacks/{stack_id}")
def get_stack(stack_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return iac.stack_out(db, _stack(db, stack_id), detail=True)


@router.put("/infra/stacks/{stack_id}")
def update_stack(stack_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession, body: dict = Body(...)):
    st = _stack(db, stack_id)
    body = {k: v for k, v in dict(body).items() if k != "client_id"}
    try:
        iac.save_stack(db, get_client_or_404(db, st.client_id), body, user, stack=st, request=request)
    except iac.SpecError as exc:
        db.rollback()
        return _issues(exc)
    except iac.IacError as exc:
        db.rollback()
        raise _err(exc) from None
    db.commit()
    return iac.stack_out(db, st, detail=True)


@router.delete("/infra/stacks/{stack_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_stack(stack_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    try:
        iac.delete_stack(db, _stack(db, stack_id), user, request)
    except iac.IacError as exc:
        raise _err(exc) from None
    db.commit()


@router.get("/infra/stacks/{stack_id}/terraform.zip")
def download_project(stack_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """The stack's Terraform project, ready to run or commit. No credentials are in it."""
    st = _stack(db, stack_id)
    client = get_client_or_404(db, st.client_id)
    data = iac.project_zip(st, client)
    audit.record(db, AuditAction.INFRA_CODE_DOWNLOADED, actor=user, target_type="infra_stack", target_id=str(st.id), request=request)
    db.commit()
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{client.code}-{st.name}-terraform.zip"'})


@router.get("/infra/stacks/{stack_id}/deployment-prefill")
def deployment_prefill(stack_id: uuid.UUID, _: CurrentUser, db: DbSession):
    """Deployment-wizard data with the built servers' IPs."""
    st = _stack(db, stack_id)
    try:
        data = iac.wizard_prefill(st)
    except iac.IacError as exc:
        raise _err(exc) from None
    return {"client_id": str(st.client_id), "name": st.name, "infra_stack_id": str(st.id), "data": data}


# --------------------------------------------------------------------------- runs


def _enqueue(db, run: InfraRun) -> None:
    from app.workers import tasks  # noqa: PLC0415

    run.celery_task_id = tasks.enqueue_infra(run.id)
    db.commit()


@router.post("/infra/stacks/{stack_id}/plan", status_code=status.HTTP_201_CREATED)
def start_plan(stack_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession, mode: str = "apply"):
    try:
        run = iac.start_plan(db, _stack(db, stack_id), user, mode, request)
    except iac.SpecError as exc:
        db.rollback()
        return _issues(exc)
    except iac.IacError as exc:
        db.rollback()
        raise _err(exc) from None
    db.commit()
    _enqueue(db, run)
    return iac.run_out(db, run, log=True)


def _run(db, run_id: uuid.UUID) -> InfraRun:
    r = db.get(InfraRun, run_id)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    return r


@router.post("/infra/runs/{run_id}/approve", status_code=status.HTTP_201_CREATED)
def approve(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """The approval gate: records who approved which plan, then applies exactly that plan."""
    try:
        run = iac.approve(db, _run(db, run_id), user, request)
    except iac.IacError as exc:
        db.rollback()
        raise _err(exc) from None
    db.commit()
    _enqueue(db, run)
    return iac.run_out(db, run, log=True)


@router.get("/infra/runs/{run_id}")
def get_run(run_id: uuid.UUID, _: CurrentUser, db: DbSession):
    r = _run(db, run_id)
    return {**iac.run_out(db, r, log=True), "stack": iac.stack_out(db, r.stack)}


@router.get("/infra/runs/{run_id}/log")
def download_log(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    r = _run(db, run_id)
    audit.record(db, AuditAction.INFRA_LOG_DOWNLOADED, actor=user, target_type="infra_run", target_id=str(r.id), request=request)
    db.commit()
    return PlainTextResponse(r.log or "", headers={"Content-Disposition": f'attachment; filename="terraform-{r.kind}-{str(r.id)[:8]}.log"'})


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def run_events(run_id: uuid.UUID, poll: float = 1.0, max_seconds: float = 2 * 3600):
    sent, last, started, idle = 0, None, time.monotonic(), 0.0
    while time.monotonic() - started < max_seconds:
        with SessionLocal() as db:
            r = db.get(InfraRun, run_id)
            if r is None:
                yield _sse("error", {"detail": "Run not found"})
                return
            log = r.log or ""
            if len(log) > sent:
                yield _sse("log", {"text": log[sent:]})
                sent, idle = len(log), 0.0
            state = {"status": r.status, "phase": r.phase, "error_summary": r.error_summary, "changes": r.changes or {}}
            if state != last:
                yield _sse("state", state)
                last = state
            active = r.status in iac.ACTIVE
        if not active:
            yield _sse("end", {"status": state["status"]})
            return
        time.sleep(poll)
        idle += poll
        if idle >= 15:
            yield ": keep-alive\n\n"
            idle = 0.0


@router.get("/infra/runs/{run_id}/stream")
def stream(run_id: uuid.UUID, _: CurrentUser, db: DbSession):
    _run(db, run_id)  # 404 unless the run belongs to one of the user's clients
    return StreamingResponse(run_events(run_id), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
