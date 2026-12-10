from sqlalchemy import text
from datetime import datetime

from .models import SystemSetting
from .database import SessionLocal

SCHEMA_VERSION = 21

def run_v3(engine):
    """新增收据日期和收据编号字段"""
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(payment_records)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "receipt_date" not in cols:
            conn.execute(text("ALTER TABLE payment_records ADD COLUMN receipt_date DATE"))
        if "receipt_number" not in cols:
            conn.execute(text("ALTER TABLE payment_records ADD COLUMN receipt_number VARCHAR(50)"))
        paid_col = "paid_on" if "paid_on" in cols else "paid_at"
        conn.execute(text(f"UPDATE payment_records SET receipt_date = date({paid_col}) WHERE receipt_date IS NULL"))
        conn.execute(text("UPDATE payment_records SET receipt_number = '' WHERE receipt_number IS NULL"))
        conn.commit()

def run_v4(engine):
    """将 paid_at 字段重命名为 paid_on"""
    with engine.connect() as conn:
        # 先检查 paid_at 列是否存在（兼容新库已有 paid_on）
        cursor = conn.execute(text("PRAGMA table_info(payment_records)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "paid_at" in cols and "paid_on" not in cols:
            conn.execute(text("ALTER TABLE payment_records RENAME COLUMN paid_at TO paid_on"))
            conn.commit()

def run_v6(engine):
    """发票表新增冲销相关字段"""
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(invoices)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "red_invoice_number" not in cols:
            conn.execute(text("ALTER TABLE invoices ADD COLUMN red_invoice_number VARCHAR(100)"))
        if "cancelled_reason" not in cols:
            conn.execute(text("ALTER TABLE invoices ADD COLUMN cancelled_reason TEXT"))
        if "cancelled_at" not in cols:
            conn.execute(text("ALTER TABLE invoices ADD COLUMN cancelled_at DATETIME"))
        conn.commit()

def run_v5(engine):
    """将 paid_on 从 DateTime 转为 Date（去除时间部分）"""
    with engine.connect() as conn:
        cursor = conn.execute(text("SELECT 1 FROM payment_records WHERE paid_on LIKE '%:%' LIMIT 1"))
        needs_convert = cursor.fetchone() is not None
        if not needs_convert:
            return
        conn.execute(text("ALTER TABLE payment_records ADD COLUMN paid_on_new DATE"))
        conn.execute(text("UPDATE payment_records SET paid_on_new = date(paid_on)"))
        conn.execute(text("ALTER TABLE payment_records DROP COLUMN paid_on"))
        conn.execute(text("ALTER TABLE payment_records RENAME COLUMN paid_on_new TO paid_on"))
        conn.commit()

def run_v7(engine):
    """将 period_type 从月/季/年改为包月/包季/包年"""
    with engine.connect() as conn:
        conn.execute(text("UPDATE payment_records SET period_type = '包月' WHERE period_type = '月'"))
        conn.execute(text("UPDATE payment_records SET period_type = '包季' WHERE period_type = '季'"))
        conn.execute(text("UPDATE payment_records SET period_type = '包年' WHERE period_type = '年'"))
        conn.commit()

def run_v8(engine):
    """将发票状态'已冲销'统一更新为'发票已冲销'"""
    with engine.connect() as conn:
        conn.execute(text("UPDATE invoices SET status = '发票已冲销' WHERE status = '已冲销'"))
        conn.commit()

def run_v9(engine):
    """车辆表新增 remark 备注字段"""
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(vehicles)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "remark" not in cols:
            conn.execute(text("ALTER TABLE vehicles ADD COLUMN remark TEXT"))
            conn.commit()

def run_v10(engine):
    """车辆表新增替换字段（replaced_in_at / replaced_out_at / replacement_vehicle_id）"""
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(vehicles)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "replaced_in_at" not in cols:
            conn.execute(text("ALTER TABLE vehicles ADD COLUMN replaced_in_at DATETIME"))
        if "replaced_out_at" not in cols:
            conn.execute(text("ALTER TABLE vehicles ADD COLUMN replaced_out_at DATETIME"))
        if "replacement_vehicle_id" not in cols:
            conn.execute(text("ALTER TABLE vehicles ADD COLUMN replacement_vehicle_id INTEGER"))
        conn.commit()

def run_v11(engine):
    """Resident table gains special-room fields: is_special, status, description."""
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(residents)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "is_special" not in cols:
            conn.execute(text("ALTER TABLE residents ADD COLUMN is_special BOOLEAN NOT NULL DEFAULT 0"))
        if "status" not in cols:
            conn.execute(text("ALTER TABLE residents ADD COLUMN status VARCHAR(10) NOT NULL DEFAULT '有效'"))
        if "description" not in cols:
            conn.execute(text("ALTER TABLE residents ADD COLUMN description TEXT"))
        conn.commit()

def run_v12(engine):
    """Billing strategy management: create billing_strategies table, backfill existing
    fee_tiers / residents rows to the built-in default strategy."""
    from .models import BillingStrategy
    from .database import SessionLocal

    with engine.connect() as conn:
        # 1. Create billing_strategies table if missing.
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS billing_strategies (
                id INTEGER PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                is_default BOOLEAN NOT NULL DEFAULT 0,
                is_active BOOLEAN NOT NULL DEFAULT 1,
                max_vehicles INTEGER NOT NULL DEFAULT 8,
                description TEXT,
                parent_id INTEGER,
                created_by INTEGER,
                created_at DATETIME
            )
        """))
        conn.commit()

    # 2. Ensure one default strategy row exists.
    db = SessionLocal()
    try:
        default = db.query(BillingStrategy).filter_by(is_default=True).first()
        if not default:
            default = BillingStrategy(
                name="小区默认策略",
                version=1,
                is_default=True,
                is_active=True,
                max_vehicles=8,
                description="系统内置默认计费策略，不可删除",
            )
            db.add(default)
            db.commit()
            db.refresh(default)
        default_id = default.id
    finally:
        db.close()

    with engine.connect() as conn:
        # 3. Add strategy_id columns if missing.
        for table in ("fee_tiers", "residents"):
            cursor = conn.execute(text(f"PRAGMA table_info({table})"))
            cols = {row[1] for row in cursor.fetchall()}
            if "strategy_id" not in cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN strategy_id INTEGER"))
                conn.commit()

        # 4. Backfill NULL strategy_id with the default strategy id.
        conn.execute(text(f"UPDATE fee_tiers SET strategy_id = {default_id} WHERE strategy_id IS NULL"))
        conn.execute(text(f"UPDATE residents SET strategy_id = {default_id} WHERE strategy_id IS NULL"))
        conn.commit()

def run_v13(engine):
    """Rename vehicles.status → vehicles.validity and backfill its values.

    Old values (正常/停用) map to new values (生效/挂起). Rely on SQLite
    ALTER TABLE RENAME COLUMN; fall back to ADD COLUMN when the source
    column is already missing.
    """
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(vehicles)"))
        cols = {row[1] for row in cursor.fetchall()}

        if "validity" not in cols and "status" in cols:
            try:
                conn.execute(text("ALTER TABLE vehicles RENAME COLUMN status TO validity"))
            except Exception:
                # Older SQLite without RENAME COLUMN support.
                conn.execute(text("ALTER TABLE vehicles ADD COLUMN validity VARCHAR(10) NOT NULL DEFAULT '生效'"))
                conn.execute(text("UPDATE vehicles SET validity = status"))
        elif "validity" not in cols:
            conn.execute(text("ALTER TABLE vehicles ADD COLUMN validity VARCHAR(10) NOT NULL DEFAULT '生效'"))

        conn.execute(text("UPDATE vehicles SET validity='生效' WHERE validity='正常' OR validity IS NULL"))
        conn.execute(text("UPDATE vehicles SET validity='挂起' WHERE validity='停用'"))
        conn.commit()

def run_v14(engine):
    """Drop users.display_name column (display name is now derived from role).

    Requires SQLite >= 3.35 for ALTER TABLE DROP COLUMN. On older SQLite the
    column cannot be removed, so we blank it out as a fallback; the ORM no
    longer reads or writes it anyway.
    """
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(users)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "display_name" not in cols:
            return
        try:
            conn.execute(text("ALTER TABLE users DROP COLUMN display_name"))
        except Exception:
            conn.execute(text("UPDATE users SET display_name = ''"))
        conn.commit()

def run_v15(engine):
    """User table gains must_change_password flag.

    Accounts created with a random password (or whose password was reset by a
    super admin) get this flag = 1, forcing the owner to change the temporary
    password on first login before any business page becomes accessible.
    """
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(users)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "must_change_password" not in cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT 0"))
        conn.commit()

def run_v16(engine):
    """Physically move history vehicles (validity in 换出/退出) out of vehicles
    into a dedicated vehicle_history table, and release their plate numbers.

    Steps (idempotent):
      1. Create vehicle_history table if missing.
      2. Backfill payment_records.plate_snapshot for payments of history rows.
      3. Snapshot each history vehicle row into vehicle_history.
      4. Delete vehicle_pauses and the history vehicle rows themselves.
    """
    with engine.connect() as conn:
        # 1. Create vehicle_history if missing.
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS vehicle_history (
                id INTEGER PRIMARY KEY,
                resident_id INTEGER,
                plate_number VARCHAR(20) NOT NULL,
                brand VARCHAR(50),
                color VARCHAR(20),
                vehicle_type VARCHAR(20),
                sort_order INTEGER,
                remark TEXT,
                reason VARCHAR(10) NOT NULL,
                replaced_out_at DATETIME NOT NULL,
                replaced_in_at DATETIME,
                replacement_plate VARCHAR(20),
                vehicle_created_at DATETIME,
                created_at DATETIME
            )
        """))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vehicle_history_resident ON vehicle_history(resident_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vehicle_history_plate ON vehicle_history(plate_number)"))
        # This index references replaced_out_at which v17 renames to xx_out_at.
        # If the table already has the v17 layout (e.g. tests run create_all
        # before migrations), skip gracefully - v17 recreates the index.
        try:
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vehicle_history_out ON vehicle_history(replaced_out_at)"))
        except Exception:
            pass

        # 2. Add plate_snapshot column to payment_records if missing.
        cursor = conn.execute(text("PRAGMA table_info(payment_records)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "plate_snapshot" not in cols:
            conn.execute(text("ALTER TABLE payment_records ADD COLUMN plate_snapshot VARCHAR(20)"))

        # 3. Snapshot history vehicles into vehicle_history. Guard against
        #    re-running when the source vehicles rows were already deleted.
        #    Match ANY row that is not currently active (生效/挂起). Legacy
        #    data may carry validity='换出', '退出', or the older '失效'
        #    marker; excluding only active states catches all of them.
        #    Wrapped in try/except: if vehicles already has the v17 layout
        #    (no replaced_in_at/replaced_out_at/replacement_vehicle_id), the
        #    legacy columns are gone and there is nothing to migrate.
        try:
            cursor = conn.execute(text(
                "SELECT id, resident_id, plate_number, brand, color, vehicle_type, sort_order, "
                "remark, validity, replaced_out_at, replaced_in_at, replacement_vehicle_id, created_at "
                "FROM vehicles WHERE validity NOT IN ('生效','挂起')"
            ))
            history_rows = cursor.fetchall()
        except Exception:
            history_rows = []

        for row in history_rows:
            (vid, resident_id, plate_number, brand, color, vehicle_type, sort_order,
             remark, validity, replaced_out_at, replaced_in_at, replacement_vehicle_id, created_at) = row

            # Resolve the replacement plate (the new vehicle that took over).
            replacement_plate = None
            if replacement_vehicle_id:
                cur = conn.execute(text(
                    "SELECT plate_number FROM vehicles WHERE id = :id"
                ), {"id": replacement_vehicle_id})
                r = cur.fetchone()
                if r:
                    replacement_plate = r[0]

            # Backfill payment_records.plate_snapshot for this vehicle.
            conn.execute(text(
                "UPDATE payment_records SET plate_snapshot = :plate WHERE vehicle_id = :vid AND plate_snapshot IS NULL"
            ), {"plate": plate_number, "vid": vid})

            # Reason: a successor vehicle (replacement_plate) means this row
            # was swapped out (换出). Legacy rows marked '失效' or '退出' with
            # no successor are voluntary exits (退出).
            reason = "换出" if replacement_plate else "退出"
            out_at = replaced_out_at or created_at
            # INSERT into vehicle_history. If the table already has the v17
            # layout (xx_out_at, no replaced_in_at), map to the new schema.
            try:
                conn.execute(text("""
                    INSERT INTO vehicle_history
                        (resident_id, plate_number, brand, color, vehicle_type, sort_order,
                         remark, reason, replaced_out_at, replaced_in_at, replacement_plate,
                         vehicle_created_at, created_at)
                    VALUES
                        (:resident_id, :plate_number, :brand, :color, :vehicle_type, :sort_order,
                         :remark, :reason, :replaced_out_at, :replaced_in_at, :replacement_plate,
                         :vehicle_created_at, :created_at)
                """), {
                    "resident_id": resident_id,
                    "plate_number": plate_number,
                    "brand": brand,
                    "color": color,
                    "vehicle_type": vehicle_type,
                    "sort_order": sort_order,
                    "remark": remark,
                    "reason": reason,
                    "replaced_out_at": out_at,
                    "replaced_in_at": replaced_in_at,
                    "replacement_plate": replacement_plate,
                    "vehicle_created_at": created_at,
                    "created_at": datetime.now(),
                })
            except Exception:
                # Fallback for v17 layout: xx_out_at instead of replaced_out_at,
                # no replaced_in_at column.
                conn.execute(text("""
                    INSERT INTO vehicle_history
                        (resident_id, plate_number, brand, color, vehicle_type, sort_order,
                         remark, reason, xx_out_at, replacement_plate,
                         vehicle_created_at, created_at)
                    VALUES
                        (:resident_id, :plate_number, :brand, :color, :vehicle_type, :sort_order,
                         :remark, :reason, :xx_out_at, :replacement_plate,
                         :vehicle_created_at, :created_at)
                """), {
                    "resident_id": resident_id,
                    "plate_number": plate_number,
                    "brand": brand,
                    "color": color,
                    "vehicle_type": vehicle_type,
                    "sort_order": sort_order,
                    "remark": remark,
                    "reason": reason,
                    "xx_out_at": out_at,
                    "replacement_plate": replacement_plate,
                    "vehicle_created_at": created_at,
                    "created_at": datetime.now(),
                })

            # 4. Remove child pauses and the vehicle row itself.
            conn.execute(text("DELETE FROM vehicle_pauses WHERE vehicle_id = :vid"), {"vid": vid})
            conn.execute(text("DELETE FROM vehicles WHERE id = :vid"), {"vid": vid})

        conn.commit()

def run_v17(engine):
    """Rename and slim replacement-related columns.

    vehicles:
      - replaced_in_at  -> xx_in_at
      - drop replaced_out_at (always NULL for active rows)
      - drop replacement_vehicle_id (replaced by original_plate string)
      - add original_plate VARCHAR(20), backfilled from vehicle_history.replacement_plate
    vehicle_history:
      - replaced_out_at -> xx_out_at
      - drop replaced_in_at (redundant; equals the new vehicle's xx_in_at)
    """
    with engine.connect() as conn:
        # ---- vehicles rebuild ----
        cur = conn.execute(text("PRAGMA table_info(vehicles)"))
        vcols = {row[1] for row in cur.fetchall()}
        if "xx_in_at" not in vcols:
            # Drop any leftover staging table from a previous failed run so the
            # CREATE below is not silently skipped.
            conn.execute(text("DROP TABLE IF EXISTS vehicles_new"))
            # Rebuild vehicles table with the new column set.
            conn.execute(text("""
                CREATE TABLE vehicles_new (
                    id INTEGER PRIMARY KEY,
                    plate_number VARCHAR(20) NOT NULL UNIQUE,
                    brand VARCHAR(50),
                    color VARCHAR(20),
                    vehicle_type VARCHAR(20) DEFAULT '小车',
                    sort_order INTEGER NOT NULL DEFAULT 1,
                    validity VARCHAR(10) NOT NULL DEFAULT '生效',
                    resident_id INTEGER,
                    is_garage BOOLEAN,
                    garage_number VARCHAR(50),
                    garage_valid_until DATE,
                    remark TEXT,
                    xx_in_at DATETIME,
                    original_plate VARCHAR(20),
                    created_at DATETIME,
                    updated_at DATETIME
                )
            """))
            # Copy over retained columns, mapping replaced_in_at -> xx_in_at.
            conn.execute(text("""
                INSERT INTO vehicles_new
                    (id, plate_number, brand, color, vehicle_type, sort_order, validity,
                     resident_id, is_garage, garage_number, garage_valid_until, remark,
                     xx_in_at, original_plate, created_at, updated_at)
                SELECT id, plate_number, brand, color, vehicle_type, sort_order, validity,
                       resident_id, is_garage, garage_number, garage_valid_until, remark,
                       replaced_in_at, NULL, created_at, updated_at
                FROM vehicles
            """))
            conn.execute(text("DROP TABLE vehicles"))
            conn.execute(text("ALTER TABLE vehicles_new RENAME TO vehicles"))

        # ---- vehicle_history rebuild (do this BEFORE backfill so the
        # backfill below can reference xx_out_at regardless of run order) ----
        cur = conn.execute(text("PRAGMA table_info(vehicle_history)"))
        hcols = {row[1] for row in cur.fetchall()}
        if "xx_out_at" not in hcols:
            conn.execute(text("DROP TABLE IF EXISTS vehicle_history_new"))
            conn.execute(text("""
                CREATE TABLE vehicle_history_new (
                    id INTEGER PRIMARY KEY,
                    resident_id INTEGER,
                    plate_number VARCHAR(20) NOT NULL,
                    brand VARCHAR(50),
                    color VARCHAR(20),
                    vehicle_type VARCHAR(20),
                    sort_order INTEGER,
                    remark TEXT,
                    reason VARCHAR(10) NOT NULL,
                    xx_out_at DATETIME NOT NULL,
                    replacement_plate VARCHAR(20),
                    vehicle_created_at DATETIME,
                    created_at DATETIME
                )
            """))
            conn.execute(text("""
                INSERT INTO vehicle_history_new
                    (id, resident_id, plate_number, brand, color, vehicle_type, sort_order,
                     remark, reason, xx_out_at, replacement_plate, vehicle_created_at, created_at)
                SELECT id, resident_id, plate_number, brand, color, vehicle_type, sort_order,
                       remark, reason, replaced_out_at, replacement_plate, vehicle_created_at, created_at
                FROM vehicle_history
            """))
            conn.execute(text("DROP TABLE vehicle_history"))
            conn.execute(text("ALTER TABLE vehicle_history_new RENAME TO vehicle_history"))

        # Backfill original_plate: for each active vehicle that took over a
        # slot, look up the history row whose replacement_plate matches its
        # plate_number, and copy that history row's plate_number.
        conn.execute(text("""
            UPDATE vehicles
            SET original_plate = (
                SELECT h.plate_number
                FROM vehicle_history h
                WHERE h.replacement_plate = vehicles.plate_number
                ORDER BY h.xx_out_at DESC
                LIMIT 1
            )
            WHERE original_plate IS NULL
              AND plate_number IN (SELECT replacement_plate FROM vehicle_history WHERE replacement_plate IS NOT NULL)
        """))

        # Rebuild indexes on vehicle_history.
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vehicle_history_resident ON vehicle_history(resident_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vehicle_history_plate ON vehicle_history(plate_number)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vehicle_history_out ON vehicle_history(xx_out_at)"))

        conn.commit()

def run_v18(engine):
    """Drop legacy replacement columns from vehicles: replaced_in_at,
    replaced_out_at, replacement_vehicle_id.

    v17 renamed/replaced these columns but SQLite's table-rebuild sometimes
    leaves the old columns appended to the new table definition. This
    migration rebuilds vehicles a second time, copying only the canonical
    column set, so the legacy columns are physically removed.
    """
    with engine.connect() as conn:
        cur = conn.execute(text("PRAGMA table_info(vehicles)"))
        vcols = {row[1] for row in cur.fetchall()}
        legacy = {"replaced_in_at", "replaced_out_at", "replacement_vehicle_id"}

        # Only rebuild if at least one legacy column still exists.
        if not legacy.intersection(vcols):
            return

        conn.execute(text("DROP TABLE IF EXISTS vehicles_clean"))
        conn.execute(text("""
            CREATE TABLE vehicles_clean (
                id INTEGER PRIMARY KEY,
                plate_number VARCHAR(20) NOT NULL UNIQUE,
                brand VARCHAR(50),
                color VARCHAR(20),
                vehicle_type VARCHAR(20) DEFAULT '小车',
                sort_order INTEGER NOT NULL DEFAULT 1,
                validity VARCHAR(10) NOT NULL DEFAULT '生效',
                resident_id INTEGER,
                is_garage BOOLEAN,
                garage_number VARCHAR(50),
                garage_valid_until DATE,
                remark TEXT,
                xx_in_at DATETIME,
                original_plate VARCHAR(20),
                created_at DATETIME,
                updated_at DATETIME
            )
        """))
        # Copy only the canonical columns; legacy columns are silently dropped.
        conn.execute(text("""
            INSERT INTO vehicles_clean
                (id, plate_number, brand, color, vehicle_type, sort_order, validity,
                 resident_id, is_garage, garage_number, garage_valid_until, remark,
                 xx_in_at, original_plate, created_at, updated_at)
            SELECT id, plate_number, brand, color, vehicle_type, sort_order, validity,
                   resident_id, is_garage, garage_number, garage_valid_until, remark,
                   xx_in_at, original_plate, created_at, updated_at
            FROM vehicles
        """))
        conn.execute(text("DROP TABLE vehicles"))
        conn.execute(text("ALTER TABLE vehicles_clean RENAME TO vehicles"))
        conn.commit()

def run_v19(engine):
    """Add stable ID-snapshot columns so archived payments can be attributed
    without relying on plate_number (which may appear in multiple history
    rows for different residents).

    Adds:
      - payment_records.original_vehicle_id   (the vehicles.id that was deleted)
      - payment_records.original_resident_id (that vehicle's resident_id)
      - vehicle_history.original_vehicle_id  (the vehicles.id that was archived)

    Backfill is best-effort / approximate for pre-existing archived rows:
    when original_vehicle_id cannot be derived we fall back to the latest
    vehicle_history row matching plate_snapshot (the same heuristic the code
    used before this migration). New archives going forward write the exact
    ids directly.
    """
    with engine.connect() as conn:
        # 1. payment_records columns.
        cursor = conn.execute(text("PRAGMA table_info(payment_records)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "original_vehicle_id" not in cols:
            conn.execute(text("ALTER TABLE payment_records ADD COLUMN original_vehicle_id INTEGER"))
        if "original_resident_id" not in cols:
            conn.execute(text("ALTER TABLE payment_records ADD COLUMN original_resident_id INTEGER"))

        # 2. vehicle_history column.
        cursor = conn.execute(text("PRAGMA table_info(vehicle_history)"))
        hcols = {row[1] for row in cursor.fetchall()}
        if "original_vehicle_id" not in hcols:
            conn.execute(text("ALTER TABLE vehicle_history ADD COLUMN original_vehicle_id INTEGER"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vehicle_history_orig_veh ON vehicle_history(original_vehicle_id)"))

        # 3. Best-effort backfill for already-archived payment rows.
        #    Match each orphan payment (plate_snapshot set, original_resident_id
        #    not yet filled) to the LATEST vehicle_history row with the same
        #    plate_number, and copy that row's resident_id. This is the same
        #    heuristic the code used before v19; it is approximate for legacy
        #    rows when the same plate was archived multiple times across
        #    different residents. New archives going forward write exact ids.
        conn.execute(text("""
            UPDATE payment_records
            SET original_resident_id = (
                SELECT h.resident_id
                FROM vehicle_history h
                WHERE h.plate_number = payment_records.plate_snapshot
                ORDER BY h.xx_out_at DESC
                LIMIT 1
            )
            WHERE original_resident_id IS NULL
              AND plate_snapshot IS NOT NULL
        """))

        conn.commit()

def run_v20(engine):
    """Rebuild vehicles and residents as INTEGER PRIMARY KEY AUTOINCREMENT.

    SQLite's plain INTEGER PRIMARY KEY reuses the largest+1 freed id. We
    snapshot vehicle/resident ids onto archived payment_records and
    vehicle_history rows; id reuse would make orphaned archived payments
    silently re-attach to brand-new rows. AUTOINCREMENT guarantees ids are
    monotonically increasing and never reused.

    Rebuild preserves original ids (INSERT ... SELECT *), so all FK
    references (payment_records.vehicle_id, vehicle_pauses.vehicle_id, etc.)
    keep working. Idempotent: no-op when the table already has AUTOINCREMENT.
    """
    with engine.connect() as conn:
        def _has_autoincrement(table):
            row = conn.execute(text(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"
            ), {"t": table}).fetchone()
            return bool(row and "AUTOINCREMENT" in (row[0] or "").upper())

        # ---- vehicles ----
        if not _has_autoincrement("vehicles"):
            conn.execute(text("DROP TABLE IF EXISTS vehicles_auto"))
            conn.execute(text("""
                CREATE TABLE vehicles_auto (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plate_number VARCHAR(20) NOT NULL UNIQUE,
                    brand VARCHAR(50),
                    color VARCHAR(20),
                    vehicle_type VARCHAR(20) DEFAULT '小车',
                    sort_order INTEGER NOT NULL DEFAULT 1,
                    validity VARCHAR(10) NOT NULL DEFAULT '生效',
                    resident_id INTEGER,
                    is_garage BOOLEAN,
                    garage_number VARCHAR(50),
                    garage_valid_until DATE,
                    remark TEXT,
                    xx_in_at DATETIME,
                    original_plate VARCHAR(20),
                    created_at DATETIME,
                    updated_at DATETIME
                )
            """))
            conn.execute(text("""
                INSERT INTO vehicles_auto
                    (id, plate_number, brand, color, vehicle_type, sort_order, validity,
                     resident_id, is_garage, garage_number, garage_valid_until, remark,
                     xx_in_at, original_plate, created_at, updated_at)
                SELECT id, plate_number, brand, color, vehicle_type, sort_order, validity,
                       resident_id, is_garage, garage_number, garage_valid_until, remark,
                       xx_in_at, original_plate, created_at, updated_at
                FROM vehicles
            """))
            conn.execute(text("DROP TABLE vehicles"))
            conn.execute(text("ALTER TABLE vehicles_auto RENAME TO vehicles"))
            # SQLite does not update sqlite_sequence on RENAME; reset it
            # explicitly so the next autoincrement id starts above the max
            # id we just copied over (otherwise the next insert could reuse 1
            # and collide with preserved rows). INSERT OR REPLACE keeps this
            # compatible with SQLite versions lacking ON CONFLICT.
            conn.execute(text("""
                INSERT OR REPLACE INTO sqlite_sequence(name, seq)
                SELECT 'vehicles', MAX(id) FROM vehicles
            """))

        # ---- residents ----
        if not _has_autoincrement("residents"):
            conn.execute(text("DROP TABLE IF EXISTS residents_auto"))
            conn.execute(text("""
                CREATE TABLE residents_auto (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_number VARCHAR(50) NOT NULL UNIQUE,
                    owner_name VARCHAR(100) NOT NULL,
                    phone VARCHAR(20),
                    remark TEXT,
                    is_special BOOLEAN NOT NULL DEFAULT 0,
                    status VARCHAR(10) NOT NULL DEFAULT '有效',
                    description TEXT,
                    strategy_id INTEGER,
                    created_at DATETIME,
                    updated_at DATETIME
                )
            """))
            conn.execute(text("""
                INSERT INTO residents_auto
                    (id, room_number, owner_name, phone, remark, is_special, status,
                     description, strategy_id, created_at, updated_at)
                SELECT id, room_number, owner_name, phone, remark, is_special, status,
                       description, strategy_id, created_at, updated_at
                FROM residents
            """))
            conn.execute(text("DROP TABLE residents"))
            conn.execute(text("ALTER TABLE residents_auto RENAME TO residents"))
            conn.execute(text("""
                INSERT OR REPLACE INTO sqlite_sequence(name, seq)
                SELECT 'residents', MAX(id) FROM residents
            """))

        conn.commit()

def run_v21(engine):
    """Add inherited_paid_to / inherited_pause_end to vehicles.

    These columns snapshot the replaced-out vehicle's current contract end
    and active pause end at the moment of 换入. The new vehicle row has no
    own PaymentRecord yet, so get_vehicle_payment_status falls back to these
    fields instead of reporting "未缴费".
    """
    with engine.connect() as conn:
        cursor = conn.execute(text("PRAGMA table_info(vehicles)"))
        cols = {row[1] for row in cursor.fetchall()}
        if "inherited_paid_to" not in cols:
            conn.execute(text("ALTER TABLE vehicles ADD COLUMN inherited_paid_to DATE"))
        if "inherited_pause_end" not in cols:
            conn.execute(text("ALTER TABLE vehicles ADD COLUMN inherited_pause_end DATE"))
        conn.commit()

MIGRATIONS = {
    3: ("新增 receipt_date 和 receipt_number 字段", run_v3),
    4: ("将 paid_at 重命名为 paid_on", run_v4),
    5: ("将 paid_on 从 DateTime 转为 Date", run_v5),
    6: ("发票表新增冲销相关字段", run_v6),
    7: ("将 period_type 从月/季/年改为包月/包季/包年", run_v7),
    8: ("将发票状态'已冲销'统一更新为'发票已冲销'", run_v8),
    9: ("车辆表新增 remark 备注字段", run_v9),
    10: ("车辆表新增替换字段", run_v10),
    11: ("住户表新增特殊户号字段", run_v11),
    12: ("计费策略管理（billing_strategies 表 + 回填 strategy_id）", run_v12),
    13: ("vehicles.status 改名 vehicles.validity 并回填取值", run_v13),
    14: ("移除 users.display_name 列（显示名由角色决定）", run_v14),
    15: ("users 表新增 must_change_password 标记（临时密码强制首登改密）", run_v15),
    16: ("历史车辆物理迁出到 vehicle_history 表", run_v16),
    17: ("替换字段重命名：xx_in_at / xx_out_at / original_plate", run_v17),
    18: ("删除 vehicles 表残留的 replaced_in_at/replaced_out_at/replacement_vehicle_id", run_v18),
    19: ("payment_records / vehicle_history 增加稳定 ID 快照列（original_vehicle_id/original_resident_id）", run_v19),
    20: ("vehicles / residents 表重建为 AUTOINCREMENT，避免 id 复用陷阱", run_v20),
    21: ("vehicles 表新增 inherited_paid_to / inherited_pause_end，支持换入时状态继承", run_v21),
}

def get_current_version(db):
    setting = db.query(SystemSetting).filter_by(key='db_schema_version').first()
    if setting:
        return int(setting.value)
    return 0

def set_current_version(db, version):
    setting = db.query(SystemSetting).filter_by(key='db_schema_version').first()
    if setting:
        setting.value = str(version)
    else:
        db.add(SystemSetting(key='db_schema_version', value=str(version)))
    db.commit()

def run_migrations(engine):
    db = SessionLocal()
    try:
        current = get_current_version(db)

        # Always sweep from v=1 up to SCHEMA_VERSION. Each run_vX function is
        # idempotent internally (PRAGMA checks for ADD COLUMN, WHERE guards on
        # UPDATEs, etc.) so repeated runs are safe and let us heal scenarios
        # where db_schema_version drifted ahead of the actual table structure.
        for v in range(1, SCHEMA_VERSION + 1):
            if v in MIGRATIONS:
                desc, fn = MIGRATIONS[v]
                print(f"[迁移] 检查 v{v}: {desc}")
                fn(engine)
            set_current_version(db, v)

        # Force-align the version marker so any lagging marker catches up.
        set_current_version(db, SCHEMA_VERSION)
        print(f"[迁移] schema 已校验并对齐至 v{SCHEMA_VERSION}")
    finally:
        db.close()