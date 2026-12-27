import os
from fastapi import FastAPI, Depends, Request, HTTPException, Response
from fastapi.responses import RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from datetime import datetime, date
from typing import Optional
import json

from .database import engine, get_db, Base
from .models import User, SystemSetting
from .auth import set_session_cookie, clear_session_cookie, verify_password, get_password_hash, decode_session_data, create_session_data, FORCE_CHANGE_PASSWORD_WHITELIST, FORCE_CHANGE_PASSWORD_WHITELIST_PREFIXES
from .deps import get_user, require_role
from .jinja import templates
from ._path import get_data_dir, ensure_user_data_dir
from .migration import run_migrations

app = FastAPI()

@app.get("/favicon.ico")
async def favicon():
    return FileResponse(
        os.path.join(get_data_dir(), "app/static/favicon.ico"),
        media_type="image/x-icon",
    )

def init_default_settings(db: Session):
    settings = [
        {"key": "grace_period_days", "value": "15", "description": "车辆过期宽限期(天)"},
        {"key": "api_token", "value": "", "description": "外部API访问令牌"},
        {"key": "company_name", "value": "小区停车管理系统", "description": "系统标题"},
        {"key": "community_address", "value": "", "description": "小区地址（开票备注中使用）"},
        {"key": "temp_parking_rules", "value": '{"free_minutes": 30, "daily_cap": 20.00, "tiers": [], "flat_tiers": [], "overflow": "daily_reset", "rate_type": "tier", "midnight_reset": false}', "description": "临时停车费率规则"}
    ]
    for s in settings:
        existing = db.query(SystemSetting).filter_by(key=s["key"]).first()
        if not existing:
            db.add(SystemSetting(**s))
    db.commit()

try:
    app.mount("/static", StaticFiles(directory=os.path.join(get_data_dir(), "app/static")), name="static")

    ensure_user_data_dir()
    Base.metadata.create_all(bind=engine)
    run_migrations(engine)

    from .database import SessionLocal
    _db = SessionLocal()
    if _db.query(User).count() == 0:
        admin_user = User(
            username="sadmin",
            password_hash=get_password_hash("password123"),
            role="super_admin",
            is_active=True,
            created_at=datetime.now()
        )
        _db.add(admin_user)
        init_default_settings(_db)
        _db.commit()
        print("[初始化] 默认超级管理员已创建: sadmin / password123")
    _db.close()

    from .routers import users, residents, vehicles, payments, fee_tiers, discounts, stats, logs, settings, api, invoices, billing_strategies
    app.include_router(users.router, prefix="/users", tags=["users"])
    app.include_router(residents.router, prefix="/residents", tags=["residents"])
    app.include_router(vehicles.router, prefix="/vehicles", tags=["vehicles"])
    app.include_router(payments.router, prefix="/payments", tags=["payments"])
    app.include_router(fee_tiers.router, prefix="/fee-tiers", tags=["fee_tiers"])
    app.include_router(discounts.router, prefix="/discounts", tags=["discounts"])
    app.include_router(stats.router, prefix="/stats", tags=["stats"])
    app.include_router(logs.router, prefix="/logs", tags=["logs"])
    app.include_router(settings.router, prefix="/settings", tags=["settings"])
    app.include_router(api.router, prefix="/api", tags=["api"])
    app.include_router(invoices.router, prefix="/invoices", tags=["invoices"])
    app.include_router(billing_strategies.router, prefix="/billing-strategies", tags=["billing_strategies"])
except Exception:
    import traceback
    log_path = ensure_user_data_dir() / 'error.log'
    with open(log_path, 'w', encoding='utf-8') as f:
        f.write(f"启动异常时间: {datetime.now()}\n\n")
        traceback.print_exc(file=f)
    print(f"[错误] 启动失败，详情请查看: {log_path}")
    raise

@app.middleware("http")
async def db_session_middleware(request: Request, call_next):
    request.state.db = next(get_db())
    try:
        request.state.community_address = ""
        try:
            from .models import SystemSetting
            setting = request.state.db.query(SystemSetting).filter_by(key="community_address").first()
            if setting:
                request.state.community_address = setting.value or ""
        except Exception:
            request.state.community_address = ""
        response = await call_next(request)
        return response
    except Exception as e:
        if type(e).__name__ in ('EndOfStream', 'ExceptionGroup'):
            raise
        print(f"\n!!! EXCEPTION OCCURRED !!!")
        import traceback
        traceback.print_exc()
        raise
    finally:
        db = getattr(request.state, "db", None)
        if db:
            db.close()

