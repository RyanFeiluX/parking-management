from fastapi import APIRouter, Request, Depends
from sqlalchemy.orm import Session
from sqlalchemy import func
from datetime import datetime, date

from ..models import Vehicle, Resident, VehiclePause, Invoice, PaymentRecord, OperationLog, VehicleHistory
from ..deps import require_role, require_login
from ..utils import validate_plate_number, get_resident_max_vehicles, count_effective_vehicles
from ..jinja import templates
from .residents import build_resident_detail_context, build_resident_list_context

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

@router.post("/{resident_id}/add")
async def add_vehicle(request: Request, resident_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    form_data = await request.form()
    plate_number = form_data.get("plate_number")
    
    valid, msg = validate_plate_number(plate_number)
    if not valid:
        db = request.state.db
        resident = db.query(Resident).filter_by(id=resident_id).first()
        if not resident:
            return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "住户不存在"})
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": msg}))
    
    brand = form_data.get("brand")
    color = form_data.get("color")
    vehicle_type = form_data.get("vehicle_type", "小车")
    remark = form_data.get("remark", "").strip() or None
    is_garage = form_data.get("is_garage") == "on"
    garage_number = form_data.get("garage_number", "").strip() or None
    garage_valid_until_str = form_data.get("garage_valid_until")
    
    db = request.state.db
    resident = db.query(Resident).filter_by(id=resident_id).first()
    
    if not resident:
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "住户不存在"})
    
    # Vehicle count limit comes from the resident's bound billing strategy.
    # Only currently-effective vehicles count toward the cap; history rows
    # (换出/退出) stay linked to the resident for traceability but are not
    # considered when validating the cap.
    max_vehicles = get_resident_max_vehicles(resident, db)
    current_count = count_effective_vehicles(db, resident_id)
    if current_count >= max_vehicles:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": f"最多只能添加{max_vehicles}辆车（当前策略上限）"}))
    
    existing = db.query(Vehicle).filter_by(plate_number=plate_number).first()
    if existing:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": "车牌号已存在"}))
    
    # 检查车库编号唯一性
    if garage_number:
        existing_garage = db.query(Vehicle).filter(
            Vehicle.garage_number == garage_number,
            Vehicle.id != 0
        ).first()
        if existing_garage:
            return templates.TemplateResponse("residents/detail.html",
                build_resident_detail_context(resident, db, request, user,
                    extra={"error": f"车库编号 {garage_number} 已被车辆 {existing_garage.plate_number} 使用"}))
    
    # 解析车库有效期
    garage_valid_until = None
    if garage_valid_until_str and is_garage:
        try:
            garage_valid_until = datetime.strptime(garage_valid_until_str, "%Y-%m-%d").date()
        except ValueError:
            pass
    
    # Resolve vehicle sort order
    sort_order_input = form_data.get("sort_order")

    # Calculate current max sort order for the resident
    max_sort_row = db.query(func.max(Vehicle.sort_order)).filter_by(resident_id=resident_id).first()
    max_sort_order = max_sort_row[0] if max_sort_row[0] is not None else 0

    if sort_order_input:
        try:
            sort_order = int(sort_order_input)
        except ValueError:
            sort_order = max_sort_order + 1
    else:
        sort_order = max_sort_order + 1

    # Clamp to the resident's strategy-defined vehicle cap.
    sort_order = max(1, min(sort_order, max_vehicles))

    # If the requested sort_order is already taken, shift later vehicles backward
    existing_with_sort = db.query(Vehicle).filter_by(
        resident_id=resident_id, sort_order=sort_order
    ).first()
    if existing_with_sort:
        vehicles_to_shift = db.query(Vehicle).filter(
            Vehicle.resident_id == resident_id,
            Vehicle.sort_order >= sort_order
        ).order_by(Vehicle.sort_order.desc()).all()
        for v in vehicles_to_shift:
            v.sort_order += 1
    
    vehicle = Vehicle(
        plate_number=plate_number,
        brand=brand,
        color=color,
        vehicle_type=vehicle_type,
        sort_order=sort_order,
        resident_id=resident_id,
        is_garage=is_garage,
        garage_number=garage_number if is_garage else None,
        garage_valid_until=garage_valid_until if is_garage else None,
        remark=remark
    )
    db.add(vehicle)
    db.commit()
    
    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "create_vehicle", f"车辆 {plate_number}", f"为住户 {resident.room_number} 添加车辆{'（车库）' if is_garage else ''}", client_host)
    
    return templates.TemplateResponse("residents/detail.html",
        build_resident_detail_context(resident, db, request, user, extra={"success": "车辆添加成功"}))

