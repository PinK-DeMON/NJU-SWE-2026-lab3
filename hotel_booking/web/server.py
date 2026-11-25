"""基于标准库 ThreadingHTTPServer 的 REST API 路由器与三端前端服务器。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from hotel_booking.config import parse_date
from hotel_booking.domain.enums import HotelStatus, OrderStatus, ReviewStatus, RoomStatus, StaffRole
from hotel_booking.exceptions import AuthorizationError, HotelBookingError, NotFoundError, ValidationError
from hotel_booking.services import BookingApplication

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _int(val: Any, name: str, default: int | None = None, *, opt: bool = False) -> Any:
    if val is None or val == "":
        if opt:
            return None
        if default is not None:
            return default
        raise ValidationError(f"缺少必填整数参数：{name}")
    try:
        return int(val)
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"参数 {name} 必须是整数") from exc


def _dec(val: Any, name: str, *, opt: bool = False) -> Decimal | None:
    if val is None or val == "":
        if opt:
            return None
        raise ValidationError(f"缺少必填金额参数：{name}")
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"参数 {name} 必须是有效数字") from exc


def _date(val: Any, name: str, *, opt: bool = False) -> Any:
    if not val:
        if opt:
            return None
        raise ValidationError(f"缺少必填日期参数：{name}")
    try:
        return parse_date(str(val))
    except ValueError as exc:
        raise ValidationError(f"参数 {name} 日期格式应为 YYYY-MM-DD") from exc


def _bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    return val if isinstance(val, bool) else str(val).strip().lower() in {"1", "true", "yes", "on"}


class RestApiRouter:
    """传输无关的 REST API 路由分发器。"""

    def __init__(self, app: BookingApplication) -> None:
        self.app = app

    @staticmethod
    def _token(headers: dict[str, str]) -> str | None:
        low = {k.lower(): v for k, v in headers.items()}
        auth = low.get("authorization", "")
        return auth[7:].strip() if auth.startswith("Bearer ") else low.get("x-auth-token")

    def _actor(self, headers: dict[str, str]):
        return self.app.auth_service.authenticate_token(self._token(headers))

    @staticmethod
    def load_static_file(rel_path: str) -> tuple[bytes, str]:
        safe = (STATIC_DIR / rel_path.lstrip("/")).resolve()
        if not str(safe).startswith(str(STATIC_DIR.resolve())) or not safe.is_file():
            raise NotFoundError("静态资源不存在")
        mime, _ = mimetypes.guess_type(str(safe))
        return safe.read_bytes(), f"{mime or 'application/octet-stream'}; charset=utf-8"

    def dispatch_api(
        self, method: str, raw_path: str, *, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, Any]]:
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
        try:
            st, payload = self._route(method.upper(), path, query, body or {}, headers or {})
            return int(st), payload
        except HotelBookingError as err:
            return err.status_code, {"error": err.error_code, "message": err.message, "details": err.details}
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return int(HTTPStatus.INTERNAL_SERVER_ERROR), {"error": "INTERNAL_ERROR", "message": f"服务器内部错误：{exc}"}

    def _route(
        self, m: str, p: str, q: dict[str, str], b: dict[str, Any], h: dict[str, str]
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        app = self.app

        # 公开接口与认证
        if m == "GET" and p == "/api/health":
            return HTTPStatus.OK, {"status": "ok", "server_time": app.now_provider().isoformat()}
        if m == "POST" and p == "/api/auth/register":
            c = app.auth_service.register_customer(str(b.get("phone", "")), str(b.get("name", "")), str(b.get("password", "")))
            return HTTPStatus.CREATED, {"account": c.to_dict()}
        if m == "POST" and p == "/api/auth/login":
            tok, acc = app.auth_service.login(str(b.get("username", "")), str(b.get("password", "")))
            return HTTPStatus.OK, {"token": tok, "account": acc.to_dict()}
        if m == "POST" and p == "/api/auth/logout":
            if tok := self._token(h):
                app.auth_service.logout(tok)
            return HTTPStatus.OK, {"message": "已退出登录"}
        if m == "GET" and p == "/api/auth/me":
            return HTTPStatus.OK, {"account": self._actor(h).to_dict()}
        if m == "GET" and p == "/api/search":
            today = app.now_provider().date()
            ci = _date(q.get("check_in"), "check_in", opt=True) or today
            co = _date(q.get("check_out"), "check_out", opt=True) or (ci + timedelta(days=1))
            return HTTPStatus.OK, app.booking_service.search_available_room_types(
                city=q.get("city", "上海"), check_in_date=ci, check_out_date=co,
                adults_per_room=_int(q.get("adults"), "adults", 2), children_per_room=_int(q.get("children"), "children", 0),
                room_count=_int(q.get("room_count"), "room_count", 1), bed_type=q.get("bed_type") or None,
                min_price=_dec(q.get("min_price"), "min_price", opt=True), max_price=_dec(q.get("max_price"), "max_price", opt=True),
                sort_by=q.get("sort_by", "price_asc"),
            )
        if m == "GET" and p == "/api/hotels":
            st = HotelStatus(q["status"]) if q.get("status") else None
            return HTTPStatus.OK, {"hotels": [x.to_dict() for x in app.hotel_service.list_hotels(city=q.get("city") or None, status=st)]}
        if m == "POST" and p == "/api/hotels/apply":
            hotel = app.hotel_service.apply_for_onboarding(
                name=str(b.get("name", "")), city=str(b.get("city", "")), address=str(b.get("address", "")),
                star_rating=_int(b.get("star_rating"), "star_rating", 4), contact_name=str(b.get("contact_name", "")),
                contact_phone=str(b.get("contact_phone", "")), phone=str(b.get("phone", "")),
                description=str(b.get("description", "")), image_url=str(b.get("image_url", "")),
            )
            return HTTPStatus.CREATED, {"hotel": hotel.to_dict()}
        if m == "GET" and (mt := re.fullmatch(r"/api/hotels/(\d+)", p)):
            return HTTPStatus.OK, app.hotel_service.get_hotel_detail(int(mt.group(1)))

        # 订单与站内消息
        if m == "GET" and p == "/api/orders":
            st = OrderStatus(q["status"]) if q.get("status") else None
            return HTTPStatus.OK, {"orders": app.booking_service.list_orders(
                self._actor(h), status=st, hotel_id=_int(q.get("hotel_id"), "hotel_id", opt=True),
                check_in_date=_date(q.get("check_in_date"), "check_in_date", opt=True), keyword=q.get("keyword") or None,
            )}
        if m == "POST" and p == "/api/orders":
            res = app.booking_service.create_order(
                self._actor(h), room_type_id=_int(b.get("room_type_id"), "room_type_id"),
                check_in_date=_date(b.get("check_in_date"), "check_in_date"),
                check_out_date=_date(b.get("check_out_date"), "check_out_date"),
                room_count=_int(b.get("room_count"), "room_count", 1),
                adults_per_room=_int(b.get("adults_per_room"), "adults_per_room", 2),
                children_per_room=_int(b.get("children_per_room"), "children_per_room", 0),
                guest_name=str(b.get("guest_name", "")), guest_phone=str(b.get("guest_phone", "")),
                idempotency_key=b.get("idempotency_key"), confirm_duplicate=_bool(b.get("confirm_duplicate")),
            )
            return (HTTPStatus.OK if res.get("duplicate_warning") else HTTPStatus.CREATED), res
        if mt := re.fullmatch(r"/api/orders/([^/]+)", p):
            actor, ono = self._actor(h), mt.group(1)
            if m == "GET":
                return HTTPStatus.OK, {"order": app.booking_service.get_order_detail(actor, ono)}
            if m == "PATCH":
                o = app.booking_service.modify_order(
                    actor, ono,
                    new_check_in_date=_date(b.get("check_in_date"), "check_in_date", opt=True),
                    new_check_out_date=_date(b.get("check_out_date"), "check_out_date", opt=True),
                    new_room_count=_int(b.get("room_count"), "room_count", opt=True),
                    new_adults_per_room=_int(b.get("adults_per_room"), "adults_per_room", opt=True),
                    new_children_per_room=_int(b.get("children_per_room"), "children_per_room", opt=True),
                    new_guest_name=b.get("guest_name"), new_guest_phone=b.get("guest_phone"),
                )
                return HTTPStatus.OK, {"order": o.to_dict()}
        if m == "POST" and (mt := re.fullmatch(r"/api/orders/([^/]+)/(confirm|reject|cancel|check-in|check-out)", p)):
            actor, ono, act = self._actor(h), mt.group(1), mt.group(2)
            if act == "confirm":
                return HTTPStatus.OK, {"order": app.booking_service.confirm_order(actor, ono).to_dict()}
            if act == "reject":
                return HTTPStatus.OK, {"order": app.booking_service.reject_order(actor, ono, str(b.get("reason", ""))).to_dict()}
            if act == "cancel":
                return HTTPStatus.OK, {"order": app.booking_service.cancel_order(actor, ono, str(b.get("reason", ""))).to_dict()}
            if act == "check-in":
                rooms = b.get("room_numbers", [])
                if not isinstance(rooms, list):
                    raise ValidationError("room_numbers 必须是字符串列表")
                return HTTPStatus.OK, {"order": app.stay_service.check_in(actor, ono, [str(r) for r in rooms]).to_dict()}
            return HTTPStatus.OK, app.stay_service.check_out(actor, ono)
        if m == "GET" and p == "/api/messages":
            msgs = app.message_service.list_my_messages(self._actor(h), unread_only=_bool(q.get("unread_only")))
            return HTTPStatus.OK, {"messages": [x.to_dict() for x in msgs]}
        if m == "POST" and (mt := re.fullmatch(r"/api/messages/(\d+)/read", p)):
            app.message_service.mark_read(self._actor(h), int(mt.group(1)))
            return HTTPStatus.OK, {"message": "已标记为已读"}

        return self._route_hotel_and_admin(m, p, q, b, h)

    def _route_hotel_and_admin(
        self, m: str, p: str, q: dict[str, str], b: dict[str, Any], h: dict[str, str]
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        app = self.app
        if p.startswith("/api/logs") and m in {"PUT", "PATCH", "DELETE"}:
            raise AuthorizationError("操作记录只读，任何角色不可修改或删除")
        actor = self._actor(h)

        # 酒店工作台
        if m == "GET" and p == "/api/hotel/dashboard":
            return HTTPStatus.OK, app.booking_service.get_hotel_dashboard_stats(actor, target_date=_date(q.get("date"), "date", opt=True))
        if m == "PUT" and p == "/api/hotel/info":
            hid = _int(b.get("hotel_id", getattr(actor, "hotel_id", None)), "hotel_id")
            return HTTPStatus.OK, {"hotel": app.hotel_service.update_hotel_info(actor, hid, **b).to_dict()}
        if m == "POST" and p == "/api/hotel/room-types":
            hid = _int(b.get("hotel_id", getattr(actor, "hotel_id", None)), "hotel_id")
            bp = _dec(b.get("base_price"), "base_price")
            assert bp is not None
            rnums = [x.strip() for x in b["room_numbers"].split(",") if x.strip()] if isinstance(b.get("room_numbers"), str) else b.get("room_numbers")
            rt, rooms = app.hotel_service.create_room_type(
                actor, hotel_id=hid, name=str(b.get("name", "")), bed_type=str(b.get("bed_type", "")),
                max_occupancy=_int(b.get("max_occupancy"), "max_occupancy"), total_rooms=_int(b.get("total_rooms"), "total_rooms"),
                base_price=bp, area_sqm=_int(b.get("area_sqm"), "area_sqm", 30),
                breakfast_included=_bool(b.get("breakfast_included")), room_numbers=rnums,
            )
            return HTTPStatus.CREATED, {"room_type": rt.to_dict(), "rooms": [r.to_dict() for r in rooms]}
        if m == "PUT" and (mt := re.fullmatch(r"/api/hotel/room-types/(\d+)", p)):
            fields = {**b}
            if "base_price" in fields:
                fields["base_price"] = _dec(fields["base_price"], "base_price", opt=True)
            return HTTPStatus.OK, {"room_type": app.hotel_service.update_room_type(actor, int(mt.group(1)), **fields).to_dict()}
        if m == "GET" and p == "/api/hotel/rooms":
            st = RoomStatus(q["status"]) if q.get("status") else None
            return HTTPStatus.OK, {"rooms": app.stay_service.list_rooms(actor, room_type_id=_int(q.get("room_type_id"), "room_type_id", opt=True), status=st)}
        if m == "PATCH" and (mt := re.fullmatch(r"/api/hotel/rooms/(\d+)/status", p)):
            try:
                st = RoomStatus(str(b.get("status", "")))
            except ValueError as exc:
                raise ValidationError("无效的房间状态") from exc
            return HTTPStatus.OK, app.stay_service.update_room_status(
                actor, int(mt.group(1)), st, maintenance_end_date=_date(b.get("maintenance_end_date"), "maintenance_end_date", opt=True)
            )
        if m == "GET" and p == "/api/hotel/inventory":
            sd = _date(q.get("start_date"), "start_date", opt=True) or app.now_provider().date()
            ed = _date(q.get("end_date"), "end_date", opt=True) or (sd + timedelta(days=13))
            items = app.inventory_service.get_inventory_calendar(actor, _int(q.get("room_type_id"), "room_type_id"), sd, ed)
            return HTTPStatus.OK, {"inventories": [x.to_dict() for x in items]}
        if m == "PUT" and p == "/api/hotel/inventory":
            items = app.inventory_service.set_daily_inventory(
                actor, _int(b.get("room_type_id"), "room_type_id"),
                _date(b.get("start_date"), "start_date"), _date(b.get("end_date"), "end_date"),
                available_count=_int(b.get("available_count"), "available_count", opt=True),
                price=_dec(b.get("price"), "price", opt=True),
            )
            return HTTPStatus.OK, {"inventories": [x.to_dict() for x in items]}
        if m == "PUT" and p == "/api/hotel/inventory/stop-sale":
            items = app.inventory_service.set_stop_sale(
                actor, _int(b.get("room_type_id"), "room_type_id"),
                _date(b.get("start_date"), "start_date"), _date(b.get("end_date"), "end_date"),
                is_stopped=_bool(b.get("is_stopped"), True),
            )
            return HTTPStatus.OK, {"inventories": [x.to_dict() for x in items]}
        if m == "GET" and p == "/api/hotel/modify-requests":
            st = ReviewStatus(q["status"]) if q.get("status") else None
            return HTTPStatus.OK, {"requests": [x.to_dict() for x in app.inventory_service.list_modify_requests(actor, status=st)]}
        if m == "POST" and p == "/api/hotel/modify-requests":
            req = app.inventory_service.submit_modify_request(
                actor, room_type_id=_int(b.get("room_type_id"), "room_type_id"),
                request_type=str(b.get("request_type", "PRICE")),
                target_start_date=_date(b.get("target_start_date"), "target_start_date"),
                target_end_date=_date(b.get("target_end_date"), "target_end_date"),
                proposed_price=_dec(b.get("proposed_price"), "proposed_price", opt=True),
                proposed_available=_int(b.get("proposed_available"), "proposed_available", opt=True),
                content=str(b.get("content", "")), order_no=b.get("order_no"),
            )
            return HTTPStatus.CREATED, {"request": req.to_dict()}
        if m == "POST" and (mt := re.fullmatch(r"/api/hotel/modify-requests/(\d+)/review", p)):
            req = app.inventory_service.review_modify_request(
                actor, int(mt.group(1)), approved=_bool(b.get("approved")), comment=str(b.get("comment", ""))
            )
            return HTTPStatus.OK, {"request": req.to_dict()}
        if m == "POST" and p == "/api/hotel/closures":
            hid = _int(b.get("hotel_id", getattr(actor, "hotel_id", None)), "hotel_id")
            return HTTPStatus.CREATED, app.hotel_service.set_temporary_closure(
                actor, hotel_id=hid, start_date=_date(b.get("start_date"), "start_date"),
                end_date=_date(b.get("end_date"), "end_date"), reason=str(b.get("reason", "")),
            )
        if m == "GET" and p == "/api/hotel/closures/affected-orders":
            return HTTPStatus.OK, {"affected_orders": app.hotel_service.list_closure_affected_orders(actor, hotel_id=_int(q.get("hotel_id"), "hotel_id", opt=True))}
        if m == "GET" and p == "/api/hotel/staff":
            return HTTPStatus.OK, {"staff": [a.to_dict() for a in app.auth_service.list_accounts(actor)]}
        if m == "POST" and p == "/api/hotel/staff":
            hid = _int(b.get("hotel_id", getattr(actor, "hotel_id", None)), "hotel_id")
            try:
                role = StaffRole(str(b.get("role", StaffRole.RECEPTIONIST.value)))
            except ValueError as exc:
                raise ValidationError("角色必须是「店长」或「前台」") from exc
            staff = app.auth_service.create_staff_account(
                actor, hotel_id=hid, username=str(b.get("username", "")), name=str(b.get("name", "")),
                phone=str(b.get("phone", "")), password=str(b.get("password", "")), role=role,
            )
            return HTTPStatus.CREATED, {"staff": staff.to_dict()}

        # 平台管理员与日志
        if m == "POST" and (mt := re.fullmatch(r"/api/admin/hotels/(\d+)/(review|takedown|restore)", p)):
            hid, act = int(mt.group(1)), mt.group(2)
            if act == "review":
                return HTTPStatus.OK, app.hotel_service.review_onboarding(
                    actor, hid, approved=_bool(b.get("approved")), reject_reason=str(b.get("reject_reason", "")),
                    manager_username=b.get("manager_username"), manager_password=b.get("manager_password"),
                )
            if act == "takedown":
                return HTTPStatus.OK, {"hotel": app.hotel_service.takedown_hotel(actor, hid, str(b.get("reason", ""))).to_dict()}
            return HTTPStatus.OK, {"hotel": app.hotel_service.restore_hotel(actor, hid).to_dict()}
        if m == "GET" and p == "/api/admin/accounts":
            accs = app.auth_service.list_accounts(actor, account_type=q.get("account_type") or None, hotel_id=_int(q.get("hotel_id"), "hotel_id", opt=True))
            return HTTPStatus.OK, {"accounts": [a.to_dict() for a in accs]}
        if m == "POST" and (mt := re.fullmatch(r"/api/admin/accounts/(\d+)/status", p)):
            return HTTPStatus.OK, {"account": app.auth_service.set_account_status(actor, int(mt.group(1)), enabled=_bool(b.get("enabled"), True)).to_dict()}
        if m == "GET" and p == "/api/logs":
            logs = app.audit_service.list_logs(
                actor, hotel_id=_int(q.get("hotel_id"), "hotel_id", opt=True),
                operator_id=_int(q.get("operator_id"), "operator_id", opt=True),
                operation_type=q.get("operation_type") or None, limit=_int(q.get("limit"), "limit", 200),
            )
            return HTTPStatus.OK, {"logs": [x.to_dict() for x in logs]}
        if m == "POST" and p == "/api/admin/scheduler/run":
            if actor.account_type != "PLATFORM_ADMIN":
                raise AuthorizationError("只有平台管理员可以手动触发定时扫描任务")
            return HTTPStatus.OK, app.scheduler.run_all_once()

        raise NotFoundError(f"未找到接口：{m} {p}")


class HotelHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], app: BookingApplication) -> None:
        self.app = app
        self.router = RestApiRouter(app)
        super().__init__(server_address, HotelRequestHandler)


class HotelRequestHandler(BaseHTTPRequestHandler):
    server: HotelHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        _ = (format, args)

    def _send(self, status: int, content: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def _send_json(self, status: int, payload: Any) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _dispatch(self, method: str) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        if method == "GET" and (path == "/" or path.startswith("/static/")):
            rel = "index.html" if path == "/" else path[len("/static/"):]
            try:
                data, ctype = self.server.router.load_static_file(rel)
                self._send(HTTPStatus.OK, data, ctype)
            except NotFoundError as err:
                self._send_json(err.status_code, {"error": err.error_code, "message": err.message})
            return
        if path.startswith("/api/"):
            body: dict[str, Any] = {}
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0 and method in {"POST", "PUT", "PATCH"}:
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                    if not isinstance(body, dict):
                        raise ValueError("JSON body must be an object")
                except (UnicodeDecodeError, ValueError):
                    self._send_json(400, {"error": "VALIDATION_ERROR", "message": "请求体必须是合法 JSON 对象"})
                    return
            st, payload = self.server.router.dispatch_api(method, self.path, body=body, headers=dict(self.headers.items()))
            self._send_json(st, payload)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "message": "接口路径不存在"})

    do_GET = lambda self: self._dispatch("GET")  # noqa: E731
    do_POST = lambda self: self._dispatch("POST")  # noqa: E731
    do_PUT = lambda self: self._dispatch("PUT")  # noqa: E731
    do_PATCH = lambda self: self._dispatch("PATCH")  # noqa: E731
    do_DELETE = lambda self: self._dispatch("DELETE")  # noqa: E731


def create_server(app: BookingApplication, host: str = "127.0.0.1", port: int = 8000) -> HotelHTTPServer:
    return HotelHTTPServer((host, port), app)
