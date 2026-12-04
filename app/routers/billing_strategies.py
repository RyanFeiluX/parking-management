from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from datetime import datetime, date
from urllib.parse import quote

from ..models import BillingStrategy, FeeTier, Resident, OperationLog
from ..deps import require_role
from ..utils import get_default_strategy_id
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

def _strategy_tiers(db: Session, strategy_id: int):
    """Return active fee tiers of a strategy ordered by seq_from."""
    return db.query(FeeTier).filter(
        FeeTier.strategy_id == strategy_id,
        FeeTier.expired_at.is_(None)
    ).order_by(FeeTier.seq_from).all()

def _strategy_binding_count(db: Session, strategy_id: int) -> int:
    return db.query(Resident).filter_by(strategy_id=strategy_id).count()

def _parse_tier_rows(form_data) -> list[dict]:
    """Parse the dynamic fee-tier rows from the strategy form.

    The form submits parallel arrays: tier_seq_from[], tier_seq_to[],
    tier_monthly[], tier_quarterly[], tier_yearly[]. Rows with empty
    seq_from are skipped.
    """
    seq_froms = form_data.getlist("tier_seq_from[]")
    seq_tos = form_data.getlist("tier_seq_to[]")
    monthlies = form_data.getlist("tier_monthly[]")
    quarterlies = form_data.getlist("tier_quarterly[]")
    yearlies = form_data.getlist("tier_yearly[]")

    rows = []
    for i in range(len(seq_froms)):
        sf = (seq_froms[i] or "").strip()
        if not sf:
            continue
        try:
            row = {
                "seq_from": int(sf),
                "seq_to": int((seq_tos[i] or "").strip()),
                "monthly_fee": float(monthlies[i]),
                "quarterly_fee": float(quarterlies[i]) if (i < len(quarterlies) and (quarterlies[i] or "").strip()) else None,
                "yearly_fee": float(yearlies[i]) if (i < len(yearlies) and (yearlies[i] or "").strip()) else None,
            }
        except (ValueError, IndexError):
            continue
        rows.append(row)
    return rows

