"""The signed-in user (/api/me) and, for administrators, everyone's accounts (/api/users)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from ..accounts import OTHER, ROLE_NAMES, clean_purpose
from ..audit import record
from .deps import ADMIN, VIEWER, bool_field, json_body, services

router = APIRouter(dependencies=[VIEWER])


def _me(request: Request) -> dict:
    user, settings = request.state.user, services(request).settings()
    return {"username": user["username"], "role": user["role"], "role_name": ROLE_NAMES[user["role"]],
            "purpose": user["purpose"], "purposes": list(settings.get("purposes") or []), "other": OTHER,
            "require_purpose": bool(settings.get("require_purpose", True)), "must_change": user["must_change"]}


@router.get("/api/me")
def me(request: Request):
    return _me(request)


@router.post("/api/me/purpose")
async def change_purpose(request: Request):
    """{"purpose": "..."}: the reason for access this session's actions are logged with. Any
    words are accepted (the sign-in page's "Other"); required when require_purpose is on."""
    svc = services(request)
    body = await json_body(request)
    try:
        purpose = clean_purpose(body.get("purpose"), bool(svc.settings().get("require_purpose", True)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    user = request.state.user
    old = user["purpose"]
    svc.accounts.set_purpose(user["session"], purpose)
    user["purpose"] = purpose
    record(request, "purpose_change", detail={"from": old, "to": purpose})
    return _me(request)


@router.post("/api/me/password")
async def change_password(request: Request):
    """{"current": "...", "new": "..."}. Signs the user out everywhere else."""
    svc = services(request)
    body = await json_body(request)
    try:
        await run_in_threadpool(svc.accounts.change_own_password, request.state.user, body.get("current"),
                                body.get("new"))
    except PermissionError as e:
        raise HTTPException(429, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    record(request, "password_change")
    return {"ok": True}


# -- administrators: everyone's accounts --------------------------------------------------------
def _user_or_404(svc, user_id: int) -> dict:
    u = svc.store.get_user(user_id)
    if u is None:
        raise HTTPException(404, "No such user.")
    return u


@router.get("/api/users", dependencies=[ADMIN])
def list_users(request: Request):
    return services(request).store.list_users()


@router.post("/api/users", dependencies=[ADMIN])
async def add_user(request: Request):
    """{"username", "password", "role"}. The new user is asked to choose their own password
    (must_change) since an administrator knows this one."""
    svc = services(request)
    body = await json_body(request)
    try:
        u = await run_in_threadpool(svc.accounts.add_user, body.get("username"), body.get("password"),
                                    body.get("role"), True)
    except ValueError as e:
        raise HTTPException(409 if "taken" in str(e) else 400, str(e))
    record(request, "user_add", target=u["username"], detail={"role": u["role"]})
    return u


@router.patch("/api/users/{user_id}", dependencies=[ADMIN])
async def patch_user(request: Request, user_id: int):
    """{"role"?, "active"?, "password"?}. Any of them signs the user out everywhere; a new
    password set here must be changed by its owner. Never leaves platescan without an active
    administrator (400)."""
    svc = services(request)
    body = await json_body(request)
    target = _user_or_404(svc, user_id)
    active = bool_field(body, "active") if "active" in body else None
    role, password = body.get("role"), body.get("password")
    try:
        u = await run_in_threadpool(lambda: svc.accounts.update_user(
            user_id, role=role, active=active, password=password, must_change=True if password is not None else None))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if u is None:
        raise HTTPException(404, "No such user.")
    detail = {k: v for k, v in (("role", role), ("active", active)) if v is not None}
    if password is not None:
        detail["password"] = "reset"
    record(request, "user_change", target=target["username"], detail=detail)
    return u


@router.delete("/api/users/{user_id}", dependencies=[ADMIN])
def delete_user(request: Request, user_id: int):
    svc = services(request)
    target = _user_or_404(svc, user_id)
    try:
        svc.accounts.delete_user(user_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    record(request, "user_delete", target=target["username"], detail={"role": target["role"]})
    return {"ok": True}
