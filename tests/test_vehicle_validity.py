"""Tests for vehicle validity (生效/挂起/换出/退出) and the external
/api/vehicle/{plate}/status endpoint behavior under each case.

Run from the project root:
    python -m pytest tests/test_vehicle_validity.py -q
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
from app.models import Resident, Vehicle, SystemSetting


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


def test_get_vehicle_payment_status_history_returns_temp(db_session):
    from app.utils import get_vehicle_payment_status

    r = _make_resident(db_session)
    v_out = _make_vehicle(db_session, "京A00003", r, validity="换出")
    v_exit = _make_vehicle(db_session, "京A00004", r, validity="退出", sort_order=2)

    out_status = get_vehicle_payment_status(v_out, db_session)
    exit_status = get_vehicle_payment_status(v_exit, db_session)

    assert out_status["status"] == "临时"
    assert out_status["detail"] == "已换出合约"
    assert exit_status["status"] == "临时"
    assert exit_status["detail"] == "已退出合约"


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
    r = _make_resident(db_session, room="T-201", owner="李四")
    _make_vehicle(db_session, "京A00010", r, validity="换出")

    c = _client()
    resp = c.get("/api/vehicle/京A00010/status", params={"token": "test-token"})
    assert resp.status_code == 200
    data = resp.json()
    # The caller must treat it as unregistered for gate control.
    assert data["is_registered"] is False
    assert data["payment_status"] == "临时"
    assert data["status_detail"] == "已换出合约"
    # But the original resident is still exposed for traceability.
    assert data["resident_info"]["room_number"] == "T-201"
    assert data["resident_info"]["owner_name"] == "李四"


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
