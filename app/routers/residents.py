from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from datetime import datetime

from ..models import Resident, Vehicle, VehicleHistory, PaymentRecord, Invoice, OperationLog, BillingStrategy
from ..deps import require_role, require_login
from ..utils import generate_room_number, get_area_options, resolve_resident_strategy_id, get_resident_max_vehicles, count_effective_vehicles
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

def calculate_payment_status(vehicle, db):
    from ..utils import get_vehicle_payment_status
    return get_vehicle_payment_status(vehicle, db)

def build_resident_list_context(db):
    """Build the resident list rows with vehicle/expired counts.

    After the history migration (v16), the vehicles table only holds active
    rows (生效/挂起), so expired counting no longer needs an explicit
    validity filter.
    """
    residents = db.query(Resident).all()
    resident_data = []
    for r in residents:
        vehicle_count = count_effective_vehicles(db, r.id)
        expired_count = 0
        for v in r.vehicles:
            status = calculate_payment_status(v, db)
            if status["status"] == "过期":
                expired_count += 1
        resident_data.append({
            "resident": r,
            "vehicle_count": vehicle_count,
            "expired_count": expired_count,
            "max_vehicles": get_resident_max_vehicles(r, db),
        })
    return resident_data

def build_resident_detail_context(resident, db, request, user, extra=None):
    """Build the common template context for the resident detail page.

    Packages vehicles_with_status, history_vehicles, max_sort_order and
    next_sort_order along with the standard fields. Callers can inject
    page-specific keys via ``extra`` (e.g. "error", "success",
    "resident_invoices").
    """
    vehicles_with_status = []
    history_vehicles = []

    # History rows now live in vehicle_history; fetch them directly rather
    # than scanning resident.vehicles (which only contains active rows).
    for h in db.query(VehicleHistory).filter_by(resident_id=resident.id).order_by(VehicleHistory.xx_out_at.desc()).all():
        history_vehicles.append({
            "vehicle": h,
            "reason": h.reason,
            "exited_at": h.xx_out_at.strftime("%Y-%m-%d") if h.xx_out_at else None,
            "new_plate": h.replacement_plate,
        })

    for vehicle in resident.vehicles:
        status = calculate_payment_status(vehicle, db)
        latest_payment = vehicle.payments[0] if vehicle.payments else None

        # Replacement info: xx_in_at non-null means this vehicle was swapped
        # in. The original plate it replaced is stored directly on the row
        # (original_plate), so no JOIN back to vehicle_history is needed.
        replaced_in_date = None
        replaced_from_plate = vehicle.original_plate
        if vehicle.xx_in_at:
            replaced_in_date = vehicle.xx_in_at.date()

        vehicles_with_status.append({
            "vehicle": vehicle,
            "status": status,
            "latest_payment": latest_payment,
            "replaced_in_date": replaced_in_date,
            "replaced_from_plate": replaced_from_plate,
        })

    max_sort_order = 0
    for item in vehicles_with_status:
        if item["vehicle"].sort_order > max_sort_order:
            max_sort_order = item["vehicle"].sort_order
    next_sort_order = max_sort_order + 1

    # Resolve billing strategy binding (for super_admin-only UI on detail page).
    effective_strategy_id = resolve_resident_strategy_id(resident, db)
    resident_strategy = None
    if resident.strategy_id:
        resident_strategy = db.query(BillingStrategy).filter_by(id=resident.strategy_id).first()
    effective_strategy = db.query(BillingStrategy).filter_by(id=effective_strategy_id).first() if effective_strategy_id else None
    available_strategies = db.query(BillingStrategy).filter_by(is_active=True).order_by(
        BillingStrategy.is_default.desc(), BillingStrategy.id.asc()
    ).all()

    context = {
        "request": request,
        "current_user": user,
        "resident": resident,
        "vehicles": vehicles_with_status,
        "history_vehicles": history_vehicles,
        "max_sort_order": max_sort_order,
        "next_sort_order": next_sort_order,
        "resident_strategy": resident_strategy,
        "effective_strategy": effective_strategy,
        "available_strategies": available_strategies,
    }
    if extra:
        context.update(extra)
    return context

