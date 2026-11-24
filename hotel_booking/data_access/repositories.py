"""各领域对象的数据仓储类实现，隔离 SQL 与事务细节。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import json
import sqlite3
from typing import Iterable

from hotel_booking.config import format_dt, parse_date, parse_dt
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.domain.account import (
    Account,
    Customer,
    Manager,
    PlatformAdmin,
    Receptionist,
    Staff,
)
from hotel_booking.domain.audit import Message, OperationLog
from hotel_booking.domain.enums import (
    AccountStatus,
    HotelStatus,
    OrderStatus,
    ReviewStatus,
    RoomStatus,
    StaffRole,
)
from hotel_booking.domain.hotel import (
    ClosureRecord,
    DailyInventory,
    Hotel,
    Room,
    RoomType,
)
from hotel_booking.domain.order import ModifyRequest, Order, OrderNight


class AccountRepository:
    """账号仓储（Account / Customer / Manager / Receptionist / PlatformAdmin）。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_account(row: sqlite3.Row) -> Account:
        status = AccountStatus(row["status"])
        locked_until = parse_dt(row["locked_until"])
        created_at = parse_dt(row["created_at"])
        account_type = row["account_type"]

        common = {
            "account_id": row["account_id"],
            "username": row["username"],
            "password_hash": row["password_hash"],
            "status": status,
            "failed_login_attempts": row["failed_login_attempts"],
            "locked_until": locked_until,
            "created_at": created_at,
        }
        if account_type == "CUSTOMER":
            return Customer(**common, name=row["name"], phone=row["phone"])
        if account_type == "MANAGER":
            return Manager(
                **common,
                name=row["name"],
                phone=row["phone"],
                role=StaffRole.MANAGER,
                hotel_id=row["hotel_id"],
            )
        if account_type == "RECEPTIONIST":
            return Receptionist(
                **common,
                name=row["name"],
                phone=row["phone"],
                role=StaffRole.RECEPTIONIST,
                hotel_id=row["hotel_id"],
            )
        return PlatformAdmin(**common, name=row["name"])

    def create(self, account: Account) -> Account:
        """插入新账号并返回带主键的领域对象。"""
        name = getattr(account, "name", "")
        phone = getattr(account, "phone", "")
        staff_role = account.role.value if isinstance(account, Staff) else None
        hotel_id = account.hotel_id if isinstance(account, Staff) else None
        created_str = format_dt(account.created_at) or ""

        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO accounts (
                    username, password_hash, account_type, name, phone,
                    staff_role, hotel_id, status, failed_login_attempts,
                    locked_until, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account.username,
                    account.password_hash,
                    account.account_type,
                    name,
                    phone,
                    staff_role,
                    hotel_id,
                    account.status.value,
                    account.failed_login_attempts,
                    format_dt(account.locked_until),
                    created_str,
                ),
            )
            account.account_id = cursor.lastrowid
        return account

    def get_by_id(self, account_id: int) -> Account | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        return self._row_to_account(row) if row else None

    def get_by_username(self, username: str) -> Account | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM accounts WHERE username = ?", (username,)
        ).fetchone()
        return self._row_to_account(row) if row else None

    def get_by_phone(self, phone: str) -> Account | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM accounts WHERE phone = ? AND phone != ''", (phone,)
        ).fetchone()
        return self._row_to_account(row) if row else None

    def update_security_state(self, account: Account) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE accounts
                SET status = ?, failed_login_attempts = ?, locked_until = ?
                WHERE account_id = ?
                """,
                (
                    account.status.value,
                    account.failed_login_attempts,
                    format_dt(account.locked_until),
                    account.account_id,
                ),
            )

    def list_by_hotel(self, hotel_id: int) -> list[Staff]:
        conn = self._db.get_connection()
        rows = conn.execute(
            """
            SELECT * FROM accounts
            WHERE hotel_id = ? AND account_type IN ('MANAGER', 'RECEPTIONIST')
            ORDER BY account_id ASC
            """,
            (hotel_id,),
        ).fetchall()
        result: list[Staff] = []
        for row in rows:
            acc = self._row_to_account(row)
            if isinstance(acc, Staff):
                result.append(acc)
        return result

    def list_admins(self) -> list[PlatformAdmin]:
        conn = self._db.get_connection()
        rows = conn.execute(
            "SELECT * FROM accounts WHERE account_type = 'PLATFORM_ADMIN' ORDER BY account_id ASC"
        ).fetchall()
        admins: list[PlatformAdmin] = []
        for row in rows:
            acc = self._row_to_account(row)
            if isinstance(acc, PlatformAdmin):
                admins.append(acc)
        return admins

    def list_all(
        self,
        *,
        account_type: str | None = None,
        status: AccountStatus | None = None,
        hotel_id: int | None = None,
    ) -> list[Account]:
        clauses: list[str] = []
        params: list[object] = []
        if account_type:
            clauses.append("account_type = ?")
            params.append(account_type)
        if status:
            clauses.append("status = ?")
            params.append(status.value)
        if hotel_id is not None:
            clauses.append("hotel_id = ?")
            params.append(hotel_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._db.get_connection()
        rows = conn.execute(
            f"SELECT * FROM accounts {where_sql} ORDER BY account_id ASC",
            params,
        ).fetchall()
        return [self._row_to_account(row) for row in rows]


class SessionRepository:
    """登录会话 Token 仓储。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def create(
        self, token: str, account_id: int, expires_at: datetime, created_at: datetime
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO sessions (token, account_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (token, account_id, format_dt(expires_at), format_dt(created_at)),
            )

    def get(self, token: str) -> tuple[int, datetime] | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT account_id, expires_at FROM sessions WHERE token = ?", (token,)
        ).fetchone()
        if not row:
            return None
        expires = parse_dt(row["expires_at"])
        if expires is None:
            return None
        return int(row["account_id"]), expires

    def delete(self, token: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

    def delete_for_account(self, account_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE account_id = ?", (account_id,))


class HotelRepository:
    """酒店、房型、物理房间与停业记录仓储。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_hotel(row: sqlite3.Row) -> Hotel:
        return Hotel(
            hotel_id=row["hotel_id"],
            name=row["name"],
            city=row["city"],
            address=row["address"],
            star_rating=row["star_rating"],
            status=HotelStatus(row["status"]),
            phone=row["phone"],
            description=row["description"],
            image_url=row["image_url"],
            contact_name=row["contact_name"],
            contact_phone=row["contact_phone"],
            reject_reason=row["reject_reason"],
            created_at=parse_dt(row["created_at"]),
        )

    @staticmethod
    def _row_to_room_type(row: sqlite3.Row) -> RoomType:
        return RoomType(
            room_type_id=row["room_type_id"],
            hotel_id=row["hotel_id"],
            name=row["name"],
            bed_type=row["bed_type"],
            max_occupancy=row["max_occupancy"],
            total_rooms=row["total_rooms"],
            area_sqm=row["area_sqm"],
            breakfast_included=bool(row["breakfast_included"]),
            base_price=Decimal(row["base_price"]),
        )

    @staticmethod
    def _row_to_room(row: sqlite3.Row) -> Room:
        end_str = row["maintenance_end_date"]
        return Room(
            room_id=row["room_id"],
            room_type_id=row["room_type_id"],
            hotel_id=row["hotel_id"],
            room_number=row["room_number"],
            status=RoomStatus(row["status"]),
            maintenance_end_date=parse_date(end_str) if end_str else None,
        )

    @staticmethod
    def _row_to_closure(row: sqlite3.Row) -> ClosureRecord:
        created = parse_dt(row["created_at"])
        assert created is not None
        return ClosureRecord(
            closure_id=row["closure_id"],
            hotel_id=row["hotel_id"],
            start_date=parse_date(row["start_date"]),
            end_date=parse_date(row["end_date"]),
            reason=row["reason"],
            created_at=created,
        )

    def create_hotel(self, hotel: Hotel) -> Hotel:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO hotels (
                    name, city, address, star_rating, status, phone,
                    description, image_url, contact_name, contact_phone,
                    reject_reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hotel.name,
                    hotel.city,
                    hotel.address,
                    hotel.star_rating,
                    hotel.status.value,
                    hotel.phone,
                    hotel.description,
                    hotel.image_url,
                    hotel.contact_name,
                    hotel.contact_phone,
                    hotel.reject_reason,
                    format_dt(hotel.created_at) or "",
                ),
            )
            hotel.hotel_id = cursor.lastrowid
        return hotel

    def update_hotel(self, hotel: Hotel) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE hotels
                SET name = ?, city = ?, address = ?, star_rating = ?,
                    status = ?, phone = ?, description = ?, image_url = ?,
                    contact_name = ?, contact_phone = ?, reject_reason = ?
                WHERE hotel_id = ?
                """,
                (
                    hotel.name,
                    hotel.city,
                    hotel.address,
                    hotel.star_rating,
                    hotel.status.value,
                    hotel.phone,
                    hotel.description,
                    hotel.image_url,
                    hotel.contact_name,
                    hotel.contact_phone,
                    hotel.reject_reason,
                    hotel.hotel_id,
                ),
            )

    def get_hotel(self, hotel_id: int) -> Hotel | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM hotels WHERE hotel_id = ?", (hotel_id,)
        ).fetchone()
        if not row:
            return None
        hotel = self._row_to_hotel(row)
        hotel.closures = self.list_closures(hotel_id)
        return hotel

    def list_hotels(
        self,
        *,
        city: str | None = None,
        status: HotelStatus | None = None,
    ) -> list[Hotel]:
        clauses: list[str] = []
        params: list[object] = []
        if city:
            clauses.append("city = ?")
            params.append(city)
        if status:
            clauses.append("status = ?")
            params.append(status.value)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._db.get_connection()
        rows = conn.execute(
            f"SELECT * FROM hotels {where_sql} ORDER BY hotel_id ASC",
            params,
        ).fetchall()
        hotels = [self._row_to_hotel(row) for row in rows]
        for hotel in hotels:
            assert hotel.hotel_id is not None
            hotel.closures = self.list_closures(hotel.hotel_id)
        return hotels

    def create_room_type(self, room_type: RoomType) -> RoomType:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO room_types (
                    hotel_id, name, bed_type, max_occupancy, total_rooms,
                    area_sqm, breakfast_included, base_price
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    room_type.hotel_id,
                    room_type.name,
                    room_type.bed_type,
                    room_type.max_occupancy,
                    room_type.total_rooms,
                    room_type.area_sqm,
                    1 if room_type.breakfast_included else 0,
                    str(room_type.base_price),
                ),
            )
            room_type.room_type_id = cursor.lastrowid
        return room_type

    def update_room_type(self, room_type: RoomType) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE room_types
                SET name = ?, bed_type = ?, max_occupancy = ?, total_rooms = ?,
                    area_sqm = ?, breakfast_included = ?, base_price = ?
                WHERE room_type_id = ?
                """,
                (
                    room_type.name,
                    room_type.bed_type,
                    room_type.max_occupancy,
                    room_type.total_rooms,
                    room_type.area_sqm,
                    1 if room_type.breakfast_included else 0,
                    str(room_type.base_price),
                    room_type.room_type_id,
                ),
            )

    def get_room_type(self, room_type_id: int) -> RoomType | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM room_types WHERE room_type_id = ?", (room_type_id,)
        ).fetchone()
        return self._row_to_room_type(row) if row else None

    def list_room_types(self, hotel_id: int | None = None) -> list[RoomType]:
        conn = self._db.get_connection()
        if hotel_id is not None:
            rows = conn.execute(
                "SELECT * FROM room_types WHERE hotel_id = ? ORDER BY room_type_id ASC",
                (hotel_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM room_types ORDER BY room_type_id ASC"
            ).fetchall()
        return [self._row_to_room_type(row) for row in rows]

    def create_room(self, room: Room) -> Room:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO rooms (
                    room_type_id, hotel_id, room_number, status, maintenance_end_date
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    room.room_type_id,
                    room.hotel_id,
                    room.room_number,
                    room.status.value,
                    (
                        room.maintenance_end_date.isoformat()
                        if room.maintenance_end_date
                        else None
                    ),
                ),
            )
            room.room_id = cursor.lastrowid
        return room

    def get_room(self, room_id: int) -> Room | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM rooms WHERE room_id = ?", (room_id,)
        ).fetchone()
        return self._row_to_room(row) if row else None

    def get_room_by_number(self, hotel_id: int, room_number: str) -> Room | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM rooms WHERE hotel_id = ? AND room_number = ?",
            (hotel_id, room_number),
        ).fetchone()
        return self._row_to_room(row) if row else None

    def list_rooms(
        self,
        hotel_id: int,
        *,
        room_type_id: int | None = None,
        status: RoomStatus | None = None,
    ) -> list[Room]:
        clauses = ["hotel_id = ?"]
        params: list[object] = [hotel_id]
        if room_type_id is not None:
            clauses.append("room_type_id = ?")
            params.append(room_type_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        conn = self._db.get_connection()
        rows = conn.execute(
            f"SELECT * FROM rooms WHERE {' AND '.join(clauses)} ORDER BY room_number ASC",
            params,
        ).fetchall()
        return [self._row_to_room(row) for row in rows]

    def update_room_status(
        self, room_id: int, status: RoomStatus, maintenance_end_date: date | None
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE rooms SET status = ?, maintenance_end_date = ? WHERE room_id = ?",
                (
                    status.value,
                    maintenance_end_date.isoformat() if maintenance_end_date else None,
                    room_id,
                ),
            )

    def create_closure(self, record: ClosureRecord) -> ClosureRecord:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO closure_records (hotel_id, start_date, end_date, reason, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    record.hotel_id,
                    record.start_date.isoformat(),
                    record.end_date.isoformat(),
                    record.reason,
                    format_dt(record.created_at),
                ),
            )
            record.closure_id = cursor.lastrowid
        return record

    def list_closures(self, hotel_id: int | None = None) -> list[ClosureRecord]:
        conn = self._db.get_connection()
        if hotel_id is not None:
            rows = conn.execute(
                "SELECT * FROM closure_records WHERE hotel_id = ? ORDER BY start_date ASC",
                (hotel_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM closure_records ORDER BY start_date ASC"
            ).fetchall()
        return [self._row_to_closure(row) for row in rows]


class InventoryRepository:
    """每日库存仓储，实现带条件的原子扣减与释放（防超卖核心）。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_inventory(row: sqlite3.Row) -> DailyInventory:
        return DailyInventory(
            inventory_id=row["inventory_id"],
            room_type_id=row["room_type_id"],
            inv_date=parse_date(row["inv_date"]),
            available_count=row["available_count"],
            sold_count=row["sold_count"],
            price=Decimal(row["price"]),
            is_stopped=bool(row["is_stopped"]),
        )

    def get_by_date(self, room_type_id: int, inv_date: date) -> DailyInventory | None:
        conn = self._db.get_connection()
        row = conn.execute(
            """
            SELECT * FROM daily_inventories
            WHERE room_type_id = ? AND inv_date = ?
            """,
            (room_type_id, inv_date.isoformat()),
        ).fetchone()
        return self._row_to_inventory(row) if row else None

    def list_range(
        self, room_type_id: int, start_date: date, end_date: date
    ) -> list[DailyInventory]:
        conn = self._db.get_connection()
        rows = conn.execute(
            """
            SELECT * FROM daily_inventories
            WHERE room_type_id = ? AND inv_date >= ? AND inv_date <= ?
            ORDER BY inv_date ASC
            """,
            (room_type_id, start_date.isoformat(), end_date.isoformat()),
        ).fetchall()
        return [self._row_to_inventory(row) for row in rows]

    def upsert(self, inventory: DailyInventory) -> DailyInventory:
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO daily_inventories (
                    room_type_id, inv_date, available_count, sold_count, price, is_stopped
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(room_type_id, inv_date) DO UPDATE SET
                    available_count = excluded.available_count,
                    price = excluded.price,
                    is_stopped = excluded.is_stopped
                """,
                (
                    inventory.room_type_id,
                    inventory.inv_date.isoformat(),
                    inventory.available_count,
                    inventory.sold_count,
                    str(inventory.price),
                    1 if inventory.is_stopped else 0,
                ),
            )
            saved = self.get_by_date(inventory.room_type_id, inventory.inv_date)
            assert saved is not None
            return saved

    def upsert_many_if_missing(self, items: Iterable[DailyInventory]) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO daily_inventories (
                    room_type_id, inv_date, available_count, sold_count, price, is_stopped
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        item.room_type_id,
                        item.inv_date.isoformat(),
                        item.available_count,
                        item.sold_count,
                        str(item.price),
                        1 if item.is_stopped else 0,
                    )
                    for item in items
                ],
            )

    def atomic_deduct(self, room_type_id: int, inv_date: date, count: int) -> bool:
        """执行条件 UPDATE 原子扣减库存（UML 时序图-提交预订核心 SQL）。"""
        conn = self._db.get_connection()
        cursor = conn.execute(
            """
            UPDATE daily_inventories
            SET sold_count = sold_count + ?
            WHERE room_type_id = ?
              AND inv_date = ?
              AND is_stopped = 0
              AND sold_count + ? <= available_count
            """,
            (count, room_type_id, inv_date.isoformat(), count),
        )
        return cursor.rowcount == 1

    def atomic_release(self, room_type_id: int, inv_date: date, count: int) -> bool:
        """释放已占用库存，确保已售数量不低于 0。"""
        conn = self._db.get_connection()
        cursor = conn.execute(
            """
            UPDATE daily_inventories
            SET sold_count = MAX(0, sold_count - ?)
            WHERE room_type_id = ? AND inv_date = ?
            """,
            (count, room_type_id, inv_date.isoformat()),
        )
        return cursor.rowcount == 1

    def decrement_available_for_maintenance(
        self, room_id: int, room_type_id: int, inv_date: date
    ) -> bool:
        """维修期间尝试扣减 1 间可售数量，仅在剩余库存 >= 1 时生效并记录。"""
        conn = self._db.get_connection()
        cursor = conn.execute(
            """
            UPDATE daily_inventories
            SET available_count = available_count - 1
            WHERE room_type_id = ?
              AND inv_date = ?
              AND available_count - sold_count >= 1
            """,
            (room_type_id, inv_date.isoformat()),
        )
        if cursor.rowcount == 1:
            conn.execute(
                """
                INSERT OR IGNORE INTO room_maintenance_deductions (
                    room_id, room_type_id, inv_date
                ) VALUES (?, ?, ?)
                """,
                (room_id, room_type_id, inv_date.isoformat()),
            )
            return True
        return False

    def restore_available_from_maintenance(
        self, room_id: int, room_type_id: int, from_date: date, total_rooms: int
    ) -> list[date]:
        """维修提前结束时恢复 from_date 及之后被该房间扣减的可售数量。"""
        conn = self._db.get_connection()
        rows = conn.execute(
            """
            SELECT inv_date FROM room_maintenance_deductions
            WHERE room_id = ? AND inv_date >= ?
            ORDER BY inv_date ASC
            """,
            (room_id, from_date.isoformat()),
        ).fetchall()
        restored: list[date] = []
        for row in rows:
            inv_date_str = row["inv_date"]
            conn.execute(
                """
                UPDATE daily_inventories
                SET available_count = MIN(?, available_count + 1)
                WHERE room_type_id = ? AND inv_date = ?
                """,
                (total_rooms, room_type_id, inv_date_str),
            )
            restored.append(parse_date(inv_date_str))
        conn.execute(
            "DELETE FROM room_maintenance_deductions WHERE room_id = ?",
            (room_id,),
        )
        return restored


class OrderRepository:
    """订单与每晚明细仓储。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def _load_nights(self, order_no: str) -> list[OrderNight]:
        conn = self._db.get_connection()
        rows = conn.execute(
            """
            SELECT order_no, stay_date, room_count, unit_price
            FROM order_nights
            WHERE order_no = ?
            ORDER BY stay_date ASC
            """,
            (order_no,),
        ).fetchall()
        return [
            OrderNight(
                order_no=row["order_no"],
                stay_date=parse_date(row["stay_date"]),
                room_count=row["room_count"],
                unit_price=Decimal(row["unit_price"]),
            )
            for row in rows
        ]

    def _row_to_order(self, row: sqlite3.Row) -> Order:
        actual_co = row["actual_check_out_date"]
        assigned = json.loads(row["assigned_rooms_json"] or "[]")
        order = Order(
            order_no=row["order_no"],
            customer_id=row["customer_id"],
            hotel_id=row["hotel_id"],
            room_type_id=row["room_type_id"],
            check_in_date=parse_date(row["check_in_date"]),
            check_out_date=parse_date(row["check_out_date"]),
            room_count=row["room_count"],
            adults_per_room=row["adults_per_room"],
            children_per_room=row["children_per_room"],
            guest_name=row["guest_name"],
            guest_phone=row["guest_phone"],
            total_amount=Decimal(row["total_amount"]),
            status=OrderStatus(row["status"]),
            created_at=parse_dt(row["created_at"]),
            updated_at=parse_dt(row["updated_at"]),
            actual_check_out_date=parse_date(actual_co) if actual_co else None,
            assigned_rooms=list(assigned),
            cancel_reason=row["cancel_reason"],
            idempotency_key=row["idempotency_key"],
        )
        order.nights = self._load_nights(order.order_no)
        return order

    def create(self, order: Order) -> Order:
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO orders (
                    order_no, customer_id, hotel_id, room_type_id,
                    check_in_date, check_out_date, room_count,
                    adults_per_room, children_per_room, guest_name, guest_phone,
                    total_amount, status, created_at, updated_at,
                    actual_check_out_date, assigned_rooms_json, cancel_reason,
                    idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order.order_no,
                    order.customer_id,
                    order.hotel_id,
                    order.room_type_id,
                    order.check_in_date.isoformat(),
                    order.check_out_date.isoformat(),
                    order.room_count,
                    order.adults_per_room,
                    order.children_per_room,
                    order.guest_name,
                    order.guest_phone,
                    str(order.total_amount),
                    order.status.value,
                    format_dt(order.created_at),
                    format_dt(order.updated_at),
                    (
                        order.actual_check_out_date.isoformat()
                        if order.actual_check_out_date
                        else None
                    ),
                    json.dumps(order.assigned_rooms, ensure_ascii=False),
                    order.cancel_reason,
                    order.idempotency_key,
                ),
            )
            conn.executemany(
                """
                INSERT INTO order_nights (order_no, stay_date, room_count, unit_price)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        order.order_no,
                        night.stay_date.isoformat(),
                        night.room_count,
                        str(night.unit_price),
                    )
                    for night in order.nights
                ],
            )
        return order

    def update(self, order: Order, *, replace_nights: bool = False) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE orders
                SET check_in_date = ?, check_out_date = ?, room_count = ?,
                    adults_per_room = ?, children_per_room = ?,
                    guest_name = ?, guest_phone = ?, total_amount = ?,
                    status = ?, updated_at = ?, actual_check_out_date = ?,
                    assigned_rooms_json = ?, cancel_reason = ?
                WHERE order_no = ?
                """,
                (
                    order.check_in_date.isoformat(),
                    order.check_out_date.isoformat(),
                    order.room_count,
                    order.adults_per_room,
                    order.children_per_room,
                    order.guest_name,
                    order.guest_phone,
                    str(order.total_amount),
                    order.status.value,
                    format_dt(order.updated_at),
                    (
                        order.actual_check_out_date.isoformat()
                        if order.actual_check_out_date
                        else None
                    ),
                    json.dumps(order.assigned_rooms, ensure_ascii=False),
                    order.cancel_reason,
                    order.order_no,
                ),
            )
            if replace_nights:
                conn.execute(
                    "DELETE FROM order_nights WHERE order_no = ?", (order.order_no,)
                )
                conn.executemany(
                    """
                    INSERT INTO order_nights (order_no, stay_date, room_count, unit_price)
                    VALUES (?, ?, ?, ?)
                    """,
                    [
                        (
                            order.order_no,
                            night.stay_date.isoformat(),
                            night.room_count,
                            str(night.unit_price),
                        )
                        for night in order.nights
                    ],
                )

    def get_by_order_no(self, order_no: str) -> Order | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM orders WHERE order_no = ?", (order_no,)
        ).fetchone()
        return self._row_to_order(row) if row else None

    def get_by_idempotency_key(self, key: str) -> Order | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM orders WHERE idempotency_key = ?", (key,)
        ).fetchone()
        return self._row_to_order(row) if row else None

    def list_orders(
        self,
        *,
        customer_id: int | None = None,
        hotel_id: int | None = None,
        status: OrderStatus | None = None,
        statuses: Iterable[OrderStatus] | None = None,
        check_in_date: date | None = None,
        keyword: str | None = None,
    ) -> list[Order]:
        clauses: list[str] = []
        params: list[object] = []
        if customer_id is not None:
            clauses.append("customer_id = ?")
            params.append(customer_id)
        if hotel_id is not None:
            clauses.append("hotel_id = ?")
            params.append(hotel_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if statuses is not None:
            status_values = [item.value for item in statuses]
            if status_values:
                placeholders = ",".join("?" for _ in status_values)
                clauses.append(f"status IN ({placeholders})")
                params.extend(status_values)
        if check_in_date is not None:
            clauses.append("check_in_date = ?")
            params.append(check_in_date.isoformat())
        if keyword:
            like = f"%{keyword.strip()}%"
            clauses.append("(order_no LIKE ? OR guest_phone LIKE ? OR guest_name LIKE ?)")
            params.extend([like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._db.get_connection()
        rows = conn.execute(
            f"SELECT * FROM orders {where_sql} ORDER BY created_at DESC",
            params,
        ).fetchall()
        return [self._row_to_order(row) for row in rows]

    def find_duplicate_active(
        self,
        customer_id: int,
        hotel_id: int,
        room_type_id: int,
        check_in: date,
        check_out: date,
    ) -> list[Order]:
        conn = self._db.get_connection()
        rows = conn.execute(
            """
            SELECT * FROM orders
            WHERE customer_id = ?
              AND hotel_id = ?
              AND room_type_id = ?
              AND check_in_date = ?
              AND check_out_date = ?
              AND status IN ('待确认', '已确认', '已入住')
            """,
            (
                customer_id,
                hotel_id,
                room_type_id,
                check_in.isoformat(),
                check_out.isoformat(),
            ),
        ).fetchall()
        return [self._row_to_order(row) for row in rows]


class ModifyRequestRepository:
    """前台价格/库存修改申请仓储。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_request(row: sqlite3.Row) -> ModifyRequest:
        return ModifyRequest(
            request_id=row["request_id"],
            hotel_id=row["hotel_id"],
            room_type_id=row["room_type_id"],
            applicant_id=row["applicant_id"],
            order_no=row["order_no"],
            request_type=row["request_type"],
            target_start_date=parse_date(row["target_start_date"]),
            target_end_date=parse_date(row["target_end_date"]),
            proposed_price=(
                Decimal(row["proposed_price"])
                if row["proposed_price"] is not None
                else None
            ),
            proposed_available=row["proposed_available"],
            content=row["content"],
            review_status=ReviewStatus(row["review_status"]),
            reviewer_id=row["reviewer_id"],
            review_comment=row["review_comment"],
            created_at=parse_dt(row["created_at"]),
            reviewed_at=parse_dt(row["reviewed_at"]),
        )

    def create(self, req: ModifyRequest) -> ModifyRequest:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO modify_requests (
                    hotel_id, room_type_id, applicant_id, order_no,
                    request_type, target_start_date, target_end_date,
                    proposed_price, proposed_available, content,
                    review_status, reviewer_id, review_comment,
                    created_at, reviewed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    req.hotel_id,
                    req.room_type_id,
                    req.applicant_id,
                    req.order_no,
                    req.request_type,
                    req.target_start_date.isoformat(),
                    req.target_end_date.isoformat(),
                    str(req.proposed_price) if req.proposed_price is not None else None,
                    req.proposed_available,
                    req.content,
                    req.review_status.value,
                    req.reviewer_id,
                    req.review_comment,
                    format_dt(req.created_at),
                    format_dt(req.reviewed_at),
                ),
            )
            req.request_id = cursor.lastrowid
        return req

    def update(self, req: ModifyRequest) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE modify_requests
                SET review_status = ?, reviewer_id = ?,
                    review_comment = ?, reviewed_at = ?
                WHERE request_id = ?
                """,
                (
                    req.review_status.value,
                    req.reviewer_id,
                    req.review_comment,
                    format_dt(req.reviewed_at),
                    req.request_id,
                ),
            )

    def get_by_id(self, request_id: int) -> ModifyRequest | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM modify_requests WHERE request_id = ?", (request_id,)
        ).fetchone()
        return self._row_to_request(row) if row else None

    def list_by_hotel(
        self, hotel_id: int, *, status: ReviewStatus | None = None
    ) -> list[ModifyRequest]:
        clauses = ["hotel_id = ?"]
        params: list[object] = [hotel_id]
        if status is not None:
            clauses.append("review_status = ?")
            params.append(status.value)
        conn = self._db.get_connection()
        rows = conn.execute(
            f"""
            SELECT * FROM modify_requests
            WHERE {' AND '.join(clauses)}
            ORDER BY created_at DESC
            """,
            params,
        ).fetchall()
        return [self._row_to_request(row) for row in rows]


class MessageRepository:
    """站内消息仓储。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> Message:
        return Message(
            message_id=row["message_id"],
            receiver_id=row["receiver_id"],
            title=row["title"],
            content=row["content"],
            is_read=bool(row["is_read"]),
            related_order_no=row["related_order_no"],
            created_at=parse_dt(row["created_at"]),
        )

    def create(self, msg: Message) -> Message:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO messages (
                    receiver_id, title, content, is_read, related_order_no, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    msg.receiver_id,
                    msg.title,
                    msg.content,
                    1 if msg.is_read else 0,
                    msg.related_order_no,
                    format_dt(msg.created_at),
                ),
            )
            msg.message_id = cursor.lastrowid
        return msg

    def get_by_id(self, message_id: int) -> Message | None:
        conn = self._db.get_connection()
        row = conn.execute(
            "SELECT * FROM messages WHERE message_id = ?", (message_id,)
        ).fetchone()
        return self._row_to_message(row) if row else None

    def list_by_receiver(
        self, receiver_id: int, *, unread_only: bool = False
    ) -> list[Message]:
        clauses = ["receiver_id = ?"]
        params: list[object] = [receiver_id]
        if unread_only:
            clauses.append("is_read = 0")
        conn = self._db.get_connection()
        rows = conn.execute(
            f"""
            SELECT * FROM messages
            WHERE {' AND '.join(clauses)}
            ORDER BY created_at DESC, message_id DESC
            """,
            params,
        ).fetchall()
        return [self._row_to_message(row) for row in rows]

    def mark_read(self, message_id: int, receiver_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE messages SET is_read = 1 WHERE message_id = ? AND receiver_id = ?",
                (message_id, receiver_id),
            )
            return cursor.rowcount == 1


class OperationLogRepository:
    """只读审计日志仓储（仅提供写入与查询接口，不可修改或删除）。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_log(row: sqlite3.Row) -> OperationLog:
        created = parse_dt(row["created_at"])
        assert created is not None
        return OperationLog(
            log_id=row["log_id"],
            operator_id=row["operator_id"],
            operator_role=row["operator_role"],
            hotel_id=row["hotel_id"],
            operation_type=row["operation_type"],
            target_type=row["target_type"],
            target_id=row["target_id"],
            before_value=row["before_value"],
            after_value=row["after_value"],
            created_at=created,
        )

    def append(self, log: OperationLog) -> OperationLog:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO operation_logs (
                    operator_id, operator_role, hotel_id, operation_type,
                    target_type, target_id, before_value, after_value, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log.operator_id,
                    log.operator_role,
                    log.hotel_id,
                    log.operation_type,
                    log.target_type,
                    log.target_id,
                    log.before_value,
                    log.after_value,
                    format_dt(log.created_at),
                ),
            )
            return OperationLog(
                log_id=cursor.lastrowid,
                operator_id=log.operator_id,
                operator_role=log.operator_role,
                hotel_id=log.hotel_id,
                operation_type=log.operation_type,
                target_type=log.target_type,
                target_id=log.target_id,
                before_value=log.before_value,
                after_value=log.after_value,
                created_at=log.created_at,
            )

    def query(
        self,
        *,
        hotel_id: int | None = None,
        operator_id: int | None = None,
        operation_type: str | None = None,
        limit: int = 200,
    ) -> list[OperationLog]:
        clauses: list[str] = []
        params: list[object] = []
        if hotel_id is not None:
            clauses.append("hotel_id = ?")
            params.append(hotel_id)
        if operator_id is not None:
            clauses.append("operator_id = ?")
            params.append(operator_id)
        if operation_type:
            clauses.append("operation_type = ?")
            params.append(operation_type)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        conn = self._db.get_connection()
        rows = conn.execute(
            f"""
            SELECT * FROM operation_logs
            {where_sql}
            ORDER BY created_at DESC, log_id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [self._row_to_log(row) for row in rows]
