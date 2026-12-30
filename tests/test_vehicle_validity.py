"""Tests for vehicle validity (生效/挂起) and the external
/api/vehicle/{plate}/status endpoint behavior under each case.

After the v16 migration, replaced-out / exited vehicles are physically moved
from the vehicles table into the vehicle_history table. This suite verifies:
  - is_effective_vehicle / count_effective_vehicles still treat 生效/挂起 as
    the only active states;
  - an active vehicle registered under a resident is reported as registered;
  - a plate that no longer exists in vehicles (e.g. one that was replaced out
    in a previous run) is reported back to the external caller as an
    unregistered visitor.
"""
import os
import sys
from datetime import date, timedelta

# Use an isolated in-memory database before importing app modules.
# Static pool + shared connection so that multiple sessions in the same
# process see the same in-memory SQLite schema.
os.environ["PARKING_DB_URL"] = "sqlite://"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient

from app.database import Base
from app.main import app
from app.models import Resident, Vehicle, SystemSetting, PaymentRecord


@pytest.fixture()
def db_session():
    # Build a dedicated in-memory engine per test with a single shared connection
    # so schema/data persist across session instances during the test.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    connection = engine.connect()
    trans = connection.begin()
    Session = sessionmaker(bind=connection)
    session = Session()

    # Monkey-patch both app.database.get_db and app.main.get_db because main
    # imported the function by name (from .database import get_db). The
    # middleware does `next(get_db())`, so we must return a generator.
    from app import database as db_mod
    from app import main as main_mod
    original_get_db = db_mod.get_db

    def fake_get_db():
        yield session

    db_mod.get_db = fake_get_db
    main_mod.get_db = fake_get_db

    Base.metadata.create_all(bind=connection)
    session.merge(SystemSetting(key="api_token", value="test-token"))
    session.commit()

    yield session

    session.close()
    trans.rollback()
    connection.close()
    engine.dispose()
    db_mod.get_db = original_get_db
    main_mod.get_db = original_get_db


def _make_resident(db, room="T-101", owner="张三"):
    r = Resident(room_number=room, owner_name=owner)
    db.add(r)
    db.commit()
    return r


def _make_vehicle(db, plate, resident, validity="生效", sort_order=1):
    v = Vehicle(
        plate_number=plate,
        vehicle_type="小车",
        sort_order=sort_order,
        validity=validity,
        resident_id=resident.id,
    )
    db.add(v)
    db.commit()
    return v


def test_is_effective_vehicle_filters_history(db_session):
    from app.utils import is_effective_vehicle

    r = _make_resident(db_session)
    v_active = _make_vehicle(db_session, "京A00001", r, validity="生效")
    v_suspended = _make_vehicle(db_session, "京A00002", r, validity="挂起", sort_order=2)
    v_replaced_out = _make_vehicle(db_session, "京A00003", r, validity="换出", sort_order=3)
    v_exited = _make_vehicle(db_session, "京A00004", r, validity="退出", sort_order=4)

    assert is_effective_vehicle(v_active) is True
    assert is_effective_vehicle(v_suspended) is True
    assert is_effective_vehicle(v_replaced_out) is False
    assert is_effective_vehicle(v_exited) is False


def test_count_effective_vehicles_excludes_history(db_session):
    from app.utils import count_effective_vehicles

    r = _make_resident(db_session)
    _make_vehicle(db_session, "京A00001", r, validity="生效")
    _make_vehicle(db_session, "京A00002", r, validity="挂起", sort_order=2)
    _make_vehicle(db_session, "京A00003", r, validity="换出", sort_order=3)
    _make_vehicle(db_session, "京A00004", r, validity="退出", sort_order=4)

    assert count_effective_vehicles(db_session, r.id) == 2


def test_get_vehicle_payment_status_unpaid_registered_returns_expired(db_session):
    """A newly registered vehicle with no payment record defaults to 过期."""
    from app.utils import get_vehicle_payment_status

    r = _make_resident(db_session)
    v_active = _make_vehicle(db_session, "京A00003", r, validity="生效")

    status = get_vehicle_payment_status(v_active, db_session)
    assert status["status"] == "过期"
    assert "已登记" in status["detail"]


