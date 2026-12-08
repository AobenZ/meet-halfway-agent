const $ = (selector) => document.querySelector(selector);

const STATUS_LABELS = {
  eligible: ["双方都方便", "chip-ok"],
  over_limit: ["超出单程上限", "chip-warn"],
  no_route: ["无可用路线", "chip-danger"],
  upstream_error: ["查询暂不可用", "chip-danger"],
};

const SORTS = [
  { key: "balanced", label: "距离两者适中" },
  { key: "time", label: "时间消耗" },
  { key: "a", label: "距离 A 近" },
  { key: "b", label: "距离 B 近" },
];

const SORT_HINTS = {
  balanced: "距离两者适中：双方路线距离差最小优先，其次看较长一方的距离。",
  time: "时间消耗：双方中较长一方的用时最短优先。总时间取较长一方。",
  a: "距离 A 近：A 的路线距离最短优先。",
  b: "距离 B 近：B 的路线距离最短优先。",
};

const state = {
  report: null,
  shops: [],
  sort: "balanced",
  busy: false,
};

const form = $("#recommendForm");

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
  if (meters === null || meters === undefined) return "距离未知";
  if (meters < 1000) return `${Math.round(meters)} 米`;
  return `${(meters / 1000).toFixed(1)} 公里`;
}

function money(value) {
  if (value === null || value === undefined) return "—";
  return Number.isInteger(Number(value)) ? String(Number(value)) : Number(value).toFixed(2);
}

function modeLabel(mode) {
  const labels = {
    transit: "公共交通",
    driving: "驾车",
    taxi: "打车",
    bicycling: "骑行",
    walking: "步行",
  };
  return labels[mode] || mode;
}

function clock(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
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

function buildPayload() {
  const data = new FormData(form);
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
    dining: String(data.get("dining") || "").trim() || null,
    max_shops: Number(data.get("max_shops") || 20),
    max_one_way_minutes: numberOrNull("max_one_way_minutes"),
    radius_meters: Number(data.get("radius_meters") || 2000),
    exclude_restricted: data.get("exclude_restricted") === "on",
  };
}

function renderSummary(report) {
  const travelerA = report.traveler_a;
  const travelerB = report.traveler_b;
  const limit = report.max_one_way_seconds == null
    ? "不限单程"
    : `单程上限 ${duration(report.max_one_way_seconds)}`;
  const excluded = report.excluded_restricted || 0;
  const excludedText = excluded
    ? ` · 已排除 ${excluded} 家可能不对外营业的店`
    : "";
  $("#summary").innerHTML = `
    <b>${esc(travelerA.origin.name)}</b>（${modeLabel(travelerA.mode)}）
    → <b>${esc(travelerB.origin.name)}</b>（${modeLabel(travelerB.mode)}）
    · 已比较 <b>${report.shops.length}</b> 家店
    · ${esc(limit)}
    · 总时间取较长一方
    ${esc(excludedText)}
    · 查询时间 ${esc(clock(report.queried_at))}
  `;
}

