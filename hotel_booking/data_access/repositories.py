"""领域对象数据仓储集合，封装通用 CRUD、防超卖条件 UPDATE 与事务细节。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import json
import sqlite3
from typing import Any, Iterable, Sequence

from hotel_booking.config import format_dt, parse_date, parse_dt
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.domain.account import Account, Customer, Manager, PlatformAdmin, Receptionist, Staff
from hotel_booking.domain.audit import Message, OperationLog
from hotel_booking.domain.enums import (
    AccountStatus, HotelStatus, OrderStatus, ReviewStatus, RoomStatus, StaffRole,
)
from hotel_booking.domain.hotel import ClosureRecord, DailyInventory, Hotel, Room, RoomType
from hotel_booking.domain.order import ModifyRequest, Order, OrderNight


class _BaseRepo:
    """仓储公共 CRUD 与查询辅助基类。"""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def _one(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Row | None:
        return self._db.get_connection().execute(sql, params).fetchone()

    def _all(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        return self._db.get_connection().execute(sql, params).fetchall()

    def _insert(self, table: str, data: dict[str, Any]) -> int | None:
        cols = ", ".join(data.keys())
        ph = ", ".join("?" for _ in data)
        with self._db.transaction() as conn:
            return conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({ph})", tuple(data.values())).lastrowid

    def _update(self, table: str, pk_col: str, pk_val: Any, data: dict[str, Any]) -> int:
        sets = ", ".join(f"{k}=?" for k in data)
        with self._db.transaction() as conn:
            return conn.execute(f"UPDATE {table} SET {sets} WHERE {pk_col}=?", (*data.values(), pk_val)).rowcount

    @staticmethod
    def _where(filters: list[tuple[str, object]]) -> tuple[str, list[object]]:
        clauses = [cond for cond, val in filters if val is not None]
        params = [val for _, val in filters if val is not None]
        return (f"WHERE {' AND '.join(clauses)}" if clauses else ""), params


class AccountRepository(_BaseRepo):
    @staticmethod
    def _to_entity(r: sqlite3.Row) -> Account:
        base = dict(
            account_id=r["account_id"], username=r["username"], password_hash=r["password_hash"],
            status=AccountStatus(r["status"]), failed_login_attempts=r["failed_login_attempts"],
            locked_until=parse_dt(r["locked_until"]), created_at=parse_dt(r["created_at"]),
        )
        t = r["account_type"]
        if t == "CUSTOMER":
            return Customer(**base, name=r["name"], phone=r["phone"])
        if t == "MANAGER":
            return Manager(**base, name=r["name"], phone=r["phone"], role=StaffRole.MANAGER, hotel_id=r["hotel_id"])
        if t == "RECEPTIONIST":
            return Receptionist(**base, name=r["name"], phone=r["phone"], role=StaffRole.RECEPTIONIST, hotel_id=r["hotel_id"])
        return PlatformAdmin(**base, name=r["name"])

    def create(self, acc: Account) -> Account:
        acc.account_id = self._insert("accounts", {
            "username": acc.username, "password_hash": acc.password_hash, "account_type": acc.account_type,
            "name": getattr(acc, "name", ""), "phone": getattr(acc, "phone", ""),
            "staff_role": acc.role.value if isinstance(acc, Staff) else None,
            "hotel_id": acc.hotel_id if isinstance(acc, Staff) else None,
            "status": acc.status.value, "failed_login_attempts": acc.failed_login_attempts,
            "locked_until": format_dt(acc.locked_until), "created_at": format_dt(acc.created_at) or "",
        })
        return acc

    def get_by_id(self, account_id: int) -> Account | None:
        r = self._one("SELECT * FROM accounts WHERE account_id=?", (account_id,))
        return self._to_entity(r) if r else None

    def get_by_username(self, username: str) -> Account | None:
        r = self._one("SELECT * FROM accounts WHERE username=?", (username,))
        return self._to_entity(r) if r else None

    def get_by_phone(self, phone: str) -> Account | None:
        r = self._one("SELECT * FROM accounts WHERE phone=? AND phone!=''", (phone,))
        return self._to_entity(r) if r else None

    def update_security_state(self, acc: Account) -> None:
        self._update("accounts", "account_id", acc.account_id, {
            "status": acc.status.value, "failed_login_attempts": acc.failed_login_attempts, "locked_until": format_dt(acc.locked_until),
        })

    def list_by_hotel(self, hotel_id: int) -> list[Staff]:
        rows = self._all("SELECT * FROM accounts WHERE hotel_id=? AND account_type IN ('MANAGER','RECEPTIONIST') ORDER BY account_id", (hotel_id,))
        return [a for a in (self._to_entity(r) for r in rows) if isinstance(a, Staff)]

    def list_admins(self) -> list[PlatformAdmin]:
        return [a for a in (self._to_entity(r) for r in self._all("SELECT * FROM accounts WHERE account_type='PLATFORM_ADMIN' ORDER BY account_id")) if isinstance(a, PlatformAdmin)]

    def list_all(self, *, account_type: str | None = None, status: AccountStatus | None = None, hotel_id: int | None = None) -> list[Account]:
        where, params = self._where([("account_type=?", account_type), ("status=?", status.value if status else None), ("hotel_id=?", hotel_id)])
        return [self._to_entity(r) for r in self._all(f"SELECT * FROM accounts {where} ORDER BY account_id", params)]


class SessionRepository(_BaseRepo):
    def create(self, token: str, account_id: int, expires_at: datetime, created_at: datetime) -> None:
        self._insert("sessions", {"token": token, "account_id": account_id, "expires_at": format_dt(expires_at), "created_at": format_dt(created_at)})

    def get(self, token: str) -> tuple[int, datetime] | None:
        r = self._one("SELECT account_id, expires_at FROM sessions WHERE token=?", (token,))
        exp = parse_dt(r["expires_at"]) if r else None
        return (int(r["account_id"]), exp) if (r and exp) else None

    def delete(self, token: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE token=?", (token,))

    def delete_for_account(self, account_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE account_id=?", (account_id,))


class HotelRepository(_BaseRepo):
    @staticmethod
    def _to_hotel(r: sqlite3.Row) -> Hotel:
        return Hotel(
            r["hotel_id"], r["name"], r["city"], r["address"], r["star_rating"], HotelStatus(r["status"]),
            r["phone"], r["description"], r["image_url"], r["contact_name"], r["contact_phone"],
            r["reject_reason"], parse_dt(r["created_at"]),
        )

    @staticmethod
    def _to_rt(r: sqlite3.Row) -> RoomType:
        return RoomType(r["room_type_id"], r["hotel_id"], r["name"], r["bed_type"], r["max_occupancy"],
                        r["total_rooms"], r["area_sqm"], bool(r["breakfast_included"]), Decimal(r["base_price"]))

    @staticmethod
    def _to_room(r: sqlite3.Row) -> Room:
        end_s = r["maintenance_end_date"]
        return Room(r["room_id"], r["room_type_id"], r["hotel_id"], r["room_number"], RoomStatus(r["status"]), parse_date(end_s) if end_s else None)

    @staticmethod
    def _to_closure(r: sqlite3.Row) -> ClosureRecord:
        created = parse_dt(r["created_at"])
        assert created is not None
        return ClosureRecord(r["closure_id"], r["hotel_id"], parse_date(r["start_date"]), parse_date(r["end_date"]), r["reason"], created)

    def _hotel_data(self, h: Hotel) -> dict[str, Any]:
        return {
            "name": h.name, "city": h.city, "address": h.address, "star_rating": h.star_rating,
            "status": h.status.value, "phone": h.phone, "description": h.description, "image_url": h.image_url,
            "contact_name": h.contact_name, "contact_phone": h.contact_phone, "reject_reason": h.reject_reason,
        }

    def create_hotel(self, h: Hotel) -> Hotel:
        h.hotel_id = self._insert("hotels", {**self._hotel_data(h), "created_at": format_dt(h.created_at) or ""})
        return h

    def update_hotel(self, h: Hotel) -> None:
        self._update("hotels", "hotel_id", h.hotel_id, self._hotel_data(h))

    def get_hotel(self, hotel_id: int) -> Hotel | None:
        r = self._one("SELECT * FROM hotels WHERE hotel_id=?", (hotel_id,))
        if not r:
            return None
        hotel = self._to_hotel(r)
        hotel.closures = self.list_closures(hotel_id)
        return hotel

    def list_hotels(self, *, city: str | None = None, status: HotelStatus | None = None) -> list[Hotel]:
        where, params = self._where([("city=?", city), ("status=?", status.value if status else None)])
        hotels = [self._to_hotel(r) for r in self._all(f"SELECT * FROM hotels {where} ORDER BY hotel_id", params)]
        for h in hotels:
            assert h.hotel_id is not None
            h.closures = self.list_closures(h.hotel_id)
        return hotels

    def create_room_type(self, rt: RoomType) -> RoomType:
        rt.room_type_id = self._insert("room_types", {
            "hotel_id": rt.hotel_id, "name": rt.name, "bed_type": rt.bed_type, "max_occupancy": rt.max_occupancy,
            "total_rooms": rt.total_rooms, "area_sqm": rt.area_sqm, "breakfast_included": int(rt.breakfast_included), "base_price": str(rt.base_price),
        })
        return rt

    def update_room_type(self, rt: RoomType) -> None:
        self._update("room_types", "room_type_id", rt.room_type_id, {
            "name": rt.name, "bed_type": rt.bed_type, "max_occupancy": rt.max_occupancy,
            "total_rooms": rt.total_rooms, "area_sqm": rt.area_sqm, "breakfast_included": int(rt.breakfast_included), "base_price": str(rt.base_price),
        })

    def get_room_type(self, room_type_id: int) -> RoomType | None:
        r = self._one("SELECT * FROM room_types WHERE room_type_id=?", (room_type_id,))
        return self._to_rt(r) if r else None

    def list_room_types(self, hotel_id: int | None = None) -> list[RoomType]:
        where, params = self._where([("hotel_id=?", hotel_id)])
        return [self._to_rt(r) for r in self._all(f"SELECT * FROM room_types {where} ORDER BY room_type_id", params)]

    def create_room(self, room: Room) -> Room:
        room.room_id = self._insert("rooms", {
            "room_type_id": room.room_type_id, "hotel_id": room.hotel_id, "room_number": room.room_number,
            "status": room.status.value, "maintenance_end_date": room.maintenance_end_date.isoformat() if room.maintenance_end_date else None,
        })
        return room

    def get_room(self, room_id: int) -> Room | None:
        r = self._one("SELECT * FROM rooms WHERE room_id=?", (room_id,))
        return self._to_room(r) if r else None

    def get_room_by_number(self, hotel_id: int, room_number: str) -> Room | None:
        r = self._one("SELECT * FROM rooms WHERE hotel_id=? AND room_number=?", (hotel_id, room_number))
        return self._to_room(r) if r else None

    def list_rooms(self, hotel_id: int, *, room_type_id: int | None = None, status: RoomStatus | None = None) -> list[Room]:
        where, params = self._where([("hotel_id=?", hotel_id), ("room_type_id=?", room_type_id), ("status=?", status.value if status else None)])
        return [self._to_room(r) for r in self._all(f"SELECT * FROM rooms {where} ORDER BY room_number", params)]

    def update_room_status(self, room_id: int, status: RoomStatus, end_date: date | None) -> None:
        self._update("rooms", "room_id", room_id, {"status": status.value, "maintenance_end_date": end_date.isoformat() if end_date else None})

    def create_closure(self, rec: ClosureRecord) -> ClosureRecord:
        rec.closure_id = self._insert("closure_records", {
            "hotel_id": rec.hotel_id, "start_date": rec.start_date.isoformat(),
            "end_date": rec.end_date.isoformat(), "reason": rec.reason, "created_at": format_dt(rec.created_at),
        })
        return rec

    def list_closures(self, hotel_id: int | None = None) -> list[ClosureRecord]:
        where, params = self._where([("hotel_id=?", hotel_id)])
        return [self._to_closure(r) for r in self._all(f"SELECT * FROM closure_records {where} ORDER BY start_date", params)]


class InventoryRepository(_BaseRepo):
    @staticmethod
    def _to_inv(r: sqlite3.Row) -> DailyInventory:
        return DailyInventory(r["inventory_id"], r["room_type_id"], parse_date(r["inv_date"]),
                              r["available_count"], r["sold_count"], Decimal(r["price"]), bool(r["is_stopped"]))

    def get_by_date(self, room_type_id: int, inv_date: date) -> DailyInventory | None:
        r = self._one("SELECT * FROM daily_inventories WHERE room_type_id=? AND inv_date=?", (room_type_id, inv_date.isoformat()))
        return self._to_inv(r) if r else None

    def list_range(self, room_type_id: int, start_date: date, end_date: date) -> list[DailyInventory]:
        rows = self._all("SELECT * FROM daily_inventories WHERE room_type_id=? AND inv_date>=? AND inv_date<=? ORDER BY inv_date",
                         (room_type_id, start_date.isoformat(), end_date.isoformat()))
        return [self._to_inv(r) for r in rows]

    def upsert(self, inv: DailyInventory) -> DailyInventory:
        with self._db.transaction() as conn:
            conn.execute(
                """INSERT INTO daily_inventories (room_type_id, inv_date, available_count, sold_count, price, is_stopped)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(room_type_id, inv_date) DO UPDATE SET
                   available_count=excluded.available_count, price=excluded.price, is_stopped=excluded.is_stopped""",
                (inv.room_type_id, inv.inv_date.isoformat(), inv.available_count, inv.sold_count, str(inv.price), int(inv.is_stopped)),
            )
            saved = self.get_by_date(inv.room_type_id, inv.inv_date)
            assert saved is not None
            return saved

    def upsert_many_if_missing(self, items: Iterable[DailyInventory]) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO daily_inventories (room_type_id, inv_date, available_count, sold_count, price, is_stopped) VALUES (?,?,?,?,?,?)",
                [(i.room_type_id, i.inv_date.isoformat(), i.available_count, i.sold_count, str(i.price), int(i.is_stopped)) for i in items],
            )

    def atomic_deduct(self, room_type_id: int, inv_date: date, count: int) -> bool:
        """条件 UPDATE 原子扣减库存（防超卖核心）。"""
        return self._db.get_connection().execute(
            "UPDATE daily_inventories SET sold_count=sold_count+? WHERE room_type_id=? AND inv_date=? AND is_stopped=0 AND sold_count+?<=available_count",
            (count, room_type_id, inv_date.isoformat(), count),
        ).rowcount == 1

    def atomic_release(self, room_type_id: int, inv_date: date, count: int) -> bool:
        return self._db.get_connection().execute(
            "UPDATE daily_inventories SET sold_count=MAX(0, sold_count-?) WHERE room_type_id=? AND inv_date=?",
            (count, room_type_id, inv_date.isoformat()),
        ).rowcount == 1

    def decrement_available_for_maintenance(self, room_id: int, room_type_id: int, inv_date: date) -> bool:
        conn = self._db.get_connection()
        if conn.execute(
            "UPDATE daily_inventories SET available_count=available_count-1 WHERE room_type_id=? AND inv_date=? AND available_count-sold_count>=1",
            (room_type_id, inv_date.isoformat()),
        ).rowcount == 1:
            conn.execute("INSERT OR IGNORE INTO room_maintenance_deductions (room_id, room_type_id, inv_date) VALUES (?,?,?)",
                         (room_id, room_type_id, inv_date.isoformat()))
            return True
        return False

    def restore_available_from_maintenance(self, room_id: int, room_type_id: int, from_date: date, total_rooms: int) -> list[date]:
        conn = self._db.get_connection()
        rows = self._all("SELECT inv_date FROM room_maintenance_deductions WHERE room_id=? AND inv_date>=? ORDER BY inv_date", (room_id, from_date.isoformat()))
        for r in rows:
            conn.execute("UPDATE daily_inventories SET available_count=MIN(?, available_count+1) WHERE room_type_id=? AND inv_date=?",
                         (total_rooms, room_type_id, r["inv_date"]))
        conn.execute("DELETE FROM room_maintenance_deductions WHERE room_id=?", (room_id,))
        return [parse_date(r["inv_date"]) for r in rows]


class OrderRepository(_BaseRepo):
    def _to_order(self, r: sqlite3.Row) -> Order:
        co = r["actual_check_out_date"]
        nights = [OrderNight(n["order_no"], parse_date(n["stay_date"]), n["room_count"], Decimal(n["unit_price"]))
                  for n in self._all("SELECT * FROM order_nights WHERE order_no=? ORDER BY stay_date", (r["order_no"],))]
        return Order(
            r["order_no"], r["customer_id"], r["hotel_id"], r["room_type_id"], parse_date(r["check_in_date"]),
            parse_date(r["check_out_date"]), r["room_count"], r["adults_per_room"], r["children_per_room"],
            r["guest_name"], r["guest_phone"], Decimal(r["total_amount"]), OrderStatus(r["status"]),
            parse_dt(r["created_at"]), parse_dt(r["updated_at"]), parse_date(co) if co else None,
            list(json.loads(r["assigned_rooms_json"] or "[]")), r["cancel_reason"], r["idempotency_key"], nights,
        )

    def _order_fields(self, o: Order) -> dict[str, Any]:
        return {
            "check_in_date": o.check_in_date.isoformat(), "check_out_date": o.check_out_date.isoformat(),
            "room_count": o.room_count, "adults_per_room": o.adults_per_room, "children_per_room": o.children_per_room,
            "guest_name": o.guest_name, "guest_phone": o.guest_phone, "total_amount": str(o.total_amount),
            "status": o.status.value, "updated_at": format_dt(o.updated_at),
            "actual_check_out_date": o.actual_check_out_date.isoformat() if o.actual_check_out_date else None,
            "assigned_rooms_json": json.dumps(o.assigned_rooms, ensure_ascii=False), "cancel_reason": o.cancel_reason,
        }

    def create(self, o: Order) -> Order:
        with self._db.transaction() as conn:
            self._insert("orders", {
                "order_no": o.order_no, "customer_id": o.customer_id, "hotel_id": o.hotel_id,
                "room_type_id": o.room_type_id, "created_at": format_dt(o.created_at),
                "idempotency_key": o.idempotency_key, **self._order_fields(o),
            })
            conn.executemany(
                "INSERT INTO order_nights (order_no, stay_date, room_count, unit_price) VALUES (?,?,?,?)",
                [(o.order_no, n.stay_date.isoformat(), n.room_count, str(n.unit_price)) for n in o.nights],
            )
        return o

    def update(self, o: Order, *, replace_nights: bool = False) -> None:
        with self._db.transaction() as conn:
            self._update("orders", "order_no", o.order_no, self._order_fields(o))
            if replace_nights:
                conn.execute("DELETE FROM order_nights WHERE order_no=?", (o.order_no,))
                conn.executemany(
                    "INSERT INTO order_nights (order_no, stay_date, room_count, unit_price) VALUES (?,?,?,?)",
                    [(o.order_no, n.stay_date.isoformat(), n.room_count, str(n.unit_price)) for n in o.nights],
                )

    def get_by_order_no(self, order_no: str) -> Order | None:
        r = self._one("SELECT * FROM orders WHERE order_no=?", (order_no,))
        return self._to_order(r) if r else None

    def get_by_idempotency_key(self, key: str) -> Order | None:
        r = self._one("SELECT * FROM orders WHERE idempotency_key=?", (key,))
        return self._to_order(r) if r else None

    def list_orders(
        self, *, customer_id: int | None = None, hotel_id: int | None = None, status: OrderStatus | None = None,
        statuses: Iterable[OrderStatus] | None = None, check_in_date: date | None = None, keyword: str | None = None,
    ) -> list[Order]:
        clauses, params = [], []
        for col, val in [("customer_id=?", customer_id), ("hotel_id=?", hotel_id), ("status=?", status.value if status else None),
                         ("check_in_date=?", check_in_date.isoformat() if check_in_date else None)]:
            if val is not None:
                clauses.append(col)
                params.append(val)
        if statuses:
            vals = [s.value for s in statuses]
            clauses.append(f"status IN ({','.join('?' for _ in vals)})")
            params.extend(vals)
        if keyword:
            like = f"%{keyword.strip()}%"
            clauses.append("(order_no LIKE ? OR guest_phone LIKE ? OR guest_name LIKE ?)")
            params.extend([like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return [self._to_order(r) for r in self._all(f"SELECT * FROM orders {where} ORDER BY created_at DESC", params)]

    def find_duplicate_active(self, customer_id: int, hotel_id: int, room_type_id: int, ci: date, co: date) -> list[Order]:
        rows = self._all(
            "SELECT * FROM orders WHERE customer_id=? AND hotel_id=? AND room_type_id=? AND check_in_date=? AND check_out_date=? AND status IN ('待确认','已确认','已入住')",
            (customer_id, hotel_id, room_type_id, ci.isoformat(), co.isoformat()),
        )
        return [self._to_order(r) for r in rows]


class ModifyRequestRepository(_BaseRepo):
    @staticmethod
    def _to_req(r: sqlite3.Row) -> ModifyRequest:
        return ModifyRequest(
            r["request_id"], r["hotel_id"], r["room_type_id"], r["applicant_id"], r["request_type"],
            parse_date(r["target_start_date"]), parse_date(r["target_end_date"]),
            Decimal(r["proposed_price"]) if r["proposed_price"] is not None else None,
            r["proposed_available"], r["content"], ReviewStatus(r["review_status"]),
            r["reviewer_id"], r["review_comment"], r["order_no"], parse_dt(r["created_at"]), parse_dt(r["reviewed_at"]),
        )

    def create(self, req: ModifyRequest) -> ModifyRequest:
        req.request_id = self._insert("modify_requests", {
            "hotel_id": req.hotel_id, "room_type_id": req.room_type_id, "applicant_id": req.applicant_id,
            "order_no": req.order_no, "request_type": req.request_type,
            "target_start_date": req.target_start_date.isoformat(), "target_end_date": req.target_end_date.isoformat(),
            "proposed_price": str(req.proposed_price) if req.proposed_price is not None else None,
            "proposed_available": req.proposed_available, "content": req.content,
            "review_status": req.review_status.value, "reviewer_id": req.reviewer_id,
            "review_comment": req.review_comment, "created_at": format_dt(req.created_at), "reviewed_at": format_dt(req.reviewed_at),
        })
        return req

    def update(self, req: ModifyRequest) -> None:
        self._update("modify_requests", "request_id", req.request_id, {
            "review_status": req.review_status.value, "reviewer_id": req.reviewer_id,
            "review_comment": req.review_comment, "reviewed_at": format_dt(req.reviewed_at),
        })

    def get_by_id(self, request_id: int) -> ModifyRequest | None:
        r = self._one("SELECT * FROM modify_requests WHERE request_id=?", (request_id,))
        return self._to_req(r) if r else None

    def list_by_hotel(self, hotel_id: int, *, status: ReviewStatus | None = None) -> list[ModifyRequest]:
        where, params = self._where([("hotel_id=?", hotel_id), ("review_status=?", status.value if status else None)])
        return [self._to_req(r) for r in self._all(f"SELECT * FROM modify_requests {where} ORDER BY created_at DESC", params)]


class MessageRepository(_BaseRepo):
    @staticmethod
    def _to_msg(r: sqlite3.Row) -> Message:
        return Message(r["message_id"], r["receiver_id"], r["title"], r["content"], bool(r["is_read"]), r["related_order_no"], parse_dt(r["created_at"]))

    def create(self, msg: Message) -> Message:
        msg.message_id = self._insert("messages", {
            "receiver_id": msg.receiver_id, "title": msg.title, "content": msg.content,
            "is_read": int(msg.is_read), "related_order_no": msg.related_order_no, "created_at": format_dt(msg.created_at),
        })
        return msg

    def list_by_receiver(self, receiver_id: int, *, unread_only: bool = False) -> list[Message]:
        extra = " AND is_read=0" if unread_only else ""
        return [self._to_msg(r) for r in self._all(f"SELECT * FROM messages WHERE receiver_id=?{extra} ORDER BY created_at DESC, message_id DESC", (receiver_id,))]

    def mark_read(self, message_id: int, receiver_id: int) -> bool:
        with self._db.transaction() as conn:
            return conn.execute("UPDATE messages SET is_read=1 WHERE message_id=? AND receiver_id=?", (message_id, receiver_id)).rowcount == 1


class OperationLogRepository(_BaseRepo):
    @staticmethod
    def _to_log(r: sqlite3.Row) -> OperationLog:
        created = parse_dt(r["created_at"])
        assert created is not None
        return OperationLog(r["log_id"], r["operator_id"], r["operator_role"], r["hotel_id"], r["operation_type"],
                            r["target_type"], r["target_id"], r["before_value"], r["after_value"], created)

    def append(self, log: OperationLog) -> OperationLog:
        lid = self._insert("operation_logs", {
            "operator_id": log.operator_id, "operator_role": log.operator_role, "hotel_id": log.hotel_id,
            "operation_type": log.operation_type, "target_type": log.target_type, "target_id": log.target_id,
            "before_value": log.before_value, "after_value": log.after_value, "created_at": format_dt(log.created_at),
        })
        return OperationLog(lid, log.operator_id, log.operator_role, log.hotel_id, log.operation_type,
                            log.target_type, log.target_id, log.before_value, log.after_value, log.created_at)

    def query(self, *, hotel_id: int | None = None, operator_id: int | None = None, operation_type: str | None = None, limit: int = 200) -> list[OperationLog]:
        where, params = self._where([("hotel_id=?", hotel_id), ("operator_id=?", operator_id), ("operation_type=?", operation_type)])
        params.append(limit)
        return [self._to_log(r) for r in self._all(f"SELECT * FROM operation_logs {where} ORDER BY created_at DESC, log_id DESC LIMIT ?", params)]