@router.get("/")
async def list_residents(request: Request, user: dict = Depends(require_login)):
    db = request.state.db
    search_query = request.query_params.get("q", "")
    show_expired = request.query_params.get("show_expired", "") == "1"
    
    query = db.query(Resident)
    if search_query:
        query = query.filter(
            (Resident.room_number.ilike(f"%{search_query}%")) |
            (Resident.owner_name.ilike(f"%{search_query}%")) |
            (Resident.phone.ilike(f"%{search_query}%"))
        )
    
    # Default: hide expired special residents unless show_expired=1.
    if not show_expired:
        query = query.filter(
            ~((Resident.is_special == True) & (Resident.status == "失效"))
        )

    residents = query.all()

    resident_data = []
    for r in residents:
        vehicle_count = count_effective_vehicles(db, r.id)
        expired_count = 0
        for v in r.vehicles:
            status = calculate_payment_status(v, db)
            if status["status"] == "过期":
                expired_count += 1
        resident_data.append({
            "resident": r,
            "vehicle_count": vehicle_count,
            "expired_count": expired_count,
            "max_vehicles": get_resident_max_vehicles(r, db),
        })
    
    return templates.TemplateResponse("residents/list.html", {
        "request": request,
        "current_user": user,
        "residents": resident_data,
        "search_query": search_query,
        "show_expired": show_expired,
    })

@router.get("/add")
async def add_resident_page(request: Request, user: dict = Depends(require_role("admin", "super_admin"))):
    db = request.state.db
    area_options = get_area_options(db)
    return templates.TemplateResponse("residents/form.html", {"request": request, "current_user": user, "area_options": area_options})

@router.get("/api/preview-room-number")
async def preview_room_number_api(request: Request, area: str = "", building: str = "", unit: str = "", room: str = ""):
    db = request.state.db
    room_number = generate_room_number(area, building, unit, room, db)
    return JSONResponse({"room_number": room_number})

@router.post("/add")
async def add_resident(request: Request, user: dict = Depends(require_role("admin", "super_admin"))):
    form_data = await request.form()
    area = form_data.get("area", "")
    building = form_data.get("building", "")
    unit = form_data.get("unit", "")
    room = form_data.get("room", "")
    owner_name = form_data.get("owner_name")
    phone = form_data.get("phone")
    remark = form_data.get("remark")
    is_special = form_data.get("is_special") == "on"
    special_room_number = form_data.get("special_room_number", "").strip()
    special_description = form_data.get("special_description", "").strip()
    special_status = form_data.get("special_status", "有效")
    
    db = request.state.db
    area_options = get_area_options(db)
    
    # Special room creation: only super_admin is allowed.
    if is_special and user["role"] != "super_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅超级管理员可创建特殊户号")
    
    if is_special:
        # Free-text room number, no pattern generation.
        room_number = special_room_number
        if not room_number:
            return templates.TemplateResponse("residents/form.html", {
                "request": request,
                "current_user": user,
                "error": "特殊户号的房号不能为空",
                "area_options": area_options
            })
    else:
        # Generate room number from segments (existing flow).
        room_number = generate_room_number(area, building, unit, room, db)
        if not room_number:
            return templates.TemplateResponse("residents/form.html", {
                "request": request,
                "current_user": user,
                "error": "请至少填写楼号",
                "area_options": area_options
            })
    
    existing = db.query(Resident).filter_by(room_number=room_number).first()
    if existing:
        return templates.TemplateResponse("residents/form.html", {
            "request": request,
            "current_user": user,
            "error": f"房号 {room_number} 已存在",
            "area_options": area_options
        })
    
    resident = Resident(
        room_number=room_number,
        owner_name=owner_name,
        phone=phone,
        remark=remark,
        is_special=is_special,
        status=special_status if is_special else "有效",
        description=special_description if is_special else None,
    )
    db.add(resident)
    db.commit()
    
    client_host = request.client.host if request.client else "unknown"
    tag = "[特殊户号]" if is_special else ""
    log_operation(db, user["user_id"], "create_resident", f"住户 {room_number}", f"创建住户{tag}: {owner_name}", client_host)
    
    resident_data = build_resident_list_context(db)
    return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": resident_data, "success": "住户创建成功"})

