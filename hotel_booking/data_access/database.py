"""SQLite 数据库连接管理、表结构初始化与事务并发控制模块。"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading
from typing import Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    account_type TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    staff_role TEXT,
    hotel_id INTEGER,
    status TEXT NOT NULL DEFAULT '启用',
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_accounts_phone ON accounts(phone);
CREATE INDEX IF NOT EXISTS idx_accounts_hotel ON accounts(hotel_id);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
);

CREATE TABLE IF NOT EXISTS hotels (
    hotel_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    address TEXT NOT NULL,
    star_rating INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT '待审核',
    phone TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    contact_name TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    reject_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_hotels_city_status ON hotels(city, status);

CREATE TABLE IF NOT EXISTS room_types (
    room_type_id INTEGER PRIMARY KEY AUTOINCREMENT,
    hotel_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    bed_type TEXT NOT NULL,
    max_occupancy INTEGER NOT NULL,
    total_rooms INTEGER NOT NULL,
    area_sqm INTEGER NOT NULL DEFAULT 30,
    breakfast_included INTEGER NOT NULL DEFAULT 0,
    base_price TEXT NOT NULL DEFAULT '399.00',
    FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id)
);

CREATE INDEX IF NOT EXISTS idx_room_types_hotel ON room_types(hotel_id);

CREATE TABLE IF NOT EXISTS rooms (
    room_id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_type_id INTEGER NOT NULL,
    hotel_id INTEGER NOT NULL,
    room_number TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '空闲',
    maintenance_end_date TEXT,
    UNIQUE(hotel_id, room_number),
    FOREIGN KEY (room_type_id) REFERENCES room_types(room_type_id),
    FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id)
);

CREATE INDEX IF NOT EXISTS idx_rooms_type_status ON rooms(room_type_id, status);

CREATE TABLE IF NOT EXISTS room_maintenance_deductions (
    deduction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL,
    room_type_id INTEGER NOT NULL,
    inv_date TEXT NOT NULL,
    UNIQUE(room_id, inv_date),
    FOREIGN KEY (room_id) REFERENCES rooms(room_id),
    FOREIGN KEY (room_type_id) REFERENCES room_types(room_type_id)
);

CREATE TABLE IF NOT EXISTS daily_inventories (
    inventory_id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_type_id INTEGER NOT NULL,
    inv_date TEXT NOT NULL,
    available_count INTEGER NOT NULL,
    sold_count INTEGER NOT NULL DEFAULT 0,
    price TEXT NOT NULL,
    is_stopped INTEGER NOT NULL DEFAULT 0,
    UNIQUE(room_type_id, inv_date),
    CHECK(available_count >= 0),
    CHECK(sold_count >= 0),
    CHECK(sold_count <= available_count),
    FOREIGN KEY (room_type_id) REFERENCES room_types(room_type_id)
);

CREATE INDEX IF NOT EXISTS idx_daily_inv_type_date
    ON daily_inventories(room_type_id, inv_date);

CREATE TABLE IF NOT EXISTS closure_records (
    closure_id INTEGER PRIMARY KEY AUTOINCREMENT,
    hotel_id INTEGER NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id)
);

CREATE INDEX IF NOT EXISTS idx_closures_hotel ON closure_records(hotel_id);

CREATE TABLE IF NOT EXISTS orders (
    order_no TEXT PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    hotel_id INTEGER NOT NULL,
    room_type_id INTEGER NOT NULL,
    check_in_date TEXT NOT NULL,
    check_out_date TEXT NOT NULL,
    room_count INTEGER NOT NULL,
    adults_per_room INTEGER NOT NULL,
    children_per_room INTEGER NOT NULL,
    guest_name TEXT NOT NULL,
    guest_phone TEXT NOT NULL,
    total_amount TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '待确认',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    actual_check_out_date TEXT,
    assigned_rooms_json TEXT NOT NULL DEFAULT '[]',
    cancel_reason TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT UNIQUE,
    FOREIGN KEY (customer_id) REFERENCES accounts(account_id),
    FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id),
    FOREIGN KEY (room_type_id) REFERENCES room_types(room_type_id)
);

CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_hotel_status ON orders(hotel_id, status);
CREATE INDEX IF NOT EXISTS idx_orders_status_dates ON orders(status, check_in_date);

CREATE TABLE IF NOT EXISTS order_nights (
    night_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT NOT NULL,
    stay_date TEXT NOT NULL,
    room_count INTEGER NOT NULL,
    unit_price TEXT NOT NULL,
    UNIQUE(order_no, stay_date),
    FOREIGN KEY (order_no) REFERENCES orders(order_no)
);

CREATE INDEX IF NOT EXISTS idx_order_nights_order ON order_nights(order_no);

CREATE TABLE IF NOT EXISTS modify_requests (
    request_id INTEGER PRIMARY KEY AUTOINCREMENT,
    hotel_id INTEGER NOT NULL,
    room_type_id INTEGER NOT NULL,
    applicant_id INTEGER NOT NULL,
    order_no TEXT,
    request_type TEXT NOT NULL,
    target_start_date TEXT NOT NULL,
    target_end_date TEXT NOT NULL,
    proposed_price TEXT,
    proposed_available INTEGER,
    content TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT '待审核',
    reviewer_id INTEGER,
    review_comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    reviewed_at TEXT,
    FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id),
    FOREIGN KEY (room_type_id) REFERENCES room_types(room_type_id),
    FOREIGN KEY (applicant_id) REFERENCES accounts(account_id)
);

CREATE TABLE IF NOT EXISTS messages (
    message_id INTEGER PRIMARY KEY AUTOINCREMENT,
    receiver_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    related_order_no TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (receiver_id) REFERENCES accounts(account_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_receiver ON messages(receiver_id, is_read);

CREATE TABLE IF NOT EXISTS operation_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_id INTEGER,
    operator_role TEXT NOT NULL,
    hotel_id INTEGER,
    operation_type TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    before_value TEXT NOT NULL DEFAULT '',
    after_value TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_logs_hotel_time ON operation_logs(hotel_id, created_at);

CREATE TRIGGER IF NOT EXISTS prevent_operation_logs_update
BEFORE UPDATE ON operation_logs
BEGIN
    SELECT RAISE(ABORT, '操作记录不可修改');
END;

CREATE TRIGGER IF NOT EXISTS prevent_operation_logs_delete
BEFORE DELETE ON operation_logs
BEGIN
    SELECT RAISE(ABORT, '操作记录不可删除');
END;
"""


