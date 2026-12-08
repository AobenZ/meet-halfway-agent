const $ = (selector) => document.querySelector(selector);

const STATUS_LABELS = {
  ok: ["符合当前条件", "chip-ok"],
  pending: ["待确认", "chip-pending"],
  over_limit: ["超出单程上限", "chip-warn"],
  over_budget: ["超出预算", "chip-warn"],
  closed: ["可能不在营业时段", "chip-warn"],
  no_route: ["无可用路线", "chip-danger"],
  upstream_error: ["地图查询暂不可用", "chip-danger"],
};

const MODE_LABELS = {
  transit: "公共交通",
  driving: "驾车",
  taxi: "打车",
  bicycling: "骑行",
  walking: "步行",
};

const FIELD_LABELS = {
  mode_a: "A 交通方式",
  mode_b: "B 交通方式",
  dining: "餐饮偏好",
  activity: "饭后活动",
  budget_yuan: "每人预算",
  max_one_way_minutes: "单程上限",
  meet_time: "见面时间",
  preferred: "自选地点",
  fixed: "固定地点",
  candidates: "候选地点",
};

const state = {
  sessionId: null,
  version: null,
  request: null,
  plans: [],
  selectedPlanId: null,
  mapPlanId: null,
  busy: false,
};

const planForm = $("#planForm");
const editForm = $("#editForm");
const cityInput = planForm.elements.namedItem("city");
const cityStatus = $("#cityStatus");
const candidatesInput = $("#candidates");
const fixedInput = $("#fixed");
const mapImage = $("#mapImage");
const mapFallback = $("#mapFallback");

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[character]));
}

