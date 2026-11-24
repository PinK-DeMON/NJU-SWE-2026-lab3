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
from hotel_booking.domain.enums import (
    HotelStatus,
    OrderStatus,
    ReviewStatus,
    RoomStatus,
    StaffRole,
)
from hotel_booking.exceptions import (
    AuthorizationError,
    HotelBookingError,
    NotFoundError,
    ValidationError,
)
from hotel_booking.services import BookingApplication

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _parse_int(value: Any, field_name: str, default: int | None = None) -> int:
    if value is None or value == "":
        if default is not None:
            return default
        raise ValidationError(f"缺少必填整数参数：{field_name}")
    try:
        return int(value)
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"参数 {field_name} 必须是整数") from exc


def _parse_optional_int(value: Any, field_name: str) -> int | None:
    if value is None or value == "":
        return None
    return _parse_int(value, field_name)


def _parse_decimal(
    value: Any, field_name: str, *, allow_none: bool = False
) -> Decimal | None:
    if value is None or value == "":
        if allow_none:
            return None
        raise ValidationError(f"缺少必填金额参数：{field_name}")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"参数 {field_name} 必须是有效数字") from exc


def _parse_date_param(value: Any, field_name: str) -> date:
    if not value:
        raise ValidationError(f"缺少必填日期参数：{field_name}")
    try:
        return parse_date(str(value))
    except ValueError as exc:
        raise ValidationError(f"参数 {field_name} 日期格式应为 YYYY-MM-DD") from exc


def _parse_optional_date(value: Any, field_name: str) -> date | None:
    if not value:
        return None
    return _parse_date_param(value, field_name)


def _parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


