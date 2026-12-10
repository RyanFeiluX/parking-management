from fastapi import APIRouter, Request, Depends
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import or_
from datetime import datetime, date
from dateutil.relativedelta import relativedelta
from calendar import monthrange

from ..models import PaymentRecord, Vehicle, Resident, User, OperationLog, VehiclePause, VehicleHistory
from dateutil.relativedelta import relativedelta
from ..deps import require_role, require_login
from ..jinja import templates
from ..utils import calculate_payment_amount, build_contract_remark

router = APIRouter()

def calc_period_end(period_start: date, period_type: str, months: int) -> date:
    if period_type == "包季":
        months *= 3
    elif period_type == "包年":
        months *= 12
    return period_start + relativedelta(months=months) - relativedelta(days=1)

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

@router.get("/")
async def payment_form(request: Request, user: dict = Depends(require_login)):
    db = request.state.db
    plate_number = request.query_params.get("plate", "")
    
    vehicle = None
    amount_info = None
    period_end = None
    period_type = "包月"
    months = 1
    
    if plate_number:
        vehicle = db.query(Vehicle).filter_by(plate_number=plate_number).first()
        if vehicle:
            amount_info = calculate_payment_amount(vehicle, period_type, months, db)
            period_end = calc_period_end(date.today(), period_type, months)
    
    today = date.today()
    pause_records = []
    if vehicle:
        pause_records = db.query(VehiclePause).filter_by(vehicle_id=vehicle.id).order_by(VehiclePause.pause_start).all()
    return templates.TemplateResponse("payments/form.html", {
        "request": request,
        "current_user": user,
        "vehicle": vehicle,
        "amount_info": amount_info,
        "plate_number": plate_number,
        "period_start": today,
        "period_end": period_end,
        "period_type": period_type,
        "months": months,
        "pause_records": pause_records,
        "today": today
    })