function duration(seconds) {
  if (seconds === null || seconds === undefined) return "—";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟`;
  return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
}

function distance(meters) {
  if (meters === null || meters === undefined) return "";
  if (meters < 1000) return `${Math.round(meters)} 米`;
  return `${(meters / 1000).toFixed(1)} 公里`;
}

function money(value) {
  if (value === null || value === undefined) return "—";
  return Number.isInteger(Number(value)) ? String(Number(value)) : Number(value).toFixed(2);
}

function modeLabel(mode) {
  return MODE_LABELS[mode] || mode;
}

function clock(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

function dateTime(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const time = clock(iso);
  const meet = state.request?.meet_time ? new Date(state.request.meet_time) : null;
  if (meet && !Number.isNaN(meet.getTime()) && date.toDateString() !== meet.toDateString()) {
    return `${date.getMonth() + 1}-${date.getDate()} ${time}`;
  }
  return time;
}

function subtractSeconds(iso, seconds) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Date(date.getTime() - seconds * 1000).toISOString();
}

function setStatus(element, message, kind = "") {
  element.textContent = message || "";
  element.className = `status ${kind}`.trim();
}

async function api(path, options = {}) {
  const { headers, ...rest } = options;
  const response = await fetch(path, {
    ...rest,
    headers: { "Content-Type": "application/json", ...(headers || {}) },
  });
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (!response.ok) {
    let detail = data?.detail ?? `请求失败（${response.status}）`;
    if (Array.isArray(detail)) {
      detail = detail.map((item) => item.msg || JSON.stringify(item)).join("；");
    } else if (typeof detail !== "string") {
      detail = JSON.stringify(detail);
    }
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return data;
}

/* City detection */

function readSavedCity() {
  try {
    return localStorage.getItem("meetHalfwayCity") || "";
  } catch (error) {
    return "";
  }
}

function saveCity(city) {
  try {
    if (city) localStorage.setItem("meetHalfwayCity", city);
  } catch (error) {
    // Ignore storage failures in private browsing.
  }
}

let cityManuallyEdited = false;
let cityDetecting = false;
const savedCity = readSavedCity();
if (savedCity) {
  cityInput.value = savedCity;
  cityStatus.textContent = `上次选择的城市：${savedCity}`;
}

function getCurrentPosition() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) {
      reject(new Error("unsupported"));
      return;
    }
    navigator.geolocation.getCurrentPosition(resolve, reject, {
      enableHighAccuracy: false,
      timeout: 8000,
      maximumAge: 10 * 60 * 1000,
    });
  });
}

function applyDetectedCity(data, force) {
  if (!data || !data.city) return false;
  if (force || !cityManuallyEdited) {
    cityInput.value = data.city;
    saveCity(data.city);
  }
  const source = data.source === "coordinates" ? "定位" : "网络位置";
  cityStatus.textContent = cityManuallyEdited && !force
    ? `检测到${data.city}，已保留手动输入`
    : `已根据${source}选择：${data.city}`;
  return true;
}

async function detectCity(force = false) {
  if (cityDetecting) return;
  cityDetecting = true;
  cityStatus.textContent = "正在根据定位选择城市…";
  try {
    let data = null;
    try {
      const position = await getCurrentPosition();
      const params = new URLSearchParams({
        longitude: String(position.coords.longitude),
        latitude: String(position.coords.latitude),
      });
      data = await api(`/api/city/detect?${params}`);
    } catch (error) {
      data = await api("/api/city/detect");
    }
    if (!applyDetectedCity(data, force)) {
      cityStatus.textContent = "未能确定城市，可手动填写";
    }
  } catch (error) {
    const current = cityInput.value.trim();
    cityStatus.textContent = current
      ? `定位失败，沿用当前城市：${current}`
      : "定位失败，可手动填写城市";
  } finally {
    cityDetecting = false;
  }
}

cityInput.addEventListener("input", () => {
  cityManuallyEdited = true;
  saveCity(cityInput.value.trim());
});

$("#detectCityButton").addEventListener("click", () => {
  cityManuallyEdited = false;
  detectCity(true);
});

detectCity(false);

/* Place suggestions */

function setupSuggestions(input, panel) {
  let timer = null;
  let items = [];
  let activeIndex = -1;
  let requestId = 0;

  const close = () => {
    panel.classList.add("hidden");
    panel.innerHTML = "";
    items = [];
    activeIndex = -1;
  };

  const render = () => {
    if (!items.length) {
      close();
      return;
    }
    panel.innerHTML = items.map((item, index) => {
      const meta = [item.district, item.address].filter(Boolean).join(" · ");
      return `<button type="button"
        class="suggestion ${index === activeIndex ? "active" : ""}"
        data-index="${index}"
        role="option">
        <span class="suggestion-name">${esc(item.name)}</span>
        ${meta ? `<span class="suggestion-meta">${esc(meta)}</span>` : ""}
      </button>`;
    }).join("");
    panel.classList.remove("hidden");
  };

  const choose = (item) => {
    input.value = item.name;
    close();
    input.focus();
  };

  panel.addEventListener("mousedown", (event) => {
    const button = event.target.closest("[data-index]");
    if (!button) return;
    event.preventDefault();
    choose(items[Number(button.dataset.index)]);
  });

  input.addEventListener("input", () => {
    clearTimeout(timer);
    const query = input.value.trim();
    const city = String(cityInput?.value || "").trim();
    if (query.length < 2 || !city) {
      close();
      return;
    }
    const current = ++requestId;
    timer = setTimeout(async () => {
      try {
        const data = await api(
          `/api/places/suggest?${new URLSearchParams({ city, query })}`,
        );
        if (current !== requestId) return;
        items = data.suggestions || [];
        activeIndex = -1;
        render();
      } catch (error) {
        close();
      }
    }, 250);
  });

  input.addEventListener("keydown", (event) => {
    if (panel.classList.contains("hidden") || !items.length) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      activeIndex = (activeIndex + 1) % items.length;
      render();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      activeIndex = (activeIndex - 1 + items.length) % items.length;
      render();
    } else if (event.key === "Enter" && activeIndex >= 0) {
      event.preventDefault();
      choose(items[activeIndex]);
    } else if (event.key === "Escape") {
      close();
    }
  });

  input.addEventListener("blur", () => {
    setTimeout(close, 120);
  });
}

setupSuggestions($("#originA"), $("#originASuggestions"));
setupSuggestions($("#originB"), $("#originBSuggestions"));
setupSuggestions($("#preferred"), $("#preferredSuggestions"));

/* Form */

function nextSaturdayAt1830() {
  const now = new Date();
  const date = new Date(now);
  const day = date.getDay();
  let delta = (6 - day + 7) % 7;
  if (delta === 0 && (now.getHours() > 18 || (now.getHours() === 18 && now.getMinutes() >= 30))) {
    delta = 7;
  }
  date.setDate(date.getDate() + delta);
  date.setHours(18, 30, 0, 0);
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T18:30`;
}

