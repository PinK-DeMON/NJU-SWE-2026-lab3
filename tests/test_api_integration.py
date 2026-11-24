"""REST API 端到端集成测试（通过 RestApiRouter 覆盖三端完整 HTTP 调用链路）。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from hotel_booking.seed import seed_demo_data
from hotel_booking.services import BookingApplication
from hotel_booking.web.server import RestApiRouter


def _call(
    router: RestApiRouter,
    method: str,
    path: str,
    *,
    token: str | None = None,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return router.dispatch_api(method, path, body=payload, headers=headers)


@pytest.fixture
def api_env(tmp_path: Path):
    """初始化带示范数据的应用与 REST API 路由器。"""
    app = BookingApplication(tmp_path / "api_test.db")
    seed_demo_data(app)
    router = RestApiRouter(app)
    try:
        yield router, app
    finally:
        app.close()


def test_full_three_portal_rest_lifecycle(api_env) -> None:
    """完整走通：静态页面加载 -> 游客搜索 -> 顾客预订 -> 前台确认/入住/退房 -> 管理员审日志与防删。"""
    router, app = api_env
    today = app.now_provider().date()
    check_in = today.isoformat()
    check_out = (today + timedelta(days=2)).isoformat()

    # 1. 健康检查与前端静态资源加载
    code, health = _call(router, "GET", "/api/health")
    assert code == 200 and health["status"] == "ok"
    html_bytes, content_type = router.load_static_file("index.html")
    assert "text/html" in content_type
    assert "云栖" in html_bytes.decode("utf-8")

    # 2. 游客免登录搜索空房
    code, search = _call(
        router,
        "GET",
        f"/api/search?city=%E4%B8%8A%E6%B5%B7&check_in={check_in}&check_out={check_out}&adults=2",
    )
    assert code == 200
    assert len(search["results"]) >= 1
    rt_id = search["results"][0]["room_type"]["room_type_id"]

    # 3. 顾客登录并提交预订
    code, c_login = _call(
        router,
        "POST",
        "/api/auth/login",
        payload={"username": "13800138001", "password": "Guest@123"},
    )
    assert code == 200
    c_token = c_login["token"]

    code, book_res = _call(
        router,
        "POST",
        "/api/orders",
        token=c_token,
        payload={
            "room_type_id": rt_id,
            "check_in_date": check_in,
            "check_out_date": check_out,
            "room_count": 1,
            "adults_per_room": 2,
            "children_per_room": 0,
            "guest_name": "李华",
            "guest_phone": "13800138001",
            "idempotency_key": "api-idem-1",
        },
    )
    assert code == 201
    order_no = book_res["order"]["order_no"]

    # 4. 酒店前台登录、查看脱敏列表与完整详情、确认订单、办理入住与退房
    code, r_login = _call(
        router,
        "POST",
        "/api/auth/login",
        payload={"username": "front_sh1", "password": "Hotel@123"},
    )
    assert code == 200
    r_token = r_login["token"]

    code, list_res = _call(router, "GET", "/api/orders", token=r_token)
    assert code == 200
    matched = [o for o in list_res["orders"] if o["order_no"] == order_no][0]
    assert matched["guest_phone"] == "138****8001"

    code, detail_res = _call(router, "GET", f"/api/orders/{order_no}", token=r_token)
    assert code == 200
    assert detail_res["order"]["guest_phone"] == "13800138001"

    code, _ = _call(router, "POST", f"/api/orders/{order_no}/confirm", token=r_token)
    assert code == 200

    code, rooms_res = _call(
        router, "GET", f"/api/hotel/rooms?room_type_id={rt_id}", token=r_token
    )
    free_room = [r["room_number"] for r in rooms_res["rooms"] if r["status"] == "空闲"][0]
    code, ci_res = _call(
        router,
        "POST",
        f"/api/orders/{order_no}/check-in",
        token=r_token,
        payload={"room_numbers": [free_room]},
    )
    assert code == 200 and ci_res["order"]["status"] == "已入住"

    code, co_res = _call(router, "POST", f"/api/orders/{order_no}/check-out", token=r_token)
    assert code == 200 and co_res["order"]["status"] == "已完成"

    # 5. 平台管理员登录查看日志、验证日志禁止删除、触发定时任务扫描
    code, a_login = _call(
        router,
        "POST",
        "/api/auth/login",
        payload={"username": "admin", "password": "Admin@123"},
    )
    assert code == 200
    a_token = a_login["token"]

    code, logs_res = _call(router, "GET", "/api/logs", token=a_token)
    assert code == 200 and len(logs_res["logs"]) > 0

    code, del_res = _call(router, "DELETE", "/api/logs/1", token=a_token)
    assert code == 403 and "不可修改或删除" in del_res["message"]

    code, sched_res = _call(router, "POST", "/api/admin/scheduler/run", token=a_token)
    assert code == 200 and "timeout_cancelled" in sched_res
