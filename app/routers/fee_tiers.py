from fastapi import APIRouter, Request, Depends
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from datetime import datetime, date

from ..models import FeeTier, OperationLog, BillingStrategy
from ..deps import require_role
from ..jinja import templates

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

def _default_strategy_id(db: Session) -> int:
    """Resolve the built-in default strategy id (fallback: any row with id=1)."""
    s = db.query(BillingStrategy).filter_by(is_default=True).first()
    return s.id if s else None

@router.get("/")
async def list_fee_tiers(request: Request, user: dict = Depends(require_role("admin", "super_admin"))):
    db = request.state.db
    show_history = request.query_params.get("show_history", "false") == "true"
    success = request.query_params.get("success", "")
    error = request.query_params.get("error", "")
    default_id = _default_strategy_id(db)

    # Fetch the default strategy row itself so the page can render its
    # max_vehicles setting (the single source of truth for default strategy config).
    default_strategy = None
    if default_id is not None:
        default_strategy = db.query(BillingStrategy).filter_by(id=default_id).first()

    base_q = db.query(FeeTier)
    if default_id is not None:
        base_q = base_q.filter(FeeTier.strategy_id == default_id)

    if show_history:
        tiers = base_q.order_by(FeeTier.seq_from, FeeTier.effective_date.desc()).all()
    else:
        tiers = base_q.filter_by(expired_at=None).order_by(FeeTier.seq_from).all()

    return templates.TemplateResponse("fee_tiers/list.html", {
        "request": request,
        "current_user": user,
        "tiers": tiers,
        "show_history": show_history,
        "default_strategy": default_strategy,
        "success": success,
        "error": error,
    })

@router.get("/add")
async def add_fee_tier_page(request: Request, user: dict = Depends(require_role("admin", "super_admin"))):
    today = date.today()
    return templates.TemplateResponse("fee_tiers/form.html", {
        "request": request,
        "current_user": user,
        "today": today.isoformat()
    })

@router.post("/add")
async def add_fee_tier(request: Request, user: dict = Depends(require_role("admin", "super_admin"))):
    form_data = await request.form()
    seq_from = int(form_data.get("seq_from"))
    seq_to = int(form_data.get("seq_to"))
    monthly_fee = float(form_data.get("monthly_fee"))
    quarterly_fee = float(form_data.get("quarterly_fee")) if form_data.get("quarterly_fee") else None
    yearly_fee = float(form_data.get("yearly_fee")) if form_data.get("yearly_fee") else None
    effective_date = date.fromisoformat(form_data.get("effective_date"))

    today = date.today()
    if effective_date < today:
        return templates.TemplateResponse("fee_tiers/form.html", {
            "request": request,
            "current_user": user,
            "today": today.isoformat(),
            "error": "生效日期不能早于今天"
        })

    db = request.state.db
    default_id = _default_strategy_id(db)

    overlap_q = db.query(FeeTier).filter(
        FeeTier.seq_from <= seq_to,
        FeeTier.seq_to >= seq_from,
        FeeTier.expired_at.is_(None)
    )
    if default_id is not None:
        overlap_q = overlap_q.filter(FeeTier.strategy_id == default_id)
    existing = overlap_q.first()

    if existing:
        return templates.TemplateResponse("fee_tiers/form.html", {
            "request": request,
            "current_user": user,
            "today": today.isoformat(),
            "error": f"序号范围 {seq_from}~{seq_to} 与现有档位重叠"
        })

    tier = FeeTier(
        strategy_id=default_id,
        seq_from=seq_from,
        seq_to=seq_to,
        monthly_fee=monthly_fee,
        quarterly_fee=quarterly_fee,
        yearly_fee=yearly_fee,
        effective_date=effective_date
    )
    db.add(tier)
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "update_fee_tier", f"档位 {seq_from}-{seq_to}", f"新增档位: 月费{monthly_fee}元，生效{effective_date}", client_host)

    active_q = db.query(FeeTier).filter_by(expired_at=None)
    if default_id is not None:
        active_q = active_q.filter(FeeTier.strategy_id == default_id)
    tiers = active_q.order_by(FeeTier.seq_from).all()
    return templates.TemplateResponse("fee_tiers/list.html", {
        "request": request,
        "current_user": user,
        "tiers": tiers,
        "success": "档位规则添加成功"
    })