if (!$("#meetTime").value) {
  $("#meetTime").value = nextSaturdayAt1830();
}

function buildPayload() {
  const data = new FormData(planForm);
  const fixed = data.get("fixed") === "on";
  const candidates = fixed
    ? []
    : String(data.get("candidates") || "")
        .split(/[\n,，;；]/)
        .map((value) => value.trim())
        .filter(Boolean);
  const numberOrNull = (name) => {
    const value = String(data.get(name) || "").trim();
    return value === "" ? null : Number(value);
  };
  return {
    city: String(data.get("city") || "").trim(),
    origin_a: String(data.get("origin_a") || "").trim(),
    mode_a: data.get("mode_a"),
    origin_b: String(data.get("origin_b") || "").trim(),
    mode_b: data.get("mode_b"),
    candidates,
    preferred: String(data.get("preferred") || "").trim() || null,
    meet_time: String(data.get("meet_time") || ""),
    budget_yuan: numberOrNull("budget_yuan"),
    dining: String(data.get("dining") || "").trim() || null,
    activity: String(data.get("activity") || "").trim() || null,
    max_one_way_minutes: numberOrNull("max_one_way_minutes"),
    fixed,
  };
}

function syncForm(request) {
  if (!request) return;
  const set = (name, value) => {
    const field = planForm.elements.namedItem(name);
    if (!field) return;
    if (field.type === "checkbox") {
      field.checked = Boolean(value);
    } else {
      field.value = value ?? "";
    }
  };
  set("city", request.city);
  set("origin_a", request.origin_a);
  set("mode_a", request.mode_a);
  set("origin_b", request.origin_b);
  set("mode_b", request.mode_b);
  set("candidates", (request.candidates || []).join("\n"));
  set("preferred", request.preferred);
  set("fixed", request.fixed);
  set("meet_time", String(request.meet_time || "").slice(0, 16));
  set("budget_yuan", request.budget_yuan);
  set("dining", request.dining);
  set("activity", request.activity);
  set("max_one_way_minutes", request.max_one_way_minutes);
  candidatesInput.disabled = Boolean(request.fixed);
}

fixedInput.addEventListener("change", () => {
  candidatesInput.disabled = fixedInput.checked;
  if (fixedInput.checked) candidatesInput.value = "";
});

/* Rendering */

function render(data) {
  state.sessionId = data.session_id;
  state.version = data.version;
  state.request = data.request;
  state.plans = data.plans || [];
  state.selectedPlanId = data.selected_plan_id;
  state.mapPlanId = data.selected_plan_id;

  $("#results").classList.remove("hidden");
  $("#versionBadge").textContent = `版本 ${data.version}`;
  $("#versionBadge").classList.remove("hidden");
  $("#planCount").textContent = state.plans.length
    ? `${state.plans.length} 组方案`
    : "暂无方案";
  editForm.classList.remove("hidden");

  renderPlans();
  updateMap();
  syncForm(data.request);
}

function renderPlans() {
  const container = $("#plans");
  if (!state.plans.length) {
    container.innerHTML = '<p class="empty">没有可生成方案的会合点，试试增加候选地点或放宽条件。</p>';
    return;
  }
  container.innerHTML = state.plans.map((plan, index) => planCard(plan, index)).join("");
}