@router.get("/{vehicle_id}/edit")
async def edit_vehicle_page(request: Request, vehicle_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    db = request.state.db
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id).first()
    if not vehicle:
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "车辆不存在"})
    return templates.TemplateResponse("vehicles/form.html", {"request": request, "current_user": user, "vehicle": vehicle})

@router.get("/{vehicle_id}/sort-order-preview")
async def sort_order_preview(request: Request, vehicle_id: int, new_sort: int, user: dict = Depends(require_role("admin", "super_admin"))):
    db = request.state.db
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id).first()
    if not vehicle:
        return {"error": "车辆不存在"}
    
    current_sort_order = vehicle.sort_order
    resident_id = vehicle.resident_id

    # Clamp to the resident's strategy-defined vehicle cap.
    resident = db.query(Resident).filter_by(id=resident_id).first() if resident_id else None
    cap = get_resident_max_vehicles(resident, db) if resident else 8
    new_sort_order = max(1, min(new_sort, cap))
    
    if new_sort_order == current_sort_order:
        return {"affected": []}
    
    affected = []
    if new_sort_order < current_sort_order:
        vehicles_to_shift = db.query(Vehicle).filter(
            Vehicle.resident_id == resident_id,
            Vehicle.sort_order >= new_sort_order,
            Vehicle.sort_order < current_sort_order,
            Vehicle.id != vehicle.id
        ).order_by(Vehicle.sort_order.desc()).all()
        for v in vehicles_to_shift:
            affected.append({
                "plate_number": v.plate_number,
                "current_sort": v.sort_order,
                "new_sort": v.sort_order + 1,
                "change": "+1"
            })
    else:
        vehicles_to_shift = db.query(Vehicle).filter(
            Vehicle.resident_id == resident_id,
            Vehicle.sort_order > current_sort_order,
            Vehicle.sort_order <= new_sort_order,
            Vehicle.id != vehicle.id
        ).order_by(Vehicle.sort_order.asc()).all()
        for v in vehicles_to_shift:
            affected.append({
                "plate_number": v.plate_number,
                "current_sort": v.sort_order,
                "new_sort": v.sort_order - 1,
                "change": "-1"
            })
    
    return {"affected": affected}

@router.post("/{vehicle_id}/edit")
async def edit_vehicle(request: Request, vehicle_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    form_data = await request.form()
    brand = form_data.get("brand")
    color = form_data.get("color")
    vehicle_type = form_data.get("vehicle_type")
    validity = form_data.get("validity")
    remark = form_data.get("remark", "").strip() or None
    is_garage = form_data.get("is_garage") == "on"
    garage_number = form_data.get("garage_number", "").strip() or None
    garage_valid_until_str = form_data.get("garage_valid_until")

    db = request.state.db
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id).first()
    if not vehicle:
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "车辆不存在"})

    # History rows (换出/退出) cannot be edited back into an active state via
    # this form; use the resident detail page's history card instead.
    if vehicle.validity in ("换出", "退出"):
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "历史车辆不允许编辑，请在住户详情页历史区块操作"})

    if validity not in ("生效", "挂起"):
        validity = "生效"
    
    # 检查车库编号唯一性（排除自己）
    if garage_number:
        existing_garage = db.query(Vehicle).filter(
            Vehicle.garage_number == garage_number,
            Vehicle.id != vehicle.id
        ).first()
        if existing_garage:
            resident = vehicle.resident
            return templates.TemplateResponse("residents/detail.html",
                build_resident_detail_context(resident, db, request, user,
                    extra={"error": f"车库编号 {garage_number} 已被车辆 {existing_garage.plate_number} 使用"}))
    
    # 解析车库有效期
    garage_valid_until = None
    if garage_valid_until_str and is_garage:
        try:
            garage_valid_until = datetime.strptime(garage_valid_until_str, "%Y-%m-%d").date()
        except ValueError:
            pass
    
    # 处理车辆序号
    sort_order_input = form_data.get("sort_order")
    if sort_order_input:
        try:
            new_sort_order = int(sort_order_input)
        except ValueError:
            new_sort_order = vehicle.sort_order
    else:
        new_sort_order = vehicle.sort_order
    
    current_sort_order = vehicle.sort_order
    resident_id = vehicle.resident_id

    # Clamp sort order to the resident's strategy-defined vehicle cap.
    resident = vehicle.resident
    cap = get_resident_max_vehicles(resident, db) if resident else 8
    new_sort_order = max(1, min(new_sort_order, cap))
    
    # Adjust sort orders of sibling vehicles if the order changed
    if new_sort_order != current_sort_order:
        if new_sort_order < current_sort_order:
            # Moving earlier: shift vehicles in [new, current) forward by +1
            vehicles_to_shift = db.query(Vehicle).filter(
                Vehicle.resident_id == resident_id,
                Vehicle.sort_order >= new_sort_order,
                Vehicle.sort_order < current_sort_order,
                Vehicle.id != vehicle.id
            ).order_by(Vehicle.sort_order.desc()).all()
            for v in vehicles_to_shift:
                v.sort_order += 1
        else:
            # Moving later: shift vehicles in (current, new] backward by -1
            vehicles_to_shift = db.query(Vehicle).filter(
                Vehicle.resident_id == resident_id,
                Vehicle.sort_order > current_sort_order,
                Vehicle.sort_order <= new_sort_order,
                Vehicle.id != vehicle.id
            ).order_by(Vehicle.sort_order.asc()).all()
            for v in vehicles_to_shift:
                v.sort_order -= 1
    
    vehicle.sort_order = new_sort_order
    vehicle.brand = brand
    vehicle.color = color
    vehicle.vehicle_type = vehicle_type
    vehicle.validity = validity
    vehicle.remark = remark
    vehicle.is_garage = is_garage
    vehicle.garage_number = garage_number if is_garage else None
    vehicle.garage_valid_until = garage_valid_until if is_garage else None
    db.commit()
    
    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "update_vehicle", f"车辆 {vehicle.plate_number}", f"修改车辆信息{'（车库）' if is_garage else ''}", client_host)
    
    resident = vehicle.resident
    return templates.TemplateResponse("residents/detail.html",
        build_resident_detail_context(resident, db, request, user, extra={"success": "车辆信息已更新"}))

