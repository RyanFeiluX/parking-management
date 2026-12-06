from fastapi import APIRouter, Request, Depends
from sqlalchemy.orm import Session
from datetime import datetime

from ..models import User, OperationLog
from ..auth import get_password_hash, verify_password, generate_random_password
from ..deps import require_role
from ..jinja import templates
from ..constants import ROLE_LABELS, ROLE_CHOICES, DEV_SUPER_ADMIN_USERNAME, MAX_ADMIN_COUNT, RANDOM_PASSWORD_LENGTH

router = APIRouter()

def log_operation(db: Session, user_id: int, action_type: str, target: str, detail: str, ip_address: str = None):
    if ip_address is None:
        ip_address = "unknown"
    log = OperationLog(
        user_id=user_id,
        action_type=action_type,
        target=target,
        detail=detail,
        ip_address=ip_address
    )
    db.add(log)
    db.commit()

def count_admins(db: Session) -> int:
    """Count customer-side admin accounts (excluding the reserved developer sadmin)."""
    return db.query(User).filter(User.role == "admin", User.username != DEV_SUPER_ADMIN_USERNAME).count()

def can_grant_admin(db: Session, target_username: str) -> bool:
    """Return True when promoting target_username to admin stays within the cap."""
    current = count_admins(db)
    # If the target is already admin, promoting again does not change the count.
    existing = db.query(User).filter_by(username=target_username).first()
    if existing and existing.role == "admin":
        return True
    return current < MAX_ADMIN_COUNT