@router.get("/")
async def list_strategies(request: Request, user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    # Toggle: show deactivated strategies only when requested via query param.
    show_inactive = request.query_params.get("show_inactive", "false") == "true"
    # PRG: success/error messages are carried via query params after POST redirects.
    success = request.query_params.get("success", "")
    error = request.query_params.get("error", "")

    query = db.query(BillingStrategy).order_by(
        BillingStrategy.is_default.desc(),
        BillingStrategy.id.asc()
    )
    if not show_inactive:
        query = query.filter(BillingStrategy.is_active == True)
    strategies = query.all()

    rows = []
    for s in strategies:
        rows.append({
            "strategy": s,
            "tiers": _strategy_tiers(db, s.id),
            "binding_count": _strategy_binding_count(db, s.id),
        })

    return templates.TemplateResponse("billing_strategies/list.html", {
        "request": request,
        "current_user": user,
        "rows": rows,
        "show_inactive": show_inactive,
        "success": success,
        "error": error,
    })

def _list_redirect(success: str = "", error: str = "", show_inactive: bool = False) -> RedirectResponse:
    """Build a RedirectResponse back to the list page.

    Preserves the current `show_inactive` filter so the toggle state does not
    reset when the user creates/edits/deletes a strategy.
    """
    params = []
    if show_inactive:
        params.append("show_inactive=true")
    if success:
        params.append(f"success={quote(success)}")
    if error:
        params.append(f"error={quote(error)}")
    url = "/billing-strategies"
    if params:
        url += "?" + "&".join(params)
    return RedirectResponse(url=url, status_code=302)

@router.get("/add")
async def add_strategy_page(request: Request, user: dict = Depends(require_role("super_admin"))):
    today = date.today().isoformat()
    show_inactive = request.query_params.get("show_inactive", "false") == "true"
    return templates.TemplateResponse("billing_strategies/form.html", {
        "request": request,
        "current_user": user,
        "today": today,
        "is_default": False,
        "show_inactive": show_inactive,
    })

@router.post("/add")
async def add_strategy(request: Request, user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    form_data = await request.form()
    name = (form_data.get("name") or "").strip()
    description = (form_data.get("description") or "").strip()
    show_inactive = (form_data.get("show_inactive") or "") == "true"
    try:
        max_vehicles = int(form_data.get("max_vehicles") or 8)
    except ValueError:
        max_vehicles = 8
    if max_vehicles < 1:
        max_vehicles = 1

    today = date.today().isoformat()
    if not name:
        return templates.TemplateResponse("billing_strategies/form.html", {
            "request": request, "current_user": user, "today": today,
            "error": "策略名称不能为空",
            "form_data": form_data,
            "is_default": False,
        })

    rows = _parse_tier_rows(form_data)
    if not rows:
        return templates.TemplateResponse("billing_strategies/form.html", {
            "request": request, "current_user": user, "today": today,
            "error": "至少需要一行费用档位",
            "form_data": form_data,
            "is_default": False,
        })

    strategy = BillingStrategy(
        name=name,
        version=1,
        is_default=False,
        is_active=True,
        max_vehicles=max_vehicles,
        description=description or None,
        parent_id=None,
        created_by=user["user_id"],
    )
    db.add(strategy)
    db.flush()  # obtain strategy.id

    for r in rows:
        db.add(FeeTier(
            strategy_id=strategy.id,
            seq_from=r["seq_from"],
            seq_to=r["seq_to"],
            monthly_fee=r["monthly_fee"],
            quarterly_fee=r["quarterly_fee"],
            yearly_fee=r["yearly_fee"],
            effective_date=date.today(),
        ))
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "create_billing_strategy",
                  f"策略 {name} v{strategy.version}",
                  f"新建策略: max_vehicles={max_vehicles}, 档位{len(rows)}条", client_host)

    # PRG: redirect to list so refreshing the URL does not re-create the strategy.
    return _list_redirect(success=f"策略「{name}」已创建", show_inactive=show_inactive)

@router.get("/{strategy_id}/edit")
async def edit_strategy_page(request: Request, strategy_id: int, user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    strategy = db.query(BillingStrategy).filter_by(id=strategy_id).first()
    if not strategy:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="策略不存在")
    # Default strategy edits are centralized on the fee-tiers page to avoid
    # two divergent versioning mechanisms overwriting each other.
    if strategy.is_default:
        show_inactive = request.query_params.get("show_inactive", "false") == "true"
        return _list_redirect(error="默认策略请到收费标准页修改", show_inactive=show_inactive)
    today = date.today().isoformat()
    show_inactive = request.query_params.get("show_inactive", "false") == "true"
    return templates.TemplateResponse("billing_strategies/form.html", {
        "request": request, "current_user": user, "today": today,
        "strategy": strategy,
        "tiers": _strategy_tiers(db, strategy_id),
        "is_default": strategy.is_default,
        "show_inactive": show_inactive,
    })

@router.post("/{strategy_id}/edit")
async def edit_strategy(request: Request, strategy_id: int, user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    strategy = db.query(BillingStrategy).filter_by(id=strategy_id).first()
    if not strategy:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="策略不存在")

    form_data = await request.form()
    show_inactive = (form_data.get("show_inactive") or "") == "true"

    # Default strategy edits are centralized on the fee-tiers page to avoid
    # two divergent versioning mechanisms overwriting each other.
    if strategy.is_default:
        return _list_redirect(error="默认策略请到收费标准页修改", show_inactive=show_inactive)

    name = (form_data.get("name") or "").strip()
    description = (form_data.get("description") or "").strip()
    try:
        max_vehicles = int(form_data.get("max_vehicles") or strategy.max_vehicles)
    except ValueError:
        max_vehicles = strategy.max_vehicles
    if max_vehicles < 1:
        max_vehicles = 1

    today = date.today().isoformat()
    if not name:
        return templates.TemplateResponse("billing_strategies/form.html", {
            "request": request, "current_user": user, "today": today,
            "error": "策略名称不能为空", "strategy": strategy,
            "tiers": _strategy_tiers(db, strategy_id),
            "is_default": strategy.is_default,
        })

    rows = _parse_tier_rows(form_data)
    if not rows:
        return templates.TemplateResponse("billing_strategies/form.html", {
            "request": request, "current_user": user, "today": today,
            "error": "至少需要一行费用档位", "strategy": strategy,
            "tiers": _strategy_tiers(db, strategy_id),
            "is_default": strategy.is_default,
        })

    # Create a new version: copy content, link parent, deactivate old row.
    new_strategy = BillingStrategy(
        name=name,
        version=strategy.version + 1,
        is_default=strategy.is_default,
        is_active=True,
        max_vehicles=max_vehicles,
        description=description or None,
        parent_id=strategy.id,
        created_by=user["user_id"],
    )
    db.add(new_strategy)
    db.flush()

    for r in rows:
        db.add(FeeTier(
            strategy_id=new_strategy.id,
            seq_from=r["seq_from"],
            seq_to=r["seq_to"],
            monthly_fee=r["monthly_fee"],
            quarterly_fee=r["quarterly_fee"],
            yearly_fee=r["yearly_fee"],
            effective_date=date.today(),
        ))

    # Deactivate the old version so it stops receiving new bindings.
    strategy.is_active = False
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "update_billing_strategy",
                  f"策略 {name} v{new_strategy.version}",
                  f"由 v{strategy.version} 升级: max_vehicles={max_vehicles}, 档位{len(rows)}条", client_host)

    # PRG: redirect to list so refreshing the URL does not re-create the version.
    return _list_redirect(success=f"策略「{name}」已生成 v{new_strategy.version}", show_inactive=show_inactive)