class RestApiRouter:
    """传输无关的 REST API 路由分发器（供 HTTP Server 与集成测试复用）。"""

    def __init__(self, app: BookingApplication) -> None:
        self.app = app

    @staticmethod
    def _extract_token(headers: dict[str, str]) -> str | None:
        lowered = {k.lower(): v for k, v in headers.items()}
        auth = lowered.get("authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        return lowered.get("x-auth-token")

    def _require_actor(self, headers: dict[str, str]):
        return self.app.auth_service.authenticate_token(self._extract_token(headers))

    @staticmethod
    def load_static_file(rel_path: str) -> tuple[bytes, str]:
        """读取静态前端文件并返回 (字节内容, Content-Type)。"""
        safe_path = (STATIC_DIR / rel_path.lstrip("/")).resolve()
        if (
            not str(safe_path).startswith(str(STATIC_DIR.resolve()))
            or not safe_path.is_file()
        ):
            raise NotFoundError("静态资源不存在")
        mime, _ = mimetypes.guess_type(str(safe_path))
        return safe_path.read_bytes(), f"{mime or 'application/octet-stream'}; charset=utf-8"

    def dispatch_api(
        self,
        method: str,
        raw_path: str,
        *,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """解析 URL 与查询参数，执行对应业务路由并捕获领域异常转为标准 JSON 响应。"""
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
        req_headers = headers or {}
        req_body = body or {}

        try:
            status, payload = self._route(method.upper(), path, query, req_body, req_headers)
            return int(status), payload
        except HotelBookingError as err:
            return err.status_code, {
                "error": err.error_code,
                "message": err.message,
                "details": err.details,
            }
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return int(HTTPStatus.INTERNAL_SERVER_ERROR), {
                "error": "INTERNAL_ERROR",
                "message": f"服务器内部错误：{exc}",
            }

    def _route(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        body: dict[str, Any],
        headers: dict[str, str],
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        app = self.app

        # ---------- 1. 公开接口与认证 ----------
        if method == "GET" and path == "/api/health":
            return HTTPStatus.OK, {
                "status": "ok",
                "server_time": app.now_provider().isoformat(),
            }

        if method == "POST" and path == "/api/auth/register":
            customer = app.auth_service.register_customer(
                phone=str(body.get("phone", "")),
                name=str(body.get("name", "")),
                password=str(body.get("password", "")),
            )
            return HTTPStatus.CREATED, {"account": customer.to_dict()}

        if method == "POST" and path == "/api/auth/login":
            token, account = app.auth_service.login(
                username=str(body.get("username", "")),
                password=str(body.get("password", "")),
            )
            return HTTPStatus.OK, {"token": token, "account": account.to_dict()}

        if method == "POST" and path == "/api/auth/logout":
            token = self._extract_token(headers)
            if token:
                app.auth_service.logout(token)
            return HTTPStatus.OK, {"message": "已退出登录"}

        if method == "GET" and path == "/api/auth/me":
            actor = self._require_actor(headers)
            return HTTPStatus.OK, {"account": actor.to_dict()}

        if method == "GET" and path == "/api/search":
            today = app.now_provider().date()
            check_in = (
                _parse_date_param(query["check_in"], "check_in")
                if "check_in" in query
                else today
            )
            check_out = (
                _parse_date_param(query["check_out"], "check_out")
                if "check_out" in query
                else check_in + timedelta(days=1)
            )
            res = app.booking_service.search_available_room_types(
                city=query.get("city", "上海"),
                check_in_date=check_in,
                check_out_date=check_out,
                adults_per_room=_parse_int(query.get("adults"), "adults", 2),
                children_per_room=_parse_int(query.get("children"), "children", 0),
                room_count=_parse_int(query.get("room_count"), "room_count", 1),
                bed_type=query.get("bed_type") or None,
                min_price=_parse_decimal(
                    query.get("min_price"), "min_price", allow_none=True
                ),
                max_price=_parse_decimal(
                    query.get("max_price"), "max_price", allow_none=True
                ),
                sort_by=query.get("sort_by", "price_asc"),
            )
            return HTTPStatus.OK, res

        if method == "GET" and path == "/api/hotels":
            status_val = query.get("status")
            status_enum = HotelStatus(status_val) if status_val else None
            hotels = app.hotel_service.list_hotels(
                city=query.get("city") or None, status=status_enum
            )
            return HTTPStatus.OK, {"hotels": [h.to_dict() for h in hotels]}

        if method == "POST" and path == "/api/hotels/apply":
            hotel = app.hotel_service.apply_for_onboarding(
                name=str(body.get("name", "")),
                city=str(body.get("city", "")),
                address=str(body.get("address", "")),
                star_rating=_parse_int(body.get("star_rating"), "star_rating", 4),
                contact_name=str(body.get("contact_name", "")),
                contact_phone=str(body.get("contact_phone", "")),
                phone=str(body.get("phone", "")),
                description=str(body.get("description", "")),
                image_url=str(body.get("image_url", "")),
            )
            return HTTPStatus.CREATED, {"hotel": hotel.to_dict()}

        match = re.fullmatch(r"/api/hotels/(\d+)", path)
        if method == "GET" and match:
            return HTTPStatus.OK, app.hotel_service.get_hotel_detail(int(match.group(1)))

        # ---------- 2. 订单与站内消息 ----------
        if method == "GET" and path == "/api/orders":
            actor = self._require_actor(headers)
            status_enum = OrderStatus(query["status"]) if query.get("status") else None
            orders = app.booking_service.list_orders(
                actor,
                status=status_enum,
                hotel_id=_parse_optional_int(query.get("hotel_id"), "hotel_id"),
                check_in_date=_parse_optional_date(
                    query.get("check_in_date"), "check_in_date"
                ),
                keyword=query.get("keyword") or None,
            )
            return HTTPStatus.OK, {"orders": orders}

        if method == "POST" and path == "/api/orders":
            actor = self._require_actor(headers)
            res = app.booking_service.create_order(
                actor,
                room_type_id=_parse_int(body.get("room_type_id"), "room_type_id"),
                check_in_date=_parse_date_param(
                    body.get("check_in_date"), "check_in_date"
                ),
                check_out_date=_parse_date_param(
                    body.get("check_out_date"), "check_out_date"
                ),
                room_count=_parse_int(body.get("room_count"), "room_count", 1),
                adults_per_room=_parse_int(
                    body.get("adults_per_room"), "adults_per_room", 2
                ),
                children_per_room=_parse_int(
                    body.get("children_per_room"), "children_per_room", 0
                ),
                guest_name=str(body.get("guest_name", "")),
                guest_phone=str(body.get("guest_phone", "")),
                idempotency_key=body.get("idempotency_key"),
                confirm_duplicate=_parse_bool(body.get("confirm_duplicate"), False),
            )
            code = HTTPStatus.OK if res.get("duplicate_warning") else HTTPStatus.CREATED
            return code, res

        match = re.fullmatch(r"/api/orders/([^/]+)", path)
        if match:
            order_no = match.group(1)
            actor = self._require_actor(headers)
            if method == "GET":
                return HTTPStatus.OK, {
                    "order": app.booking_service.get_order_detail(actor, order_no)
                }
            if method == "PATCH":
                updated = app.booking_service.modify_order(
                    actor,
                    order_no,
                    new_check_in_date=_parse_optional_date(
                        body.get("check_in_date"), "check_in_date"
                    ),
                    new_check_out_date=_parse_optional_date(
                        body.get("check_out_date"), "check_out_date"
                    ),
                    new_room_count=_parse_optional_int(
                        body.get("room_count"), "room_count"
                    ),
                    new_adults_per_room=_parse_optional_int(
                        body.get("adults_per_room"), "adults_per_room"
                    ),
                    new_children_per_room=_parse_optional_int(
                        body.get("children_per_room"), "children_per_room"
                    ),
                    new_guest_name=body.get("guest_name"),
                    new_guest_phone=body.get("guest_phone"),
                )
                return HTTPStatus.OK, {"order": updated.to_dict()}

        match = re.fullmatch(
            r"/api/orders/([^/]+)/(confirm|reject|cancel|check-in|check-out)", path
        )
        if method == "POST" and match:
            order_no, action = match.group(1), match.group(2)
            actor = self._require_actor(headers)
            if action == "confirm":
                return HTTPStatus.OK, {
                    "order": app.booking_service.confirm_order(actor, order_no).to_dict()
                }
            if action == "reject":
                return HTTPStatus.OK, {
                    "order": app.booking_service.reject_order(
                        actor, order_no, str(body.get("reason", ""))
                    ).to_dict()
                }
            if action == "cancel":
                return HTTPStatus.OK, {
                    "order": app.booking_service.cancel_order(
                        actor, order_no, str(body.get("reason", ""))
                    ).to_dict()
                }
            if action == "check-in":
                rooms = body.get("room_numbers", [])
                if not isinstance(rooms, list):
                    raise ValidationError("room_numbers 必须是字符串列表")
                return HTTPStatus.OK, {
                    "order": app.stay_service.check_in(
                        actor, order_no, [str(r) for r in rooms]
                    ).to_dict()
                }
            if action == "check-out":
                return HTTPStatus.OK, app.stay_service.check_out(actor, order_no)

        if method == "GET" and path == "/api/messages":
            actor = self._require_actor(headers)
            msgs = app.message_service.list_my_messages(
                actor, unread_only=_parse_bool(query.get("unread_only"), False)
            )
            return HTTPStatus.OK, {"messages": [m.to_dict() for m in msgs]}

        match = re.fullmatch(r"/api/messages/(\d+)/read", path)
        if method == "POST" and match:
            actor = self._require_actor(headers)
            app.message_service.mark_read(actor, int(match.group(1)))
            return HTTPStatus.OK, {"message": "已标记为已读"}

        # ---------- 3. 酒店工作台接口 ----------
        if path.startswith("/api/hotel/"):
            return self._route_hotel_portal(method, path, query, body, headers)

        # ---------- 4. 平台管理员与只读审计日志接口 ----------
        return self._route_admin_and_logs(method, path, query, body, headers)

    def _route_hotel_portal(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        body: dict[str, Any],
        headers: dict[str, str],
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        app = self.app
        actor = self._require_actor(headers)

        if method == "GET" and path == "/api/hotel/dashboard":
            return HTTPStatus.OK, app.booking_service.get_hotel_dashboard_stats(
                actor, target_date=_parse_optional_date(query.get("date"), "date")
            )

        if method == "PUT" and path == "/api/hotel/info":
            hotel_id = _parse_int(
                body.get("hotel_id", getattr(actor, "hotel_id", None)), "hotel_id"
            )
            hotel = app.hotel_service.update_hotel_info(
                actor,
                hotel_id,
                name=body.get("name"),
                city=body.get("city"),
                address=body.get("address"),
                star_rating=_parse_optional_int(body.get("star_rating"), "star_rating"),
                phone=body.get("phone"),
                description=body.get("description"),
                image_url=body.get("image_url"),
            )
            return HTTPStatus.OK, {"hotel": hotel.to_dict()}

        if method == "POST" and path == "/api/hotel/room-types":
            hotel_id = _parse_int(
                body.get("hotel_id", getattr(actor, "hotel_id", None)), "hotel_id"
            )
            base_price = _parse_decimal(body.get("base_price"), "base_price")
            assert base_price is not None
            room_nums = body.get("room_numbers")
            if isinstance(room_nums, str):
                room_nums = [x.strip() for x in room_nums.split(",") if x.strip()]
            rt, rooms = app.hotel_service.create_room_type(
                actor,
                hotel_id=hotel_id,
                name=str(body.get("name", "")),
                bed_type=str(body.get("bed_type", "")),
                max_occupancy=_parse_int(body.get("max_occupancy"), "max_occupancy"),
                total_rooms=_parse_int(body.get("total_rooms"), "total_rooms"),
                base_price=base_price,
                area_sqm=_parse_int(body.get("area_sqm"), "area_sqm", 30),
                breakfast_included=_parse_bool(body.get("breakfast_included"), False),
                room_numbers=room_nums,
            )
            return HTTPStatus.CREATED, {
                "room_type": rt.to_dict(),
                "rooms": [r.to_dict() for r in rooms],
            }

        match = re.fullmatch(r"/api/hotel/room-types/(\d+)", path)
        if method == "PUT" and match:
            rt = app.hotel_service.update_room_type(
                actor,
                int(match.group(1)),
                name=body.get("name"),
                bed_type=body.get("bed_type"),
                max_occupancy=_parse_optional_int(
                    body.get("max_occupancy"), "max_occupancy"
                ),
                area_sqm=_parse_optional_int(body.get("area_sqm"), "area_sqm"),
                breakfast_included=(
                    _parse_bool(body["breakfast_included"])
                    if "breakfast_included" in body
                    else None
                ),
                base_price=_parse_decimal(
                    body.get("base_price"), "base_price", allow_none=True
                ),
            )
            return HTTPStatus.OK, {"room_type": rt.to_dict()}

        if method == "GET" and path == "/api/hotel/rooms":
            status_enum = RoomStatus(query["status"]) if query.get("status") else None
            rooms = app.stay_service.list_rooms(
                actor,
                room_type_id=_parse_optional_int(
                    query.get("room_type_id"), "room_type_id"
                ),
                status=status_enum,
            )
            return HTTPStatus.OK, {"rooms": rooms}

        match = re.fullmatch(r"/api/hotel/rooms/(\d+)/status", path)
        if method == "PATCH" and match:
            try:
                target_status = RoomStatus(str(body.get("status", "")))
            except ValueError as exc:
                raise ValidationError("无效的房间状态") from exc
            res = app.stay_service.update_room_status(
                actor,
                int(match.group(1)),
                target_status,
                maintenance_end_date=_parse_optional_date(
                    body.get("maintenance_end_date"), "maintenance_end_date"
                ),
            )
            return HTTPStatus.OK, res

        if method == "GET" and path == "/api/hotel/inventory":
            today = app.now_provider().date()
            rt_id = _parse_int(query.get("room_type_id"), "room_type_id")
            start_d = (
                _parse_date_param(query["start_date"], "start_date")
                if "start_date" in query
                else today
            )
            end_d = (
                _parse_date_param(query["end_date"], "end_date")
                if "end_date" in query
                else start_d + timedelta(days=13)
            )
            items = app.inventory_service.get_inventory_calendar(
                actor, rt_id, start_d, end_d
            )
            return HTTPStatus.OK, {"inventories": [item.to_dict() for item in items]}

        if method == "PUT" and path == "/api/hotel/inventory":
            items = app.inventory_service.set_daily_inventory(
                actor,
                _parse_int(body.get("room_type_id"), "room_type_id"),
                _parse_date_param(body.get("start_date"), "start_date"),
                _parse_date_param(body.get("end_date"), "end_date"),
                available_count=_parse_optional_int(
                    body.get("available_count"), "available_count"
                ),
                price=_parse_decimal(body.get("price"), "price", allow_none=True),
            )
            return HTTPStatus.OK, {"inventories": [item.to_dict() for item in items]}

        if method == "PUT" and path == "/api/hotel/inventory/stop-sale":
            items = app.inventory_service.set_stop_sale(
                actor,
                _parse_int(body.get("room_type_id"), "room_type_id"),
                _parse_date_param(body.get("start_date"), "start_date"),
                _parse_date_param(body.get("end_date"), "end_date"),
                is_stopped=_parse_bool(body.get("is_stopped"), True),
            )
            return HTTPStatus.OK, {"inventories": [item.to_dict() for item in items]}

        if method == "GET" and path == "/api/hotel/modify-requests":
            status_enum = (
                ReviewStatus(query["status"]) if query.get("status") else None
            )
            reqs = app.inventory_service.list_modify_requests(actor, status=status_enum)
            return HTTPStatus.OK, {"requests": [r.to_dict() for r in reqs]}

        if method == "POST" and path == "/api/hotel/modify-requests":
            req = app.inventory_service.submit_modify_request(
                actor,
                room_type_id=_parse_int(body.get("room_type_id"), "room_type_id"),
                request_type=str(body.get("request_type", "PRICE")),
                target_start_date=_parse_date_param(
                    body.get("target_start_date"), "target_start_date"
                ),
                target_end_date=_parse_date_param(
                    body.get("target_end_date"), "target_end_date"
                ),
                proposed_price=_parse_decimal(
                    body.get("proposed_price"), "proposed_price", allow_none=True
                ),
                proposed_available=_parse_optional_int(
                    body.get("proposed_available"), "proposed_available"
                ),
                content=str(body.get("content", "")),
                order_no=body.get("order_no"),
            )
            return HTTPStatus.CREATED, {"request": req.to_dict()}

        match = re.fullmatch(r"/api/hotel/modify-requests/(\d+)/review", path)
        if method == "POST" and match:
            req = app.inventory_service.review_modify_request(
                actor,
                int(match.group(1)),
                approved=_parse_bool(body.get("approved"), False),
                comment=str(body.get("comment", "")),
            )
            return HTTPStatus.OK, {"request": req.to_dict()}

        if method == "POST" and path == "/api/hotel/closures":
            hotel_id = _parse_int(
                body.get("hotel_id", getattr(actor, "hotel_id", None)), "hotel_id"
            )
            res = app.hotel_service.set_temporary_closure(
                actor,
                hotel_id=hotel_id,
                start_date=_parse_date_param(body.get("start_date"), "start_date"),
                end_date=_parse_date_param(body.get("end_date"), "end_date"),
                reason=str(body.get("reason", "")),
            )
            return HTTPStatus.CREATED, res

        if method == "GET" and path == "/api/hotel/closures/affected-orders":
            items = app.hotel_service.list_closure_affected_orders(
                actor,
                hotel_id=_parse_optional_int(query.get("hotel_id"), "hotel_id"),
            )
            return HTTPStatus.OK, {"affected_orders": items}

        if method == "GET" and path == "/api/hotel/staff":
            staff = app.auth_service.list_accounts(actor)
            return HTTPStatus.OK, {"staff": [acc.to_dict() for acc in staff]}

        if method == "POST" and path == "/api/hotel/staff":
            hotel_id = _parse_int(
                body.get("hotel_id", getattr(actor, "hotel_id", None)), "hotel_id"
            )
            try:
                role = StaffRole(str(body.get("role", StaffRole.RECEPTIONIST.value)))
            except ValueError as exc:
                raise ValidationError("角色必须是「店长」或「前台」") from exc
            staff = app.auth_service.create_staff_account(
                actor,
                hotel_id=hotel_id,
                username=str(body.get("username", "")),
                name=str(body.get("name", "")),
                phone=str(body.get("phone", "")),
                password=str(body.get("password", "")),
                role=role,
            )
            return HTTPStatus.CREATED, {"staff": staff.to_dict()}

        raise NotFoundError(f"未找到接口：{method} {path}")

    def _route_admin_and_logs(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        body: dict[str, Any],
        headers: dict[str, str],
    ) -> tuple[HTTPStatus, dict[str, Any]]:
        app = self.app

        match = re.fullmatch(r"/api/admin/hotels/(\d+)/(review|takedown|restore)", path)
        if method == "POST" and match:
            hotel_id, action = int(match.group(1)), match.group(2)
            actor = self._require_actor(headers)
            if action == "review":
                res = app.hotel_service.review_onboarding(
                    actor,
                    hotel_id,
                    approved=_parse_bool(body.get("approved"), False),
                    reject_reason=str(body.get("reject_reason", "")),
                    manager_username=body.get("manager_username"),
                    manager_password=body.get("manager_password"),
                )
                return HTTPStatus.OK, res
            if action == "takedown":
                hotel = app.hotel_service.takedown_hotel(
                    actor, hotel_id, str(body.get("reason", ""))
                )
                return HTTPStatus.OK, {"hotel": hotel.to_dict()}
            if action == "restore":
                hotel = app.hotel_service.restore_hotel(actor, hotel_id)
                return HTTPStatus.OK, {"hotel": hotel.to_dict()}

        if method == "GET" and path == "/api/admin/accounts":
            actor = self._require_actor(headers)
            accounts = app.auth_service.list_accounts(
                actor,
                account_type=query.get("account_type") or None,
                hotel_id=_parse_optional_int(query.get("hotel_id"), "hotel_id"),
            )
            return HTTPStatus.OK, {"accounts": [acc.to_dict() for acc in accounts]}

        match = re.fullmatch(r"/api/admin/accounts/(\d+)/status", path)
        if method == "POST" and match:
            actor = self._require_actor(headers)
            acc = app.auth_service.set_account_status(
                actor,
                int(match.group(1)),
                enabled=_parse_bool(body.get("enabled"), True),
            )
            return HTTPStatus.OK, {"account": acc.to_dict()}

        if method == "GET" and path == "/api/logs":
            actor = self._require_actor(headers)
            logs = app.audit_service.list_logs(
                actor,
                hotel_id=_parse_optional_int(query.get("hotel_id"), "hotel_id"),
                operator_id=_parse_optional_int(
                    query.get("operator_id"), "operator_id"
                ),
                operation_type=query.get("operation_type") or None,
                limit=_parse_int(query.get("limit"), "limit", 200),
            )
            return HTTPStatus.OK, {"logs": [log.to_dict() for log in logs]}

        if path.startswith("/api/logs") and method in {"PUT", "PATCH", "DELETE"}:
            raise AuthorizationError("操作记录只读，任何角色不可修改或删除")

        if method == "POST" and path == "/api/admin/scheduler/run":
            actor = self._require_actor(headers)
            if actor.account_type != "PLATFORM_ADMIN":
                raise AuthorizationError("只有平台管理员可以手动触发定时扫描任务")
            return HTTPStatus.OK, app.scheduler.run_all_once()

        raise NotFoundError(f"未找到接口：{method} {path}")


class HotelHTTPServer(ThreadingHTTPServer):
    """持有 RestApiRouter 与 BookingApplication 实例的多线程 HTTP 服务器。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        app: BookingApplication,
    ) -> None:
        self.app = app
        self.router = RestApiRouter(app)
        super().__init__(server_address, HotelRequestHandler)


class HotelRequestHandler(BaseHTTPRequestHandler):
    """HTTP 协议适配层，将请求委托给 RestApiRouter 或静态资源加载器。"""

    server: HotelHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        _ = (format, args)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, rel_path: str) -> None:
        try:
            content, content_type = self.server.router.load_static_file(rel_path)
        except NotFoundError as err:
            self._send_json(
                err.status_code, {"error": err.error_code, "message": err.message}
            )
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("请求体必须是合法 JSON") from exc
        if not isinstance(data, dict):
            raise ValidationError("请求体必须是 JSON 对象")
        return data

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if method == "GET" and path == "/":
            self._send_static("index.html")
            return
        if method == "GET" and path.startswith("/static/"):
            self._send_static(path[len("/static/") :])
            return
        if path.startswith("/api/"):
            try:
                body = self._read_json_body() if method in {"POST", "PUT", "PATCH"} else {}
            except ValidationError as err:
                self._send_json(
                    err.status_code, {"error": err.error_code, "message": err.message}
                )
                return
            headers = {k: v for k, v in self.headers.items()}
            status, payload = self.server.router.dispatch_api(
                method, self.path, body=body, headers=headers
            )
            self._send_json(status, payload)
            return
        self._send_json(
            HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "message": "接口路径不存在"}
        )

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")


def create_server(
    app: BookingApplication,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> HotelHTTPServer:
    """创建并返回绑定指定地址的 HotelHTTPServer 实例。"""
    return HotelHTTPServer((host, port), app)