@router.get("/")
async def list_users(request: Request, user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    users = db.query(User).all()
    return templates.TemplateResponse(
        "users/list.html",
        {
            "request": request,
            "current_user": user,
            "users": users,
            "admin_count": count_admins(db),
            "max_admin_count": MAX_ADMIN_COUNT,
            "dev_super_admin_username": DEV_SUPER_ADMIN_USERNAME,
        },
    )

@router.get("/add")
async def add_user_page(request: Request, user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    admin_full = count_admins(db) >= MAX_ADMIN_COUNT
    return templates.TemplateResponse(
        "users/form.html",
        {
            "request": request,
            "current_user": user,
            "role_choices": ROLE_CHOICES,
            "admin_full": admin_full,
            "max_admin_count": MAX_ADMIN_COUNT,
        },
    )

@router.post("/add")
async def add_user(request: Request, user: dict = Depends(require_role("super_admin"))):
    form_data = await request.form()
    username = (form_data.get("username") or "").strip()
    role = form_data.get("role", "operator")

    db = request.state.db

    # Only allow roles that exist in the role table; never let the super-admin
    # create another super_admin from this form (sadmin is the only reserved one).
    allowed_roles = {"admin", "operator"}
    if role not in allowed_roles:
        role = "operator"

    if not username:
        return templates.TemplateResponse(
            "users/form.html",
            {"request": request, "current_user": user, "role_choices": ROLE_CHOICES, "error": "用户名不能为空"},
        )

    existing = db.query(User).filter_by(username=username).first()
    if existing:
        return templates.TemplateResponse(
            "users/form.html",
            {"request": request, "current_user": user, "role_choices": ROLE_CHOICES, "error": "用户名已存在"},
        )

    if role == "admin" and not can_grant_admin(db, username):
        return templates.TemplateResponse(
            "users/form.html",
            {
                "request": request,
                "current_user": user,
                "role_choices": ROLE_CHOICES,
                "error": f"管理员账号最多 {MAX_ADMIN_COUNT} 个，已达上限",
            },
        )

    # Generate a random password; must_change_password=True forces the owner
    # to change it on first login.
    raw_password = generate_random_password(RANDOM_PASSWORD_LENGTH)
    new_user = User(
        username=username,
        password_hash=get_password_hash(raw_password),
        role=role,
        must_change_password=True,
    )
    db.add(new_user)
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "create_user", f"用户 {username}", f"创建用户: {ROLE_LABELS.get(role, role)}", client_host)

    return templates.TemplateResponse(
        "users/list.html",
        {
            "request": request,
            "current_user": user,
            "users": db.query(User).all(),
            "admin_count": count_admins(db),
            "max_admin_count": MAX_ADMIN_COUNT,
            "dev_super_admin_username": DEV_SUPER_ADMIN_USERNAME,
            "success": f"用户 {username} 创建成功",
            "created_username": username,
            "created_temp_password": raw_password,
            "created_role": ROLE_LABELS.get(role, role),
        },
    )

@router.get("/{user_id}/edit")
async def edit_user_page(request: Request, user_id: int, current_user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    target = db.query(User).filter_by(id=user_id).first()
    if not target:
        return templates.TemplateResponse(
            "users/list.html",
            {"request": request, "current_user": current_user, "users": db.query(User).all(), "error": "用户不存在"},
        )
    return templates.TemplateResponse(
        "users/form.html",
        {
            "request": request,
            "current_user": current_user,
            "user": target,
            "role_choices": ROLE_CHOICES,
            "is_dev_super": target.username == DEV_SUPER_ADMIN_USERNAME,
            "admin_count": count_admins(db),
            "max_admin_count": MAX_ADMIN_COUNT,
        },
    )

@router.post("/{user_id}/edit")
async def edit_user(request: Request, user_id: int, current_user: dict = Depends(require_role("super_admin"))):
    form_data = await request.form()
    role = form_data.get("role")
    password = form_data.get("password")

    db = request.state.db
    target = db.query(User).filter_by(id=user_id).first()
    if not target:
        return templates.TemplateResponse(
            "users/list.html",
            {"request": request, "current_user": current_user, "users": db.query(User).all(), "error": "用户不存在"},
        )

    is_dev_super = target.username == DEV_SUPER_ADMIN_USERNAME

    # Role updates are forbidden on the reserved developer super-admin, and
    # no one can create / promote another super_admin from this form.
    if is_dev_super:
        role = target.role
    elif role == "super_admin":
        role = "operator"

    # Enforce the admin cap when granting or keeping the admin role.
    if role == "admin" and not can_grant_admin(db, target.username):
        return templates.TemplateResponse(
            "users/form.html",
            {
                "request": request,
                "current_user": current_user,
                "user": target,
                "role_choices": ROLE_CHOICES,
                "is_dev_super": is_dev_super,
                "error": f"管理员账号最多 {MAX_ADMIN_COUNT} 个，已达上限",
            },
        )

    target.role = role

    if password:
        confirm_password = form_data.get("confirm_password")
        if password != confirm_password:
            return templates.TemplateResponse(
                "users/form.html",
                {
                    "request": request,
                    "current_user": current_user,
                    "user": target,
                    "role_choices": ROLE_CHOICES,
                    "is_dev_super": is_dev_super,
                    "error": "两次输入的密码不一致",
                },
            )
        target.password_hash = get_password_hash(password)
        # A super-admin-reset password is treated as a temporary password:
        # the owner must change it on next login.
        target.must_change_password = True

    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, current_user["user_id"], "update_user", f"用户 {target.username}", f"修改用户: {ROLE_LABELS.get(role, role)}", client_host)

    return templates.TemplateResponse(
        "users/list.html",
        {
            "request": request,
            "current_user": current_user,
            "users": db.query(User).all(),
            "admin_count": count_admins(db),
            "max_admin_count": MAX_ADMIN_COUNT,
            "dev_super_admin_username": DEV_SUPER_ADMIN_USERNAME,
            "success": "用户修改成功",
        },
    )

@router.post("/{user_id}/toggle")
async def toggle_user(request: Request, user_id: int, current_user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    target = db.query(User).filter_by(id=user_id).first()
    if not target:
        return templates.TemplateResponse(
            "users/list.html",
            {"request": request, "current_user": current_user, "users": db.query(User).all(), "error": "用户不存在"},
        )

    if target.username == DEV_SUPER_ADMIN_USERNAME:
        return templates.TemplateResponse(
            "users/list.html",
            {"request": request, "current_user": current_user, "users": db.query(User).all(), "error": "开发方调试账号 sadmin 不可停用"},
        )

    if target.id == current_user["user_id"]:
        return templates.TemplateResponse(
            "users/list.html",
            {"request": request, "current_user": current_user, "users": db.query(User).all(), "error": "不能停用自己"},
        )

    target.is_active = not target.is_active
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, current_user["user_id"], "update_user", f"用户 {target.username}", f"{'启用' if target.is_active else '停用'}用户", client_host)

    return templates.TemplateResponse(
        "users/list.html",
        {
            "request": request,
            "current_user": current_user,
            "users": db.query(User).all(),
            "admin_count": count_admins(db),
            "max_admin_count": MAX_ADMIN_COUNT,
            "dev_super_admin_username": DEV_SUPER_ADMIN_USERNAME,
            "success": "用户状态已更新",
        },
    )

@router.post("/{user_id}/delete")
async def delete_user(request: Request, user_id: int, current_user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    target = db.query(User).filter_by(id=user_id).first()
    if not target:
        return templates.TemplateResponse(
            "users/list.html",
            {"request": request, "current_user": current_user, "users": db.query(User).all(), "error": "用户不存在"},
        )

    if target.username == DEV_SUPER_ADMIN_USERNAME:
        return templates.TemplateResponse(
            "users/list.html",
            {"request": request, "current_user": current_user, "users": db.query(User).all(), "error": "开发方调试账号 sadmin 不可删除"},
        )

    if target.id == current_user["user_id"]:
        return templates.TemplateResponse(
            "users/list.html",
            {"request": request, "current_user": current_user, "users": db.query(User).all(), "error": "不能删除自己"},
        )

    target_name = target.username
    db.delete(target)
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, current_user["user_id"], "delete_user", f"用户 {target_name}", "删除用户", client_host)

    return templates.TemplateResponse(
        "users/list.html",
        {
            "request": request,
            "current_user": current_user,
            "users": db.query(User).all(),
            "admin_count": count_admins(db),
            "max_admin_count": MAX_ADMIN_COUNT,
            "dev_super_admin_username": DEV_SUPER_ADMIN_USERNAME,
            "success": "用户已删除",
        },
    )