@app.middleware("http")
async def refresh_session_middleware(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception as e:
        if type(e).__name__ in ('EndOfStream', 'ExceptionGroup'):
            raise
        raise
    else:
        session_cookie = request.cookies.get("parking_session")
        if session_cookie:
            has_session_cookie = any(
                k.lower() == b'set-cookie' and v.startswith(b'parking_session=')
                for k, v in response.raw_headers
            )
            if not has_session_cookie:
                user_data = decode_session_data(session_cookie)
                if user_data:
                    new_session = create_session_data(
                        user_data["user_id"],
                        user_data["username"],
                        user_data["role"]
                    )
                    response.set_cookie(
                        key="parking_session",
                        value=new_session,
                        httponly=True,
                        samesite="lax",
                        secure=False
                    )
        return response

@app.middleware("http")
async def force_password_change_middleware(request: Request, call_next):
    """Redirect users flagged with must_change_password to /change-password.

    Only the change-password page, logout, and static assets stay reachable.
    This guarantees a temporary-password account cannot touch any business
    page until the owner sets their own password.

    Runs as the outermost middleware, BEFORE db_session_middleware opens
    request.state.db. So we open a short-lived session here instead of
    relying on request.state.db.
    """
    path = request.url.path
    if path in FORCE_CHANGE_PASSWORD_WHITELIST or path.startswith(FORCE_CHANGE_PASSWORD_WHITELIST_PREFIXES):
        return await call_next(request)

    session_cookie = request.cookies.get("parking_session")
    if not session_cookie:
        return await call_next(request)

    user_data = decode_session_data(session_cookie)
    if not user_data:
        return await call_next(request)

    from .database import SessionLocal
    db = SessionLocal()
    try:
        db_user = db.query(User).filter_by(id=user_data["user_id"]).first()
    finally:
        db.close()

    if not db_user or not db_user.must_change_password:
        return await call_next(request)

    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/change-password?forced=1", status_code=302)

@app.get("/")
async def index(request: Request):
    db = request.state.db
    user_count = db.query(User).count()
    
    if user_count == 0:
        return templates.TemplateResponse("auth/setup.html", {"request": request})
    
    current_user = await get_user(request)
    if not current_user:
        return templates.TemplateResponse("auth/login.html", {"request": request})
    
    from .models import Resident, Vehicle, PaymentRecord
    from .utils import get_vehicle_payment_status
    
    today = date.today()
    current_month = today.replace(day=1)
    
    garage_count = 0
    paused_count = 0
    contract_count = 0
    urge_count = 0
    temp_count = 0
    expired_count = 0
    
    vehicles = db.query(Vehicle).all()
    for v in vehicles:
        status = get_vehicle_payment_status(v, db)
        if status["status"] == "车库":
            garage_count += 1
        elif status["status"] == "暂停":
            paused_count += 1
        elif status["status"] == "合约":
            contract_count += 1
        elif status["status"] == "催缴":
            urge_count += 1
        elif status["status"] == "临时":
            temp_count += 1
        elif status["status"] == "过期":
            expired_count += 1
    
    # Resident distribution split: ordinary vs special-active vs special-deactivated
    # (the deactivated rows are tombstones waiting for super_admin hard-deletion).
    ordinary_resident_count = db.query(Resident).filter(Resident.is_special == False).count()
    special_active_count = db.query(Resident).filter(
        Resident.is_special == True, Resident.status == "有效"
    ).count()
    deactivated_special_count = db.query(Resident).filter(
        Resident.is_special == True, Resident.status == "失效"
    ).count()
    resident_count = ordinary_resident_count + special_active_count
    vehicle_count = len(vehicles)
    
    monthly_payment = db.query(PaymentRecord).filter(
        PaymentRecord.receipt_date >= current_month
    ).with_entities(PaymentRecord.amount).all()
    monthly_total = sum(p[0] for p in monthly_payment)
    
    yearly_payment = db.query(PaymentRecord).filter(
        PaymentRecord.receipt_date >= today.replace(month=1, day=1)
    ).with_entities(PaymentRecord.amount).all()
    yearly_total = sum(p[0] for p in yearly_payment)
    
    return templates.TemplateResponse("index.html", {
        "request": request,
        "current_user": current_user,
        "resident_count": resident_count,
        "ordinary_resident_count": ordinary_resident_count,
        "special_active_count": special_active_count,
        "deactivated_special_count": deactivated_special_count,
        "vehicle_count": vehicle_count,
        "garage_count": garage_count,
        "paused_count": paused_count,
        "contract_count": contract_count,
        "urge_count": urge_count,
        "temp_count": temp_count,
        "expired_count": expired_count,
        "monthly_total": monthly_total,
        "yearly_total": yearly_total
    })

@app.get("/setup")
async def setup_page(request: Request):
    db = request.state.db
    user_count = db.query(User).count()
    if user_count > 0:
        return templates.TemplateResponse("auth/login.html", {"request": request})
    return templates.TemplateResponse("auth/setup.html", {"request": request})

@app.post("/setup")
async def setup(request: Request):
    form_data = await request.form()
    username = form_data.get("username")
    password = form_data.get("password")
    confirm_password = form_data.get("confirm_password")
    
    if password != confirm_password:
        return templates.TemplateResponse("auth/setup.html", {"request": request, "error": "两次输入的密码不一致"})
    
    if len(password) < 6:
        return templates.TemplateResponse("auth/setup.html", {"request": request, "error": "密码长度至少6位"})
    
    db = request.state.db
    existing = db.query(User).filter_by(username=username).first()
    if existing:
        return templates.TemplateResponse("auth/setup.html", {"request": request, "error": "用户名已存在"})
    
    user = User(
        username=username,
        password_hash=get_password_hash(password),
        role="super_admin"
    )
    db.add(user)
    init_default_settings(db)
    db.commit()
    
    response = templates.TemplateResponse("auth/login.html", {"request": request, "success": "超级管理员账号创建成功，请登录"})
    return response

@app.get("/login")
async def login_page(request: Request):
    db = request.state.db
    user_count = db.query(User).count()
    if user_count == 0:
        return templates.TemplateResponse("auth/setup.html", {"request": request})
    return templates.TemplateResponse("auth/login.html", {"request": request})

@app.post("/login")
async def login(request: Request):
    form_data = await request.form()
    username = form_data.get("username")
    password = form_data.get("password")
    
    db = request.state.db
    user = db.query(User).filter_by(username=username).first()
    
    if not user or not verify_password(password, user.password_hash):
        return templates.TemplateResponse("auth/login.html", {"request": request, "error": "用户名或密码错误", "username": username})
    
    if not user.is_active:
        return templates.TemplateResponse("auth/login.html", {"request": request, "error": "账号已被停用", "username": username})
    
    user.last_login = datetime.now()
    db.commit()

    # Send temporary-password accounts straight to the change-password page.
    # The middleware keeps them there until they set their own password.
    if user.must_change_password:
        response = RedirectResponse(url="/change-password?forced=1", status_code=303)
    else:
        response = RedirectResponse(url="/", status_code=303)
    return set_session_cookie(response, user.id, user.username, user.role)

@app.post("/logout")
async def logout(request: Request):
    response = templates.TemplateResponse("auth/login.html", {"request": request})
    return clear_session_cookie(response)

@app.get("/change-password")
async def change_password_page(request: Request, user: dict = Depends(require_role("super_admin", "admin", "operator"))):
    forced = request.query_params.get("forced") == "1"
    return templates.TemplateResponse("auth/change_password.html", {"request": request, "current_user": user, "forced": forced})

@app.post("/change-password")
async def change_password(request: Request, user: dict = Depends(require_role("super_admin", "admin", "operator"))):
    form_data = await request.form()
    old_password = form_data.get("old_password")
    new_password = form_data.get("new_password")
    confirm_password = form_data.get("confirm_password")
    
    db = request.state.db
    db_user = db.query(User).filter_by(id=user["user_id"]).first()
    
    if not verify_password(old_password, db_user.password_hash):
        return templates.TemplateResponse("auth/change_password.html", {"request": request, "current_user": user, "error": "原密码错误"})
    
    if new_password != confirm_password:
        return templates.TemplateResponse("auth/change_password.html", {"request": request, "current_user": user, "error": "两次输入的密码不一致"})
    
    if len(new_password) < 6:
        return templates.TemplateResponse("auth/change_password.html", {"request": request, "current_user": user, "error": "密码长度至少6位"})

    db_user.password_hash = get_password_hash(new_password)
    # Clear the forced-change flag now that the owner has set their own password.
    db_user.must_change_password = False
    db.commit()

    return templates.TemplateResponse("auth/change_password.html", {"request": request, "current_user": user, "success": "密码修改成功，可以开始使用系统"})