@router.post("/{vehicle_id}/delete")
async def delete_vehicle(request: Request, vehicle_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    """Hard-delete a history snapshot. Active rows must never reach this
    endpoint; they go through the /exit flow first which moves them into
    vehicle_history. Only super_admin can purge history rows."""
    db = request.state.db

    if user["role"] != "super_admin":
        return templates.TemplateResponse("residents/list.html", {
            "request": request, "current_user": user,
            "residents": build_resident_list_context(db),
            "error": "仅超级管理员可彻底删除历史车辆"})

    history = db.query(VehicleHistory).filter_by(id=vehicle_id).first()
    if not history:
        return templates.TemplateResponse("residents/list.html", {
            "request": request, "current_user": user,
            "residents": build_resident_list_context(db),
            "error": "历史车辆不存在"})

    resident = db.query(Resident).filter_by(id=history.resident_id).first() if history.resident_id else None
    target_name = f"历史车辆 {history.plate_number}"

    # Wipe payment rows that belong to this snapshot. Match by the stable
    # original_vehicle_id key rather than plate_snapshot so a hard delete does
    # not accidentally remove payments from other archive events that happen
    # to share the same plate (the same plate can be archived multiple times).
    if history.original_vehicle_id is not None:
        db.query(PaymentRecord).filter_by(original_vehicle_id=history.original_vehicle_id).delete()
    else:
        # Legacy history rows written before v19 lack original_vehicle_id; fall
        # back to plate_snapshot matching (approximate but unavoidable).
        db.query(PaymentRecord).filter_by(plate_snapshot=history.plate_number).delete()
    db.delete(history)
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "delete_vehicle", target_name, "彻底删除历史车辆", client_host)

    if resident:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user))
    return templates.TemplateResponse("vehicles/history.html", {
        "request": request, "current_user": user,
        "history_items": build_history_items(db),
        "success": "历史车辆已彻底删除"})

@router.post("/{vehicle_id}/move-up")
async def move_up(request: Request, vehicle_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    db = request.state.db
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id).first()
    if not vehicle:
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "车辆不存在"})
    
    if vehicle.sort_order == 1:
        resident = vehicle.resident
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user))
    
    # Find the previous vehicle by sort order (not necessarily -1, since orders can be non-contiguous)
    prev_vehicle = db.query(Vehicle).filter(
        Vehicle.resident_id == vehicle.resident_id,
        Vehicle.sort_order < vehicle.sort_order
    ).order_by(Vehicle.sort_order.desc()).first()
    if prev_vehicle:
        vehicle.sort_order, prev_vehicle.sort_order = prev_vehicle.sort_order, vehicle.sort_order
        db.commit()
    
    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "update_vehicle", f"车辆 {vehicle.plate_number}", f"排序上移", client_host)
    
    resident = vehicle.resident
    return templates.TemplateResponse("residents/detail.html",
        build_resident_detail_context(resident, db, request, user))

