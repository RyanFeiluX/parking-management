from sqlalchemy import Column, Integer, String, Text, DateTime, Date, ForeignKey, Boolean, Numeric, desc
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from datetime import datetime, date

from .constants import InvoiceStatus
from .database import Base

class BillingStrategy(Base):
    """A billing strategy bundles a set of fee tiers and a per-resident vehicle cap.

    A strategy is versioned: editing it produces a new row (version+1) that
    copies the previous row's fee tiers, so historical versions remain
    immutable snapshots. `is_default=True` marks the built-in default strategy
    that every resident binds to unless super_admin assigns another one.
    """
    __tablename__ = "billing_strategies"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    version = Column(Integer, default=1, nullable=False)
    is_default = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    max_vehicles = Column(Integer, nullable=False, default=8)
    description = Column(Text)
    parent_id = Column(Integer, ForeignKey("billing_strategies.id"), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.now)

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String(50), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default="operator")
    is_active = Column(Boolean, default=True)
    # Flag for random-password / reset-password accounts: forces the owner to
    # change the temporary password on first login before any business page
    # becomes accessible. Cleared automatically after a successful password change.
    must_change_password = Column(Boolean, default=False, nullable=False, server_default="0")
    last_login = Column(DateTime)
    created_at = Column(DateTime, default=datetime.now)