function planCard(plan, index) {
  const area = plan.area?.candidate?.place || {};
  const meeting = plan.meeting_place || {};
  const proposed = plan.area?.candidate?.proposed
    ? '<span class="proposed-tag">你提议的地点</span>'
    : "";
  const [statusLabel, statusClass] = STATUS_LABELS[plan.status] || [
    plan.status,
    "chip-muted",
  ];
  const selected = plan.plan_id === state.selectedPlanId;
  const active =
    plan.plan_id === (state.mapPlanId || state.selectedPlanId);
  const disabled = plan.status === "no_route" || plan.status === "upstream_error";
  const mapUrl = `https://uri.amap.com/marker?position=${meeting.longitude},${meeting.latitude}&name=${encodeURIComponent(meeting.name || area.name || "")}&coordinate=gaode&callnative=0`;

  return `<article class="plan-card ${selected ? "is-selected" : ""} ${active ? "is-active" : ""}"
    data-plan-card="${esc(plan.plan_id)}">
    <div class="plan-head">
      <div class="plan-heading">
        <div class="plan-rank">方案 ${index + 1}</div>
        <div class="plan-title">
          ${esc(area.name || meeting.name || "会合点")}
          ${proposed}
        </div>
        <div class="plan-place">${esc(meeting.address || "")}</div>
      </div>
      <span class="chip ${statusClass}">${esc(statusLabel)}</span>
    </div>

    <div class="route-headline">
      ${routeSide("A", "route-a", state.request?.mode_a, plan.route_a, plan.over_limit_a_seconds)}
      <span class="route-divider">·</span>
      ${routeSide("B", "route-b", state.request?.mode_b, plan.route_b, plan.over_limit_b_seconds)}
    </div>

    <div class="plan-budget">
      ${budgetLine(plan)}
    </div>

    <ol class="timeline">
      ${timelineItems(plan)}
    </ol>

    ${planNotes(plan)}

    <div class="plan-actions">
      <button type="button"
        class="select-button ${selected ? "is-selected" : ""}"
        data-select-plan="${esc(plan.plan_id)}"
        ${disabled ? "disabled" : ""}>
        ${selected ? "已选择这个方案" : disabled ? "该方案不可选" : "选择这个方案"}
      </button>
      <a class="map-link" href="${esc(mapUrl)}" target="_blank" rel="noopener">在高德地图打开</a>
    </div>
  </article>`;
}

function routeSide(label, className, mode, route, excess) {
  if (!route || route.status !== "ok" || route.duration_seconds == null) {
    const message = route?.message || (route?.status === "no_route" ? "无可用路线" : "未获取路线");
    return `<div class="route-side ${className}">
      <span class="route-label">${label}</span>
      <span class="route-error">${esc(message)}</span>
    </div>`;
  }

  const distanceText = route.distance_meters != null
    ? `<small>${distance(route.distance_meters)}</small>`
    : "";
  const excessText = excess != null
    ? `<small class="route-excess">超出 ${duration(excess)}</small>`
    : "";

  return `<div class="route-side ${className}">
    <span class="route-label">${label}</span>
    <span class="route-mode">${esc(modeLabel(mode))}</span>
    <strong>${duration(route.duration_seconds)}</strong>
    ${distanceText}
    ${excessText}
  </div>`;
}

function budgetLine(plan) {
  const budget = state.request?.budget_yuan;
  const budgetText = budget != null ? `<span>预算 ${money(budget)} 元/人</span>` : "";
  if (plan.total_cost_yuan == null) {
    return `<span>人均费用待确认</span>${budgetText}`;
  }
  return `<span>人均约 <b>${money(plan.total_cost_yuan)}</b> 元</span>${budgetText}`;
}