@router.get("/{tier_id}/edit")
async def edit_fee_tier_page(request: Request, tier_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    db = request.state.db
    tier = db.query(FeeTier).filter_by(id=tier_id).first()
    default_id = _default_strategy_id(db)

    if not tier:
        active_q = db.query(FeeTier).filter_by(expired_at=None)
        if default_id is not None:
            active_q = active_q.filter(FeeTier.strategy_id == default_id)
        tiers = active_q.order_by(FeeTier.seq_from).all()
        return templates.TemplateResponse("fee_tiers/list.html", {
            "request": request,
            "current_user": user,
            "tiers": tiers,
            "error": "档位不存在"
        })

    today = date.today()
    return templates.TemplateResponse("fee_tiers/form.html", {
        "request": request,
        "current_user": user,
        "tier": tier,
        "today": today.isoformat()
    })

@router.post("/{tier_id}/edit")
async def edit_fee_tier(request: Request, tier_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    form_data = await request.form()
    seq_from = int(form_data.get("seq_from"))
    seq_to = int(form_data.get("seq_to"))
    monthly_fee = float(form_data.get("monthly_fee"))
    quarterly_fee = float(form_data.get("quarterly_fee")) if form_data.get("quarterly_fee") else None
    yearly_fee = float(form_data.get("yearly_fee")) if form_data.get("yearly_fee") else None
    effective_date = date.fromisoformat(form_data.get("effective_date"))

    today = date.today()
    if effective_date < today:
        return templates.TemplateResponse("fee_tiers/form.html", {
            "request": request,
            "current_user": user,
            "today": today.isoformat(),
            "error": "生效日期不能早于今天"
        })

    db = request.state.db
    old_tier = db.query(FeeTier).filter_by(id=tier_id).first()
    default_id = _default_strategy_id(db)

    if not old_tier:
        active_q = db.query(FeeTier).filter_by(expired_at=None)
        if default_id is not None:
            active_q = active_q.filter(FeeTier.strategy_id == default_id)
        tiers = active_q.order_by(FeeTier.seq_from).all()
        return templates.TemplateResponse("fee_tiers/list.html", {
            "request": request,
            "current_user": user,
            "tiers": tiers,
            "error": "档位不存在"
        })

    old_tier.expired_at = datetime.now()

    new_tier = FeeTier(
        strategy_id=old_tier.strategy_id or default_id,
        seq_from=seq_from,
        seq_to=seq_to,
        monthly_fee=monthly_fee,
        quarterly_fee=quarterly_fee,
        yearly_fee=yearly_fee,
        effective_date=effective_date
    )
    db.add(new_tier)
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "update_fee_tier", f"档位 {seq_from}-{seq_to}", f"更新档位: {old_tier.monthly_fee}元 → {monthly_fee}元，生效{effective_date}", client_host)

    active_q = db.query(FeeTier).filter_by(expired_at=None)
    if default_id is not None:
        active_q = active_q.filter(FeeTier.strategy_id == default_id)
    tiers = active_q.order_by(FeeTier.seq_from).all()
    return templates.TemplateResponse("fee_tiers/list.html", {
        "request": request,
        "current_user": user,
        "tiers": tiers,
        "success": "档位规则已更新（创建新版本）"
    })

@router.post("/max-vehicles")
async def update_max_vehicles(request: Request, user: dict = Depends(require_role("super_admin"))):
    """Update the per-resident vehicle cap of the default billing strategy.

    This is the single source of truth for the default strategy's max_vehicles.
    Custom strategies are managed via the billing-strategies page and are not
    affected by this endpoint.
    """
    from urllib.parse import quote

    form_data = await request.form()
    try:
        new_cap = int(form_data.get("max_vehicles") or 0)
    except ValueError:
        new_cap = 0
    if new_cap < 1:
        return RedirectResponse(
            url=f"/fee-tiers?error={quote('车辆上限必须是 ≥1 的整数')}",
            status_code=302,
        )

    db = request.state.db
    strategy = db.query(BillingStrategy).filter_by(is_default=True).first()
    if not strategy:
        return RedirectResponse(
            url="/fee-tiers?error=" + quote("未找到默认策略"),
            status_code=302,
        )

    old_cap = strategy.max_vehicles
    strategy.max_vehicles = new_cap
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "update_default_max_vehicles",
                  f"默认策略 v{strategy.version}",
                  f"车辆上限: {old_cap} → {new_cap} 辆", client_host)

    return RedirectResponse(
        url=f"/fee-tiers?success={quote(f'车辆上限已更新为 {new_cap} 辆')}",
        status_code=302,
    )