@router.post("/{vehicle_id}/move-down")
async def move_down(request: Request, vehicle_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    db = request.state.db
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id).first()
    if not vehicle:
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "车辆不存在"})
    
    max_sort_row = db.query(func.max(Vehicle.sort_order)).filter_by(resident_id=vehicle.resident_id).first()
    max_sort = max_sort_row[0] if max_sort_row[0] is not None else 0
    if vehicle.sort_order >= max_sort:
        resident = vehicle.resident
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user))
    
    # Find the next vehicle by sort order (not necessarily +1, since orders can be non-contiguous)
    next_vehicle = db.query(Vehicle).filter(
        Vehicle.resident_id == vehicle.resident_id,
        Vehicle.sort_order > vehicle.sort_order
    ).order_by(Vehicle.sort_order.asc()).first()
    if next_vehicle:
        vehicle.sort_order, next_vehicle.sort_order = next_vehicle.sort_order, vehicle.sort_order
        db.commit()
    
    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "update_vehicle", f"车辆 {vehicle.plate_number}", f"排序下移", client_host)
    
    resident = vehicle.resident
    return templates.TemplateResponse("residents/detail.html",
        build_resident_detail_context(resident, db, request, user))

@router.post("/{vehicle_id}/replace")
async def replace_vehicle(request: Request, vehicle_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    """Replace a vehicle: a new plate takes over the slot; the old vehicle
    is snapshotted into vehicle_history and physically deleted from vehicles.

    Eligibility rule: only a vehicle currently in "合约" (包月合约有效),
    "车库" (车库有效期内), or "暂停" (合约暂停期内) status can be replaced.
    暂停 is allowed because the paused vehicle carries an active contract with
    a future pause_end, which the new vehicle inherits via inherited_pause_end.
    Vehicles with no active right (催缴 / 过期 / 临时) must use 退出 instead. The
    incoming plate must also not exist in the vehicles table at all: there is
    no "接管访客" path, because 临时 visitors have no contract semantics to
    merge with.
    """
    db = request.state.db
    old_vehicle = db.query(Vehicle).filter_by(id=vehicle_id).first()
    if not old_vehicle or old_vehicle.resident_id is None:
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "车辆不存在或已不在住户名下"})

    resident = old_vehicle.resident
    form_data = await request.form()
    new_plate = form_data.get("plate_number")
    valid, msg = validate_plate_number(new_plate)
    if not valid:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user, extra={"error": msg}))

    # Eligibility: replacement exists to hand over an active contract (for
    # 包月车), an active garage right (for 车库车), or an active contract
    # that is currently paused (暂停 car inherits pause_end). Anything else —
    # 催缴 (未缴费 / 宽限期), 临时 (访客) and 过期 — have no active right to
    # inherit, so the operator should use 退出 instead.
    from ..utils import get_vehicle_payment_status
    old_status = get_vehicle_payment_status(old_vehicle, db)
    ELIGIBLE = ("合约", "车库", "暂停")
    if old_status["status"] not in ELIGIBLE:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user,
                extra={"error": f"仅「合约」「车库（有效期内）」「暂停」状态的车辆可替换（当前状态：{old_status['status']}）；其他状态请使用退出"}))

    # Incoming plate must not exist. Previously this flow allowed "接管" an
    # unregistered visitor row; that path is removed because visitors have no
    # contract to merge with and their own payments would pollute the
    # inherited state.
    existing = db.query(Vehicle).filter_by(plate_number=new_plate).first()
    if existing:
        return templates.TemplateResponse("residents/detail.html",
            build_resident_detail_context(resident, db, request, user,
                extra={"error": "车牌号已存在，替换仅接受全新车牌"}))

    brand = form_data.get("brand")
    color = form_data.get("color")
    vehicle_type = form_data.get("vehicle_type", "小车")
    remark = (form_data.get("remark") or "").strip() or None

    # Single event timestamp shared by the new vehicle's xx_in_at and the
    # history row's xx_out_at, so the two tables can be joined on it.
    now = datetime.now()

    # Snapshot the old vehicle's current contract end (max period_end) and
    # any active pause_end. The new vehicle row has no own PaymentRecord yet;
    # get_vehicle_payment_status falls back to these columns so the operator
    # does not see "未缴费" the moment a contract is swapped in.
    old_paid_to = max((p.period_end for p in old_vehicle.payments), default=None)
    # A replacement vehicle may itself have no own payments and only carry
    # inherited snapshots; pass those through so chained swaps keep the
    # contract lifecycle continuous instead of falling back to 未缴费.
    if old_paid_to is None:
        old_paid_to = old_vehicle.inherited_paid_to
    old_pause_end = None
    from sqlalchemy import exists as sa_exists
    active_pause = db.query(VehiclePause).filter(
        VehiclePause.vehicle_id == old_vehicle.id,
        VehiclePause.pause_start <= now.date(),
        VehiclePause.pause_end >= now.date(),
        ~sa_exists().where(
            PaymentRecord.vehicle_id == VehiclePause.vehicle_id,
            PaymentRecord.id != VehiclePause.payment_id,
            PaymentRecord.period_start <= VehiclePause.pause_start,
            PaymentRecord.period_end >= VehiclePause.pause_end,
        ),
    ).first()
    if active_pause:
        old_pause_end = active_pause.pause_end
    elif old_vehicle.inherited_pause_end and old_vehicle.inherited_pause_end >= now.date():
        old_pause_end = old_vehicle.inherited_pause_end

    # Incoming plate is guaranteed fresh (existing rejected above), so there
    # is only the "正常新建" path.
    new_vehicle = Vehicle(
        plate_number=new_plate,
        brand=brand,
        color=color,
        vehicle_type=vehicle_type,
        sort_order=old_vehicle.sort_order,  # 继承车辆编号
        resident_id=old_vehicle.resident_id,
        is_garage=old_vehicle.is_garage,  # 车库随编号位置转移
        garage_number=old_vehicle.garage_number,
        garage_valid_until=old_vehicle.garage_valid_until,
        remark=remark,
        xx_in_at=now,
        original_plate=old_vehicle.plate_number,
        validity="生效",
        inherited_paid_to=old_paid_to,
        inherited_pause_end=old_pause_end,
    )
    db.add(new_vehicle)

    db.flush()  # 获得新车辆 id

    # Snapshot the old vehicle into vehicle_history, then physically delete
    # it from vehicles so the plate number is immediately reusable.
    history_row = VehicleHistory(
        resident_id=old_vehicle.resident_id,
        plate_number=old_vehicle.plate_number,
        brand=old_vehicle.brand,
        color=old_vehicle.color,
        vehicle_type=old_vehicle.vehicle_type,
        sort_order=old_vehicle.sort_order,
        remark=old_vehicle.remark,
        reason="换出",
        xx_out_at=now,
        replacement_plate=new_vehicle.plate_number,
        vehicle_created_at=old_vehicle.created_at,
        original_vehicle_id=old_vehicle.id,
    )
    db.add(history_row)

    # Backfill snapshot columns on the old vehicle's payment rows; keep its
    # pauses for audit (the replaced vehicle's pause timeline is now recorded
    # via the new vehicle's inherited_pause_end, but the original VehiclePause
    # rows remain queryable for historical reporting).
    db.query(PaymentRecord).filter_by(vehicle_id=old_vehicle.id).update({
        PaymentRecord.plate_snapshot: old_vehicle.plate_number,
        PaymentRecord.original_vehicle_id: old_vehicle.id,
        PaymentRecord.original_resident_id: old_vehicle.resident_id,
    })
    db.delete(old_vehicle)

    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "replace_vehicle",
                  f"车辆 {old_vehicle.plate_number} → {new_vehicle.plate_number}",
                  f"住户 {resident.room_number} 车辆编号{history_row.sort_order} 完成替换", client_host)

    return templates.TemplateResponse("residents/detail.html",
        build_resident_detail_context(resident, db, request, user, extra={"success": "车辆替换成功"}))