class DatabaseManager:
    """管理 SQLite 连接、表结构、显式事务与写并发串行化。"""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self._is_memory = self.db_path == ":memory:"
        self._write_lock = threading.RLock()
        self._local = threading.local()
        self._shared_memory_conn: sqlite3.Connection | None = None
        self._all_connections: list[sqlite3.Connection] = []
        self._conn_registry_lock = threading.Lock()
        self.init_schema()

    def _create_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        if not self._is_memory:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
        with self._conn_registry_lock:
            self._all_connections.append(conn)
        return conn

    def get_connection(self) -> sqlite3.Connection:
        """获取当前线程的数据库连接（内存库复用共享连接）。"""
        if self._is_memory:
            if self._shared_memory_conn is None:
                self._shared_memory_conn = self._create_connection()
            return self._shared_memory_conn

        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._create_connection()
            self._local.conn = conn
        return conn

    def init_schema(self) -> None:
        """初始化所有数据表、索引及操作日志不可变触发器。"""
        with self._write_lock:
            conn = self.get_connection()
            conn.executescript(SCHEMA_SQL)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """开启支持嵌套的原子写事务（BEGIN IMMEDIATE），异常自动回滚。"""
        with self._write_lock:
            conn = self.get_connection()
            depth: int = getattr(self._local, "tx_depth", 0)
            if depth == 0:
                conn.execute("BEGIN IMMEDIATE;")
            else:
                conn.execute(f"SAVEPOINT sp_{depth};")
            self._local.tx_depth = depth + 1
            try:
                yield conn
            except Exception:
                self._local.tx_depth = depth
                if depth == 0:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                else:
                    conn.execute(f"ROLLBACK TO SAVEPOINT sp_{depth};")
                    conn.execute(f"RELEASE SAVEPOINT sp_{depth};")
                raise
            else:
                self._local.tx_depth = depth
                if depth == 0:
                    if conn.in_transaction:
                        conn.execute("COMMIT;")
                else:
                    conn.execute(f"RELEASE SAVEPOINT sp_{depth};")

    def close(self) -> None:
        """关闭所有已创建的数据库连接。"""
        with self._conn_registry_lock:
            for conn in self._all_connections:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._all_connections.clear()
            self._shared_memory_conn = None
        if hasattr(self._local, "conn"):
            delattr(self._local, "conn")