function timelineItems(plan) {
  const rows = [];
  if (
    plan.walk_to_restaurant &&
    plan.walk_to_restaurant.duration_seconds != null &&
    plan.dining_start
  ) {
    const start = subtractSeconds(
      plan.dining_start,
      plan.walk_to_restaurant.duration_seconds,
    );
    rows.push(
      timelineItem(
        dateTime(start),
        dateTime(plan.dining_start),
        `从会合点步行到${esc(plan.restaurant?.name || "餐厅")}`,
        "",
        "walk",
      ),
    );
  }
  if (plan.restaurant && plan.dining_start && plan.dining_end) {
    rows.push(
      timelineItem(
        dateTime(plan.dining_start),
        dateTime(plan.dining_end),
        `在${esc(plan.restaurant.name)}用餐`,
        plan.restaurant.cost_yuan == null
          ? ""
          : `人均 ${money(plan.restaurant.cost_yuan)} 元`,
      ),
    );
  }
  if (
    plan.walk_to_activity &&
    plan.walk_to_activity.duration_seconds != null &&
    plan.dining_end &&
    plan.activity_start
  ) {
    rows.push(
      timelineItem(
        dateTime(plan.dining_end),
        dateTime(plan.activity_start),
        `步行到${esc(plan.activity?.name || "活动场所")}`,
        "",
        "walk",
      ),
    );
  }
  if (plan.activity && plan.activity_start && plan.activity_end) {
    rows.push(
      timelineItem(
        dateTime(plan.activity_start),
        dateTime(plan.activity_end),
        `在${esc(plan.activity.name)}活动`,
        plan.activity.cost_yuan == null
          ? ""
          : `人均 ${money(plan.activity.cost_yuan)} 元`,
      ),
    );
  }
  if (!rows.length) {
    return '<li class="timeline-empty">用餐和活动安排待确认。</li>';
  }
  return rows.join("");
}

function timelineItem(start, end, title, detail, kind = "") {
  return `<li class="timeline-item ${kind}">
    <span class="timeline-time">${start}–${end}</span>
    <span class="timeline-dot"></span>
    <span class="timeline-body">
      <b>${title}</b>
      ${detail ? `<small>${detail}</small>` : ""}
    </span>
  </li>`;
}

function planNotes(plan) {
  const notes = [
    ...(plan.pending || []).map(
      (item) => `<div class="plan-note">待确认 · ${esc(item)}</div>`,
    ),
    ...(plan.issues || []).map(
      (item) => `<div class="plan-note issue">说明 · ${esc(item)}</div>`,
    ),
  ];
  if (!notes.length) return "";
  return `<div class="plan-notes">${notes.join("")}</div>`;
}

/* Map */

function updateMap() {
  if (!state.sessionId) return;
  const planId = state.mapPlanId || state.selectedPlanId || "";
  const params = new URLSearchParams({ t: String(Date.now()) });
  if (planId) params.set("plan_id", planId);

  mapImage.classList.add("hidden");
  mapFallback.textContent = "地图加载中…";
  mapFallback.classList.remove("hidden");

  mapImage.onload = () => {
    mapImage.classList.remove("hidden");
    mapFallback.classList.add("hidden");
  };
  mapImage.onerror = () => {
    mapImage.classList.add("hidden");
    mapFallback.textContent = "地图暂不可用，可在方案卡中打开高德地图链接。";
    mapFallback.classList.remove("hidden");
  };
  mapImage.src = `/api/plans/${state.sessionId}/map?${params}`;
}

/* Selection and edits */

async function refreshSession() {
  if (!state.sessionId) return;
  try {
    const data = await api(`/api/plans/${state.sessionId}`);
    render(data);
  } catch (error) {
    setStatus($("#editStatus"), error.message, "error");
  }
}

async function selectPlan(plan) {
  if (!state.sessionId || state.version == null) return;
  let confirmPending = false;
  if (plan.status !== "ok") {
    const items = [...(plan.pending || []), ...(plan.issues || [])];
    const status = (STATUS_LABELS[plan.status] || [plan.status])[0];
    const message = `该方案状态为「${status}」` +
      (items.length ? `：\n\n${items.join("\n")}` : "") +
      "\n\n仍要选择吗？";
    if (!window.confirm(message)) return;
    confirmPending = true;
  }
  try {
    const data = await api(`/api/plans/${state.sessionId}/selection`, {
      method: "POST",
      body: JSON.stringify({
        version: state.version,
        plan_id: plan.plan_id,
        confirm_pending: confirmPending,
      }),
    });
    state.selectedPlanId = data.selected_plan_id;
    state.mapPlanId = data.selected_plan_id;
    renderPlans();
    updateMap();
    setStatus($("#editStatus"), "已记录当前行程。", "good");
  } catch (error) {
    setStatus($("#editStatus"), error.message, "error");
    if (error.status === 409 && error.message.includes("版本")) {
      await refreshSession();
    }
  }
}