@router.post("/calculate")
async def calculate_amount(request: Request, user: dict = Depends(require_login)):
    form_data = await request.form()
    plate_number = form_data.get("plate_number")
    period_type = form_data.get("period_type", "包月")
    months = int(form_data.get("months", 1))
    period_start_str = form_data.get("period_start", "")
    pause_start_str = form_data.get("pause_start", "")
    pause_months = int(form_data.get("pause_months", 0))
    
    try:
        period_start = datetime.strptime(period_start_str, "%Y-%m-%d").date() if period_start_str else date.today()
    except ValueError:
        period_start = date.today()
    
    period_end = calc_period_end(period_start, period_type, months)
    
    # 验证暂停字段
    pause_start = None
    pause_end = None
    if pause_months > 0:
        try:
            pause_start = datetime.strptime(pause_start_str, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return JSONResponse({"error": "设置了暂停月数但未填写暂停起始日期"})
        if pause_start < date.today():
            return JSONResponse({"error": "暂停起始日期不能早于今天"})
        if pause_start < period_start or pause_start > period_end:
            return JSONResponse({"error": "暂停起始日期必须在缴费周期范围内"})
        pause_end = pause_start + relativedelta(months=pause_months) - relativedelta(days=1)
        if pause_end > period_end:
            return JSONResponse({"error": "暂停区间超出缴费周期范围"})
    
    db = request.state.db
    vehicle = db.query(Vehicle).filter_by(plate_number=plate_number).first()

    if not vehicle:
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JSONResponse({"error": "车辆不存在"})
        return templates.TemplateResponse("payments/form.html", {
            "request": request,
            "current_user": user,
            "error": "车辆不存在",
            "plate_number": plate_number,
            "period_type": period_type,
            "months": months,
            "period_start": period_start,
            "today": date.today()
        })

    from ..utils import check_period_overlap
    amount_info = calculate_payment_amount(vehicle, period_type, months, db, pause_months)
    warnings = check_period_overlap(vehicle.id, period_start, period_end, db)
    
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        resp = {
            "summary": amount_info.get("summary", ""),
            "amount": amount_info.get("amount", 0),
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "warnings": warnings
        }
        if pause_start:
            resp["pause_start"] = pause_start.isoformat()
            resp["pause_end"] = pause_end.isoformat()
            resp["pause_months"] = pause_months
        return JSONResponse(resp)
    
    return templates.TemplateResponse("payments/form.html", {
        "request": request,
        "current_user": user,
        "vehicle": vehicle,
        "amount_info": amount_info,
        "plate_number": plate_number,
        "period_type": period_type,
        "months": months,
        "period_start": period_start,
        "today": date.today()
    })

@router.post("/pay")
async def pay(request: Request, user: dict = Depends(require_login)):
    form_data = await request.form()
    vehicle_id = int(form_data.get("vehicle_id"))
    period_type = form_data.get("period_type")
    months = int(form_data.get("months"))
    period_start_str = form_data.get("period_start", "")
    payment_method = form_data.get("payment_method")
    remark = (form_data.get("remark") or "").strip()
    receipt_date_str = form_data.get("receipt_date", "")
    receipt_number = form_data.get("receipt_number", "")
    pause_start_str = form_data.get("pause_start", "")
    pause_months = int(form_data.get("pause_months", 0))
    
    try:
        period_start = datetime.strptime(period_start_str, "%Y-%m-%d").date() if period_start_str else date.today()
    except ValueError:
        period_start = date.today()
    
    period_end = calc_period_end(period_start, period_type, months)
    
    db = request.state.db
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id).first()

    if not vehicle:
        return templates.TemplateResponse("payments/form.html", {
            "request": request,
            "current_user": user,
            "error": "车辆不存在",
            "today": date.today()
        })

    if not remark:
        remark = build_contract_remark(vehicle)
    
    pause_records = db.query(VehiclePause).filter_by(vehicle_id=vehicle.id).order_by(VehiclePause.pause_start).all()
    
    # 验证暂停字段
    pause_start = None
    pause_end = None
    if pause_months > 0:
        try:
            pause_start = datetime.strptime(pause_start_str, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return templates.TemplateResponse("payments/form.html", {
                "request": request, "current_user": user, "vehicle": vehicle,
                "error": "设置了暂停月数但未填写暂停起始日期",
                "pause_records": pause_records,
                "today": date.today()
            })
        if pause_start < date.today():
            return templates.TemplateResponse("payments/form.html", {
                "request": request, "current_user": user, "vehicle": vehicle,
                "error": "暂停起始日期不能早于今天",
                "pause_records": pause_records,
                "today": date.today()
            })
        if pause_start < period_start or pause_start > period_end:
            return templates.TemplateResponse("payments/form.html", {
                "request": request, "current_user": user, "vehicle": vehicle,
                "error": "暂停起始日期必须在缴费周期范围内",
                "pause_records": pause_records,
                "today": date.today()
            })
        pause_end = pause_start + relativedelta(months=pause_months) - relativedelta(days=1)
        if pause_end > period_end:
            return templates.TemplateResponse("payments/form.html", {
                "request": request, "current_user": user, "vehicle": vehicle,
                "error": "暂停区间超出缴费周期范围",
                "pause_records": pause_records,
                "today": date.today()
            })
    
    amount_info = calculate_payment_amount(vehicle, period_type, months, db, pause_months)
    amount = amount_info["amount"]
    
    if amount <= 0:
        return templates.TemplateResponse("payments/form.html", {
            "request": request,
            "current_user": user,
            "vehicle": vehicle,
            "error": "缴费金额必须大于0",
            "pause_records": pause_records,
            "today": date.today()
        })
    
    try:
        receipt_date = datetime.strptime(receipt_date_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        receipt_date = date.today()

    payment = PaymentRecord(
        vehicle_id=vehicle_id,
        period_start=period_start,
        period_end=period_end,
        period_type=period_type,
        amount=amount,
        rule_summary=amount_info.get("summary", ""),
        payment_method=payment_method,
        operator_id=user["user_id"],
        remark=remark,
        receipt_date=receipt_date,
        receipt_number=receipt_number
    )
    
    db.add(payment)
    db.flush()

    # Once this vehicle has its own PaymentRecord, any inherited contract
    # state (from a prior 换入) is no longer authoritative — clear it so
    # get_vehicle_payment_status reads the vehicle's actual payments instead.
    vehicle.inherited_paid_to = None
    vehicle.inherited_pause_end = None
    
    # 创建暂停记录
    if pause_start and pause_months > 0:
        vp = VehiclePause(
            vehicle_id=vehicle_id,
            payment_id=payment.id,
            pause_start=pause_start,
            pause_end=pause_end,
            pause_months=pause_months
        )
        db.add(vp)
        db.flush()
    
    db.commit()
    
    detail_parts = [f"缴费 {amount}元，{period_type}{months}期，{period_start}~{period_end}"]
    if pause_start:
        detail_parts.append(f"暂停{pause_months}个月({pause_start}~{pause_end})")
    detail = "，".join(detail_parts)
    
    client_host = request.client.host if request.client else "unknown"
    log_operation(db, user["user_id"], "payment", f"车辆 {vehicle.plate_number}", detail, client_host)

    # POST-redirect-GET: send the operator straight to the freshly created
    # payment detail page. Base.html's built-in toast reader renders the
    # `success` query-param value as a one-time success notification.
    success_msg = f"缴费成功！已缴纳 {amount} 元，{period_type}{months}期（{period_start}~{period_end}）"
    from urllib.parse import quote
    return RedirectResponse(url=f"/payments/{payment.id}?success={quote(success_msg)}", status_code=303)

@router.get("/logs")
async def payment_logs(request: Request, user: dict = Depends(require_login)):
    db = request.state.db
    
    start_date = request.query_params.get("start_date", "")
    end_date = request.query_params.get("end_date", "")
    plate_number = request.query_params.get("plate_number", "")
    room_number = request.query_params.get("room_number", "")
    payment_method = request.query_params.get("payment_method", "")
    
    query = db.query(PaymentRecord).order_by(PaymentRecord.receipt_date.desc(), PaymentRecord.id.desc())
    
    if start_date:
        query = query.filter(PaymentRecord.receipt_date >= datetime.strptime(start_date, "%Y-%m-%d"))
    if end_date:
        query = query.filter(PaymentRecord.receipt_date <= datetime.strptime(end_date, "%Y-%m-%d") + relativedelta(days=1))

    # Plate / room filtering. We must NOT use an INNER JOIN onto Vehicle here:
    # archived payments have a dangling vehicle_id (the vehicle row was
    # physically moved into vehicle_history), so an INNER JOIN would silently
    # drop them. Instead we compute matching id sets up front and OR them with
    # the archived snapshot columns.
    if plate_number:
        like = f"%{plate_number}%"
        active_vehicle_ids = [v.id for v in db.query(Vehicle.id).filter(Vehicle.plate_number.ilike(like)).all()]
        history_rows = db.query(VehicleHistory).filter(VehicleHistory.plate_number.ilike(like)).all()
        archived_vehicle_ids = [h.original_vehicle_id for h in history_rows if h.original_vehicle_id is not None]
        archived_plates = [h.plate_number for h in history_rows]
        query = query.filter(or_(
            PaymentRecord.vehicle_id.in_(active_vehicle_ids),
            PaymentRecord.original_vehicle_id.in_(archived_vehicle_ids),
            PaymentRecord.plate_snapshot.in_(archived_plates),
        ))
    if room_number:
        like = f"%{room_number}%"
        residents = db.query(Resident).filter(Resident.room_number.ilike(like)).all()
        resident_ids = [r.id for r in residents]
        query = query.filter(or_(
            PaymentRecord.vehicle_id.in_(
                [v.id for v in db.query(Vehicle.id).filter(Vehicle.resident_id.in_(resident_ids)).all()]
            ),
            PaymentRecord.original_resident_id.in_(resident_ids),
        ))
    if payment_method:
        query = query.filter(PaymentRecord.payment_method == payment_method)

    payments = query.all()

    payment_data = []
    for p in payments:
        vehicle = p.vehicle
        resident = vehicle.resident if vehicle else None
        # Archived vehicles: resolve display fields from the stable snapshot
        # keys written at archive time. Prefer original_vehicle_id (1:1 with the
        # archive event) over plate_snapshot (which is ambiguous when the same
        # plate was archived multiple times). original_resident_id is the
        # authoritative resident at payment time; fall back to it directly
        # without touching vehicle_history.
        archive_reason = None
        replacement_plate = None
        if not vehicle and p.plate_snapshot:
            if p.original_vehicle_id is not None:
                history = db.query(VehicleHistory).filter_by(
                    original_vehicle_id=p.original_vehicle_id
                ).first()
            else:
                # Legacy archived row (pre-v19): best-effort fallback.
                history = db.query(VehicleHistory).filter_by(
                    plate_number=p.plate_snapshot
                ).order_by(VehicleHistory.xx_out_at.desc()).first()
            if history:
                archive_reason = history.reason
                replacement_plate = history.replacement_plate
            if p.original_resident_id is not None:
                resident = db.query(Resident).filter_by(id=p.original_resident_id).first()
            elif history and history.resident_id:
                resident = db.query(Resident).filter_by(id=history.resident_id).first()
        display_plate = vehicle.plate_number if vehicle else p.plate_snapshot
        is_archived = vehicle is None and bool(p.plate_snapshot)
        operator = db.query(User).filter_by(id=p.operator_id).first() if p.operator_id else None
        pauses = db.query(VehiclePause).filter_by(payment_id=p.id).order_by(VehiclePause.pause_start).all()
        payment_data.append({
            "payment": p,
            "vehicle": vehicle,
            "resident": resident,
            "display_plate": display_plate,
            "is_archived": is_archived,
            "archive_reason": archive_reason,
            "replacement_plate": replacement_plate,
            "operator": operator,
            "pauses": pauses
        })
    
    return templates.TemplateResponse("payments/logs.html", {
        "request": request,
        "current_user": user,
        "payments": payment_data,
        "start_date": start_date,
        "end_date": end_date,
        "plate_number": plate_number,
        "room_number": room_number,
        "payment_method": payment_method
    })

@router.get("/arrears")
async def arrears_list(request: Request, user: dict = Depends(require_login)):
    db = request.state.db
    
    from ..utils import get_vehicle_payment_status
    
    vehicles = db.query(Vehicle).all()
    arrears = []
    
    for v in vehicles:
        status = get_vehicle_payment_status(v, db)
        if status["status"] == "过期":
            latest_payment = v.payments[0] if v.payments else None
            arrears.append({"vehicle": v, "status": status, "latest_payment": latest_payment})
    
    return templates.TemplateResponse("payments/arrears.html", {
        "request": request,
        "current_user": user,
        "arrears": arrears
    })

@router.get("/{payment_id}")
async def payment_detail(request: Request, payment_id: int, user: dict = Depends(require_login)):
    """Single payment record detail page.

    Registered AFTER the static /logs and /arrears routes so FastAPI's
    path-matching order does not swallow them.
    Falls back to plate_snapshot when the owning vehicle has been archived
    into vehicle_history.
    """
    db = request.state.db
    payment = db.query(PaymentRecord).filter_by(id=payment_id).first()
    if not payment:
        return RedirectResponse(url="/payments/logs", status_code=303)

    vehicle = payment.vehicle
    resident = vehicle.resident if vehicle else None
    # Archived vehicles: resolve ownership from stable snapshot columns.
    # Prefer original_vehicle_id (1:1 with the archive event) over the
    # ambiguous plate_snapshot, and use original_resident_id directly.
    archive_reason = None
    replacement_plate = None
    if not vehicle and payment.plate_snapshot:
        if payment.original_vehicle_id is not None:
            history = db.query(VehicleHistory).filter_by(
                original_vehicle_id=payment.original_vehicle_id
            ).first()
        else:
            history = db.query(VehicleHistory).filter_by(
                plate_number=payment.plate_snapshot
            ).order_by(VehicleHistory.xx_out_at.desc()).first()
        if history:
            archive_reason = history.reason
            replacement_plate = history.replacement_plate
        if payment.original_resident_id is not None:
            resident = db.query(Resident).filter_by(id=payment.original_resident_id).first()
        elif history and history.resident_id:
            resident = db.query(Resident).filter_by(id=history.resident_id).first()
    operator = db.query(User).filter_by(id=payment.operator_id).first() if payment.operator_id else None
    pauses = db.query(VehiclePause).filter_by(payment_id=payment.id).order_by(VehiclePause.pause_start).all()

    return templates.TemplateResponse("payments/detail.html", {
        "request": request,
        "current_user": user,
        "payment": payment,
        "vehicle": vehicle,
        "resident": resident,
        "operator": operator,
        "pauses": pauses,
        "archive_reason": archive_reason,
        "replacement_plate": replacement_plate
    })