def test_garage_vehicle_in_validity_returns_garage_status(db_session):
    from app.utils import get_vehicle_payment_status

    r = _make_resident(db_session, room="T-501")
    v = _make_vehicle(db_session, "京A00040", r)
    v.is_garage = True
    v.garage_number = "G-1"
    v.garage_valid_until = date.today() + timedelta(days=30)
    db_session.commit()

    status = get_vehicle_payment_status(v, db_session)
    assert status["status"] == "车库"


def test_garage_vehicle_without_valid_until_is_long_term_garage(db_session):
    """A garage vehicle with no expiry date must stay 车库 (长期有效),
    not fall through to the unpaid registered -> 过期 branch."""
    from app.utils import get_vehicle_payment_status

    r = _make_resident(db_session, room="T-502")
    v = _make_vehicle(db_session, "京A00041", r)
    v.is_garage = True
    v.garage_number = "会所二楼观堂"
    v.garage_valid_until = None
    db_session.commit()

    status = get_vehicle_payment_status(v, db_session)
    assert status["status"] == "车库"
    assert status["status_end"] is None
    assert "长期有效" in status["detail"]


def test_garage_vehicle_without_number_is_still_garage(db_session):
    from app.utils import get_vehicle_payment_status

    r = _make_resident(db_session, room="T-503")
    v = _make_vehicle(db_session, "京A00042", r)
    v.is_garage = True
    v.garage_number = None
    v.garage_valid_until = None
    db_session.commit()

    status = get_vehicle_payment_status(v, db_session)
    assert status["status"] == "车库"


def test_grace_period_returns_urge_and_overdue_returns_expired(db_session):
    from app.utils import get_vehicle_payment_status

    today = date.today()
    r = _make_resident(db_session, room="T-401")

    v_grace = _make_vehicle(db_session, "京A00030", r, sort_order=1)
    db_session.add(PaymentRecord(
        vehicle_id=v_grace.id,
        period_start=today - timedelta(days=35),
        period_end=today - timedelta(days=5),
        period_type="包月",
        amount=200,
        paid_on=today - timedelta(days=35),
        receipt_date=today - timedelta(days=35),
        receipt_number="T-1",
    ))
    db_session.commit()
    grace_status = get_vehicle_payment_status(v_grace, db_session)
    assert grace_status["status"] == "催缴"
    assert grace_status["status_start"] is not None

    v_overdue = _make_vehicle(db_session, "京A00031", r, sort_order=2)
    db_session.add(PaymentRecord(
        vehicle_id=v_overdue.id,
        period_start=today - timedelta(days=60),
        period_end=today - timedelta(days=30),
        period_type="包月",
        amount=200,
        paid_on=today - timedelta(days=60),
        receipt_date=today - timedelta(days=60),
        receipt_number="T-2",
    ))
    db_session.commit()
    overdue_status = get_vehicle_payment_status(v_overdue, db_session)
    assert overdue_status["status"] == "过期"


# ---- External API endpoint --------------------------------------------------

def _client():
    return TestClient(app)


def test_api_unknown_plate_is_temp(db_session):
    c = _client()
    resp = c.get("/api/vehicle/京Z99999/status", params={"token": "test-token"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["is_registered"] is False
    assert data["payment_status"] == "临时"
    assert data["status_detail"] == "未登记访客车辆"


def test_api_history_plate_reported_unregistered_but_traceable(db_session):
    """After v16 migration, a plate that was replaced out in a previous run
    is no longer in the vehicles table. The external API must report it as
    an unregistered visitor (gate control) rather than leaking the old
    resident binding."""
    c = _client()
    resp = c.get("/api/vehicle/京A00010/status", params={"token": "test-token"})
    assert resp.status_code == 200
    data = resp.json()
    # The caller must treat it as unregistered for gate control.
    assert data["is_registered"] is False
    assert data["payment_status"] == "临时"
    assert data["status_detail"] == "未登记访客车辆"
    # Resident info is no longer exposed for plates that left the system.
    assert data["resident_info"] is None


def test_api_active_plate_reported_registered(db_session):
    r = _make_resident(db_session, room="T-301", owner="王五")
    _make_vehicle(db_session, "京A00020", r, validity="生效")

    c = _client()
    resp = c.get("/api/vehicle/京A00020/status", params={"token": "test-token"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["is_registered"] is True
    assert data["resident_info"]["room_number"] == "T-301"


def test_api_unauthorized_without_token(db_session):
    c = _client()
    resp = c.get("/api/vehicle/京A00020/status")
    assert resp.status_code == 401
    assert resp.json() == {"detail": "unauthorized"}