function changeLabel(key, value) {
  const label = FIELD_LABELS[key] || key;
  let display = value;
  if (key === "mode_a" || key === "mode_b") {
    display = modeLabel(value);
  } else if (key === "budget_yuan") {
    display = `${money(value)} 元`;
  } else if (key === "max_one_way_minutes") {
    display = `${value} 分钟`;
  } else if (key === "fixed") {
    display = value ? "是" : "否";
  } else if (Array.isArray(value)) {
    display = value.join("、");
  }
  return `${label} → ${display}`;
}

function showEditResult(data) {
  const box = $("#editResult");
  const changes = Object.entries(data.applied_changes || {});
  const parts = [];
  if (changes.length) {
    const chips = changes
      .map(([key, value]) => `<span class="change">${esc(changeLabel(key, value))}</span>`)
      .join("");
    parts.push(`<div><strong>已应用修改</strong></div><div class="change-list">${chips}</div>`);
  }
  if (data.answer) {
    parts.push(`<div>${esc(data.answer)}</div>`);
  }
  if (data.clarification) {
    parts.push(`<div class="edit-source">${esc(data.clarification)}</div>`);
  }
  if (!parts.length) {
    parts.push("<div>没有识别到需要修改的条件，请换一种说法。</div>");
  }
  const source = data.agent_meta?.source || data.agent_source || "";
  const fallback = data.agent_meta?.fallback_reason;
  if (source || fallback) {
    parts.push(
      `<div class="edit-source">解析来源：${esc(source)}${fallback ? ` · ${esc(fallback)}` : ""}</div>`,
    );
  }
  box.innerHTML = parts.join("");
  box.classList.remove("hidden");
}

/* Events */

planForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  const button = $("#planButton");
  const status = $("#formStatus");
  state.busy = true;
  button.disabled = true;
  setStatus(status, "正在解析地址、筛选会合点并查询餐厅…");
  try {
    const data = await api("/api/plans", {
      method: "POST",
      body: JSON.stringify(buildPayload()),
    });
    state.mapPlanId = null;
    render(data);
    editForm.reset();
    $("#editResult").classList.add("hidden");
    setStatus(status, "方案已生成。", "good");
    $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    setStatus(status, error.message, "error");
  } finally {
    state.busy = false;
    button.disabled = false;
  }
});

editForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  if (!state.sessionId || state.version == null) {
    setStatus($("#editStatus"), "请先生成方案。", "error");
    return;
  }
  const instruction = $("#editInstruction").value.trim();
  if (!instruction) {
    setStatus($("#editStatus"), "请输入想修改的条件。", "error");
    return;
  }
  const button = $("#editButton");
  state.busy = true;
  button.disabled = true;
  setStatus($("#editStatus"), "正在解析修改并补查受影响的路线…");
  try {
    const data = await api(`/api/plans/${state.sessionId}/edits`, {
      method: "POST",
      body: JSON.stringify({ version: state.version, instruction }),
    });
    render(data);
    showEditResult(data);
    setStatus(
      $("#editStatus"),
      Object.keys(data.applied_changes || {}).length
        ? "已重新规划，请重新选择方案。"
        : "未修改条件。",
      Object.keys(data.applied_changes || {}).length ? "good" : "",
    );
  } catch (error) {
    setStatus($("#editStatus"), error.message, "error");
    if (error.status === 409 && error.message.includes("版本")) {
      await refreshSession();
    }
  } finally {
    state.busy = false;
    button.disabled = false;
  }
});

$("#plans").addEventListener("click", (event) => {
  if (event.target.closest(".map-link")) return;
  const selectButton = event.target.closest("[data-select-plan]");
  if (selectButton) {
    const plan = state.plans.find(
      (item) => item.plan_id === selectButton.dataset.selectPlan,
    );
    if (plan) selectPlan(plan);
    return;
  }
  const card = event.target.closest("[data-plan-card]");
  if (!card) return;
  state.mapPlanId = card.dataset.planCard;
  renderPlans();
  updateMap();
});