@router.post("/{vehicle_id}/exit")
async def exit_vehicle(request: Request, vehicle_id: int, user: dict = Depends(require_role("admin", "super_admin"))):
    """Voluntarily exit a contract: snapshot the vehicle into vehicle_history
    (reason=退出) and physically delete it from vehicles."""
    db = request.state.db
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id).first()
    if not vehicle or vehicle.resident_id is None:
        return templates.TemplateResponse("residents/list.html", {"request": request, "current_user": user, "residents": build_resident_list_context(db), "error": "车辆不存在或已不在住户名下"})

    resident = vehicle.resident
    now = datetime.now()
    history_row = VehicleHistory(
        resident_id=vehicle.resident_id,
        plate_number=vehicle.plate_number,
        brand=vehicle.brand,
        color=vehicle.color,
        vehicle_type=vehicle.vehicle_type,
        sort_order=vehicle.sort_order,
        remark=vehicle.remark,
        reason="退出",
        xx_out_at=now,
        replacement_plate=None,
        vehicle_created_at=vehicle.created_at,
        original_vehicle_id=vehicle.id,
    )
    db.add(history_row)

    db.query(PaymentRecord).filter_by(vehicle_id=vehicle.id).update({
        PaymentRecord.plate_snapshot: vehicle.plate_number,
        PaymentRecord.original_vehicle_id: vehicle.id,
        PaymentRecord.original_resident_id: vehicle.resident_id,
    })
    db.query(VehiclePause).filter_by(vehicle_id=vehicle.id).delete()
    db.delete(vehicle)
    db.commit()

    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "exit_vehicle",
                  f"车辆 {vehicle.plate_number}",
                  f"住户 {resident.room_number} 车辆退出合约", client_host)

    return templates.TemplateResponse("residents/detail.html",
        build_resident_detail_context(resident, db, request, user, extra={"success": "已退出合约，车辆转入历史记录"}))