class Resident(Base):
    __tablename__ = "residents"
    # sqlite_autoincrement => CREATE TABLE emits "INTEGER PRIMARY KEY
    # AUTOINCREMENT" so SQLite never reuses a freed id. We snapshot resident
    # ids onto archived payments via original_resident_id; if SQLite reused a
    # deleted resident's id, those archived payments would silently re-attach
    # to the new resident.
    __table_args__ = {"sqlite_autoincrement": True}
    id = Column(Integer, primary_key=True)
    room_number = Column(String(50), unique=True, nullable=False)
    owner_name = Column(String(100), nullable=False)
    phone = Column(String(20))
    remark = Column(Text)
    # Special room (shop) attributes: only super_admin can create/edit/delete them.
    # Non-special residents always have is_special=False and status="有效".
    is_special = Column(Boolean, default=False, nullable=False)
    status = Column(String(10), default="有效", nullable=False)
    description = Column(Text)
    # Billing strategy binding: NULL means "use default strategy" (legacy rows).
    # Migrations backfill existing residents with the default strategy id.
    strategy_id = Column(Integer, ForeignKey("billing_strategies.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    vehicles = relationship("Vehicle", back_populates="resident", order_by="Vehicle.sort_order")
    strategy = relationship("BillingStrategy")

class Vehicle(Base):
    __tablename__ = "vehicles"
    # sqlite_autoincrement => CREATE TABLE emits "INTEGER PRIMARY KEY
    # AUTOINCREMENT" so SQLite never reuses a freed id. We snapshot vehicle
    # ids onto archived payments via original_vehicle_id and onto vehicle_history
    # via original_vehicle_id; reusing a deleted vehicle's id would make new
    # payments share an id with orphaned archived payments, corrupting
    # vehicle.payments relationships and paid_to calculations.
    __table_args__ = {"sqlite_autoincrement": True}
    id = Column(Integer, primary_key=True)
    plate_number = Column(String(20), unique=True, nullable=False)
    brand = Column(String(50))
    color = Column(String(20))
    vehicle_type = Column(String(20), default="小车")
    sort_order = Column(Integer, nullable=False, default=1)
    # Contract-side validity of a vehicle row. After the history migration
    # (v16) this column only ever holds 生效 / 挂起; replaced-out / exited
    # rows are physically moved into vehicle_history and deleted from here.
    validity = Column(String(10), default="生效", nullable=False)
    resident_id = Column(Integer, ForeignKey("residents.id"), nullable=True)
    # 车库属性
    is_garage = Column(Boolean, default=False)  # 是否车库车
    garage_number = Column(String(50), nullable=True)  # 车库编号（唯一）
    garage_valid_until = Column(Date, nullable=True)  # 车库有效期
    remark = Column(Text)  # 车辆备注
    # Replacement linkage. xx_in_at marks when this slot was taken over by a
    # replacement (NULL = normally added). original_plate records the plate
    # that this vehicle replaced, as a plain string (not a foreign key, since
    # the replaced vehicle no longer lives in this table).
    xx_in_at = Column(DateTime, nullable=True)
    original_plate = Column(String(20), nullable=True)
    # Contract / pause state inherited from the replaced-out vehicle at the
    # moment of 换入. Meaningful ONLY when xx_in_at IS NOT NULL: the new vehicle
    # has no own PaymentRecord yet, so we snapshot the replaced vehicle's
    # current paid_to (max period_end) and any active pause_end here.
    # get_vehicle_payment_status falls back to these columns when the vehicle
    # has no own payments. Cleared automatically once this vehicle generates
    # its own PaymentRecord so the inherited view does not drift from fact.
    inherited_paid_to = Column(Date, nullable=True)
    inherited_pause_end = Column(Date, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    resident = relationship("Resident", back_populates="vehicles")
    payments = relationship("PaymentRecord", back_populates="vehicle", order_by=desc("period_start"))

class VehicleHistory(Base):
    """Snapshot of a vehicle that left a resident's contract via replace/exit.

    Unlike vehicles.plate_number, this table intentionally does NOT enforce a
    unique constraint on plate_number: the same plate can be swapped out,
    re-registered, and swapped out again, producing multiple rows that are
    all kept for traceability. Indexed by (resident_id, plate_number,
    xx_out_at) so each exit event is individually addressable.

    xx_out_at here matches the xx_in_at written on the replacement vehicle
    row in vehicles, so the two tables can be joined on that timestamp.
    """
    __tablename__ = "vehicle_history"
    id = Column(Integer, primary_key=True)
    resident_id = Column(Integer, ForeignKey("residents.id"), nullable=True, index=True)
    plate_number = Column(String(20), nullable=False, index=True)
    brand = Column(String(50))
    color = Column(String(20))
    vehicle_type = Column(String(20), default="小车")
    sort_order = Column(Integer)
    remark = Column(Text)
    reason = Column(String(10), nullable=False)  # 换出 / 退出
    xx_out_at = Column(DateTime, nullable=False, index=True)
    replacement_plate = Column(String(20), nullable=True)  # plate that took over the slot
    vehicle_created_at = Column(DateTime, nullable=True)  # original vehicles.created_at snapshot
    # The original vehicles.id of the row that was archived. This is the join
    # key back to payment_records.original_vehicle_id and is what makes
    # archived payments attributable even when the same plate appears in
    # multiple history rows.
    original_vehicle_id = Column(Integer, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.now)

class FeeTier(Base):
    __tablename__ = "fee_tiers"
    id = Column(Integer, primary_key=True)
    strategy_id = Column(Integer, ForeignKey("billing_strategies.id"), nullable=True)
    seq_from = Column(Integer, nullable=False)
    seq_to = Column(Integer, nullable=False)
    monthly_fee = Column(Numeric(10, 2), nullable=False)
    quarterly_fee = Column(Numeric(10, 2), nullable=True)
    yearly_fee = Column(Numeric(10, 2), nullable=True)
    effective_date = Column(Date, nullable=False)
    expired_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    strategy = relationship("BillingStrategy")

class DiscountPolicy(Base):
    __tablename__ = "discount_policies"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    discount_type = Column(String(20), nullable=False)
    discount_value = Column(Numeric(10, 2), nullable=False)
    scope_type = Column(String(20))
    scope_value = Column(String(100))
    apply_seq_from = Column(Integer, default=1)
    apply_seq_to = Column(Integer, default=999)
    effective_date = Column(Date, nullable=False)
    expired_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now)

class PaymentRecord(Base):
    __tablename__ = "payment_records"
    id = Column(Integer, primary_key=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=False)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=True)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    period_type = Column(String(4), nullable=False)
    amount = Column(Numeric(10, 2), nullable=False)
    rule_summary = Column(String(255))
    payment_method = Column(String(20))
    operator_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    remark = Column(Text)
    paid_on = Column(Date, default=date.today)
    receipt_date = Column(Date, nullable=False, default=date.today)
    receipt_number = Column(String(50), nullable=False, default="")
    # Plate snapshot at payment time. Backfilled when the owning vehicle row
    # is physically moved into vehicle_history; keeps payment history
    # attributable to a plate even after the vehicle row is deleted.
    # NOTE: display-only. Do NOT resolve ownership by plate, since the same plate
    # can be archived multiple times across different residents.
    plate_snapshot = Column(String(20), nullable=True)
    # Stable ID snapshot of the vehicle row that owned this payment at the
    # moment of archiving. Unlike plate_snapshot this is a hard, non-ambiguous
    # key: it matches vehicle_history.original_vehicle_id (1:1 per archive event)
    # and lets us attribute a payment to the correct resident even when the
    # same plate was later re-registered under a different resident.
    original_vehicle_id = Column(Integer, nullable=True)
    # Stable resident id snapshot at archive time. Equivalent to the old
    # vehicle's resident_id; avoids JOIN-ing through a deleted Vehicle row.
    original_resident_id = Column(Integer, nullable=True)
    vehicle = relationship("Vehicle", back_populates="payments")
    operator = relationship("User")
    invoice = relationship("Invoice", back_populates="payments")

class Invoice(Base):
    __tablename__ = "invoices"
    id = Column(Integer, primary_key=True)
    title = Column(String(200), nullable=False)
    tax_id = Column(String(100))
    summary = Column(Text)
    phone = Column(String(20))
    email = Column(String(100))
    bank_name = Column(String(200))
    bank_account = Column(String(100))
    address = Column(String(300))
    invoice_type = Column(String(10), nullable=False, default="普票")
    amount = Column(Numeric(10, 2), nullable=False)
    status = Column(String(20), nullable=False, default=InvoiceStatus.PENDING)
    invoice_number = Column(String(100))
    red_invoice_number = Column(String(100))
    cancelled_reason = Column(Text)
    cancelled_at = Column(DateTime)
    completed_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    payments = relationship("PaymentRecord", back_populates="invoice")

class OperationLog(Base):
    __tablename__ = "operation_logs"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    action_type = Column(String(50), nullable=False)
    target = Column(String(200))
    detail = Column(Text)
    ip_address = Column(String(50))
    created_at = Column(DateTime, default=datetime.now)
    user = relationship("User")

class VehiclePause(Base):
    __tablename__ = "vehicle_pauses"
    id = Column(Integer, primary_key=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=False, index=True)
    payment_id = Column(Integer, ForeignKey("payment_records.id"), nullable=True)
    pause_start = Column(Date, nullable=False)
    pause_end = Column(Date, nullable=False)
    pause_months = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.now)
    vehicle = relationship("Vehicle")
    payment = relationship("PaymentRecord")

class SystemSetting(Base):
    __tablename__ = "system_settings"
    id = Column(Integer, primary_key=True)
    key = Column(String(100), unique=True, nullable=False)
    value = Column(String(500), nullable=False)
    description = Column(String(200))
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)