@router.get("/{resident_id}")
async def resident_detail(request: Request, resident_id: int, user: dict = Depends(require_login)):
    db = request.state.db
    resident = db.query(Resident).filter_by(id=resident_id).first()
    if not resident:
        resident_data = build_resident_list_context(db)
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": resident_data, "error": "住户不存在"})
    
    invoices = []
    seen_invoice_ids = set()

    def _collect(p, vehicle_ref):
        if p.invoice and p.invoice.id not in seen_invoice_ids:
            seen_invoice_ids.add(p.invoice.id)
            invoices.append({
                "invoice": p.invoice,
                "payments": p.invoice.payments,
                "vehicle": vehicle_ref
            })

    # Active vehicles: walk resident.vehicles → payments → invoice.
    for v in resident.vehicles:
        for p in v.payments:
            _collect(p, v)

    # Archived payments: vehicles that were replaced out / exited no longer
    # live in resident.vehicles. They are discoverable via
    # PaymentRecord.original_resident_id (filled at archive time). Without this
    # step the detail page silently dropped history invoices.
    archived_payments = db.query(PaymentRecord).filter(
        PaymentRecord.original_resident_id == resident.id
    ).all()
    for p in archived_payments:
        _collect(p, None)

    return templates.TemplateResponse("residents/detail.html",
        build_resident_detail_context(resident, db, request, user,
            extra={"resident_invoices": invoices}))

@router.get("/{resident_id}/edit")
async def edit_resident_page(request: Request, resident_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    db = request.state.db
    resident = db.query(Resident).filter_by(id=resident_id).first()
    if not resident:
        resident_data = build_resident_list_context(db)
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": resident_data, "error": "住户不存在"})
    # Special residents: only super_admin can edit.
    if resident.is_special and user["role"] != "super_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅超级管理员可编辑特殊户号")
    return templates.TemplateResponse("residents/form.html", {"request": request, "current_user": user, "resident": resident})

@router.post("/{resident_id}/edit")
async def edit_resident(request: Request, resident_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    form_data = await request.form()
    owner_name = form_data.get("owner_name")
    phone = form_data.get("phone")
    remark = form_data.get("remark")
    
    db = request.state.db
    resident = db.query(Resident).filter_by(id=resident_id).first()
    if not resident:
        resident_data = build_resident_list_context(db)
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": resident_data, "error": "住户不存在"})
    
    # Special residents: only super_admin can edit.
    if resident.is_special and user["role"] != "super_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅超级管理员可编辑特殊户号")
    
    resident.owner_name = owner_name
    resident.phone = phone
    resident.remark = remark
    
    if resident.is_special:
        # Super_admin can also update room_number, description and status.
        new_room_number = form_data.get("special_room_number", "").strip()
        new_description = form_data.get("special_description", "").strip()
        new_status = form_data.get("special_status", "有效")
        
        if new_room_number and new_room_number != resident.room_number:
            existing = db.query(Resident).filter_by(room_number=new_room_number).first()
            if existing:
                return templates.TemplateResponse("residents/form.html", {
                    "request": request,
                    "current_user": user,
                    "resident": resident,
                    "error": f"房号 {new_room_number} 已存在",
                    "area_options": get_area_options(db),
                })
            resident.room_number = new_room_number

        # Guard: a special room cannot be marked 失效 while it still owns
        # active vehicles. The operator must first 换出/退出 every vehicle
        # (or delete them via the super_admin-only flow) before the room can
        # transition to 失效; otherwise the next hard-delete would orphan
        # active contracts.
        if new_status == "失效" and resident.status != "失效":
            active_count = count_effective_vehicles(db, resident.id)
            if active_count > 0:
                return templates.TemplateResponse("residents/form.html", {
                    "request": request,
                    "current_user": user,
                    "resident": resident,
                    "error": f"该户号名下仍有 {active_count} 辆生效/挂起车辆，请先将其换出或退出后再标记为失效",
                    "area_options": get_area_options(db),
                })

        resident.description = new_description
        resident.status = new_status
    
    db.commit()
    
    client_host = request.client.host if request.client else "unknown"
    tag = "[特殊户号]" if resident.is_special else ""
    log_operation(db, user["user_id"], "update_resident", f"住户 {resident.room_number}", f"修改住户信息{tag}", client_host)
    
    resident_data = build_resident_list_context(db)
    return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": resident_data, "success": "住户信息已更新"})