@router.get("/{strategy_id}/history")
async def strategy_history(request: Request, strategy_id: int, user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    strategy = db.query(BillingStrategy).filter_by(id=strategy_id).first()
    if not strategy:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="策略不存在")

    # Walk up the parent chain to find the root (logical strategy id).
    root_id = strategy.id
    node = strategy
    seen = set()
    while node.parent_id and node.id not in seen:
        seen.add(node.id)
        node = db.query(BillingStrategy).filter_by(id=node.parent_id).first()
        if node:
            root_id = node.id

    # Collect all versions in the chain from root downwards.
    versions = []
    cursor = db.query(BillingStrategy).filter_by(id=root_id).first()
    while cursor:
        versions.append({
            "strategy": cursor,
            "tiers": _strategy_tiers(db, cursor.id),
            "binding_count": _strategy_binding_count(db, cursor.id),
        })
        # Find child (the one whose parent_id == cursor.id)
        nxt = db.query(BillingStrategy).filter_by(parent_id=cursor.id).order_by(BillingStrategy.id.desc()).first()
        if not nxt:
            break
        cursor = nxt

    versions.reverse()  # oldest first
    return templates.TemplateResponse("billing_strategies/history.html", {
        "request": request, "current_user": user, "versions": versions, "root_id": root_id,
    })

@router.post("/{strategy_id}/deactivate")
async def deactivate_strategy(request: Request, strategy_id: int, user: dict = Depends(require_role("super_admin"))):
    db = request.state.db
    strategy = db.query(BillingStrategy).filter_by(id=strategy_id).first()
    if not strategy:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="策略不存在")

    form_data = await request.form()
    show_inactive = (form_data.get("show_inactive") or "") == "true"

    if strategy.is_default:
        # PRG: surface the error on the list page.
        return _list_redirect(error="默认策略不可停用", show_inactive=show_inactive)

    strategy.is_active = False
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "deactivate_billing_strategy",
                  f"策略 {strategy.name} v{strategy.version}", "停用策略（已绑定住户不受影响）", client_host)

    # PRG: redirect to list so refreshing the URL does not re-deactivate.
    return _list_redirect(success="策略已停用", show_inactive=show_inactive)

@router.post("/{strategy_id}/delete")
async def delete_strategy(request: Request, strategy_id: int, user: dict = Depends(require_role("super_admin"))):
    """Hard-delete a deactivated strategy.

    Safety guards:
      - default strategy cannot be deleted;
      - must already be deactivated (is_active=False);
      - must not be bound to any resident (otherwise residents would lose
        their explicit binding and silently fall back to default strategy).
    Also removes all FeeTier rows linked to this strategy id.
    """
    db = request.state.db
    strategy = db.query(BillingStrategy).filter_by(id=strategy_id).first()

    form_data = await request.form()
    show_inactive = (form_data.get("show_inactive") or "") == "true"

    if not strategy:
        return _list_redirect(error="策略不存在", show_inactive=show_inactive)
    if strategy.is_default:
        return _list_redirect(error="默认策略不可删除", show_inactive=show_inactive)
    if strategy.is_active:
        return _list_redirect(error="请先停用该策略再删除", show_inactive=show_inactive)

    binding_count = _strategy_binding_count(db, strategy_id)
    if binding_count > 0:
        return _list_redirect(error=f"该策略仍被 {binding_count} 个住户绑定，请先解绑后再删除", show_inactive=show_inactive)

    # Cascade delete linked fee tiers, then the strategy itself.
    db.query(FeeTier).filter_by(strategy_id=strategy_id).delete()
    db.delete(strategy)
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "delete_billing_strategy",
                  f"策略 {strategy.name} v{strategy.version}", "删除停用策略及其费用档位", client_host)

    return _list_redirect(success=f"策略「{strategy.name} v{strategy.version}」已删除", show_inactive=show_inactive)
