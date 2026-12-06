from sqlalchemy import text

from .models import SystemSetting
from .database import SessionLocal

SCHEMA_VERSION = 15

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