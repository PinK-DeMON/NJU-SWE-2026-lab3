/* 云栖酒店预订系统 · 三端交互前端（顾客端 / 酒店工作台 / 平台管理后台） */
(() => {
  "use strict";

  const todayISO = (offsetDays = 0) => {
    const d = new Date(Date.now() + offsetDays * 86400000);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  };

  const state = {
    token: localStorage.getItem("hb_token") || "",
    account: null,
    cTab: "search", // search | orders | messages | apply
    hTab: "dashboard", // dashboard | orders | stay | rooms | inventory | closure | staff | messages | logs
    aTab: "review", // review | hotels | orders | accounts | logs | messages
    searchForm: {
      city: "上海",
      check_in: todayISO(1),
      check_out: todayISO(3),
      adults: 2,
      children: 0,
      room_count: 1,
      bed_type: "",
      min_price: "",
      max_price: "",
      sort_by: "price_asc",
    },
    searchResults: null,
    orders: [],
    orderFilter: "",
    messages: [],
    dashboard: null,
    rooms: [],
    hotelDetail: null,
    selectedRoomTypeId: null,
    inventories: [],
    modifyRequests: [],
    affectedOrders: [],
    staffList: [],
    hotels: [],
    accounts: [],
    logs: [],
  };

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function toast(msg, type = "info") {
    const root = document.getElementById("toast-root");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    root.appendChild(el);
    setTimeout(() => el.remove(), 3600);
  }

  function closeModal() {
    document.getElementById("modal-root").innerHTML = "";
  }

  function openModal(title, bodyHtml) {
    const root = document.getElementById("modal-root");
    root.innerHTML = `
      <div class="mask" id="modal-mask">
        <div class="modal">
          <div class="card-h">
            <div class="h3">${esc(title)}</div>
            <button class="btn btn-ghost btn-sm" id="modal-close-btn">关闭</button>
          </div>
          <div>${bodyHtml}</div>
        </div>
      </div>`;
    document.getElementById("modal-close-btn").onclick = closeModal;
    document.getElementById("modal-mask").onclick = (e) => {
      if (e.target.id === "modal-mask") closeModal();
    };
  }

  async function api(path, options = {}) {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    const resp = await fetch(path, {
      method: options.method || "GET",
      headers,
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.message || `请求失败 (${resp.status})`);
    }
    return data;
  }

  function statusPill(status) {
    const map = {
      待确认: "pill-warn",
      待审核: "pill-warn",
      已确认: "pill-info",
      已入住: "pill-ok",
      营业中: "pill-ok",
      启用: "pill-ok",
      通过: "pill-ok",
      已完成: "pill-done",
      已取消: "pill-bad",
      已拒绝: "pill-bad",
      未入住: "pill-bad",
      已下架: "pill-bad",
      禁用: "pill-bad",
      驳回: "pill-bad",
      临时停业: "pill-warn",
    };
    return `<span class="pill ${map[status] || "pill-done"}">${esc(status)}</span>`;
  }

  async function bootstrap() {
    if (state.token) {
      try {
        const res = await api("/api/auth/me");
        state.account = res.account;
      } catch {
        state.token = "";
        localStorage.removeItem("hb_token");
        state.account = null;
      }
    }
    await loadCurrentView();
    render();
  }

  async function loadCurrentView() {
    try {
      if (state.account) {
        const msgRes = await api("/api/messages");
        state.messages = msgRes.messages || [];
      } else {
        state.messages = [];
      }

      const role = state.account ? state.account.account_type : "GUEST";
      if (role === "GUEST" || role === "CUSTOMER") {
        if (state.cTab === "search" && state.searchResults === null) {
          await runSearch();
        } else if (state.cTab === "orders" && state.account) {
          const q = state.orderFilter ? `?status=${encodeURIComponent(state.orderFilter)}` : "";
          state.orders = (await api(`/api/orders${q}`)).orders;
        }
      } else if (role === "MANAGER" || role === "RECEPTIONIST") {
        await loadHotelTab();
      } else if (role === "PLATFORM_ADMIN") {
        await loadAdminTab();
      }
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function runSearch() {
    const f = state.searchForm;
    const qs = new URLSearchParams({
      city: f.city,
      check_in: f.check_in,
      check_out: f.check_out,
      adults: String(f.adults),
      children: String(f.children),
      room_count: String(f.room_count),
      sort_by: f.sort_by,
    });
    if (f.bed_type) qs.set("bed_type", f.bed_type);
    if (f.min_price) qs.set("min_price", f.min_price);
    if (f.max_price) qs.set("max_price", f.max_price);
    state.searchResults = await api(`/api/search?${qs.toString()}`);
  }

  async function loadHotelTab() {
    const hid = state.account.hotel_id;
    state.hotelDetail = await api(`/api/hotels/${hid}`);
    if (state.hTab === "dashboard") {
      state.dashboard = await api("/api/hotel/dashboard");
    } else if (state.hTab === "orders" || state.hTab === "stay") {
      const q =
        state.hTab === "orders" && state.orderFilter
          ? `?status=${encodeURIComponent(state.orderFilter)}`
          : "";
      state.orders = (await api(`/api/orders${q}`)).orders;
      if (state.hTab === "stay") {
        state.rooms = (await api("/api/hotel/rooms")).rooms;
      }
    } else if (state.hTab === "rooms") {
      state.rooms = (await api("/api/hotel/rooms")).rooms;
    } else if (state.hTab === "inventory") {
      const rts = state.hotelDetail.room_types || [];
      if (!state.selectedRoomTypeId && rts.length) {
        state.selectedRoomTypeId = rts[0].room_type_id;
      }
      if (state.selectedRoomTypeId) {
        const res = await api(
          `/api/hotel/inventory?room_type_id=${state.selectedRoomTypeId}&start_date=${todayISO(0)}&end_date=${todayISO(13)}`
        );
        state.inventories = res.inventories;
      }
    } else if (state.hTab === "closure") {
      state.modifyRequests = (await api("/api/hotel/modify-requests")).requests;
      state.affectedOrders = (await api("/api/hotel/closures/affected-orders")).affected_orders;
    } else if (state.hTab === "staff") {
      if (state.account.account_type === "MANAGER") {
        state.staffList = (await api("/api/hotel/staff")).staff;
      }
    } else if (state.hTab === "logs") {
      state.logs = (await api("/api/logs")).logs;
    }
  }

  async function loadAdminTab() {
    if (state.aTab === "review" || state.aTab === "hotels") {
      state.hotels = (await api("/api/hotels")).hotels;
      state.affectedOrders = (await api("/api/hotel/closures/affected-orders")).affected_orders;
    } else if (state.aTab === "orders") {
      const q = state.orderFilter ? `?status=${encodeURIComponent(state.orderFilter)}` : "";
      state.orders = (await api(`/api/orders${q}`)).orders;
    } else if (state.aTab === "accounts") {
      state.accounts = (await api("/api/admin/accounts")).accounts;
    } else if (state.aTab === "logs") {
      state.logs = (await api("/api/logs")).logs;
    }
  }

  function showAuthModal(mode = "login") {
    const body = `
      <div class="tabs">
        <div class="tab ${mode === "login" ? "on" : ""}" id="tab-login">账号登录</div>
        <div class="tab ${mode === "register" ? "on" : ""}" id="tab-reg">顾客注册</div>
      </div>
      ${
        mode === "login"
          ? `
        <form id="login-form" class="col gap12 mt16">
          <label class="field"><span class="label">手机号 / 用户名</span><input class="input" name="username" required placeholder="例如 13800138000 / manager_sh1 / admin"></label>
          <label class="field"><span class="label">密码</span><input class="input" name="password" type="password" required></label>
          <button class="btn btn-primary" type="submit">登录</button>
          <div class="info-bar">
            <div>
              <b>一键填充演示账号：</b><br>
              <div class="flex wrap gap6 mt8">
                <button type="button" class="btn btn-ghost btn-sm demo-fill" data-u="13800138000" data-p="Guest@123">顾客</button>
                <button type="button" class="btn btn-ghost btn-sm demo-fill" data-u="manager_sh1" data-p="Hotel@123">外滩店长</button>
                <button type="button" class="btn btn-ghost btn-sm demo-fill" data-u="front_sh1" data-p="Hotel@123">外滩前台</button>
                <button type="button" class="btn btn-ghost btn-sm demo-fill" data-u="admin" data-p="Admin@123">平台管理员</button>
              </div>
            </div>
          </div>
        </form>`
          : `
        <form id="reg-form" class="col gap12 mt16">
          <label class="field"><span class="label">手机号（11 位）</span><input class="input" name="phone" required placeholder="13800138888"></label>
          <label class="field"><span class="label">姓名</span><input class="input" name="name" required placeholder="请输入真实姓名"></label>
          <label class="field"><span class="label">登录密码（至少 6 位）</span><input class="input" name="password" type="password" required minlength="6"></label>
          <button class="btn btn-primary" type="submit">注册顾客账号</button>
        </form>`
      }`;
    openModal(mode === "login" ? "登录云栖平台" : "顾客注册", body);
    document.getElementById("tab-login").onclick = () => showAuthModal("login");
    document.getElementById("tab-reg").onclick = () => showAuthModal("register");

    if (mode === "login") {
      document.querySelectorAll(".demo-fill").forEach((btn) => {
        btn.onclick = () => {
          const form = document.getElementById("login-form");
          form.username.value = btn.dataset.u;
          form.password.value = btn.dataset.p;
        };
      });
      document.getElementById("login-form").onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          const res = await api("/api/auth/login", {
            method: "POST",
            body: { username: fd.get("username"), password: fd.get("password") },
          });
          state.token = res.token;
          state.account = res.account;
          localStorage.setItem("hb_token", res.token);
          closeModal();
          toast(`欢迎回来，${res.account.display_name}`, "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    } else {
      document.getElementById("reg-form").onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          await api("/api/auth/register", {
            method: "POST",
            body: {
              phone: fd.get("phone"),
              name: fd.get("name"),
              password: fd.get("password"),
            },
          });
          toast("注册成功，请登录", "ok");
          showAuthModal("login");
        } catch (err) {
          toast(err.message, "err");
        }
      };
    }
  }

  async function doLogout() {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } catch {
      // ignore
    }
    state.token = "";
    state.account = null;
    state.cTab = "search";
    localStorage.removeItem("hb_token");
    toast("已退出登录", "info");
    await loadCurrentView();
    render();
  }

  function showBookingModal(item) {
    if (!state.account || state.account.account_type !== "CUSTOMER") {
      toast("请先使用顾客账号登录后再预订", "err");
      showAuthModal("login");
      return;
    }
    const f = state.searchForm;
    const idemKey = `web-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const priceRows = item.nightly_prices
      .map(
        (n) =>
          `<div class="between small muted"><span>${esc(n.date)}</span><span>¥${esc(n.price)} × ${f.room_count} 间（余 ${n.remaining}）</span></div>`
      )
      .join("");
    openModal(
      `确认预订 · ${item.hotel.name}`,
      `
      <div class="info-bar">到店支付 · 订单提交后将立即锁定每晚库存，酒店将在 30 分钟内确认。</div>
      <div class="mt12">
        <div class="strong">${esc(item.room_type.name)}（${esc(item.room_type.bed_type)} · 最多 ${item.room_type.max_occupancy} 人）</div>
        <div class="small muted mt8">入住 ${esc(f.check_in)} 至 离店 ${esc(f.check_out)} · ${f.room_count} 间 · 每间 ${f.adults} 成人 ${f.children} 儿童</div>
        <div class="mt12 col gap6">${priceRows}</div>
        <div class="between mt12 strong"><span>订单总价（到店支付）</span><span class="price-big">¥${esc(item.total_price)}</span></div>
      </div>
      <form id="book-form" class="col gap12 mt16">
        <label class="field"><span class="label">入住人姓名</span><input class="input" name="guest_name" required value="${esc(state.account.name || "")}"></label>
        <label class="field"><span class="label">联系手机号</span><input class="input" name="guest_phone" required value="${esc(state.account.phone || "")}"></label>
        <button class="btn btn-primary" type="submit">提交预订</button>
      </form>`
    );
    document.getElementById("book-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const submitOrder = async (confirmDuplicate) => {
        const res = await api("/api/orders", {
          method: "POST",
          body: {
            room_type_id: item.room_type.room_type_id,
            check_in_date: f.check_in,
            check_out_date: f.check_out,
            room_count: Number(f.room_count),
            adults_per_room: Number(f.adults),
            children_per_room: Number(f.children),
            guest_name: fd.get("guest_name"),
            guest_phone: fd.get("guest_phone"),
            idempotency_key: idemKey,
            confirm_duplicate: confirmDuplicate,
          },
        });
        if (res.duplicate_warning) {
          if (window.confirm(`${res.message}\n已有订单号：${res.existing_orders.join(", ")}\n是否仍继续预订？`)) {
            await submitOrder(true);
          }
          return;
        }
        closeModal();
        toast(`预订成功！订单号 ${res.order.order_no}，等待酒店 30 分钟内确认`, "ok");
        state.cTab = "orders";
        await loadCurrentView();
        render();
      };
      try {
        await submitOrder(false);
      } catch (err) {
        toast(err.message, "err");
      }
    };
  }

  async function showOrderDetailModal(orderNo) {
    try {
      const res = await api(`/api/orders/${encodeURIComponent(orderNo)}`);
      const o = res.order;
      const nightsHtml = (o.nights || [])
        .map(
          (n) =>
            `<tr><td>${esc(n.date)}</td><td>${n.room_count} 间</td><td>¥${esc(n.unit_price)}</td><td>¥${esc(n.subtotal)}</td></tr>`
        )
        .join("");
      openModal(
        `订单详情 · ${o.order_no}`,
        `
        <div class="between center">
          <div><b>${esc(o.hotel_name)}</b> · ${esc(o.room_type_name)}</div>
          ${statusPill(o.status)}
        </div>
        <div class="form-grid mt12 small">
          <div><span class="muted">入住/离店：</span>${esc(o.check_in_date)} ~ ${esc(o.check_out_date)}</div>
          <div><span class="muted">间数与人数：</span>${o.room_count} 间（${o.adults_per_room}大${o.children_per_room}小）</div>
          <div><span class="muted">入住人：</span>${esc(o.guest_name)}</div>
          <div><span class="muted">完整手机号：</span><b>${esc(o.guest_phone)}</b></div>
          <div><span class="muted">分配房间：</span>${o.assigned_rooms.length ? esc(o.assigned_rooms.join(", ")) : "未分配"}</div>
          <div><span class="muted">总金额：</span><b class="price-big" style="font-size:16px">¥${esc(o.total_amount)}</b></div>
        </div>
        ${o.cancel_reason ? `<div class="warn-bar mt12">取消/拒绝原因：${esc(o.cancel_reason)}</div>` : ""}
        <div class="table-wrap mt12">
          <table class="table">
            <thead><tr><th>入住晚日期</th><th>间数</th><th>每晚成交价</th><th>小计</th></tr></thead>
            <tbody>${nightsHtml}</tbody>
          </table>
        </div>`
      );
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function showModifyOrderModal(o) {
    openModal(
      `修改订单 · ${o.order_no}`,
      `
      <div class="info-bar">入住日前一天 18:00 前可修改日期、间数与入住人（不可改房型），原有日期保留原成交价。</div>
      <form id="mod-order-form" class="col gap12 mt12">
        <div class="form-grid">
          <label class="field"><span class="label">入住日期</span><input class="input" type="date" name="check_in_date" value="${esc(o.check_in_date)}" required></label>
          <label class="field"><span class="label">离店日期</span><input class="input" type="date" name="check_out_date" value="${esc(o.check_out_date)}" required></label>
          <label class="field"><span class="label">间数（1-5）</span><input class="input" type="number" min="1" max="5" name="room_count" value="${o.room_count}" required></label>
          <label class="field"><span class="label">入住人姓名</span><input class="input" name="guest_name" value="${esc(o.guest_name)}" required></label>
          <label class="field"><span class="label">联系电话</span><input class="input" name="guest_phone" value="${esc(o.guest_phone)}" required></label>
        </div>
        <button class="btn btn-primary" type="submit">保存修改</button>
      </form>`
    );
    document.getElementById("mod-order-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await api(`/api/orders/${encodeURIComponent(o.order_no)}`, {
          method: "PATCH",
          body: {
            check_in_date: fd.get("check_in_date"),
            check_out_date: fd.get("check_out_date"),
            room_count: Number(fd.get("room_count")),
            guest_name: fd.get("guest_name"),
            guest_phone: fd.get("guest_phone"),
          },
        });
        closeModal();
        toast("订单修改成功", "ok");
        await loadCurrentView();
        render();
      } catch (err) {
        toast(err.message, "err");
      }
    };
  }

  function renderMessagesView() {
    if (!state.messages.length) return `<div class="card pad empty">暂无站内消息</div>`;
    return `
      <div class="card pad col gap12">
        ${state.messages
          .map(
            (m) => `
          <div class="between center" style="padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:${m.is_read ? "#fff" : "#EFF6FF"}">
            <div class="col gap6">
              <div class="strong">${m.is_read ? "" : "● "}${esc(m.title)}</div>
              <div class="small muted">${esc(m.content)}</div>
              <div class="small muted">${esc(m.created_at || "")}</div>
            </div>
            ${
              m.is_read
                ? `<span class="pill pill-done">已读</span>`
                : `<button class="btn btn-light btn-sm mark-read-btn" data-id="${m.message_id}">标为已读</button>`
            }
          </div>`
          )
          .join("")}
      </div>`;
  }

  // ==================== 顾客端渲染 ====================
  function renderCustomerPortal() {
    const unread = state.messages.filter((m) => !m.is_read).length;
    const f = state.searchForm;
    let body = "";

    if (state.cTab === "search") {
      const res = state.searchResults;
      const cards =
        res && res.results.length
          ? `<div class="result-grid mt16">${res.results
              .map(
                (item, idx) => `
              <div class="room-card">
                <div class="between center">
                  <div>
                    <div class="h3">${esc(item.hotel.name)}</div>
                    <div class="small muted">${esc(item.hotel.city)} · ${esc(item.hotel.address)} · ${"★".repeat(item.hotel.star_rating)}</div>
                  </div>
                  <span class="pill pill-info">余 ${item.min_remaining} 间</span>
                </div>
                <div class="small">
                  <b>${esc(item.room_type.name)}</b> · ${esc(item.room_type.bed_type)} · 最多 ${item.room_type.max_occupancy} 人 · ${item.room_type.area_sqm}㎡ · ${item.room_type.breakfast_included ? "含早餐" : "不含早"}
                </div>
                <div class="between center mt8">
                  <div>
                    <span class="price-big">¥${esc(item.avg_nightly_price)}</span>
                    <span class="small muted"> / 晚均价（总价 ¥${esc(item.total_price)}）</span>
                  </div>
                  <button class="btn btn-primary btn-sm book-now-btn" data-idx="${idx}">立即预订</button>
                </div>
              </div>`
              )
              .join("")}</div>`
          : `<div class="card pad empty mt16">${esc((res && res.message) || "请输入条件搜索空房")}</div>`;

      body = `
        <section class="hero">
          <h1>今晚，想住在哪里？</h1>
          <p>覆盖每晚真实库存校验 · 防超卖原子扣减 · 到店支付免预付</p>
          <form id="search-form" class="search-box">
            <div class="form-grid">
              <label class="field"><span class="label">目的地城市</span>
                <select class="select" name="city">
                  ${["上海", "北京", "杭州", "南京"].map((c) => `<option ${f.city === c ? "selected" : ""}>${c}</option>`).join("")}
                </select>
              </label>
              <label class="field"><span class="label">入住日期</span><input class="input" type="date" name="check_in" value="${esc(f.check_in)}" required></label>
              <label class="field"><span class="label">离店日期</span><input class="input" type="date" name="check_out" value="${esc(f.check_out)}" required></label>
              <label class="field"><span class="label">每间成人</span><input class="input" type="number" min="1" max="6" name="adults" value="${f.adults}"></label>
              <label class="field"><span class="label">12岁及以下儿童</span><input class="input" type="number" min="0" max="4" name="children" value="${f.children}"></label>
              <label class="field"><span class="label">间数（1-5）</span><input class="input" type="number" min="1" max="5" name="room_count" value="${f.room_count}"></label>
              <label class="field"><span class="label">床型</span>
                <select class="select" name="bed_type">
                  <option value="">不限</option>
                  ${["大床", "双床", "家庭床"].map((b) => `<option ${f.bed_type === b ? "selected" : ""}>${b}</option>`).join("")}
                </select>
              </label>
              <label class="field"><span class="label">均价下限</span><input class="input" type="number" name="min_price" placeholder="不限" value="${esc(f.min_price)}"></label>
              <label class="field"><span class="label">均价上限</span><input class="input" type="number" name="max_price" placeholder="不限" value="${esc(f.max_price)}"></label>
              <label class="field"><span class="label">排序</span>
                <select class="select" name="sort_by">
                  <option value="price_asc" ${f.sort_by === "price_asc" ? "selected" : ""}>价格升序</option>
                  <option value="price_desc" ${f.sort_by === "price_desc" ? "selected" : ""}>价格降序</option>
                </select>
              </label>
            </div>
            <div class="between center mt12">
              <span class="small muted">规则提示：首名 12 岁及以下儿童不计入入住人数上限；只展示每一晚均有余量且未停售/停业的房型。</span>
              <button class="btn btn-primary" type="submit">搜索空房</button>
            </div>
          </form>
        </section>
        ${cards}`;
    } else if (state.cTab === "orders") {
      if (!state.account) {
        body = `<div class="card pad empty">请先登录顾客账号查看我的订单</div>`;
      } else {
        const statuses = ["", "待确认", "已确认", "已入住", "已完成", "已取消", "已拒绝", "未入住"];
        body = `
          <div class="card pad">
            <div class="card-h">
              <div class="h2">我的订单</div>
              <div class="flex wrap gap6">${statuses
                .map(
                  (st) =>
                    `<span class="chip c-order-filter ${state.orderFilter === st ? "on" : ""}" data-st="${esc(st)}">${st || "全部"}</span>`
                )
                .join("")}</div>
            </div>
            ${
              state.orders.length
                ? `<div class="table-wrap"><table class="table">
                  <thead><tr><th>订单号</th><th>酒店 / 房型</th><th>日期与间数</th><th>总金额</th><th>状态</th><th>操作</th></tr></thead>
                  <tbody>${state.orders
                    .map(
                      (o) => `<tr>
                        <td><b>${esc(o.order_no)}</b></td>
                        <td>${esc(o.hotel_name)}<br><span class="small muted">${esc(o.room_type_name)}</span></td>
                        <td>${esc(o.check_in_date)} ~ ${esc(o.check_out_date)}<br><span class="small muted">${o.room_count} 间 · ${o.nights_count} 晚</span></td>
                        <td><b>¥${esc(o.total_amount)}</b></td>
                        <td>${statusPill(o.status)}</td>
                        <td>
                          <div class="flex gap6 wrap">
                            <button class="btn btn-ghost btn-sm view-order-btn" data-no="${esc(o.order_no)}">详情</button>
                            ${
                              o.status === "待确认" || o.status === "已确认"
                                ? `<button class="btn btn-light btn-sm mod-order-btn" data-no="${esc(o.order_no)}">修改</button>
                                   <button class="btn btn-danger btn-sm cancel-order-btn" data-no="${esc(o.order_no)}">取消</button>`
                                : ""
                            }
                          </div>
                        </td>
                      </tr>`
                    )
                    .join("")}</tbody>
                </table></div>`
                : `<div class="empty">暂无符合条件的订单</div>`
            }
          </div>`;
      }
    } else if (state.cTab === "messages") {
      body = state.account
        ? renderMessagesView()
        : `<div class="card pad empty">请先登录后查看站内消息</div>`;
    } else if (state.cTab === "apply") {
      body = `
        <div class="card pad" style="max-width:720px;margin:0 auto">
          <div class="h2">酒店入驻申请（免登录）</div>
          <p class="small muted mt8">提交后将由平台管理员审核，审核通过后自动创建酒店店长账号。</p>
          <form id="hotel-apply-form" class="col gap12 mt16">
            <div class="form-grid">
              <label class="field"><span class="label">酒店名称</span><input class="input" name="name" required placeholder="例如：云栖精品酒店 · 鼓楼店"></label>
              <label class="field"><span class="label">所在城市</span><input class="input" name="city" required value="南京"></label>
              <label class="field"><span class="label">星级（1-5）</span><input class="input" type="number" min="1" max="5" name="star_rating" value="4" required></label>
              <label class="field"><span class="label">联系人姓名</span><input class="input" name="contact_name" required></label>
              <label class="field"><span class="label">联系人手机号</span><input class="input" name="contact_phone" required placeholder="13900099999"></label>
              <label class="field"><span class="label">酒店地址</span><input class="input" name="address" required></label>
            </div>
            <label class="field"><span class="label">酒店简介</span><textarea class="textarea" name="description"></textarea></label>
            <button class="btn btn-primary" type="submit">提交入驻申请</button>
          </form>
        </div>`;
    }

    return `
      <div class="c-shell">
        <header class="c-header">
          <div class="brand"><span class="logo">云</span>云栖酒店预订</div>
          <nav class="c-nav">
            <a class="c-nav-link ${state.cTab === "search" ? "on" : ""}" data-tab="search">首页搜索</a>
            <a class="c-nav-link ${state.cTab === "orders" ? "on" : ""}" data-tab="orders">我的订单</a>
            <a class="c-nav-link ${state.cTab === "messages" ? "on" : ""}" data-tab="messages">站内消息 ${unread ? `<span class="badge">${unread}</span>` : ""}</a>
            <a class="c-nav-link ${state.cTab === "apply" ? "on" : ""}" data-tab="apply">酒店入驻申请</a>
          </nav>
          <div class="c-user">
            ${
              state.account
                ? `<span class="small">顾客：<b>${esc(state.account.display_name)}</b></span>
                   <button class="btn btn-ghost btn-sm" id="logout-btn">退出</button>`
                : `<button class="btn btn-primary btn-sm" id="open-login-btn">登录 / 注册</button>`
            }
          </div>
        </header>
        <main class="c-main">${body}</main>
      </div>`;
  }

  // ==================== 酒店工作台渲染 ====================
  function renderHotelPortal() {
    const isManager = state.account.account_type === "MANAGER";
    const unread = state.messages.filter((m) => !m.is_read).length;
    const hotel = state.hotelDetail ? state.hotelDetail.hotel : { name: "酒店工作台", status: "" };
    const rts = state.hotelDetail ? state.hotelDetail.room_types : [];
    let body = "";

    if (state.hTab === "dashboard" && state.dashboard) {
      const d = state.dashboard;
      body = `
        <div class="stat-grid">
          <div class="stat"><div class="cap">待确认订单</div><div class="num" style="color:var(--warn)">${d.order_counts["待确认"] || 0}</div></div>
          <div class="stat"><div class="cap">已确认待入住</div><div class="num" style="color:var(--primary)">${d.order_counts["已确认"] || 0}</div></div>
          <div class="stat"><div class="cap">当前在住</div><div class="num" style="color:var(--ok)">${d.order_counts["已入住"] || 0}</div></div>
          <div class="stat"><div class="cap">今日预计入住 / 退房</div><div class="num">${d.today_checkins.length} / ${d.today_checkouts.length}</div></div>
        </div>
        <div class="card pad">
          <div class="card-h"><div class="h3">今日房型库存统计（${esc(d.date)}）</div>${statusPill(hotel.status)}</div>
          <div class="table-wrap"><table class="table">
            <thead><tr><th>房型</th><th>房间总数</th><th>可售</th><th>已售</th><th>剩余</th><th>当日价格</th><th>停售</th></tr></thead>
            <tbody>${d.inventory_summary
              .map(
                (i) => `<tr>
                  <td><b>${esc(i.room_type_name)}</b></td>
                  <td>${i.total_rooms}</td><td>${i.available_count}</td><td>${i.sold_count}</td>
                  <td><b>${i.remaining_count}</b></td><td>¥${esc(i.price)}</td>
                  <td>${i.is_stopped ? statusPill("已下架").replace("已下架", "已停售") : statusPill("营业中").replace("营业中", "正常")}</td>
                </tr>`
              )
              .join("")}</tbody>
          </table></div>
        </div>`;
    } else if (state.hTab === "orders") {
      const statuses = ["", "待确认", "已确认", "已入住", "已完成", "已取消", "已拒绝", "未入住"];
      body = `
        <div class="card pad">
          <div class="card-h">
            <div class="h3">订单管理（列表已按 REQ-026 隐藏手机号中间四位，点击详情查看完整号码）</div>
            <div class="flex wrap gap6">${statuses
              .map(
                (st) =>
                  `<span class="chip h-order-filter ${state.orderFilter === st ? "on" : ""}" data-st="${esc(st)}">${st || "全部"}</span>`
              )
              .join("")}</div>
          </div>
          <div class="table-wrap"><table class="table">
            <thead><tr><th>订单号</th><th>入住人 / 脱敏手机</th><th>房型与日期</th><th>金额</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>${state.orders
              .map(
                (o) => `<tr>
                  <td><b>${esc(o.order_no)}</b></td>
                  <td>${esc(o.guest_name)}<br><span class="small muted">${esc(o.guest_phone)}</span></td>
                  <td>${esc(o.room_type_name)} (${o.room_count}间)<br><span class="small muted">${esc(o.check_in_date)} ~ ${esc(o.check_out_date)}</span></td>
                  <td>¥${esc(o.total_amount)}</td>
                  <td>${statusPill(o.status)}</td>
                  <td>
                    <div class="flex gap6 wrap">
                      <button class="btn btn-ghost btn-sm view-order-btn" data-no="${esc(o.order_no)}">详情</button>
                      ${
                        o.status === "待确认"
                          ? `<button class="btn btn-ok btn-sm confirm-order-btn" data-no="${esc(o.order_no)}">确认</button>
                             <button class="btn btn-danger btn-sm reject-order-btn" data-no="${esc(o.order_no)}">拒绝</button>`
                          : ""
                      }
                      ${
                        o.status === "待确认" || o.status === "已确认"
                          ? `<button class="btn btn-danger btn-sm staff-cancel-btn" data-no="${esc(o.order_no)}">酒店取消</button>`
                          : ""
                      }
                    </div>
                  </td>
                </tr>`
              )
              .join("")}</tbody>
          </table></div>
        </div>`;
    } else if (state.hTab === "stay") {
      const toCheckIn = state.orders.filter((o) => o.status === "已确认");
      const toCheckOut = state.orders.filter((o) => o.status === "已入住");
      body = `
        <div class="card pad">
          <div class="h3">待办理入住（已确认订单）</div>
          <div class="table-wrap mt12"><table class="table">
            <thead><tr><th>订单号</th><th>客人</th><th>房型 / 间数</th><th>入住日期</th><th>分配同房型空闲房间</th></tr></thead>
            <tbody>${
              toCheckIn.length
                ? toCheckIn
                    .map((o) => {
                      const freeRooms = state.rooms.filter(
                        (r) => r.room_type_id === o.room_type_id && r.status === "空闲"
                      );
                      return `<tr>
                        <td><b>${esc(o.order_no)}</b></td>
                        <td>${esc(o.guest_name)}</td>
                        <td>${esc(o.room_type_name)} × ${o.room_count}</td>
                        <td>${esc(o.check_in_date)}</td>
                        <td>
                          <div class="flex gap6 center">
                            <input class="input" style="max-width:170px" id="ci-rooms-${esc(o.order_no)}" placeholder="房号逗号分隔" value="${esc(freeRooms.slice(0, o.room_count).map((r) => r.room_number).join(","))}">
                            <button class="btn btn-primary btn-sm checkin-btn" data-no="${esc(o.order_no)}">办理入住</button>
                          </div>
                        </td>
                      </tr>`;
                    })
                    .join("")
                : `<tr><td colspan="5" class="muted">暂无已确认订单</td></tr>`
            }</tbody>
          </table></div>
        </div>
        <div class="card pad">
          <div class="h3">在住订单（办理退房，支持提前退房释放未住库存）</div>
          <div class="table-wrap mt12"><table class="table">
            <thead><tr><th>订单号</th><th>客人</th><th>房间号</th><th>原定离店日</th><th>操作</th></tr></thead>
            <tbody>${
              toCheckOut.length
                ? toCheckOut
                    .map(
                      (o) => `<tr>
                        <td><b>${esc(o.order_no)}</b></td>
                        <td>${esc(o.guest_name)}</td>
                        <td>${esc((o.assigned_rooms || []).join(", "))}</td>
                        <td>${esc(o.check_out_date)}</td>
                        <td><button class="btn btn-primary btn-sm checkout-btn" data-no="${esc(o.order_no)}">办理退房</button></td>
                      </tr>`
                    )
                    .join("")
                : `<tr><td colspan="5" class="muted">当前无在住订单</td></tr>`
            }</tbody>
          </table></div>
        </div>`;
    } else if (state.hTab === "rooms") {
      const clsMap = { 空闲: "free", 已入住: "in", 待清扫: "dirty", 维修中: "fix" };
      body = `
        <div class="card pad">
          <div class="card-h">
            <div class="h3">物理房态看板（点击非在住房间可变更状态）</div>
            <span class="small muted">规则：已入住房间禁止手动修改；维修中自动扣减维修期可售库存</span>
          </div>
          <div class="room-board">${state.rooms
            .map(
              (r) => `
            <div class="room-tile ${clsMap[r.status] || "free"} room-tile-btn" data-id="${r.room_id}">
              <div class="between center"><b>${esc(r.room_number)}</b><span class="small">${esc(r.status)}</span></div>
              <div class="small">${esc(r.room_type_name)}</div>
              ${r.maintenance_end_date ? `<div class="small">至 ${esc(r.maintenance_end_date)}</div>` : ""}
            </div>`
            )
            .join("")}</div>
        </div>`;
    } else if (state.hTab === "inventory") {
      body = `
        <div class="card pad">
          <div class="card-h">
            <div class="h3">每日库存与价格（未来 14 天）</div>
            <div class="flex gap8 center">
              <select class="select" id="inv-rt-select" style="width:200px">
                ${rts.map((rt) => `<option value="${rt.room_type_id}" ${rt.room_type_id === state.selectedRoomTypeId ? "selected" : ""}>${esc(rt.name)}（总${rt.total_rooms}间）</option>`).join("")}
              </select>
              ${isManager ? `<button class="btn btn-primary btn-sm" id="open-add-rt-btn">+ 新增房型</button>` : ""}
            </div>
          </div>
          <div class="table-wrap"><table class="table">
            <thead><tr><th>日期</th><th>可售</th><th>已售</th><th>剩余</th><th>价格</th><th>状态</th></tr></thead>
            <tbody>${state.inventories
              .map(
                (inv) => `<tr>
                  <td><b>${esc(inv.date)}</b></td>
                  <td>${inv.available_count}</td><td>${inv.sold_count}</td>
                  <td><b>${inv.remaining_count}</b></td><td>¥${esc(inv.price)}</td>
                  <td>${inv.is_stopped ? statusPill("已下架").replace("已下架", "停售") : statusPill("营业中").replace("营业中", "可售")}</td>
                </tr>`
              )
              .join("")}</tbody>
          </table></div>
        </div>
        <div class="card pad">
          <div class="h3">${isManager ? "批量调整价格 / 库存 / 停售（店长权限）" : "提交价格 / 库存修改申请（需店长审批）"}</div>
          <form id="${isManager ? "mgr-inv-form" : "rec-req-form"}" class="form-grid mt12">
            <label class="field"><span class="label">开始日期</span><input class="input" type="date" name="start_date" value="${todayISO(1)}" required></label>
            <label class="field"><span class="label">结束日期</span><input class="input" type="date" name="end_date" value="${todayISO(3)}" required></label>
            <label class="field"><span class="label">新价格（留空不改）</span><input class="input" type="number" step="1" name="price" placeholder="例如 598"></label>
            <label class="field"><span class="label">新可售数（留空不改）</span><input class="input" type="number" min="0" name="available_count" placeholder="<= 房间总数"></label>
            ${
              isManager
                ? `<label class="field"><span class="label">停售操作</span>
                    <select class="select" name="stop_action">
                      <option value="">不改停售状态</option><option value="stop">设为停售</option><option value="open">恢复销售</option>
                    </select>
                  </label>`
                : `<label class="field"><span class="label">申请说明</span><input class="input" name="content" required placeholder="说明调价或调库原因"></label>`
            }
            <div class="field" style="justify-content:flex-end"><button class="btn btn-primary" type="submit">${isManager ? "保存设置" : "提交审批申请"}</button></div>
          </form>
        </div>`;
    } else if (state.hTab === "closure") {
      body = `
        ${
          isManager
            ? `<div class="card pad">
                <div class="h3">设置酒店临时停业（REQ-017）</div>
                <form id="closure-form" class="form-grid mt12">
                  <label class="field"><span class="label">停业开始日期</span><input class="input" type="date" name="start_date" value="${todayISO(5)}" required></label>
                  <label class="field"><span class="label">停业结束日期</span><input class="input" type="date" name="end_date" value="${todayISO(7)}" required></label>
                  <label class="field"><span class="label">停业原因</span><input class="input" name="reason" required placeholder="例如：消防设施升级维护"></label>
                  <div class="field" style="justify-content:flex-end"><button class="btn btn-danger" type="submit">确认设置停业</button></div>
                </form>
              </div>`
            : ""
        }
        <div class="card pad">
          <div class="h3">停业受影响的有效订单（超期将由系统自动取消并通知三方）</div>
          <div class="table-wrap mt12"><table class="table">
            <thead><tr><th>订单号</th><th>入住日期</th><th>停业区间</th><th>最晚处理期限</th><th>操作</th></tr></thead>
            <tbody>${
              state.affectedOrders.length
                ? state.affectedOrders
                    .map(
                      (item) => `<tr>
                        <td><b>${esc(item.order.order_no)}</b></td>
                        <td>${esc(item.order.check_in_date)} ~ ${esc(item.order.check_out_date)}</td>
                        <td>${esc(item.closure.start_date)} ~ ${esc(item.closure.end_date)}</td>
                        <td>${esc(item.handle_deadline)}</td>
                        <td><button class="btn btn-danger btn-sm closure-cancel-btn" data-no="${esc(item.order.order_no)}">联系后取消</button></td>
                      </tr>`
                    )
                    .join("")
                : `<tr><td colspan="5" class="muted">当前无待处理的停业受影响订单</td></tr>`
            }</tbody>
          </table></div>
        </div>
        <div class="card pad">
          <div class="h3">前台价格 / 库存修改申请列表</div>
          <div class="table-wrap mt12"><table class="table">
            <thead><tr><th>申请ID</th><th>日期范围</th><th>拟调价 / 库存</th><th>说明</th><th>状态 / 审核意见</th><th>操作</th></tr></thead>
            <tbody>${
              state.modifyRequests.length
                ? state.modifyRequests
                    .map(
                      (r) => `<tr>
                        <td>#${r.request_id}</td>
                        <td>${esc(r.target_start_date)} ~ ${esc(r.target_end_date)}</td>
                        <td>${r.proposed_price ? "¥" + esc(r.proposed_price) : "-"} / ${r.proposed_available ?? "-"}</td>
                        <td>${esc(r.content)}</td>
                        <td>${statusPill(r.review_status)} <span class="small muted">${esc(r.review_comment)}</span></td>
                        <td>${
                          isManager && r.review_status === "待审核"
                            ? `<button class="btn btn-ok btn-sm req-approve-btn" data-id="${r.request_id}">通过</button>
                               <button class="btn btn-danger btn-sm req-reject-btn" data-id="${r.request_id}">驳回</button>`
                            : "-"
                        }</td>
                      </tr>`
                    )
                    .join("")
                : `<tr><td colspan="6" class="muted">暂无修改申请</td></tr>`
            }</tbody>
          </table></div>
        </div>`;
    } else if (state.hTab === "staff") {
      body = `
        <div class="card pad">
          <div class="h3">新增本酒店工作人员账号（创建后自动通知平台管理员）</div>
          <form id="add-staff-form" class="form-grid mt12">
            <label class="field"><span class="label">登录名</span><input class="input" name="username" required></label>
            <label class="field"><span class="label">姓名</span><input class="input" name="name" required></label>
            <label class="field"><span class="label">手机号</span><input class="input" name="phone" required placeholder="13900018888"></label>
            <label class="field"><span class="label">密码</span><input class="input" name="password" type="password" required minlength="6" value="Hotel@123"></label>
            <label class="field"><span class="label">角色</span><select class="select" name="role"><option value="前台">前台</option><option value="店长">店长</option></select></label>
            <div class="field" style="justify-content:flex-end"><button class="btn btn-primary" type="submit">创建账号</button></div>
          </form>
        </div>
        <div class="card pad">
          <div class="h3">本酒店工作人员列表</div>
          <div class="table-wrap mt12"><table class="table">
            <thead><tr><th>ID</th><th>登录名</th><th>姓名</th><th>角色</th><th>状态</th></tr></thead>
            <tbody>${state.staffList
              .map(
                (s) => `<tr><td>${s.account_id}</td><td>${esc(s.username)}</td><td>${esc(s.name)}</td><td>${esc(s.role)}</td><td>${statusPill(s.status)}</td></tr>`
              )
              .join("")}</tbody>
          </table></div>
        </div>`;
    } else if (state.hTab === "messages") {
      body = renderMessagesView();
    } else if (state.hTab === "logs") {
      body = renderLogsTable(state.logs);
    }

    const navItems = [
      ["dashboard", "工作台首页"],
      ["orders", "订单管理"],
      ["stay", "入住 / 退房"],
      ["rooms", "房态看板"],
      ["inventory", "库存与价格"],
      ["closure", "停业与审批"],
      ...(isManager ? [["staff", "工作人员"]] : []),
      ["messages", `站内消息${unread ? ` (${unread})` : ""}`],
      ["logs", "操作日志"],
    ];

    return `
      <div class="m-shell">
        <aside class="sidebar">
          <div class="s-brand"><span class="logo">云</span><div><b>${esc(hotel.name)}</b><small>酒店工作台 · ${isManager ? "店长" : "前台"}</small></div></div>
          <nav class="s-nav">
            ${navItems.map(([k, label]) => `<a class="h-nav-link ${state.hTab === k ? "on" : ""}" data-tab="${k}">${esc(label)}</a>`).join("")}
          </nav>
          <div class="s-foot">当前登录：${esc(state.account.display_name)}<br>账号：${esc(state.account.username)}</div>
        </aside>
        <div class="m-main">
          <header class="topbar">
            <div class="strong">${esc(hotel.name)} · ${esc((navItems.find(([k]) => k === state.hTab) || ["", ""])[1])}</div>
            <button class="btn btn-ghost btn-sm" id="logout-btn">退出登录</button>
          </header>
          <main class="m-content">${body}</main>
        </div>
      </div>`;
  }

  // ==================== 平台后台渲染 ====================
  function renderLogsTable(logs) {
    return `
      <div class="card pad">
        <div class="card-h"><div class="h3">只读审计操作日志（保存至少 1 年，不可修改或删除）</div><span class="small muted">共 ${logs.length} 条</span></div>
        <div class="table-wrap"><table class="table">
          <thead><tr><th>时间</th><th>操作人角色</th><th>类型</th><th>目标</th><th>变更前</th><th>变更后</th></tr></thead>
          <tbody>${logs
            .map(
              (l) => `<tr>
                <td class="small">${esc(l.created_at)}</td>
                <td>${esc(l.operator_role)}</td>
                <td><b>${esc(l.operation_type)}</b></td>
                <td>${esc(l.target_type)}:${esc(l.target_id)}</td>
                <td class="small muted" style="max-width:220px;word-break:break-all">${esc(l.before_value || "-")}</td>
                <td class="small" style="max-width:260px;word-break:break-all">${esc(l.after_value || "-")}</td>
              </tr>`
            )
            .join("")}</tbody>
        </table></div>
      </div>`;
  }

  function renderAdminPortal() {
    const unread = state.messages.filter((m) => !m.is_read).length;
    let body = "";

    if (state.aTab === "review") {
      const pending = state.hotels.filter((h) => h.status === "待审核");
      body = `
        <div class="card pad">
          <div class="card-h"><div class="h3">酒店入驻审核（通过后自动创建店长账号）</div></div>
          <div class="table-wrap"><table class="table">
            <thead><tr><th>酒店名称</th><th>城市 / 地址</th><th>星级</th><th>联系人</th><th>操作</th></tr></thead>
            <tbody>${
              pending.length
                ? pending
                    .map(
                      (h) => `<tr>
                        <td><b>${esc(h.name)}</b><br><span class="small muted">${esc(h.description)}</span></td>
                        <td>${esc(h.city)} · ${esc(h.address)}</td>
                        <td>${h.star_rating} 星</td>
                        <td>${esc(h.contact_name)} (${esc(h.contact_phone)})</td>
                        <td>
                          <button class="btn btn-ok btn-sm admin-approve-hotel" data-id="${h.hotel_id}">通过入驻</button>
                          <button class="btn btn-danger btn-sm admin-reject-hotel" data-id="${h.hotel_id}">驳回</button>
                        </td>
                      </tr>`
                    )
                    .join("")
                : `<tr><td colspan="5" class="muted">暂无待审核酒店</td></tr>`
            }</tbody>
          </table></div>
        </div>
        <div class="card pad">
          <div class="h3">全平台停业酒店未处理订单监控</div>
          <div class="table-wrap mt12"><table class="table">
            <thead><tr><th>订单号</th><th>酒店ID</th><th>入住日期</th><th>最晚处理期限</th></tr></thead>
            <tbody>${
              state.affectedOrders.length
                ? state.affectedOrders
                    .map(
                      (x) => `<tr><td>${esc(x.order.order_no)}</td><td>#${x.order.hotel_id}</td><td>${esc(x.order.check_in_date)}</td><td>${esc(x.handle_deadline)}</td></tr>`
                    )
                    .join("")
                : `<tr><td colspan="4" class="muted">暂无待处理的停业受影响订单</td></tr>`
            }</tbody>
          </table></div>
        </div>`;
    } else if (state.aTab === "hotels") {
      body = `
        <div class="card pad">
          <div class="card-h">
            <div class="h3">全平台酒店管理</div>
            <button class="btn btn-light btn-sm" id="run-scheduler-btn">立即执行定时扫描任务</button>
          </div>
          <div class="table-wrap"><table class="table">
            <thead><tr><th>ID</th><th>酒店名称</th><th>城市</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>${state.hotels
              .map(
                (h) => `<tr>
                  <td>#${h.hotel_id}</td>
                  <td><b>${esc(h.name)}</b></td>
                  <td>${esc(h.city)}</td>
                  <td>${statusPill(h.status)}</td>
                  <td>
                    ${
                      h.status === "营业中" || h.status === "临时停业"
                        ? `<button class="btn btn-danger btn-sm admin-takedown-hotel" data-id="${h.hotel_id}">下架</button>`
                        : h.status === "已下架"
                          ? `<button class="btn btn-ok btn-sm admin-restore-hotel" data-id="${h.hotel_id}">恢复营业</button>`
                          : "-"
                    }
                  </td>
                </tr>`
              )
              .join("")}</tbody>
          </table></div>
        </div>`;
    } else if (state.aTab === "orders") {
      body = `
        <div class="card pad">
          <div class="h3">全平台订单查询</div>
          <div class="table-wrap mt12"><table class="table">
            <thead><tr><th>订单号</th><th>酒店 / 房型</th><th>客人</th><th>入住区间</th><th>总价</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>${state.orders
              .map(
                (o) => `<tr>
                  <td><b>${esc(o.order_no)}</b></td>
                  <td>${esc(o.hotel_name)} · ${esc(o.room_type_name)}</td>
                  <td>${esc(o.guest_name)} (${esc(o.guest_phone)})</td>
                  <td>${esc(o.check_in_date)} ~ ${esc(o.check_out_date)}</td>
                  <td>¥${esc(o.total_amount)}</td>
                  <td>${statusPill(o.status)}</td>
                  <td><button class="btn btn-ghost btn-sm view-order-btn" data-no="${esc(o.order_no)}">详情</button></td>
                </tr>`
              )
              .join("")}</tbody>
          </table></div>
        </div>`;
    } else if (state.aTab === "accounts") {
      body = `
        <div class="card pad">
          <div class="h3">全平台账号管理（启用 / 禁用）</div>
          <div class="table-wrap mt12"><table class="table">
            <thead><tr><th>ID</th><th>登录名</th><th>姓名</th><th>角色</th><th>所属酒店</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>${state.accounts
              .map(
                (a) => `<tr>
                  <td>#${a.account_id}</td>
                  <td><b>${esc(a.username)}</b></td>
                  <td>${esc(a.display_name)}</td>
                  <td>${esc(a.account_type)}</td>
                  <td>${a.hotel_id ? "#" + a.hotel_id : "-"}</td>
                  <td>${statusPill(a.status)}</td>
                  <td>${
                    a.account_id === state.account.account_id
                      ? "-"
                      : a.status === "启用"
                        ? `<button class="btn btn-danger btn-sm toggle-acc-btn" data-id="${a.account_id}" data-en="0">禁用</button>`
                        : `<button class="btn btn-ok btn-sm toggle-acc-btn" data-id="${a.account_id}" data-en="1">启用</button>`
                  }</td>
                </tr>`
              )
              .join("")}</tbody>
          </table></div>
        </div>`;
    } else if (state.aTab === "logs") {
      body = renderLogsTable(state.logs);
    } else if (state.aTab === "messages") {
      body = renderMessagesView();
    }

    const navItems = [
      ["review", "入驻审核"],
      ["hotels", "酒店管理"],
      ["accounts", "账号管理"],
      ["orders", "全平台订单"],
      ["logs", "操作日志"],
      ["messages", `站内消息${unread ? ` (${unread})` : ""}`],
    ];

    return `
      <div class="m-shell">
        <aside class="sidebar">
          <div class="s-brand"><span class="logo">云</span><div><b>云栖平台后台</b><small>平台管理员</small></div></div>
          <nav class="s-nav">
            ${navItems.map(([k, label]) => `<a class="a-nav-link ${state.aTab === k ? "on" : ""}" data-tab="${k}">${esc(label)}</a>`).join("")}
          </nav>
          <div class="s-foot">管理员：${esc(state.account.display_name)}</div>
        </aside>
        <div class="m-main">
          <header class="topbar">
            <div class="strong">平台管理后台 · ${esc((navItems.find(([k]) => k === state.aTab) || ["", ""])[1])}</div>
            <button class="btn btn-ghost btn-sm" id="logout-btn">退出登录</button>
          </header>
          <main class="m-content">${body}</main>
        </div>
      </div>`;
  }

  function render() {
    const root = document.getElementById("app");
    const role = state.account ? state.account.account_type : "GUEST";
    if (role === "GUEST" || role === "CUSTOMER") {
      root.innerHTML = renderCustomerPortal();
    } else if (role === "MANAGER" || role === "RECEPTIONIST") {
      root.innerHTML = renderHotelPortal();
    } else {
      root.innerHTML = renderAdminPortal();
    }
    bindEvents();
  }

  function bindEvents() {
    const loginBtn = document.getElementById("open-login-btn");
    if (loginBtn) loginBtn.onclick = () => showAuthModal("login");
    const logoutBtn = document.getElementById("logout-btn");
    if (logoutBtn) logoutBtn.onclick = doLogout;

    document.querySelectorAll(".c-nav-link").forEach((el) => {
      el.onclick = async () => {
        state.cTab = el.dataset.tab;
        await loadCurrentView();
        render();
      };
    });
    document.querySelectorAll(".h-nav-link").forEach((el) => {
      el.onclick = async () => {
        state.hTab = el.dataset.tab;
        await loadCurrentView();
        render();
      };
    });
    document.querySelectorAll(".a-nav-link").forEach((el) => {
      el.onclick = async () => {
        state.aTab = el.dataset.tab;
        await loadCurrentView();
        render();
      };
    });

    const searchForm = document.getElementById("search-form");
    if (searchForm) {
      searchForm.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(searchForm);
        Object.assign(state.searchForm, {
          city: fd.get("city"),
          check_in: fd.get("check_in"),
          check_out: fd.get("check_out"),
          adults: Number(fd.get("adults")),
          children: Number(fd.get("children")),
          room_count: Number(fd.get("room_count")),
          bed_type: fd.get("bed_type"),
          min_price: fd.get("min_price"),
          max_price: fd.get("max_price"),
          sort_by: fd.get("sort_by"),
        });
        try {
          await runSearch();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    }

    document.querySelectorAll(".book-now-btn").forEach((btn) => {
      btn.onclick = () => showBookingModal(state.searchResults.results[Number(btn.dataset.idx)]);
    });

    document.querySelectorAll(".c-order-filter, .h-order-filter").forEach((el) => {
      el.onclick = async () => {
        state.orderFilter = el.dataset.st;
        await loadCurrentView();
        render();
      };
    });

    document.querySelectorAll(".view-order-btn").forEach((btn) => {
      btn.onclick = () => showOrderDetailModal(btn.dataset.no);
    });

    document.querySelectorAll(".mod-order-btn").forEach((btn) => {
      btn.onclick = () => {
        const order = state.orders.find((o) => o.order_no === btn.dataset.no);
        if (order) showModifyOrderModal(order);
      };
    });

    document.querySelectorAll(".cancel-order-btn").forEach((btn) => {
      btn.onclick = async () => {
        if (!window.confirm(`确定取消订单 ${btn.dataset.no} 吗？`)) return;
        try {
          await api(`/api/orders/${encodeURIComponent(btn.dataset.no)}/cancel`, {
            method: "POST",
            body: { reason: "顾客在线取消" },
          });
          toast("订单已取消", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".mark-read-btn").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await api(`/api/messages/${btn.dataset.id}/read`, { method: "POST" });
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    const applyForm = document.getElementById("hotel-apply-form");
    if (applyForm) {
      applyForm.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(applyForm);
        try {
          const res = await api("/api/hotels/apply", {
            method: "POST",
            body: Object.fromEntries(fd.entries()),
          });
          toast(`入驻申请已提交（酒店ID #${res.hotel.hotel_id}），等待平台审核`, "ok");
          applyForm.reset();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    }

    // 酒店工作台事件
    document.querySelectorAll(".confirm-order-btn").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await api(`/api/orders/${encodeURIComponent(btn.dataset.no)}/confirm`, { method: "POST" });
          toast("订单已确认", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".reject-order-btn").forEach((btn) => {
      btn.onclick = async () => {
        const reason = window.prompt("请输入拒绝原因（必填）：");
        if (reason === null) return;
        try {
          await api(`/api/orders/${encodeURIComponent(btn.dataset.no)}/reject`, {
            method: "POST",
            body: { reason },
          });
          toast("订单已拒绝并释放库存", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".staff-cancel-btn, .closure-cancel-btn").forEach((btn) => {
      btn.onclick = async () => {
        const defReason = btn.classList.contains("closure-cancel-btn") ? "酒店临时停业" : "";
        const reason = window.prompt("请输入酒店取消原因（必填）：", defReason);
        if (reason === null) return;
        try {
          await api(`/api/orders/${encodeURIComponent(btn.dataset.no)}/cancel`, {
            method: "POST",
            body: { reason },
          });
          toast("订单已取消并释放库存", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".checkin-btn").forEach((btn) => {
      btn.onclick = async () => {
        const raw = document.getElementById(`ci-rooms-${btn.dataset.no}`).value;
        const rooms = raw.split(",").map((s) => s.trim()).filter(Boolean);
        try {
          await api(`/api/orders/${encodeURIComponent(btn.dataset.no)}/check-in`, {
            method: "POST",
            body: { room_numbers: rooms },
          });
          toast("办理入住成功", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".checkout-btn").forEach((btn) => {
      btn.onclick = async () => {
        try {
          const res = await api(`/api/orders/${encodeURIComponent(btn.dataset.no)}/check-out`, { method: "POST" });
          const released = res.released_dates.length ? `，释放未住日期：${res.released_dates.join(", ")}` : "";
          toast(`退房成功，房间已转为待清扫${released}`, "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".room-tile-btn").forEach((tile) => {
      tile.onclick = () => {
        const room = state.rooms.find((r) => r.room_id === Number(tile.dataset.id));
        if (!room) return;
        if (room.status === "已入住") {
          toast("已入住的房间不能手动修改状态", "err");
          return;
        }
        openModal(
          `房间 ${room.room_number} 状态维护`,
          `
          <form id="room-st-form" class="col gap12">
            <div>当前状态：<b>${esc(room.status)}</b></div>
            <label class="field"><span class="label">目标状态</span>
              <select class="select" name="status">
                ${room.status !== "空闲" ? `<option value="空闲">空闲（清扫/维修完成）</option>` : ""}
                ${room.status !== "维修中" ? `<option value="维修中">维修中</option>` : ""}
              </select>
            </label>
            <label class="field"><span class="label">预计维修结束日期（设为维修中时必填）</span><input class="input" type="date" name="maintenance_end_date" value="${todayISO(2)}"></label>
            <button class="btn btn-primary" type="submit">更新房态</button>
          </form>`
        );
        document.getElementById("room-st-form").onsubmit = async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            const target = fd.get("status");
            await api(`/api/hotel/rooms/${room.room_id}/status`, {
              method: "PATCH",
              body: {
                status: target,
                maintenance_end_date: target === "维修中" ? fd.get("maintenance_end_date") : null,
              },
            });
            closeModal();
            toast("房间状态已更新", "ok");
            await loadCurrentView();
            render();
          } catch (err) {
            toast(err.message, "err");
          }
        };
      };
    });

    const rtSel = document.getElementById("inv-rt-select");
    if (rtSel) {
      rtSel.onchange = async () => {
        state.selectedRoomTypeId = Number(rtSel.value);
        await loadCurrentView();
        render();
      };
    }

    const addRtBtn = document.getElementById("open-add-rt-btn");
    if (addRtBtn) {
      addRtBtn.onclick = () => {
        openModal(
          "新增房型（自动开放未来 90 天库存）",
          `
          <form id="add-rt-form" class="col gap12">
            <div class="form-grid">
              <label class="field"><span class="label">房型名称</span><input class="input" name="name" required></label>
              <label class="field"><span class="label">床型</span><input class="input" name="bed_type" value="大床" required></label>
              <label class="field"><span class="label">最多入住人数</span><input class="input" type="number" min="1" name="max_occupancy" value="2" required></label>
              <label class="field"><span class="label">房间总数</span><input class="input" type="number" min="1" name="total_rooms" value="3" required></label>
              <label class="field"><span class="label">基础房价</span><input class="input" type="number" name="base_price" value="488" required></label>
              <label class="field"><span class="label">面积（㎡）</span><input class="input" type="number" name="area_sqm" value="35"></label>
            </div>
            <label class="field"><span class="label">房间号（可选，逗号分隔）</span><input class="input" name="room_numbers" placeholder="例如 901,902,903"></label>
            <button class="btn btn-primary" type="submit">创建房型</button>
          </form>`
        );
        document.getElementById("add-rt-form").onsubmit = async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            const payload = Object.fromEntries(fd.entries());
            if (!payload.room_numbers) delete payload.room_numbers;
            const res = await api("/api/hotel/room-types", { method: "POST", body: payload });
            state.selectedRoomTypeId = res.room_type.room_type_id;
            closeModal();
            toast("房型创建成功并已初始化 90 天库存", "ok");
            await loadCurrentView();
            render();
          } catch (err) {
            toast(err.message, "err");
          }
        };
      };
    }

    const mgrInvForm = document.getElementById("mgr-inv-form");
    if (mgrInvForm) {
      mgrInvForm.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(mgrInvForm);
        try {
          const price = fd.get("price");
          const avail = fd.get("available_count");
          const stopAction = fd.get("stop_action");
          if (price || avail) {
            await api("/api/hotel/inventory", {
              method: "PUT",
              body: {
                room_type_id: state.selectedRoomTypeId,
                start_date: fd.get("start_date"),
                end_date: fd.get("end_date"),
                price: price || null,
                available_count: avail !== "" ? Number(avail) : null,
              },
            });
          }
          if (stopAction) {
            await api("/api/hotel/inventory/stop-sale", {
              method: "PUT",
              body: {
                room_type_id: state.selectedRoomTypeId,
                start_date: fd.get("start_date"),
                end_date: fd.get("end_date"),
                is_stopped: stopAction === "stop",
              },
            });
          }
          toast("每日库存/价格设置已保存", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    }

    const recReqForm = document.getElementById("rec-req-form");
    if (recReqForm) {
      recReqForm.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(recReqForm);
        const price = fd.get("price");
        const avail = fd.get("available_count");
        const reqType = price && avail ? "BOTH" : price ? "PRICE" : "INVENTORY";
        try {
          await api("/api/hotel/modify-requests", {
            method: "POST",
            body: {
              room_type_id: state.selectedRoomTypeId,
              request_type: reqType,
              target_start_date: fd.get("start_date"),
              target_end_date: fd.get("end_date"),
              proposed_price: price || null,
              proposed_available: avail !== "" ? Number(avail) : null,
              content: fd.get("content"),
            },
          });
          toast("修改申请已提交，等待店长审核", "ok");
          recReqForm.reset();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    }

    const closureForm = document.getElementById("closure-form");
    if (closureForm) {
      closureForm.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(closureForm);
        try {
          const res = await api("/api/hotel/closures", {
            method: "POST",
            body: Object.fromEntries(fd.entries()),
          });
          toast(
            `已设置临时停业，自动取消超期订单 ${res.auto_cancelled_orders.length} 笔，待处理 ${res.affected_orders.length} 笔`,
            "ok"
          );
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    }

    document.querySelectorAll(".req-approve-btn, .req-reject-btn").forEach((btn) => {
      btn.onclick = async () => {
        const approved = btn.classList.contains("req-approve-btn");
        const comment = approved ? "同意调整" : window.prompt("请输入驳回原因（必填）：");
        if (comment === null) return;
        try {
          await api(`/api/hotel/modify-requests/${btn.dataset.id}/review`, {
            method: "POST",
            body: { approved, comment },
          });
          toast(approved ? "申请已通过并生效" : "申请已驳回", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    const addStaffForm = document.getElementById("add-staff-form");
    if (addStaffForm) {
      addStaffForm.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(addStaffForm);
        try {
          await api("/api/hotel/staff", {
            method: "POST",
            body: Object.fromEntries(fd.entries()),
          });
          toast("工作人员账号创建成功，已通知平台管理员", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    }

    // 平台管理后台事件
    document.querySelectorAll(".admin-approve-hotel, .admin-reject-hotel").forEach((btn) => {
      btn.onclick = async () => {
        const approved = btn.classList.contains("admin-approve-hotel");
        const reason = approved ? "" : window.prompt("请输入审核驳回原因（必填）：");
        if (reason === null) return;
        try {
          const res = await api(`/api/admin/hotels/${btn.dataset.id}/review`, {
            method: "POST",
            body: { approved, reject_reason: reason },
          });
          if (approved) {
            toast(
              `审核通过！店长账号：${res.manager_account.username}，初始密码：${res.initial_password}`,
              "ok"
            );
          } else {
            toast("已驳回该酒店入驻申请", "info");
          }
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".admin-takedown-hotel").forEach((btn) => {
      btn.onclick = async () => {
        const reason = window.prompt("请输入下架原因（必填）：");
        if (reason === null) return;
        try {
          await api(`/api/admin/hotels/${btn.dataset.id}/takedown`, {
            method: "POST",
            body: { reason },
          });
          toast("酒店已下架", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".admin-restore-hotel").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await api(`/api/admin/hotels/${btn.dataset.id}/restore`, { method: "POST" });
          toast("酒店已恢复营业", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    document.querySelectorAll(".toggle-acc-btn").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await api(`/api/admin/accounts/${btn.dataset.id}/status`, {
            method: "POST",
            body: { enabled: btn.dataset.en === "1" },
          });
          toast("账号状态已更新", "ok");
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    const runSchedBtn = document.getElementById("run-scheduler-btn");
    if (runSchedBtn) {
      runSchedBtn.onclick = async () => {
        try {
          const res = await api("/api/admin/scheduler/run", { method: "POST" });
          toast(
            `扫描完成：超时取消 ${res.timeout_cancelled.length}，未入住 ${res.no_show_marked.length}，停业超期取消 ${res.closure_auto_cancelled.length}`,
            "ok"
          );
          await loadCurrentView();
          render();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    }
  }

  bootstrap();
})();
