"""REST API 端到端集成测试（覆盖三端完整 HTTP 调用链路）。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from hotel_booking.seed import seed_demo_data
from hotel_booking.services import BookingApplication
from hotel_booking.web.server import RestApiRouter


def _call(router: RestApiRouter, method: str, path: str, *, token: str | None = None, payload: dict[str, Any] | None = None):
    return router.dispatch_api(method, path, body=payload, headers={"Authorization": f"Bearer {token}"} if token else {})


@pytest.fixture
def api_env(tmp_path: Path):
    app = BookingApplication(tmp_path / "api_test.db")
    seed_demo_data(app)
    try:
        yield RestApiRouter(app), app
    finally:
        app.close()


def test_full_three_portal_rest_lifecycle(api_env) -> None:
    router, app = api_env
    today = app.now_provider().date()
    ci, co = today.isoformat(), (today + timedelta(days=2)).isoformat()

    code, health = _call(router, "GET", "/api/health")
    assert code == 200 and health["status"] == "ok"
    html, ctype = router.load_static_file("index.html")
    assert "text/html" in ctype and "云栖" in html.decode("utf-8")

    code, search = _call(router, "GET", f"/api/search?city=%E4%B8%8A%E6%B5%B7&check_in={ci}&check_out={co}&adults=2")
    assert code == 200 and len(search["results"]) >= 1
    rt_id = search["results"][0]["room_type"]["room_type_id"]

    c_tok = _call(router, "POST", "/api/auth/login", payload={"username": "13800138001", "password": "Guest@123"})[1]["token"]
    code, booked = _call(router, "POST", "/api/orders", token=c_tok, payload={
        "room_type_id": rt_id, "check_in_date": ci, "check_out_date": co, "room_count": 1,
        "adults_per_room": 2, "children_per_room": 0, "guest_name": "李华", "guest_phone": "13800138001", "idempotency_key": "api-1",
    })
    assert code == 201
    ono = booked["order"]["order_no"]

    r_tok = _call(router, "POST", "/api/auth/login", payload={"username": "front_sh1", "password": "Hotel@123"})[1]["token"]
    assert [o for o in _call(router, "GET", "/api/orders", token=r_tok)[1]["orders"] if o["order_no"] == ono][0]["guest_phone"] == "138****8001"
    assert _call(router, "GET", f"/api/orders/{ono}", token=r_tok)[1]["order"]["guest_phone"] == "13800138001"
    assert _call(router, "POST", f"/api/orders/{ono}/confirm", token=r_tok)[0] == 200

    free_room = [r["room_number"] for r in _call(router, "GET", f"/api/hotel/rooms?room_type_id={rt_id}", token=r_tok)[1]["rooms"] if r["status"] == "空闲"][0]
    assert _call(router, "POST", f"/api/orders/{ono}/check-in", token=r_tok, payload={"room_numbers": [free_room]})[1]["order"]["status"] == "已入住"
    assert _call(router, "POST", f"/api/orders/{ono}/check-out", token=r_tok)[1]["order"]["status"] == "已完成"

    a_tok = _call(router, "POST", "/api/auth/login", payload={"username": "admin", "password": "Admin@123"})[1]["token"]
    assert len(_call(router, "GET", "/api/logs", token=a_tok)[1]["logs"]) > 0
    del_code, del_res = _call(router, "DELETE", "/api/logs/1", token=a_tok)
    assert del_code == 403 and "不可修改或删除" in del_res["message"]
    assert _call(router, "POST", "/api/admin/scheduler/run", token=a_tok)[0] == 200
