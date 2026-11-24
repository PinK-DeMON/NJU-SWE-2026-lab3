"""酒店预订系统（云栖）本地启动入口。"""

from __future__ import annotations

import argparse
from pathlib import Path

from hotel_booking.config import DEFAULT_DB_PATH
from hotel_booking.seed import seed_demo_data
from hotel_booking.services import BookingApplication
from hotel_booking.web.server import create_server


def main() -> None:
    """解析命令行参数，初始化数据库与示范数据，启动定时任务与本地 HTTP 服务。"""
    parser = argparse.ArgumentParser(description="启动云栖酒店预订系统本地 Web 服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听主机地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB_PATH),
        help="SQLite 数据库文件路径（默认 hotel_booking.db）",
    )
    parser.add_argument(
        "--no-seed",
        action="store_true",
        help="跳过默认演示数据注入",
    )
    args = parser.parse_args()

    app = BookingApplication(Path(args.db))
    if not args.no_seed:
        seed_res = seed_demo_data(app)
        print(f"[初始化] {seed_res['message']}")

    app.scheduler.start_background()
    server = create_server(app, host=args.host, port=args.port)
    print(f"[启动成功] 云栖酒店预订系统已运行：http://{args.host}:{args.port}")
    print("[演示账号] 顾客: 13800138000 / Guest@123 | 店长: manager_sh1 / Hotel@123 | "
          "前台: front_sh1 / Hotel@123 | 管理员: admin / Admin@123")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[正在停止] 正在关闭服务与数据库连接...")
    finally:
        server.server_close()
        app.close()


if __name__ == "__main__":
    main()