@router.post("/{resident_id}/bind-strategy")
async def bind_resident_strategy(request: Request, resident_id: int, user: dict = Depends(require_role("super_admin"))):
    """Bind (or switch) the billing strategy for a resident.

    Only super_admin can perform this operation. Deactivated strategies are
    rejected. Residents that unbind back to the default strategy can be
    achieved by selecting the is_default row.
    """
    form_data = await request.form()
    strategy_id = form_data.get("strategy_id")

    db = request.state.db
    resident = db.query(Resident).filter_by(id=resident_id).first()
    if not resident:
        resident_data = build_resident_list_context(db)
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": resident_data, "error": "住户不存在"})

    # Regular residents must always follow the default strategy; only special
    # residents (shops) are allowed to bind a custom strategy.
    if not resident.is_special:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": "普通住户固定使用默认策略，不可绑定其他策略"}))

    if not strategy_id:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": "请选择计费策略"}))

    try:
        strategy_id_int = int(strategy_id)
    except (ValueError, TypeError):
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": "无效的策略编号"}))

    strategy = db.query(BillingStrategy).filter_by(id=strategy_id_int).first()
    if not strategy:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": "策略不存在"}))
    if not strategy.is_active:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": f"策略「{strategy.name}」已停用，不可绑定"}))

    old_name = resident.strategy.name if resident.strategy else "默认策略"
    resident.strategy_id = strategy_id_int
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "bind_billing_strategy",
                  f"住户 {resident.room_number}",
                  f"计费策略: {old_name} → {strategy.name} v{strategy.version}", client_host)

    return templates.TemplateResponse("residents/detail.html",
        build_resident_detail_context(resident, db, request, user, extra={"success": f"已绑定策略「{strategy.name} v{strategy.version}」"}))

@router.post("/{resident_id}/delete")
async def delete_resident(request: Request, resident_id: int, user: dict = Depends(require_role("super_admin"))):
    """Physically delete a resident.

    Policy: residents are append-only by default. A row is only eligible for
    hard delete when it is a special room (shop) AND has been explicitly
    marked 失效. Active residents (special or not) are never deletable; use
    their lifecycle fields instead. Archived vehicles / orphaned payments of
    the resident are left intact on purpose — they still reference the
    resident via original_resident_id for audit.
    """
    db = request.state.db
    resident = db.query(Resident).filter_by(id=resident_id).first()
    if not resident:
        resident_data = build_resident_list_context(db)
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": resident_data, "error": "住户不存在"})

    # Only失效 special rooms are deletable.
    if not (resident.is_special and resident.status == "失效"):
        resident_data = build_resident_list_context(db)
        return templates.TemplateResponse("residents/list.html", {
            "request": request, "current_user": user, "residents": resident_data,
            "error": "仅失效的特殊户号允许删除；普通住户不提供删除入口"})

    target_name = f"住户 {resident.room_number}"

    # Only wipe currently-active vehicles of this resident. Archived
    # (换出/退出) vehicles already live in vehicle_history and their payments
    # carry original_resident_id; leave them untouched for audit.
    for vehicle in resident.vehicles:
        db.query(PaymentRecord).filter_by(vehicle_id=vehicle.id).delete()
        db.delete(vehicle)

    db.delete(resident)
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "delete_resident", target_name, "删除失效特殊户号", client_host)

    resident_data = build_resident_list_context(db)
    return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": resident_data, "success": "住户已删除"})