function renderWarnings(warnings) {
  const box = $("#warnings");
  if (!warnings || !warnings.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.innerHTML = warnings.map((warning) => `<div>${esc(warning)}</div>`).join("");
  box.classList.remove("hidden");
}

function renderSortControls() {
  $("#sortControls").innerHTML = SORTS.map((sort) => `
    <button type="button"
      class="sort-button ${state.sort === sort.key ? "active" : ""}"
      data-sort="${sort.key}">
      ${sort.label}
    </button>
  `).join("");
}

function renderSortHint() {
  $("#sortHint").textContent = SORT_HINTS[state.sort] || "";
}

function shopDistance(shop, side) {
  const route = side === "a" ? shop.route_a : shop.route_b;
  const straightLine = side === "a" ? shop.straight_line_a_meters : shop.straight_line_b_meters;
  if (!route || route.status !== "ok") return null;
  if (route.distance_meters != null) return route.distance_meters;
  return straightLine ?? null;
}

function sortValue(shop, key) {
  const distanceA = shopDistance(shop, "a");
  const distanceB = shopDistance(shop, "b");
  const valueA = distanceA ?? Infinity;
  const valueB = distanceB ?? Infinity;
  const longest = shop.longest_seconds ?? Infinity;
  const difference = shop.difference_seconds ?? Infinity;

  if (key === "time") {
    return [longest, difference, Math.min(valueA, valueB)];
  }
  if (key === "a") {
    return [valueA, valueB, longest];
  }
  if (key === "b") {
    return [valueB, valueA, longest];
  }
  if (!Number.isFinite(valueA) || !Number.isFinite(valueB)) {
    return [Infinity, Infinity, longest];
  }
  return [Math.abs(valueA - valueB), Math.max(valueA, valueB), longest];
}

function sortedShops() {
  return [...state.shops].sort((left, right) => {
    const leftValues = sortValue(left, state.sort);
    const rightValues = sortValue(right, state.sort);
    for (let index = 0; index < leftValues.length; index += 1) {
      const leftValue = leftValues[index] == null ? Infinity : leftValues[index];
      const rightValue = rightValues[index] == null ? Infinity : rightValues[index];
      if (leftValue !== rightValue) return leftValue - rightValue;
    }
    return 0;
  });
}

function renderShops() {
  const container = $("#shops");
  const shops = sortedShops();
  if (!shops.length) {
    container.innerHTML = '<p class="empty">没有找到符合条件的店铺，试试扩大搜索半径或更换关键词。</p>';
    return;
  }
  container.innerHTML = shops.map((shop, index) => shopCard(shop, index)).join("");
}

function shopCard(shop, index) {
  const venue = shop.venue;
  const [statusLabel, statusClass] = STATUS_LABELS[shop.status] || [shop.status, "chip-muted"];
  const meta = [];
  if (venue.rating != null) meta.push(`评分 ${esc(venue.rating)}`);
  meta.push(venue.cost_yuan == null ? "人均待确认" : `人均 ${money(venue.cost_yuan)} 元`);
  meta.push(venue.open_hours ? `营业 ${esc(venue.open_hours)}` : "营业时间待确认");

  const accessTag = venue.accessibility === "restricted"
    ? '<span class="chip chip-warn access-chip">可能不对外</span>'
    : "";
  const mapUrl = `https://uri.amap.com/marker?position=${venue.longitude},${venue.latitude}&name=${encodeURIComponent(venue.name)}&coordinate=gaode&callnative=0`;

  return `<article class="shop-card">
    <div class="shop-rank">${index + 1}</div>
    <div class="shop-main">
      <div class="shop-title">${esc(venue.name)} ${accessTag}</div>
      <div class="shop-meta">${meta.join(" · ")}</div>
      <div class="shop-address">${esc(venue.address || "")}</div>
      <a class="shop-link" href="${esc(mapUrl)}" target="_blank" rel="noopener">在高德地图打开</a>
    </div>
    <div class="shop-routes">
      ${routeBlock("A", state.report?.traveler_a?.mode, shop.route_a, shop.straight_line_a_meters, shop.over_limit_a_seconds)}
      ${routeBlock("B", state.report?.traveler_b?.mode, shop.route_b, shop.straight_line_b_meters, shop.over_limit_b_seconds)}
    </div>
    <div class="shop-totals">
      <div title="总时间取双方中较长一方">总时间 <b>${duration(shop.longest_seconds)}</b></div>
      <div>相差 <b>${duration(shop.difference_seconds)}</b></div>
    </div>
    <div class="shop-status">
      <span class="chip ${statusClass}">${esc(statusLabel)}</span>
    </div>
  </article>`;
}

function routeBlock(label, mode, route, straightLineMeters, excessSeconds) {
  const modeText = modeLabel(mode);
  if (!route || route.status !== "ok" || route.duration_seconds == null) {
    const message = route?.message || (route?.status === "no_route" ? "无可用路线" : "未获取路线");
    return `<div class="route-block">
      <span class="route-mode">${label} · ${modeText}</span>
      <span class="route-message">${esc(message)}</span>
    </div>`;
  }

  const distanceText = route.distance_meters != null
    ? `${distance(route.distance_meters)} · 路线距离`
    : (straightLineMeters != null
      ? `${distance(straightLineMeters)} · 直线距离`
      : "距离未知");
  const excess = excessSeconds != null
    ? `<span class="route-excess">超出上限 ${duration(excessSeconds)}</span>`
    : "";

  return `<div class="route-block">
    <span class="route-mode">${label} · ${modeText}</span>
    <strong>${duration(route.duration_seconds)}</strong>
    <span class="route-distance">${distanceText}</span>
    ${excess}
  </div>`;
}

async function recommend(event) {
  event.preventDefault();
  if (state.busy) return;
  const button = $("#recommendButton");
  const status = $("#formStatus");
  state.busy = true;
  button.disabled = true;
  setStatus(status, "正在搜索店铺并查询双方路线…");

  try {
    const report = await api("/api/recommendations", {
      method: "POST",
      body: JSON.stringify(buildPayload()),
    });
    state.report = report;
    state.shops = report.shops || [];
    state.sort = "balanced";

    $("#results").classList.remove("hidden");
    $("#resultBadge").textContent = `${state.shops.length} 家店`;
    $("#resultBadge").classList.remove("hidden");

    renderSummary(report);
    renderWarnings(report.warnings);
    renderSortControls();
    renderSortHint();
    renderShops();
    setStatus(status, state.shops.length ? `已推荐 ${state.shops.length} 家店。` : "没有找到店铺。", "good");
    $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    setStatus(status, error.message, "error");
  } finally {
    state.busy = false;
    button.disabled = false;
  }
}

const cityInput = form.elements.namedItem("city");
const cityStatus = $("#cityStatus");
let cityManuallyEdited = false;
let cityDetecting = false;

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

function setupSuggestions(input, panel) {
  const cityInput = form.elements.namedItem("city");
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

form.addEventListener("submit", recommend);

$("#sortControls").addEventListener("click", (event) => {
  const button = event.target.closest("[data-sort]");
  if (!button) return;
  state.sort = button.dataset.sort;
  renderSortControls();
  renderSortHint();
  renderShops();
});
