# 云栖酒店预订系统（实验三软件实现）

基于软件工程实验二设计的 UML 类图、组件图、用例图、状态图、时序图与 UI 原型实现的多角色酒店预订与管理平台（Python 3 + SQLite + 本地 Web 三端界面，零外部运行依赖）。

## 架构与 UML 映射

- `hotel_booking/domain/`：对应 **UML 类图**（`Account`/`Customer`/`Staff`/`Manager`/`Receptionist`/`PlatformAdmin`、`Hotel`/`RoomType`/`Room`/`DailyInventory`/`ClosureRecord`、`Order`/`OrderNight`/`ModifyRequest`、`Message`/`OperationLog` 与全部枚举及状态机约束）。
- `hotel_booking/data_access/`：对应 **UML 组件图 · 数据访问层**（SQLite WAL 模式、`BEGIN IMMEDIATE` 原子事务、防超卖条件 `UPDATE`、只读审计日志防篡改触发器）。
- `hotel_booking/services/`：对应 **UML 组件图 · 7 个业务模块 + 定时任务调度器**（账号与权限、酒店与房型、库存与价格、预订与订单、入住与退房、消息通知、审计日志、定时任务调度器）。
- `hotel_booking/web/`：对应 **UML 组件图 · 表现层**（REST API 服务 + 顾客端 / 酒店工作台 / 平台管理后台三端前端）。

## 快速运行

```bash
# 在 lab3/code 目录下启动本地 Web 服务（默认 http://127.0.0.1:8000）
python run_server.py
```

默认演示账号：
- **顾客**：`13800138000` / `Guest@123`
- **酒店店长（外滩店）**：`manager_sh1` / `Hotel@123`
- **酒店前台（外滩店）**：`front_sh1` / `Hotel@123`
- **平台管理员**：`admin` / `Admin@123`

## 构建与测试

```bash
# 运行全部单元测试、并发防超卖测试与 REST API 集成测试
python -m pytest

# 检查代码语法编译
python -m compileall hotel_booking run_server.py tests
```