def build_history_items(db, search: str = ""):
    """Build vehicle_history rows for display, joining back to resident room
    numbers. Optionally filters by room number or plate substring."""
    query = db.query(VehicleHistory).order_by(VehicleHistory.xx_out_at.desc())
    items = []
    for h in query.all():
        resident = db.query(Resident).filter_by(id=h.resident_id).first() if h.resident_id else None
        room_number = resident.room_number if resident else None
        owner_name = resident.owner_name if resident else None
        if search:
            needle = search.strip().lower()
            haystacks = [h.plate_number.lower(), (room_number or "").lower(), (owner_name or "").lower()]
            if not any(needle in s for s in haystacks):
                continue
        items.append({
            "history": h,
            "room_number": room_number or "-",
            "owner_name": owner_name or "-",
            "exited_at": h.xx_out_at.strftime("%Y-%m-%d %H:%M") if h.xx_out_at else "-",
        })
    return items

@router.get("/history")
async def vehicle_history_page(request: Request, user: dict = Depends(require_login)):
    db = request.state.db
    search = request.query_params.get("q", "")
    return templates.TemplateResponse("vehicles/history.html", {
        "request": request,
        "current_user": user,
        "history_items": build_history_items(db, search),
        "search": search,
    })

@router.get("/status")
async def vehicle_status(request: Request, user: dict = Depends(require_login)):
    db = request.state.db
    filter_type = request.query_params.get("filter", "all")

    vehicles = db.query(Vehicle).all()

    garage_vehicles = []
    paused_vehicles = []
    contract_vehicles = []
    urge_vehicles = []
    expired_vehicles = []

    from ..utils import get_vehicle_payment_status

    for v in vehicles:
        if filter_type == "registered" and v.resident_id is None:
            continue
        if filter_type == "unregistered" and v.resident_id is not None:
            continue

        has_invoice = db.query(Invoice).join(PaymentRecord).filter(PaymentRecord.vehicle_id == v.id).first() is not None

        status = get_vehicle_payment_status(v, db)

        entry = {"vehicle": v, "status": status, "has_invoice": has_invoice}
        # 催缴 section only lists contracts already past due but still inside
        # the grace period (status_start marks the first day past due).
        # Unregistered temp vehicles stay out.
        if status["status"] == "车库":
            garage_vehicles.append(entry)
        elif status["status"] == "暂停":
            paused_vehicles.append(entry)
        elif status["status"] == "合约":
            contract_vehicles.append(entry)
        elif status["status"] == "催缴" and status.get("status_start"):
            urge_vehicles.append(entry)
        elif status["status"] == "过期":
            expired_vehicles.append(entry)

    return templates.TemplateResponse("vehicles/status.html", {
        "request": request,
        "current_user": user,
        "garage_vehicles": garage_vehicles,
        "paused_vehicles": paused_vehicles,
        "contract_vehicles": contract_vehicles,
        "urge_vehicles": urge_vehicles,
        "expired_vehicles": expired_vehicles,
        "filter_type": filter_type
    })