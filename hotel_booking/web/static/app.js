/* 云栖酒店预订系统 · 三端交互前端（事件委托 + 通用表格渲染精简版） */
(() => {
  "use strict";
  const todayISO = (off = 0) => new Date(Date.now() + off * 86400000).toISOString().slice(0, 10);
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const PILL = {
    待确认: "pill-warn", 待审核: "pill-warn", 临时停业: "pill-warn", 已确认: "pill-info",
    已入住: "pill-ok", 营业中: "pill-ok", 启用: "pill-ok", 通过: "pill-ok", 可售: "pill-ok", 正常: "pill-ok",
    已完成: "pill-done", 已读: "pill-done", 已取消: "pill-bad", 已拒绝: "pill-bad",
    未入住: "pill-bad", 已下架: "pill-bad", 禁用: "pill-bad", 驳回: "pill-bad", 停售: "pill-bad",
  };
  const pill = (st) => `<span class="pill ${PILL[st] || "pill-done"}">${esc(st)}</span>`;
  const table = (cols, rows, empty = "暂无数据") =>
    `<div class="table-wrap"><table class="table"><thead><tr>${cols.map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${
      rows.length ? rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("") : `<tr><td colspan="${cols.length}" class="empty">${empty}</td></tr>`
    }</tbody></table></div>`;

  const S = {
    token: localStorage.getItem("hb_token") || "", account: null,
    cTab: "search", hTab: "dashboard", aTab: "review", orderFilter: "",
    q: { city: "上海", check_in: todayISO(1), check_out: todayISO(3), adults: 2, children: 0, room_count: 1, bed_type: "", min_price: "", max_price: "", sort_by: "price_asc" },
    search: null, orders: [], messages: [], dashboard: null, rooms: [], hotelDetail: null,
    rtId: null, inventories: [], reqs: [], affected: [], staff: [], hotels: [], accounts: [], logs: [],
  };

  function toast(msg, type = "info") {
    const el = Object.assign(document.createElement("div"), { className: `toast ${type}`, textContent: msg });
    document.getElementById("toast-root").appendChild(el);
    setTimeout(() => el.remove(), 3500);
  }
  const closeModal = () => { document.getElementById("modal-root").innerHTML = ""; };
  function openModal(title, html) {
    document.getElementById("modal-root").innerHTML = `
      <div class="mask" data-act="close-mask"><div class="modal">
        <div class="card-h"><div class="h3">${esc(title)}</div><button class="btn btn-ghost btn-sm" data-act="close-modal">关闭</button></div>
        ${html}
      </div></div>`;
  }

  async function api(path, opt = {}) {
    const headers = { "Content-Type": "application/json", ...(S.token ? { Authorization: `Bearer ${S.token}` } : {}) };
    const resp = await fetch(path, { method: opt.method || "GET", headers, body: opt.body ? JSON.stringify(opt.body) : undefined });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.message || `请求失败 (${resp.status})`);
    return data;
  }

  async function runSearch() {
    const qs = new URLSearchParams(Object.entries(S.q).filter(([, v]) => v !== "" && v !== null));
    S.search = await api(`/api/search?${qs}`);
  }

  async function loadView() {
    try {
      S.messages = S.account ? (await api("/api/messages")).messages : [];
      const role = S.account ? S.account.account_type : "GUEST";
      if (role === "GUEST" || role === "CUSTOMER") {
        if (S.cTab === "search" && !S.search) await runSearch();
        if (S.cTab === "orders" && S.account) S.orders = (await api(`/api/orders${S.orderFilter ? `?status=${encodeURIComponent(S.orderFilter)}` : ""}`)).orders;
      } else if (role === "MANAGER" || role === "RECEPTIONIST") {
        S.hotelDetail = await api(`/api/hotels/${S.account.hotel_id}`);
        if (S.hTab === "dashboard") S.dashboard = await api("/api/hotel/dashboard");
        else if (S.hTab === "orders") S.orders = (await api(`/api/orders${S.orderFilter ? `?status=${encodeURIComponent(S.orderFilter)}` : ""}`)).orders;
        else if (S.hTab === "stay") [S.orders, S.rooms] = [(await api("/api/orders")).orders, (await api("/api/hotel/rooms")).rooms];
        else if (S.hTab === "rooms") S.rooms = (await api("/api/hotel/rooms")).rooms;
        else if (S.hTab === "inventory") {
          const rts = S.hotelDetail.room_types || [];
          S.rtId = S.rtId || (rts[0] && rts[0].room_type_id);
          if (S.rtId) S.inventories = (await api(`/api/hotel/inventory?room_type_id=${S.rtId}&start_date=${todayISO(0)}&end_date=${todayISO(13)}`)).inventories;
        } else if (S.hTab === "closure") {
          S.reqs = (await api("/api/hotel/modify-requests")).requests;
          S.affected = (await api("/api/hotel/closures/affected-orders")).affected_orders;
        } else if (S.hTab === "staff" && role === "MANAGER") S.staff = (await api("/api/hotel/staff")).staff;
        else if (S.hTab === "logs") S.logs = (await api("/api/logs")).logs;
      } else {
        if (S.aTab === "review" || S.aTab === "hotels") [S.hotels, S.affected] = [(await api("/api/hotels")).hotels, (await api("/api/hotel/closures/affected-orders")).affected_orders];
        else if (S.aTab === "orders") S.orders = (await api("/api/orders")).orders;
        else if (S.aTab === "accounts") S.accounts = (await api("/api/admin/accounts")).accounts;
        else if (S.aTab === "logs") S.logs = (await api("/api/logs")).logs;
      }
    } catch (err) { toast(err.message, "err"); }
  }

  const refresh = async () => { await loadView(); render(); };

  function renderMsgs() {
    if (!S.messages.length) return `<div class="card pad empty">暂无站内消息</div>`;
    return `<div class="card pad col gap12">${S.messages.map((m) => `
      <div class="between center" style="padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:${m.is_read ? "#fff" : "#EFF6FF"}">
        <div><div class="strong">${m.is_read ? "" : "● "}${esc(m.title)}</div><div class="small muted mt8">${esc(m.content)} · ${esc(m.created_at || "")}</div></div>
        ${m.is_read ? pill("已读") : `<button class="btn btn-light btn-sm" data-act="read-msg" data-id="${m.message_id}">标为已读</button>`}
      </div>`).join("")}</div>`;
  }

  const renderLogs = () => `<div class="card pad"><div class="card-h"><div class="h3">只读操作日志（不可修改或删除）</div><span class="small muted">共 ${S.logs.length} 条</span></div>${
    table(["时间", "角色", "类型", "目标", "变更前", "变更后"], S.logs.map((l) => [
      `<span class="small">${esc(l.created_at)}</span>`, esc(l.operator_role), `<b>${esc(l.operation_type)}</b>`,
      `${esc(l.target_type)}:${esc(l.target_id)}`, `<span class="small muted">${esc(l.before_value || "-")}</span>`, `<span class="small">${esc(l.after_value || "-")}</span>`,
    ]))
  }</div>`;

  function renderCustomer() {
    const unread = S.messages.filter((m) => !m.is_read).length;
    let body = "";
    if (S.cTab === "search") {
      const f = S.q;
      const cards = S.search && S.search.results.length ? `<div class="result-grid mt16">${S.search.results.map((x, i) => `
        <div class="room-card">
          <div class="between center"><div><div class="h3">${esc(x.hotel.name)}</div><div class="small muted">${esc(x.hotel.city)} · ${esc(x.hotel.address)} · ${"★".repeat(x.hotel.star_rating)}</div></div><span class="pill pill-info">余 ${x.min_remaining} 间</span></div>
          <div class="small"><b>${esc(x.room_type.name)}</b> · ${esc(x.room_type.bed_type)} · 最多 ${x.room_type.max_occupancy} 人 · ${x.room_type.area_sqm}㎡ · ${x.room_type.breakfast_included ? "含早" : "不含早"}</div>
          <div class="between center mt8"><div><span class="price-big">¥${esc(x.avg_nightly_price)}</span> <span class="small muted">/晚（总 ¥${esc(x.total_price)}）</span></div><button class="btn btn-primary btn-sm" data-act="open-book" data-idx="${i}">立即预订</button></div>
        </div>`).join("")}</div>` : `<div class="card pad empty mt16">${esc((S.search && S.search.message) || "请输入条件搜索空房")}</div>`;
      body = `<section class="hero"><h1>今晚，想住在哪里？</h1><form id="f-search" class="search-box"><div class="form-grid">
        <label class="field"><span class="label">城市</span><select class="select" name="city">${["上海", "北京", "杭州", "南京"].map((c) => `<option ${f.city === c ? "selected" : ""}>${c}</option>`).join("")}</select></label>
        <label class="field"><span class="label">入住日期</span><input class="input" type="date" name="check_in" value="${esc(f.check_in)}" required></label>
        <label class="field"><span class="label">离店日期</span><input class="input" type="date" name="check_out" value="${esc(f.check_out)}" required></label>
        <label class="field"><span class="label">每间成人</span><input class="input" type="number" min="1" max="6" name="adults" value="${f.adults}"></label>
        <label class="field"><span class="label">12岁以下儿童</span><input class="input" type="number" min="0" max="4" name="children" value="${f.children}"></label>
        <label class="field"><span class="label">间数(1-5)</span><input class="input" type="number" min="1" max="5" name="room_count" value="${f.room_count}"></label>
        <label class="field"><span class="label">床型</span><select class="select" name="bed_type"><option value="">不限</option>${["大床", "双床", "家庭床"].map((b) => `<option ${f.bed_type === b ? "selected" : ""}>${b}</option>`).join("")}</select></label>
        <label class="field"><span class="label">均价下限</span><input class="input" type="number" name="min_price" value="${esc(f.min_price)}"></label>
        <label class="field"><span class="label">均价上限</span><input class="input" type="number" name="max_price" value="${esc(f.max_price)}"></label>
        <label class="field"><span class="label">排序</span><select class="select" name="sort_by"><option value="price_asc" ${f.sort_by === "price_asc" ? "selected" : ""}>价格升序</option><option value="price_desc" ${f.sort_by === "price_desc" ? "selected" : ""}>价格降序</option></select></label>
      </div><div class="between center mt12"><span class="small muted">首名12岁及以下儿童不计入人数；仅展示每晚均有余量、未停售/停业房型。</span><button class="btn btn-primary" type="submit">搜索空房</button></div></form></section>${cards}`;
    } else if (S.cTab === "orders") {
      const sts = ["", "待确认", "已确认", "已入住", "已完成", "已取消", "已拒绝", "未入住"];
      body = !S.account ? `<div class="card pad empty">请先登录顾客账号</div>` : `<div class="card pad">
        <div class="card-h"><div class="h2">我的订单</div><div class="flex wrap gap6">${sts.map((s) => `<span class="chip ${S.orderFilter === s ? "on" : ""}" data-act="filter-order" data-st="${s}">${s || "全部"}</span>`).join("")}</div></div>
        ${table(["订单号", "酒店/房型", "日期与间数", "总金额", "状态", "操作"], S.orders.map((o) => [
          `<b>${esc(o.order_no)}</b>`, `${esc(o.hotel_name)} · ${esc(o.room_type_name)}`, `${esc(o.check_in_date)}~${esc(o.check_out_date)} (${o.room_count}间)`,
          `<b>¥${esc(o.total_amount)}</b>`, pill(o.status),
          `<div class="flex gap6"><button class="btn btn-ghost btn-sm" data-act="detail-order" data-no="${esc(o.order_no)}">详情</button>${
            (o.status === "待确认" || o.status === "已确认") ? `<button class="btn btn-light btn-sm" data-act="open-mod" data-no="${esc(o.order_no)}">修改</button><button class="btn btn-danger btn-sm" data-act="cancel-order" data-no="${esc(o.order_no)}">取消</button>` : ""
          }</div>`,
        ]))}</div>`;
    } else if (S.cTab === "messages") {
      body = S.account ? renderMsgs() : `<div class="card pad empty">请先登录查看消息</div>`;
    } else {
      body = `<div class="card pad" style="max-width:720px;margin:0 auto"><div class="h2">酒店入驻申请（免登录）</div><form id="f-apply" class="col gap12 mt12"><div class="form-grid">
        <label class="field"><span class="label">酒店名称</span><input class="input" name="name" required></label>
        <label class="field"><span class="label">城市</span><input class="input" name="city" value="南京" required></label>
        <label class="field"><span class="label">星级</span><input class="input" type="number" min="1" max="5" name="star_rating" value="4"></label>
        <label class="field"><span class="label">联系人</span><input class="input" name="contact_name" required></label>
        <label class="field"><span class="label">联系手机</span><input class="input" name="contact_phone" required></label>
        <label class="field"><span class="label">地址</span><input class="input" name="address" required></label>
      </div><label class="field"><span class="label">简介</span><textarea class="textarea" name="description"></textarea></label><button class="btn btn-primary" type="submit">提交入驻申请</button></form></div>`;
    }
    return `<header class="c-header"><div class="brand"><span class="logo">云</span>云栖酒店预订</div>
      <nav class="c-nav">${[["search", "首页搜索"], ["orders", "我的订单"], ["messages", `站内消息${unread ? ` <span class="badge">${unread}</span>` : ""}`], ["apply", "酒店入驻"]].map(([k, l]) => `<a class="${S.cTab === k ? "on" : ""}" data-act="ctab" data-tab="${k}">${l}</a>`).join("")}</nav>
      <div class="c-user">${S.account ? `<span class="small">顾客：<b>${esc(S.account.display_name)}</b></span><button class="btn btn-ghost btn-sm" data-act="logout">退出</button>` : `<button class="btn btn-primary btn-sm" data-act="open-login">登录 / 注册</button>`}</div>
    </header><main class="c-main">${body}</main>`;
  }

  function renderManageShell(brandTitle, roleSub, navs, activeKey, actName, body) {
    return `<div class="m-shell"><aside class="sidebar">
      <div class="s-brand"><span class="logo">云</span><div><b>${esc(brandTitle)}</b><small>${esc(roleSub)}</small></div></div>
      <nav class="s-nav">${navs.map(([k, l]) => `<a class="${activeKey === k ? "on" : ""}" data-act="${actName}" data-tab="${k}">${esc(l)}</a>`).join("")}</nav>
      <div class="s-foot">${esc(S.account.display_name)}<br>${esc(S.account.username)}</div>
    </aside><div class="m-main"><header class="topbar"><div class="strong">${esc(brandTitle)} · ${esc((navs.find(([k]) => k === activeKey) || [, ""])[1])}</div><button class="btn btn-ghost btn-sm" data-act="logout">退出登录</button></header><main class="m-content">${body}</main></div></div>`;
  }

  function renderHotel() {
    const isMgr = S.account.account_type === "MANAGER";
    const hotel = (S.hotelDetail && S.hotelDetail.hotel) || { name: "酒店工作台", status: "" };
    const rts = (S.hotelDetail && S.hotelDetail.room_types) || [];
    const unread = S.messages.filter((m) => !m.is_read).length;
    let body = "";

    if (S.hTab === "dashboard" && S.dashboard) {
      const d = S.dashboard;
      body = `<div class="stat-grid">
        <div class="stat"><div class="small muted">待确认</div><div class="num" style="color:var(--warn)">${d.order_counts["待确认"] || 0}</div></div>
        <div class="stat"><div class="small muted">已确认</div><div class="num" style="color:var(--primary)">${d.order_counts["已确认"] || 0}</div></div>
        <div class="stat"><div class="small muted">当前在住</div><div class="num" style="color:var(--ok)">${d.order_counts["已入住"] || 0}</div></div>
        <div class="stat"><div class="small muted">今日入住/退房</div><div class="num">${d.today_checkins.length} / ${d.today_checkouts.length}</div></div>
      </div><div class="card pad"><div class="card-h"><div class="h3">今日库存（${esc(d.date)}）</div>${pill(hotel.status)}</div>${
        table(["房型", "总数", "可售", "已售", "剩余", "价格", "状态"], d.inventory_summary.map((i) => [
          `<b>${esc(i.room_type_name)}</b>`, i.total_rooms, i.available_count, i.sold_count, `<b>${i.remaining_count}</b>`, `¥${esc(i.price)}`, pill(i.is_stopped ? "停售" : "正常"),
        ]))
      }</div>`;
    } else if (S.hTab === "orders") {
      const sts = ["", "待确认", "已确认", "已入住", "已完成", "已取消", "已拒绝", "未入住"];
      body = `<div class="card pad"><div class="card-h"><div class="h3">订单管理（列表脱敏，点详情见完整手机）</div><div class="flex wrap gap6">${sts.map((s) => `<span class="chip ${S.orderFilter === s ? "on" : ""}" data-act="filter-order" data-st="${s}">${s || "全部"}</span>`).join("")}</div></div>${
        table(["订单号", "客人 / 脱敏手机", "房型与日期", "总价", "状态", "操作"], S.orders.map((o) => [
          `<b>${esc(o.order_no)}</b>`, `${esc(o.guest_name)} (${esc(o.guest_phone)})`, `${esc(o.room_type_name)} ×${o.room_count}<br><span class="small muted">${esc(o.check_in_date)}~${esc(o.check_out_date)}</span>`,
          `¥${esc(o.total_amount)}`, pill(o.status),
          `<div class="flex gap6 wrap"><button class="btn btn-ghost btn-sm" data-act="detail-order" data-no="${esc(o.order_no)}">详情</button>${
            o.status === "待确认" ? `<button class="btn btn-ok btn-sm" data-act="confirm-order" data-no="${esc(o.order_no)}">确认</button><button class="btn btn-danger btn-sm" data-act="reject-order" data-no="${esc(o.order_no)}">拒绝</button>` : ""
          }${(o.status === "待确认" || o.status === "已确认") ? `<button class="btn btn-danger btn-sm" data-act="staff-cancel" data-no="${esc(o.order_no)}">酒店取消</button>` : ""}</div>`,
        ]))
      }</div>`;
    } else if (S.hTab === "stay") {
      const ci = S.orders.filter((o) => o.status === "已确认"), co = S.orders.filter((o) => o.status === "已入住");
      body = `<div class="card pad"><div class="h3">办理入住</div>${table(["订单号", "客人", "房型/间数", "入住日", "分配空闲房号"], ci.map((o) => {
        const free = S.rooms.filter((r) => r.room_type_id === o.room_type_id && r.status === "空闲").slice(0, o.room_count).map((r) => r.room_number).join(",");
        return [`<b>${esc(o.order_no)}</b>`, esc(o.guest_name), `${esc(o.room_type_name)} ×${o.room_count}`, esc(o.check_in_date),
          `<div class="flex gap6"><input class="input" style="max-width:150px" id="ci-${esc(o.order_no)}" value="${esc(free)}"><button class="btn btn-primary btn-sm" data-act="checkin" data-no="${esc(o.order_no)}">入住</button></div>`];
      }))}</div><div class="card pad"><div class="h3">办理退房（提前退房自动释放未住库存）</div>${table(["订单号", "客人", "房号", "离店日", "操作"], co.map((o) => [
        `<b>${esc(o.order_no)}</b>`, esc(o.guest_name), esc((o.assigned_rooms || []).join(",")), esc(o.check_out_date),
        `<button class="btn btn-primary btn-sm" data-act="checkout" data-no="${esc(o.order_no)}">办理退房</button>`,
      ]))}</div>`;
    } else if (S.hTab === "rooms") {
      const cls = { 空闲: "free", 已入住: "in", 待清扫: "dirty", 维修中: "fix" };
      body = `<div class="card pad"><div class="card-h"><div class="h3">物理房态看板（点击变更非在住房间）</div></div><div class="room-board">${
        S.rooms.map((r) => `<div class="room-tile ${cls[r.status] || "free"}" data-act="open-room" data-id="${r.room_id}"><b>${esc(r.room_number)}</b> <span class="small">${esc(r.status)}</span><div class="small">${esc(r.room_type_name)}</div></div>`).join("")
      }</div></div>`;
    } else if (S.hTab === "inventory") {
      body = `<div class="card pad"><div class="card-h"><div class="h3">14 天库存与价格</div><div class="flex gap8">
        <select class="select" id="sel-rt" style="width:200px">${rts.map((rt) => `<option value="${rt.room_type_id}" ${rt.room_type_id === S.rtId ? "selected" : ""}>${esc(rt.name)}(总${rt.total_rooms})</option>`).join("")}</select>
        ${isMgr ? `<button class="btn btn-primary btn-sm" data-act="open-add-rt">+ 新增房型</button>` : ""}
      </div></div>${table(["日期", "可售", "已售", "剩余", "价格", "状态"], S.inventories.map((i) => [
        `<b>${esc(i.date)}</b>`, i.available_count, i.sold_count, `<b>${i.remaining_count}</b>`, `¥${esc(i.price)}`, pill(i.is_stopped ? "停售" : "可售"),
      ]))}</div><div class="card pad"><div class="h3">${isMgr ? "批量维护库存/价格/停售（店长）" : "提交修改申请（需店长审批）"}</div>
      <form id="${isMgr ? "f-mgr-inv" : "f-rec-req"}" class="form-grid mt12">
        <label class="field"><span class="label">开始日期</span><input class="input" type="date" name="start_date" value="${todayISO(1)}" required></label>
        <label class="field"><span class="label">结束日期</span><input class="input" type="date" name="end_date" value="${todayISO(3)}" required></label>
        <label class="field"><span class="label">新价格</span><input class="input" type="number" name="price"></label>
        <label class="field"><span class="label">新可售数</span><input class="input" type="number" min="0" name="available_count"></label>
        ${isMgr ? `<label class="field"><span class="label">停售</span><select class="select" name="stop_action"><option value="">不变</option><option value="stop">停售</option><option value="open">恢复</option></select></label>`
                : `<label class="field"><span class="label">申请说明</span><input class="input" name="content" required></label>`}
        <div class="field" style="justify-content:flex-end"><button class="btn btn-primary" type="submit">${isMgr ? "保存" : "提交审批"}</button></div>
      </form></div>`;
    } else if (S.hTab === "closure") {
      body = `${isMgr ? `<div class="card pad"><div class="h3">设置临时停业</div><form id="f-closure" class="form-grid mt12">
        <label class="field"><span class="label">开始日期</span><input class="input" type="date" name="start_date" value="${todayISO(5)}" required></label>
        <label class="field"><span class="label">结束日期</span><input class="input" type="date" name="end_date" value="${todayISO(7)}" required></label>
        <label class="field"><span class="label">停业原因</span><input class="input" name="reason" required></label>
        <div class="field" style="justify-content:flex-end"><button class="btn btn-danger" type="submit">设置停业</button></div>
      </form></div>` : ""}<div class="card pad"><div class="h3">停业受影响订单</div>${table(["订单号", "入住区间", "停业区间", "最晚处理期限", "操作"], S.affected.map((x) => [
        `<b>${esc(x.order.order_no)}</b>`, `${esc(x.order.check_in_date)}~${esc(x.order.check_out_date)}`, `${esc(x.closure.start_date)}~${esc(x.closure.end_date)}`, esc(x.handle_deadline),
        `<button class="btn btn-danger btn-sm" data-act="staff-cancel" data-no="${esc(x.order.order_no)}" data-def="酒店临时停业">联系后取消</button>`,
      ]))}</div><div class="card pad"><div class="h3">前台价格/库存修改申请</div>${table(["ID", "日期段", "拟调价/库存", "说明", "状态", "审批"], S.reqs.map((r) => [
        `#${r.request_id}`, `${esc(r.target_start_date)}~${esc(r.target_end_date)}`, `${r.proposed_price ? "¥" + r.proposed_price : "-"} / ${r.proposed_available ?? "-"}`,
        esc(r.content), `${pill(r.review_status)} <span class="small muted">${esc(r.review_comment)}</span>`,
        (isMgr && r.review_status === "待审核") ? `<button class="btn btn-ok btn-sm" data-act="review-req" data-id="${r.request_id}" data-ok="1">通过</button> <button class="btn btn-danger btn-sm" data-act="review-req" data-id="${r.request_id}" data-ok="0">驳回</button>` : "-",
      ]))}</div>`;
    } else if (S.hTab === "staff") {
      body = `<div class="card pad"><div class="h3">新增本酒店工作人员</div><form id="f-staff" class="form-grid mt12">
        <label class="field"><span class="label">登录名</span><input class="input" name="username" required></label>
        <label class="field"><span class="label">姓名</span><input class="input" name="name" required></label>
        <label class="field"><span class="label">手机</span><input class="input" name="phone" required></label>
        <label class="field"><span class="label">密码</span><input class="input" type="password" name="password" value="Hotel@123" required></label>
        <label class="field"><span class="label">角色</span><select class="select" name="role"><option value="前台">前台</option><option value="店长">店长</option></select></label>
        <div class="field" style="justify-content:flex-end"><button class="btn btn-primary" type="submit">创建</button></div>
      </form></div><div class="card pad"><div class="h3">工作人员列表</div>${table(["ID", "登录名", "姓名", "角色", "状态"], S.staff.map((a) => [a.account_id, esc(a.username), esc(a.name), esc(a.role), pill(a.status)]))}</div>`;
    } else if (S.hTab === "messages") body = renderMsgs();
    else if (S.hTab === "logs") body = renderLogs();

    const navs = [["dashboard", "工作台首页"], ["orders", "订单管理"], ["stay", "入住/退房"], ["rooms", "房态看板"], ["inventory", "库存与价格"], ["closure", "停业与审批"], ...(isMgr ? [["staff", "工作人员"]] : []), ["messages", `站内消息${unread ? `(${unread})` : ""}`], ["logs", "操作日志"]];
    return renderManageShell(hotel.name, `酒店工作台 · ${isMgr ? "店长" : "前台"}`, navs, S.hTab, "htab", body);
  }

  function renderAdmin() {
    const unread = S.messages.filter((m) => !m.is_read).length;
    let body = "";
    if (S.aTab === "review") {
      body = `<div class="card pad"><div class="h3">待审核酒店入驻</div>${table(["酒店", "城市/地址", "联系人", "操作"], S.hotels.filter((h) => h.status === "待审核").map((h) => [
        `<b>${esc(h.name)}</b>`, `${esc(h.city)} · ${esc(h.address)}`, `${esc(h.contact_name)} (${esc(h.contact_phone)})`,
        `<button class="btn btn-ok btn-sm" data-act="review-hotel" data-id="${h.hotel_id}" data-ok="1">通过</button> <button class="btn btn-danger btn-sm" data-act="review-hotel" data-id="${h.hotel_id}" data-ok="0">驳回</button>`,
      ]))}</div><div class="card pad"><div class="h3">停业酒店未处理订单监控</div>${table(["订单号", "酒店ID", "入住日", "截止期限"], S.affected.map((x) => [esc(x.order.order_no), `#${x.order.hotel_id}`, esc(x.order.check_in_date), esc(x.handle_deadline)]))}</div>`;
    } else if (S.aTab === "hotels") {
      body = `<div class="card pad"><div class="card-h"><div class="h3">全平台酒店管理</div><button class="btn btn-light btn-sm" data-act="run-sched">执行定时扫描</button></div>${table(["ID", "酒店", "城市", "状态", "操作"], S.hotels.map((h) => [
        `#${h.hotel_id}`, `<b>${esc(h.name)}</b>`, esc(h.city), pill(h.status),
        (h.status === "营业中" || h.status === "临时停业") ? `<button class="btn btn-danger btn-sm" data-act="takedown" data-id="${h.hotel_id}">下架</button>` : h.status === "已下架" ? `<button class="btn btn-ok btn-sm" data-act="restore" data-id="${h.hotel_id}">恢复</button>` : "-",
      ]))}</div>`;
    } else if (S.aTab === "accounts") {
      body = `<div class="card pad"><div class="h3">全平台账号管理</div>${table(["ID", "登录名", "姓名", "角色", "状态", "操作"], S.accounts.map((a) => [
        `#${a.account_id}`, esc(a.username), esc(a.display_name), esc(a.account_type), pill(a.status),
        a.account_id === S.account.account_id ? "-" : `<button class="btn ${a.status === "启用" ? "btn-danger" : "btn-ok"} btn-sm" data-act="toggle-acc" data-id="${a.account_id}" data-en="${a.status === "启用" ? 0 : 1}">${a.status === "启用" ? "禁用" : "启用"}</button>`,
      ]))}</div>`;
    } else if (S.aTab === "orders") {
      body = `<div class="card pad"><div class="h3">全平台订单</div>${table(["订单号", "酒店/房型", "客人", "入住区间", "总价", "状态", "操作"], S.orders.map((o) => [
        `<b>${esc(o.order_no)}</b>`, `${esc(o.hotel_name)} · ${esc(o.room_type_name)}`, `${esc(o.guest_name)} (${esc(o.guest_phone)})`,
        `${esc(o.check_in_date)}~${esc(o.check_out_date)}`, `¥${esc(o.total_amount)}`, pill(o.status), `<button class="btn btn-ghost btn-sm" data-act="detail-order" data-no="${esc(o.order_no)}">详情</button>`,
      ]))}</div>`;
    } else if (S.aTab === "logs") body = renderLogs();
    else body = renderMsgs();
    const navs = [["review", "入驻审核"], ["hotels", "酒店管理"], ["accounts", "账号管理"], ["orders", "全平台订单"], ["logs", "操作日志"], ["messages", `站内消息${unread ? `(${unread})` : ""}`]];
    return renderManageShell("云栖平台后台", "平台管理员", navs, S.aTab, "atab", body);
  }

  function showAuthModal(mode = "login") {
    openModal(mode === "login" ? "登录云栖平台" : "顾客注册", `
      <div class="tabs"><div class="tab ${mode === "login" ? "on" : ""}" data-act="auth-mode" data-m="login">登录</div><div class="tab ${mode === "register" ? "on" : ""}" data-act="auth-mode" data-m="register">顾客注册</div></div>
      ${mode === "login" ? `<form id="f-login" class="col gap12 mt12">
        <label class="field"><span class="label">手机号/用户名</span><input class="input" name="username" required></label>
        <label class="field"><span class="label">密码</span><input class="input" type="password" name="password" required></label>
        <button class="btn btn-primary" type="submit">登录</button>
        <div class="info-bar flex wrap gap6"><b>演示账号：</b>
          <button type="button" class="btn btn-ghost btn-sm" data-act="demo" data-u="13800138000" data-p="Guest@123">顾客</button>
          <button type="button" class="btn btn-ghost btn-sm" data-act="demo" data-u="manager_sh1" data-p="Hotel@123">店长</button>
          <button type="button" class="btn btn-ghost btn-sm" data-act="demo" data-u="front_sh1" data-p="Hotel@123">前台</button>
          <button type="button" class="btn btn-ghost btn-sm" data-act="demo" data-u="admin" data-p="Admin@123">管理员</button>
        </div></form>` : `<form id="f-reg" class="col gap12 mt12">
        <label class="field"><span class="label">手机号</span><input class="input" name="phone" required></label>
        <label class="field"><span class="label">姓名</span><input class="input" name="name" required></label>
        <label class="field"><span class="label">密码(>=6位)</span><input class="input" type="password" name="password" required minlength="6"></label>
        <button class="btn btn-primary" type="submit">注册</button></form>`}`);
  }

  function render() {
    const role = S.account ? S.account.account_type : "GUEST";
    document.getElementById("app").innerHTML = (role === "GUEST" || role === "CUSTOMER") ? renderCustomer() : (role === "PLATFORM_ADMIN" ? renderAdmin() : renderHotel());
  }

  // 全局事件委托：点击、下拉切换与表单提交
  document.addEventListener("change", async (e) => {
    if (e.target.id === "sel-rt") { S.rtId = Number(e.target.value); await refresh(); }
  });

  document.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-act]");
    if (!el) return;
    const act = el.dataset.act;
    try {
      if (act === "close-modal" || (act === "close-mask" && e.target === el)) return closeModal();
      if (act === "open-login") return showAuthModal("login");
      if (act === "auth-mode") return showAuthModal(el.dataset.m);
      if (act === "demo") { const f = document.getElementById("f-login"); f.username.value = el.dataset.u; f.password.value = el.dataset.p; return; }
      if (act === "logout") { await api("/api/auth/logout", { method: "POST" }).catch(() => {}); S.token = ""; S.account = null; S.cTab = "search"; localStorage.removeItem("hb_token"); return refresh(); }
      if (act === "ctab") { S.cTab = el.dataset.tab; return refresh(); }
      if (act === "htab") { S.hTab = el.dataset.tab; return refresh(); }
      if (act === "atab") { S.aTab = el.dataset.tab; return refresh(); }
      if (act === "filter-order") { S.orderFilter = el.dataset.st; return refresh(); }
      if (act === "read-msg") { await api(`/api/messages/${el.dataset.id}/read`, { method: "POST" }); return refresh(); }

      if (act === "open-book") {
        if (!S.account || S.account.account_type !== "CUSTOMER") { toast("请先登录顾客账号", "err"); return showAuthModal("login"); }
        const item = S.search.results[Number(el.dataset.idx)];
        openModal(`预订 · ${item.hotel.name}`, `<div class="info-bar">到店支付 · 提交后锁定每晚库存，酒店 30 分钟内确认</div>
          <div class="mt12"><b>${esc(item.room_type.name)}</b> · ${esc(S.q.check_in)}~${esc(S.q.check_out)} · ${S.q.room_count}间 · 总价 <b class="price-big">¥${esc(item.total_price)}</b></div>
          <form id="f-book" data-rt="${item.room_type.room_type_id}" class="col gap12 mt12">
            <label class="field"><span class="label">入住人</span><input class="input" name="guest_name" value="${esc(S.account.name || "")}" required></label>
            <label class="field"><span class="label">联系手机</span><input class="input" name="guest_phone" value="${esc(S.account.phone || "")}" required></label>
            <button class="btn btn-primary" type="submit">确认提交预订</button></form>`);
        return;
      }
      if (act === "detail-order") {
        const o = (await api(`/api/orders/${encodeURIComponent(el.dataset.no)}`)).order;
        openModal(`订单详情 · ${o.order_no}`, `<div class="between center"><b>${esc(o.hotel_name)} · ${esc(o.room_type_name)}</b>${pill(o.status)}</div>
          <div class="small mt12">入住人：${esc(o.guest_name)} · 完整手机：<b>${esc(o.guest_phone)}</b> · 房号：${esc((o.assigned_rooms || []).join(",") || "未分配")} · 总价 ¥${esc(o.total_amount)}</div>
          ${o.cancel_reason ? `<div class="warn-bar mt8">原因：${esc(o.cancel_reason)}</div>` : ""}
          <div class="mt12">${table(["日期", "间数", "单价", "小计"], (o.nights || []).map((n) => [esc(n.date), n.room_count, `¥${esc(n.unit_price)}`, `¥${esc(n.subtotal)}`]))}</div>`);
        return;
      }
      if (act === "open-mod") {
        const o = S.orders.find((x) => x.order_no === el.dataset.no);
        openModal(`修改订单 · ${o.order_no}`, `<form id="f-mod" data-no="${esc(o.order_no)}" class="col gap12">
          <div class="form-grid"><label class="field"><span class="label">入住日</span><input class="input" type="date" name="check_in_date" value="${esc(o.check_in_date)}" required></label>
          <label class="field"><span class="label">离店日</span><input class="input" type="date" name="check_out_date" value="${esc(o.check_out_date)}" required></label>
          <label class="field"><span class="label">间数</span><input class="input" type="number" min="1" max="5" name="room_count" value="${o.room_count}" required></label>
          <label class="field"><span class="label">入住人</span><input class="input" name="guest_name" value="${esc(o.guest_name)}" required></label>
          <label class="field"><span class="label">手机</span><input class="input" name="guest_phone" value="${esc(o.guest_phone)}" required></label></div>
          <button class="btn btn-primary" type="submit">保存修改</button></form>`);
        return;
      }
      if (act === "cancel-order") { if (confirm("确定取消该订单？")) { await api(`/api/orders/${encodeURIComponent(el.dataset.no)}/cancel`, { method: "POST", body: { reason: "顾客在线取消" } }); toast("订单已取消", "ok"); return refresh(); } }
      if (act === "confirm-order") { await api(`/api/orders/${encodeURIComponent(el.dataset.no)}/confirm`, { method: "POST" }); toast("订单已确认", "ok"); return refresh(); }
      if (act === "reject-order" || act === "staff-cancel") {
        const r = prompt("请输入原因（必填）：", el.dataset.def || "");
        if (r === null) return;
        await api(`/api/orders/${encodeURIComponent(el.dataset.no)}/${act === "reject-order" ? "reject" : "cancel"}`, { method: "POST", body: { reason: r } });
        toast("操作成功，库存已释放", "ok"); return refresh();
      }
      if (act === "checkin") {
        const rooms = document.getElementById(`ci-${el.dataset.no}`).value.split(",").map((s) => s.trim()).filter(Boolean);
        await api(`/api/orders/${encodeURIComponent(el.dataset.no)}/check-in`, { method: "POST", body: { room_numbers: rooms } });
        toast("办理入住成功", "ok"); return refresh();
      }
      if (act === "checkout") {
        const res = await api(`/api/orders/${encodeURIComponent(el.dataset.no)}/check-out`, { method: "POST" });
        toast(`退房成功${res.released_dates.length ? `，释放未住日期：${res.released_dates.join(",")}` : ""}`, "ok"); return refresh();
      }
      if (act === "open-room") {
        const r = S.rooms.find((x) => x.room_id === Number(el.dataset.id));
        if (r.status === "已入住") return toast("已入住的房间不能手动修改状态", "err");
        openModal(`房间 ${r.room_number} 状态维护`, `<form id="f-room" data-id="${r.room_id}" class="col gap12">
          <label class="field"><span class="label">目标状态</span><select class="select" name="status">${r.status !== "空闲" ? `<option value="空闲">空闲</option>` : ""}${r.status !== "维修中" ? `<option value="维修中">维修中</option>` : ""}</select></label>
          <label class="field"><span class="label">预计维修结束日</span><input class="input" type="date" name="maintenance_end_date" value="${todayISO(2)}"></label>
          <button class="btn btn-primary" type="submit">保存</button></form>`);
        return;
      }
      if (act === "open-add-rt") {
        openModal("新增房型（自动初始化 90 天库存）", `<form id="f-add-rt" class="col gap12"><div class="form-grid">
          <label class="field"><span class="label">房型名</span><input class="input" name="name" required></label>
          <label class="field"><span class="label">床型</span><input class="input" name="bed_type" value="大床" required></label>
          <label class="field"><span class="label">最多人数</span><input class="input" type="number" name="max_occupancy" value="2" required></label>
          <label class="field"><span class="label">房间总数</span><input class="input" type="number" name="total_rooms" value="3" required></label>
          <label class="field"><span class="label">基础房价</span><input class="input" type="number" name="base_price" value="488" required></label>
          <label class="field"><span class="label">房间号(逗号分隔)</span><input class="input" name="room_numbers" placeholder="可选"></label>
        </div><button class="btn btn-primary" type="submit">创建</button></form>`);
        return;
      }
      if (act === "review-req") {
        const ok = el.dataset.ok === "1", c = ok ? "同意" : prompt("驳回原因（必填）：");
        if (c === null) return;
        await api(`/api/hotel/modify-requests/${el.dataset.id}/review`, { method: "POST", body: { approved: ok, comment: c } });
        toast(ok ? "已通过并生效" : "已驳回", "ok"); return refresh();
      }
      if (act === "review-hotel") {
        const ok = el.dataset.ok === "1", r = ok ? "" : prompt("驳回原因（必填）：");
        if (r === null) return;
        const res = await api(`/api/admin/hotels/${el.dataset.id}/review`, { method: "POST", body: { approved: ok, reject_reason: r } });
        toast(ok ? `已通过，店长：${res.manager_account.username} / ${res.initial_password}` : "已驳回", "ok"); return refresh();
      }
      if (act === "takedown" || act === "restore") {
        const reason = act === "takedown" ? prompt("下架原因（必填）：") : "";
        if (reason === null) return;
        await api(`/api/admin/hotels/${el.dataset.id}/${act}`, { method: "POST", body: { reason } });
        toast("酒店状态已更新", "ok"); return refresh();
      }
      if (act === "toggle-acc") { await api(`/api/admin/accounts/${el.dataset.id}/status`, { method: "POST", body: { enabled: el.dataset.en === "1" } }); toast("账号状态已更新", "ok"); return refresh(); }
      if (act === "run-sched") { const r = await api("/api/admin/scheduler/run", { method: "POST" }); toast(`超时取消 ${r.timeout_cancelled.length}，未入住 ${r.no_show_marked.length}，停业取消 ${r.closure_auto_cancelled.length}`, "ok"); return refresh(); }
    } catch (err) { toast(err.message, "err"); }
  });

  document.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target, fd = Object.fromEntries(new FormData(f).entries());
    try {
      if (f.id === "f-login") {
        const res = await api("/api/auth/login", { method: "POST", body: fd });
        S.token = res.token; S.account = res.account; localStorage.setItem("hb_token", res.token);
        closeModal(); toast(`欢迎，${res.account.display_name}`, "ok"); return refresh();
      }
      if (f.id === "f-reg") { await api("/api/auth/register", { method: "POST", body: fd }); toast("注册成功，请登录", "ok"); return showAuthModal("login"); }
      if (f.id === "f-search") { Object.assign(S.q, fd); await runSearch(); return render(); }
      if (f.id === "f-apply") { const r = await api("/api/hotels/apply", { method: "POST", body: fd }); toast(`申请已提交 (#${r.hotel.hotel_id})`, "ok"); f.reset(); return; }
      if (f.id === "f-book") {
        const submit = async (confirmDup) => {
          const r = await api("/api/orders", { method: "POST", body: { ...fd, room_type_id: Number(f.dataset.rt), check_in_date: S.q.check_in, check_out_date: S.q.check_out, room_count: Number(S.q.room_count), adults_per_room: Number(S.q.adults), children_per_room: Number(S.q.children), idempotency_key: `web-${Date.now()}`, confirm_duplicate: confirmDup } });
          if (r.duplicate_warning) { if (confirm(`${r.message}\n仍继续预订？`)) return submit(true); return; }
          closeModal(); toast(`预订成功：${r.order.order_no}`, "ok"); S.cTab = "orders"; return refresh();
        };
        return await submit(false);
      }
      if (f.id === "f-mod") { await api(`/api/orders/${encodeURIComponent(f.dataset.no)}`, { method: "PATCH", body: fd }); closeModal(); toast("修改成功", "ok"); return refresh(); }
      if (f.id === "f-room") { await api(`/api/hotel/rooms/${f.dataset.id}/status`, { method: "PATCH", body: { status: fd.status, maintenance_end_date: fd.status === "维修中" ? fd.maintenance_end_date : null } }); closeModal(); toast("房态已更新", "ok"); return refresh(); }
      if (f.id === "f-add-rt") { if (!fd.room_numbers) delete fd.room_numbers; const r = await api("/api/hotel/room-types", { method: "POST", body: fd }); S.rtId = r.room_type.room_type_id; closeModal(); toast("房型已创建", "ok"); return refresh(); }
      if (f.id === "f-mgr-inv") {
        if (fd.price || fd.available_count !== "") await api("/api/hotel/inventory", { method: "PUT", body: { room_type_id: S.rtId, start_date: fd.start_date, end_date: fd.end_date, price: fd.price || null, available_count: fd.available_count !== "" ? Number(fd.available_count) : null } });
        if (fd.stop_action) await api("/api/hotel/inventory/stop-sale", { method: "PUT", body: { room_type_id: S.rtId, start_date: fd.start_date, end_date: fd.end_date, is_stopped: fd.stop_action === "stop" } });
        toast("库存/价格已保存", "ok"); return refresh();
      }
      if (f.id === "f-rec-req") {
        await api("/api/hotel/modify-requests", { method: "POST", body: { room_type_id: S.rtId, request_type: fd.price && fd.available_count ? "BOTH" : fd.price ? "PRICE" : "INVENTORY", target_start_date: fd.start_date, target_end_date: fd.end_date, proposed_price: fd.price || null, proposed_available: fd.available_count !== "" ? Number(fd.available_count) : null, content: fd.content } });
        toast("修改申请已提交", "ok"); f.reset(); return;
      }
      if (f.id === "f-closure") { const r = await api("/api/hotel/closures", { method: "POST", body: fd }); toast(`停业已生效，自动取消 ${r.auto_cancelled_orders.length} 笔`, "ok"); return refresh(); }
      if (f.id === "f-staff") { await api("/api/hotel/staff", { method: "POST", body: fd }); toast("工作人员账号已创建", "ok"); return refresh(); }
    } catch (err) { toast(err.message, "err"); }
  });

  (async () => {
    if (S.token) {
      try { S.account = (await api("/api/auth/me")).account; }
      catch { S.token = ""; localStorage.removeItem("hb_token"); }
    }
    await refresh();
  })();
})();
