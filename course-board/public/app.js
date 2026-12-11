"use strict";

(() => {
  const COMPANION_LABELS = { flirt: "썸·소개팅", couple: "연인", friends: "친구 모임" };
  const TRANSPORT_LABELS = { walk: "도보", transit: "대중교통", car: "자가용" };
  const SDK_TIMEOUT_MS = 10000;
  const DESKTOP_QUERY = "(min-width: 960px)";

  const state = {
    config: { kakaoJsKey: "", courseCode: "" },
    plan: null,
    isDemo: false,
    activeCourseId: null,
    activeRelaxedIndex: 0,
    mapSelection: { kind: "course", index: 0 },
    kakao: null,
    map: null,
    mapStatus: "idle",
    overlays: [],
    polyline: null,
    walkController: null,
    walkToken: 0,
    mapOpen: true,
    lastFocus: null,
    toastTimer: null,
  };

  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === "class") el.className = value;
        else if (key === "text") el.textContent = value;
        else if (key === "dataset") Object.assign(el.dataset, value);
        else if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2), value);
        else el.setAttribute(key, value === true ? "" : String(value));
      }
    }
    appendChildren(el, children);
    return el;
  }

  function renderableChildren(children) {
    return children
      .flat(Infinity)
      .filter((child) => child !== null && child !== undefined && child !== false && child !== "")
      .map((child) => (child instanceof Node ? child : String(child)));
  }

  function appendChildren(el, children) {
    el.append(...renderableChildren(children));
  }

  function mount(el, ...children) {
    el.replaceChildren(...renderableChildren(children));
  }

  function isNum(value) {
    return typeof value === "number" && Number.isFinite(value);
  }

  function text(value) {
    return typeof value === "string" ? value.trim() : isNum(value) ? String(value) : "";
  }

  const HTML_ENTITY_MAP = { "&nbsp;": " ", "&lt;": "<", "&gt;": ">", "&quot;": "\"", "&#39;": "'", "&amp;": "&" };

  function decodeBasicEntities(line) {
    return line.replace(/&(?:nbsp|lt|gt|quot|#39|amp);/gi, (entity) => HTML_ENTITY_MAP[entity.toLowerCase()] ?? entity);
  }

  function multilineTextLines(raw) {
    if (typeof raw !== "string" && !isNum(raw)) return [];
    return String(raw)
      .split(/(?:<br\s*\/?>|\r?\n)+/gi)
      .map((line) => decodeBasicEntities(line.replace(/<[^>]+>/g, "")).replace(/\s+/g, " ").trim())
      .filter(Boolean);
  }

  function singleLineText(raw) {
    return multilineTextLines(raw).join(" ");
  }

  function renderMultilineText(raw) {
    return multilineTextLines(raw).flatMap((line, lineIndex) => (lineIndex === 0 ? [line] : [h("br"), line]));
  }

  function safeUrl(value) {
    if (typeof value !== "string" || !value.trim()) return null;
    try {
      const url = new URL(value.trim(), location.href);
      if (url.protocol !== "http:" && url.protocol !== "https:") return null;
      return url.href;
    } catch (error) {
      return null;
    }
  }

  function safeImageUrl(value) {
    const href = safeUrl(value);
    if (!href) return null;
    if (location.protocol === "https:" && href.startsWith("http:")) return "https:" + href.slice(5);
    return href;
  }

  function formatWonAmount(amount) {
    if (amount >= 10000) {
      const man = Math.round((amount / 10000) * 10) / 10;
      return `${man.toLocaleString("ko-KR", { maximumFractionDigits: 1 })}만 원`;
    }
    return `${Math.round(amount).toLocaleString("ko-KR")}원`;
  }

  function formatCostRange(min, max) {
    const hasMin = isNum(min);
    const hasMax = isNum(max);
    if (!hasMin && !hasMax) return "";
    if (!hasMin || !hasMax || min === max) return formatWonAmount(hasMin ? min : max);
    if (min >= 10000 && max >= 10000) {
      const low = (Math.round((min / 10000) * 10) / 10).toLocaleString("ko-KR", { maximumFractionDigits: 1 });
      const high = (Math.round((max / 10000) * 10) / 10).toLocaleString("ko-KR", { maximumFractionDigits: 1 });
      return `${low}~${high}만 원`;
    }
    return `${formatWonAmount(min)}~${formatWonAmount(max)}`;
  }

  function totalCostLabel(course) {
    const range = formatCostRange(course.cost_total_min, course.cost_total_max);
    return range ? `총 ${range}` : "";
  }

  function perPersonCostLabel(course) {
    const range = formatCostRange(course.cost_per_person_min, course.cost_per_person_max);
    return range ? `인당 ${range}` : "";
  }

  function formatMinutes(total) {
    if (!isNum(total) || total <= 0) return "";
    const hours = Math.floor(total / 60);
    const minutes = Math.round(total % 60);
    if (hours && minutes) return `${hours}시간 ${minutes}분`;
    if (hours) return `${hours}시간`;
    return `${minutes}분`;
  }

  function formatHours(hours) {
    if (!isNum(hours) || hours <= 0) return "";
    return formatMinutes(Math.round(hours * 60));
  }

  function formatMeters(meters) {
    if (!isNum(meters)) return "";
    return `${Math.round(meters).toLocaleString("ko-KR")}m`;
  }

  function formatDateWithDay(iso) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text(iso));
    if (!match) return text(iso);
    const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
    return `${match[0]} (${"일월화수목금토"[date.getUTCDay()]})`;
  }

  function timeRange(start, end) {
    const a = text(start);
    const b = text(end);
    if (a && b) return `${a} ~ ${b}`;
    return a || b;
  }

  function courseLabel(course) {
    return `${text(course.course_id)}안`;
  }

  function companionLabel(request) {
    const type = COMPANION_LABELS[request.companion_type] || text(request.companion_type);
    const size = isNum(request.party_size) ? `${request.party_size}명` : "";
    return [type, size].filter(Boolean).join(" ");
  }

  function budgetLabel(request) {
    if (!isNum(request.budget_amount)) return "예산 미지정";
    const scope = request.budget_scope === "per_person" ? "인당" : "총";
    const base = `${scope} ${formatWonAmount(request.budget_amount)} 이내`;
    return request.budget_is_hard_cap ? `${base} (강한 상한)` : base;
  }

  function transportLabel(request) {
    return TRANSPORT_LABELS[request.transport] || text(request.transport) || "도보";
  }

  function listLabel(values) {
    return Array.isArray(values) ? values.map(text).filter(Boolean).join(", ") : "";
  }

  function assumptionText(item) {
    if (typeof item === "string") return item.trim();
    if (item && typeof item === "object") {
      for (const key of ["label", "description", "note", "text", "summary"]) {
        if (text(item[key])) return text(item[key]);
      }
      const field = text(item.field);
      const value = text(item.value);
      if (field || value) return [field, value].filter(Boolean).join(": ");
    }
    return "";
  }

  function readConfig() {
    let raw = {};
    const node = document.getElementById("board-config");
    if (node) {
      try {
        raw = JSON.parse(node.textContent || "{}") || {};
      } catch (error) {
        raw = {};
      }
    }
    const kakaoJsKey = text(raw.kakaoJsKey);
    let courseCode = text(raw.courseCode);
    if (!courseCode) {
      const match = location.pathname.match(/^\/c\/([^/?#]+)/);
      if (match) {
        try {
          courseCode = decodeURIComponent(match[1]).trim();
        } catch (error) {
          courseCode = match[1];
        }
      }
    }
    if (!courseCode) courseCode = text(new URLSearchParams(location.search).get("code"));
    return { kakaoJsKey, courseCode };
  }

  function appRoot() {
    return document.getElementById("app");
  }

  function setBusy(busy) {
    appRoot().setAttribute("aria-busy", busy ? "true" : "false");
  }

  function renderLoading() {
    const root = appRoot();
    setBusy(true);
    mount(root,
      h("div", { class: "skeleton-board", "aria-hidden": "true" },
        h("div", { class: "sk sk-eyebrow" }),
        h("div", { class: "sk sk-title" }),
        h("div", { class: "sk-row" }, h("div", { class: "sk sk-chip" }), h("div", { class: "sk sk-chip" }), h("div", { class: "sk sk-chip" })),
        h("div", { class: "sk sk-card" }),
        h("div", { class: "sk-row" }, h("div", { class: "sk sk-tab" }), h("div", { class: "sk sk-tab" }), h("div", { class: "sk sk-tab" })),
        h("div", { class: "sk sk-stop" }),
        h("div", { class: "sk sk-stop" })
      ),
      h("p", { class: "visually-hidden", role: "status", text: "코스 보드를 불러오는 중입니다." })
    );
  }

  function renderLanding() {
    setBusy(false);
    document.title = "코스 보드 · 오늘뭐해?";
    const input = h("input", {
      class: "code-input",
      id: "course-code-input",
      type: "text",
      inputmode: "text",
      autocomplete: "off",
      autocapitalize: "off",
      spellcheck: "false",
      placeholder: "예: tc_20261219_a1b2c3",
    });
    const form = h("form", {
      class: "code-form",
      onsubmit: (event) => {
        event.preventDefault();
        const code = input.value.trim();
        if (!code) {
          input.focus();
          showToast("코스 코드를 입력해 주세요");
          return;
        }
        location.href = `/c/${encodeURIComponent(code)}`;
      },
    },
      h("label", { class: "code-label", for: "course-code-input", text: "코스 코드로 열기" }),
      h("div", { class: "code-row" }, input, h("button", { type: "submit", class: "btn btn-primary", text: "보드 열기" }))
    );

    mount(appRoot(),
      h("section", { class: "welcome" },
        h("p", { class: "eyebrow", text: "오늘뭐해? 코스 보드" }),
        h("h1", { class: "welcome-title" }, "에이전트가 보내 준 ", h("em", { text: "코스 보드 링크" }), "로 열어 주세요"),
        h("p", { class: "welcome-lead", text: "코스 보드는 오늘뭐해? 에이전트가 설계한 완성형 코스 3안을 지도·타임라인·근처 대안과 함께 보여 주는 화면이에요. 로그인 없이 링크만으로 열리고, 동행자에게 그대로 공유할 수 있어요." }),
        h("ol", { class: "welcome-steps" },
          h("li", null, h("strong", { text: "외출 조건 말하기" }), h("span", { text: "오늘뭐해? 에이전트에게 지역·날짜·소요 시간·동행·예산을 편하게 알려 주세요." })),
          h("li", null, h("strong", { text: "코스 보드 링크 열기" }), h("span", { text: "응답 속 /c/코스 코드 형태의 링크를 누르면 이 화면에서 3안을 비교할 수 있어요." })),
          h("li", null, h("strong", { text: "공유하고 출발하기" }), h("span", { text: "동행자에게 보드를 공유하고, 카카오맵 길찾기로 첫 스팟까지 바로 이동하세요." }))
        ),
        form,
        h("div", { class: "welcome-demo" },
          h("p", { text: "아직 링크가 없다면 예시 코스 보드로 화면 구성을 먼저 둘러보세요." }),
          h("button", { type: "button", class: "btn btn-outline", onclick: () => showPlan(buildDemoPlan(), true), text: "예시 코스 보드 미리보기" })
        )
      )
    );
  }

  function renderError(kind, code) {
    setBusy(false);
    const copy = {
      not_found: {
        title: "코스 보드를 찾을 수 없어요",
        body: "링크가 정확한지 확인해 주세요. 코스 보드는 발급 후 30일 동안 보관되며, 기간이 지났다면 오늘뭐해? 에이전트에게 같은 외출 조건으로 다시 요청하면 새 보드를 받을 수 있어요.",
      },
      network: {
        title: "네트워크 연결이 불안정해요",
        body: "코스 보드를 불러오지 못했어요. 연결 상태를 확인한 뒤 다시 시도해 주세요.",
      },
      server: {
        title: "코스 보드를 잠시 불러올 수 없어요",
        body: "일시적인 문제로 코스 제안 세트를 읽지 못했어요. 잠시 후 다시 시도해 주세요.",
      },
    }[kind] || { title: "문제가 발생했어요", body: "잠시 후 다시 시도해 주세요." };
    document.title = `${copy.title} · 오늘뭐해?`;
    mount(appRoot(),
      h("section", { class: "state-card", role: "alert" },
        h("span", { class: "state-icon", "aria-hidden": "true", text: kind === "not_found" ? "?" : "!" }),
        h("h1", { class: "state-title", text: copy.title }),
        h("p", { class: "state-body", text: copy.body }),
        code ? h("p", { class: "state-code" }, "코스 코드 ", h("code", { text: code })) : null,
        h("div", { class: "state-actions" },
          kind === "not_found" ? null : h("button", { type: "button", class: "btn btn-primary", onclick: () => loadPlan(code), text: "다시 시도" }),
          h("a", { class: "btn btn-outline", href: "/", text: "처음 화면으로" })
        )
      )
    );
  }

  async function loadPlan(code) {
    renderLoading();
    let response;
    try {
      response = await fetch(`/api/plans/${encodeURIComponent(code)}`, {
        headers: { Accept: "application/json" },
        cache: "no-store",
        credentials: "omit",
      });
    } catch (error) {
      renderError("network", code);
      return;
    }
    if (response.status === 404) {
      renderError("not_found", code);
      return;
    }
    if (!response.ok) {
      renderError("server", code);
      return;
    }
    let plan;
    try {
      plan = await response.json();
    } catch (error) {
      renderError("server", code);
      return;
    }
    if (!plan || typeof plan !== "object") {
      renderError("server", code);
      return;
    }
    if (!hasAnyCourse(plan)) {
      renderError(Array.isArray(plan.courses) || Array.isArray(plan.relaxed_alternatives) ? "not_found" : "server", code);
      return;
    }
    showPlan(plan, false);
  }

  function hasAnyCourse(plan) {
    return (Array.isArray(plan.courses) && plan.courses.length > 0) || (Array.isArray(plan.relaxed_alternatives) && plan.relaxed_alternatives.length > 0);
  }

  function normalizePlan(plan) {
    return {
      ...plan,
      courses: Array.isArray(plan.courses) ? plan.courses : [],
      relaxed_alternatives: Array.isArray(plan.relaxed_alternatives) ? plan.relaxed_alternatives : [],
    };
  }

  function isRelaxedOnly(plan) {
    return Boolean(plan) && plan.courses.length === 0 && plan.relaxed_alternatives.length > 0;
  }

  function showPlan(rawPlan, isDemo) {
    resetMapLayers();
    const plan = normalizePlan(rawPlan);
    state.plan = plan;
    state.isDemo = isDemo;
    const hashId = decodeHash();
    const ids = plan.courses.map((course) => course.course_id);
    const topId = plan.top_pick && plan.top_pick.course_id;
    state.activeCourseId = ids.includes(hashId) ? hashId : ids.includes(topId) ? topId : ids[0];
    state.activeRelaxedIndex = 0;
    state.mapSelection = isRelaxedOnly(plan) ? { kind: "relaxed", index: 0 } : { kind: "course", index: 0 };
    renderBoard();
    initMap();
  }

  function decodeHash() {
    const raw = location.hash.replace(/^#/, "").trim().toUpperCase();
    return raw || null;
  }

  function activeCourse() {
    const plan = state.plan;
    if (!plan) return null;
    return plan.courses.find((course) => course.course_id === state.activeCourseId) || plan.courses[0] || null;
  }

  function isRelaxedOnMap() {
    return state.mapSelection.kind === "relaxed" && Boolean(state.plan) && Boolean(state.plan.relaxed_alternatives[state.mapSelection.index]);
  }

  function mapCourse() {
    if (!state.plan) return null;
    if (isRelaxedOnMap()) return state.plan.relaxed_alternatives[state.mapSelection.index];
    return activeCourse();
  }

  function relaxedLabel(course, index) {
    return `참고 대안 ${text(course && course.course_id) || String.fromCharCode(65 + index)}`;
  }

  function relaxedTitle(course) {
    return text(course.title) || [text(course.axis_label), text(course.district_name)].filter(Boolean).join(" · ") || "참고 대안";
  }

  function relaxedCardDomId(index) {
    return `relaxed-card-${index}`;
  }

  function relaxedStopDomId(index, stop) {
    return `relaxed-stop-${index}-${stop.order}`;
  }

  function boardUrl() {
    const plan = state.plan;
    return safeUrl(plan && plan.board_url) || location.href.split("#")[0];
  }

  function renderBoard() {
    const plan = state.plan;
    const request = plan.request || {};
    const firstCourse = plan.courses[0] || plan.relaxed_alternatives[0];
    const region = text(request.region_or_origin) || text(firstCourse && firstCourse.district_name) || "서울·경기";
    document.title = `${region} 외출 코스 · 오늘뭐해? 코스 보드`;
    setBusy(false);

    mount(appRoot(),
      state.isDemo ? renderDemoBanner() : null,
      renderOverview(plan, region),
      renderSwitcher(plan),
      h("div", { class: "board-grid" },
        h("div", { class: "board-main" },
          h("section", { class: "course-panel", id: "course-panel", role: "tabpanel", "aria-live": "polite" }),
          renderRelaxed(plan),
          renderDisclaimers(plan)
        ),
        renderMapAside()
      )
    );
    if (isRelaxedOnly(plan)) renderRelaxedOnlyPanel();
    else renderCoursePanel();
    syncMapOpen();
  }

  function renderRelaxedOnlyPanel() {
    const panel = document.getElementById("course-panel");
    if (!panel) return;
    panel.removeAttribute("role");
    panel.removeAttribute("aria-labelledby");
    panel.classList.add("is-relaxed-only");
    mount(panel,
      h("div", { class: "notice notice-relaxed-only", role: "note" },
        h("strong", { text: "완성형 코스 없음" }),
        h("span", { text: "입력하신 외출 조건을 모두 충족하는 완성형 코스가 없어, 조건을 조금 넓힌 참고 대안을 아래에 따로 정리했습니다." }),
        h("a", { class: "notice-link", href: "#relaxed-title", text: "참고 대안 바로 보기" })
      )
    );
  }

  function renderDemoBanner() {
    return h("div", { class: "notice notice-demo", role: "note" },
      h("strong", { text: "예시 미리보기" }),
      h("span", { text: "화면 구성을 보여 주기 위한 예시 코스 제안 세트예요. 실제 장소·요금 정보가 아니에요." }),
      h("a", { href: "/", class: "notice-link", text: "처음 화면으로" })
    );
  }

  function renderOverview(plan, region) {
    const request = plan.request || {};
    const applied = plan.applied_assumptions || {};
    const weather = plan.weather || {};
    const date = text(applied.date_confirmed) || text(request.date);
    const start = text(applied.start_time_confirmed) || text(request.start_time);
    const meeting = text(applied.meeting_basis);
    const duration = formatHours(request.duration_hours);
    const sunset = text(applied.sunset_time_kst);
    const defaults = Array.isArray(applied.defaults_applied) ? applied.defaults_applied.map(assumptionText).filter(Boolean) : [];

    const facts = [
      ["확정 날짜", [formatDateWithDay(date), start ? `${start} 시작` : ""].filter(Boolean).join(" · ")],
      ["집결 기준", meeting],
      ["소요 시간", duration],
      ["동행", companionLabel(request)],
      ["예산", budgetLabel(request)],
      ["이동 수단", transportLabel(request)],
    ].filter(([, value]) => value);

    const prefs = listLabel(request.preferences);
    const excl = listLabel(request.exclusions);

    return h("section", { class: "overview", "aria-labelledby": "board-title" },
      h("header", { class: "overview-header" },
        h("p", { class: "eyebrow" }, "코스 제안 세트", plan.course_code ? h("span", { class: "eyebrow-code" }, " · 코스 코드 ", h("code", { text: plan.course_code })) : null),
        h("h1", { class: "board-title", id: "board-title" }, h("span", { text: region }), " 외출 코스 ", h("em", { text: isRelaxedOnly(plan) ? `참고 대안 ${plan.relaxed_alternatives.length}안` : `${plan.courses.length}안` }))
      ),
      h("div", { class: "overview-body" },
        h("div", { class: "overview-info" },
          plan.diff_summary ? renderDiffSummary(plan) : null,
          text(applied.start_time_notice) ? h("div", { class: "notice notice-time", role: "note" }, h("strong", { text: "시작 시각 안내" }), h("span", { text: applied.start_time_notice })) : null,
          h("div", { class: "overview-strip" },
            renderWeather(weather, applied),
            sunset ? h("div", { class: "strip-item" }, h("span", { class: "strip-label", text: "일몰" }), h("span", { class: "strip-value", text: `${sunset} (KST)` })) : null
          ),
          h("dl", { class: "fact-grid" },
            facts.map(([label, value]) => h("div", { class: "fact" }, h("dt", { text: label }), h("dd", { text: value })))
          ),
          prefs || excl ? h("p", { class: "pref-line" },
            prefs ? h("span", null, h("b", { text: "선호 " }), prefs) : null,
            excl ? h("span", null, h("b", { text: "제외 " }), excl) : null
          ) : null,
          defaults.length ? h("details", { class: "assumptions" },
            h("summary", { text: `적용 가정 ${defaults.length}건 보기` }),
            h("ul", null, defaults.map((item) => h("li", { text: item })))
          ) : null
        ),
        h("div", { class: "overview-side" },
          renderTopPick(plan),
          h("div", { class: "action-bar" },
            h("button", { type: "button", class: "btn btn-primary btn-action", onclick: copyFullContext },
              h("span", { class: "btn-icon", "aria-hidden": "true", text: "⧉" }), "현재 코스 컨텍스트 전체 복사"),
            h("button", { type: "button", class: "btn btn-outline btn-action", onclick: shareBoard },
              h("span", { class: "btn-icon", "aria-hidden": "true", text: "↗" }), "코스 보드 링크 공유")
          ),
          h("p", { class: "action-hint", text: "복사한 내용을 오늘뭐해? 에이전트 대화창에 붙여 넣고 바꾸고 싶은 점을 덧붙이면, 원본 보드는 그대로 두고 새 코스 보드를 받아요." })
        )
      )
    );
  }

  function renderDiffSummary(plan) {
    const diff = plan.diff_summary || {};
    const rows = [];
    if (text(diff.previous_stop_name) || text(diff.new_stop_name)) {
      rows.push(["스팟", `${text(diff.previous_stop_name) || "-"} → ${text(diff.new_stop_name) || "-"}`]);
    }
    if (text(diff.previous_end_time) || text(diff.new_end_time)) {
      rows.push(["종료 시각", `${text(diff.previous_end_time) || "-"} → ${text(diff.new_end_time) || "-"}`]);
    }
    if (text(diff.previous_cost_range) || text(diff.new_cost_range)) {
      rows.push(["예상 비용", `${text(diff.previous_cost_range) || "-"} → ${text(diff.new_cost_range) || "-"}`]);
    }
    const parent = text(plan.parent_course_code);
    return h("div", { class: "notice notice-diff", role: "note" },
      h("strong", { text: "변경 반영 요약" }),
      h("span", { text: text(diff.summary_text) || "이전 코스 보드에서 일부 조건을 바꿔 새로 발급한 보드예요." }),
      rows.length ? h("dl", { class: "diff-rows" }, rows.map(([label, value]) => h("div", null, h("dt", { text: label }), h("dd", { text: value })))) : null,
      parent ? h("a", { class: "notice-link", href: `/c/${encodeURIComponent(parent)}`, text: "원본 코스 보드 보기" }) : null
    );
  }

  function renderWeather(weather, applied) {
    const status = text(weather.status);
    const baseTime = text(weather.base_time_kst) || text(applied.weather_base_time_kst);
    let label;
    let detail = "";
    if (status === "out_of_range") {
      label = "예보 범위 밖";
      detail = "단기예보 범위를 넘는 날짜라 기상 정보를 반영하지 않았어요";
    } else if (status === "fetch_failed") {
      label = "기상 조회 실패";
      detail = "기상청 조회가 지연되어 기상 정보를 반영하지 못했어요";
    } else {
      label = text(weather.label) || "기상 정보";
      const parts = [];
      if (isNum(weather.temperature_c)) parts.push(`${weather.temperature_c}°C`);
      if (isNum(weather.precipitation_prob)) parts.push(`강수확률 ${weather.precipitation_prob}%`);
      if (text(weather.precipitation_type) && weather.precipitation_type !== "없음") parts.push(text(weather.precipitation_type));
      if (isNum(weather.wind_ms)) parts.push(`바람 ${weather.wind_ms}m/s`);
      detail = parts.join(" · ");
    }
    const tone = { severe: "is-severe", pleasant: "is-pleasant", out_of_range: "is-muted", fetch_failed: "is-muted" }[status] || "is-normal";
    return h("div", { class: "strip-item strip-weather" },
      h("span", { class: `weather-badge ${tone}`, text: label }),
      h("span", { class: "strip-body" },
        detail ? h("span", { class: "strip-value", text: detail }) : null,
        status !== "out_of_range" && status !== "fetch_failed" && baseTime ? h("span", { class: "strip-meta", text: `예보 발표 기준 ${baseTime} (KST)` }) : null,
        text(weather.adjustment_note) ? h("span", { class: "strip-note", text: weather.adjustment_note }) : null
      )
    );
  }

  function renderTopPick(plan) {
    const pick = plan.top_pick;
    if (!pick || !pick.course_id || !plan.courses.length) return null;
    const course = plan.courses.find((item) => item.course_id === pick.course_id);
    return h("button", {
      type: "button",
      class: "top-pick",
      onclick: () => selectCourse(pick.course_id, true),
      "aria-label": `1순위 추천 ${pick.course_id}안 보기`,
    },
      h("span", { class: "top-pick-badge", text: "1순위 추천" }),
      h("span", { class: "top-pick-head" },
        h("span", { class: "top-pick-id", text: `${pick.course_id}안` }),
        course ? h("span", { class: "top-pick-title", text: text(course.title) || text(course.axis_label) }) : null
      ),
      text(pick.reason) ? h("span", { class: "top-pick-reason", text: pick.reason }) : null
    );
  }

  function renderMapToggle() {
    return h("button", {
      type: "button",
      class: "map-toggle",
      id: "map-toggle",
      "aria-controls": "map-aside",
      "aria-expanded": "true",
      onclick: toggleMap,
    }, h("span", { class: "map-toggle-icon", "aria-hidden": "true", text: "◎" }), h("span", { class: "map-toggle-text", text: "지도 접기" }));
  }

  function renderSwitcher(plan) {
    if (!plan.courses.length) {
      return h("nav", { class: "switcher switcher-relaxed", "aria-label": "참고 대안 지도 전환" },
        h("div", { class: "switcher-inner" },
          h("div", { class: "tab-list", role: "group", "aria-label": "참고 대안 비교" },
            plan.relaxed_alternatives.map((course, index) => renderRelaxedTab(course, index))
          ),
          renderMapToggle()
        )
      );
    }
    const tabs = plan.courses.map((course) => {
      const isTop = plan.top_pick && plan.top_pick.course_id === course.course_id;
      const selected = course.course_id === state.activeCourseId;
      return h("button", {
        type: "button",
        role: "tab",
        class: `course-tab${selected ? " is-active" : ""}`,
        id: `tab-${course.course_id}`,
        "aria-selected": selected ? "true" : "false",
        "aria-controls": "course-panel",
        tabindex: selected ? "0" : "-1",
        dataset: { courseId: course.course_id },
        onclick: () => selectCourse(course.course_id, false),
        onkeydown: onTabKeydown,
      },
        h("span", { class: "tab-top" },
          h("span", { class: "tab-id", text: courseLabel(course) }),
          isTop ? h("span", { class: "tab-badge" },
            h("span", { class: "tab-badge-full", text: "1순위 추천" }),
            h("span", { class: "tab-badge-short", text: "추천" })
          ) : null
        ),
        h("span", { class: "tab-axis", text: [text(course.axis_label), text(course.district_name)].filter(Boolean).join(" · ") }),
        h("span", { class: "tab-time", text: timeRange(course.start_time, course.end_time) }),
        h("span", { class: "tab-cost" },
          h("span", { text: totalCostLabel(course) }),
          h("span", { class: "tab-cost-sub", text: perPersonCostLabel(course) })
        )
      );
    });

    return h("nav", { class: "switcher", "aria-label": "코스 전환" },
      h("div", { class: "switcher-inner" },
        h("div", { class: "tab-list", role: "tablist", "aria-label": "완성형 코스 비교" }, tabs),
        renderMapToggle()
      )
    );
  }

  function renderRelaxedTab(course, index) {
    const selected = isRelaxedOnMap() && state.mapSelection.index === index;
    const duration = formatMinutes(course.total_duration_min);
    return h("button", {
      type: "button",
      class: `course-tab relaxed-tab${selected ? " is-active" : ""}`,
      "aria-pressed": selected ? "true" : "false",
      "aria-controls": "map-aside",
      dataset: { relaxedIndex: String(index) },
      onclick: () => selectRelaxed(index, true),
    },
      h("span", { class: "tab-top" },
        h("span", { class: "tab-id", text: relaxedLabel(course, index) })
      ),
      h("span", { class: "tab-axis", text: [text(course.district_name), text(course.axis_label)].filter(Boolean).join(" · ") || relaxedTitle(course) }),
      h("span", { class: "tab-time", text: [timeRange(course.start_time, course.end_time), duration ? `총 ${duration}` : ""].filter(Boolean).join(" · ") }),
      h("span", { class: "tab-cost" },
        h("span", { text: totalCostLabel(course) }),
        h("span", { class: "tab-cost-sub", text: perPersonCostLabel(course) })
      )
    );
  }

  function selectRelaxed(index, scrollIntoView) {
    const plan = state.plan;
    if (!plan || !plan.relaxed_alternatives[index]) return;
    const changed = !isRelaxedOnMap() || state.mapSelection.index !== index;
    state.activeRelaxedIndex = index;
    state.mapSelection = { kind: "relaxed", index };
    syncRelaxedSelection();
    if (changed) drawActiveCourseOnMap();
    else fitActiveBounds();
    if (scrollIntoView) {
      const card = document.getElementById(relaxedCardDomId(index));
      if (card) card.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
    }
  }

  function syncRelaxedSelection() {
    const activeIndex = isRelaxedOnMap() ? state.mapSelection.index : -1;
    for (const tab of document.querySelectorAll(".relaxed-tab")) {
      const selected = Number(tab.dataset.relaxedIndex) === activeIndex;
      tab.classList.toggle("is-active", selected);
      tab.setAttribute("aria-pressed", selected ? "true" : "false");
    }
    for (const card of document.querySelectorAll(".relaxed-card")) {
      const selected = Number(card.dataset.relaxedIndex) === activeIndex;
      card.classList.toggle("is-active", selected);
      const button = card.querySelector(".relaxed-map-btn");
      if (!button) continue;
      button.setAttribute("aria-pressed", selected ? "true" : "false");
      const label = button.querySelector(".relaxed-map-btn-text");
      if (label) label.textContent = selected ? "지도 표시 중" : "지도에서 동선 보기";
    }
  }

  function onTabKeydown(event) {
    const keys = ["ArrowLeft", "ArrowRight", "Home", "End"];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    const ids = state.plan.courses.map((course) => course.course_id);
    const index = ids.indexOf(event.currentTarget.dataset.courseId);
    let next = index;
    if (event.key === "ArrowLeft") next = (index - 1 + ids.length) % ids.length;
    if (event.key === "ArrowRight") next = (index + 1) % ids.length;
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = ids.length - 1;
    selectCourse(ids[next], false);
    const tab = document.getElementById(`tab-${ids[next]}`);
    if (tab) tab.focus();
  }

  function selectCourse(courseId, scrollIntoView) {
    if (!state.plan) return;
    const wasRelaxedOnMap = isRelaxedOnMap();
    if (state.plan.courses.length) state.mapSelection = { kind: "course", index: 0 };
    if (wasRelaxedOnMap && courseId === state.activeCourseId) {
      syncRelaxedSelection();
      drawActiveCourseOnMap();
    }
    if (courseId !== state.activeCourseId) {
      state.activeCourseId = courseId;
      try {
        history.replaceState(null, "", `${location.pathname}${location.search}#${encodeURIComponent(courseId)}`);
      } catch (error) {
        state.activeCourseId = courseId;
      }
      for (const tab of document.querySelectorAll(".course-tab")) {
        const selected = tab.dataset.courseId === courseId;
        tab.classList.toggle("is-active", selected);
        tab.setAttribute("aria-selected", selected ? "true" : "false");
        tab.setAttribute("tabindex", selected ? "0" : "-1");
      }
      renderCoursePanel();
      syncRelaxedSelection();
      drawActiveCourseOnMap();
    }
    if (scrollIntoView) {
      const panel = document.getElementById("course-panel");
      if (panel) panel.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
    }
  }

  function prefersReducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function pairLegs(course) {
    const stops = Array.isArray(course.stops) ? course.stops : [];
    const legs = Array.isArray(course.legs) ? course.legs : [];
    const hasOriginLeg = legs.length === stops.length && stops.length > 0;
    return {
      originLeg: hasOriginLeg ? legs[0] : null,
      between: (index) => legs[index + (hasOriginLeg ? 1 : 0)] || null,
    };
  }

  function renderCoursePanel() {
    const panel = document.getElementById("course-panel");
    const course = activeCourse();
    if (!panel || !course) return;
    panel.setAttribute("aria-labelledby", `tab-${course.course_id}`);
    const stops = Array.isArray(course.stops) ? course.stops : [];
    const legs = pairLegs(course);
    const isTop = state.plan.top_pick && state.plan.top_pick.course_id === course.course_id;

    const chips = [
      formatMinutes(course.total_duration_min) ? `총 ${formatMinutes(course.total_duration_min)}` : "",
      isNum(course.total_walk_min_estimate) ? `도보 합계 약 ${course.total_walk_min_estimate}분${isNum(course.total_walk_m_estimate) ? ` · ${formatMeters(course.total_walk_m_estimate)}` : ""}` : "",
      text(course.weather_fit_note),
    ].filter(Boolean);

    const timeline = h("ol", { class: "timeline" });
    if (legs.originLeg) timeline.append(renderLeg(legs.originLeg, null, true));
    stops.forEach((stop, index) => {
      timeline.append(renderStop(course, stop));
      if (index < stops.length - 1) {
        const leg = legs.between(index);
        timeline.append(leg ? renderLeg(leg, index, false) : renderLeg({}, index, false));
      }
    });

    mount(panel,
      h("header", { class: "course-head" },
        h("div", { class: "course-head-top" },
          h("span", { class: "course-letter", text: course.course_id }),
          h("div", { class: "course-head-text" },
            h("p", { class: "course-axis" },
              [text(course.axis_label), text(course.district_name)].filter(Boolean).join(" · "),
              isTop ? h("span", { class: "tab-badge", text: "1순위 추천" }) : null
            ),
            h("h2", { class: "course-title", text: text(course.title) || courseLabel(course) })
          )
        ),
        h("dl", { class: "course-stats" },
          h("div", null, h("dt", { text: "일정" }), h("dd", { text: timeRange(course.start_time, course.end_time) })),
          h("div", null, h("dt", { text: "예상 비용" }), h("dd", null, totalCostLabel(course), perPersonCostLabel(course) ? h("small", { text: perPersonCostLabel(course) }) : null))
        ),
        chips.length ? h("ul", { class: "chip-row" }, chips.map((chip) => h("li", { class: "chip", text: chip }))) : null,
        text(course.cost_basis_note) ? h("p", { class: "course-note", text: `비용 산정: ${course.cost_basis_note}` }) : null
      ),
      timeline
    );
  }

  function renderLeg(leg, betweenIndex, isOrigin) {
    const minutes = isNum(leg.walk_min_estimate) ? `도보 약 ${leg.walk_min_estimate}분` : "도보 이동";
    const meters = isNum(leg.walk_m_estimate) ? formatMeters(leg.walk_m_estimate) : "";
    const verified = leg.verification_status === "verified_walk_route";
    const label = text(leg.verification_label) || (verified ? "도보 실제 경로 조회" : "도보 추정");
    return h("li", {
      class: `leg${isOrigin ? " leg-origin" : ""}`,
      dataset: betweenIndex === null ? {} : { legIndex: String(betweenIndex) },
    },
      h("span", { class: "leg-line", "aria-hidden": "true" }),
      h("div", { class: "leg-body" },
        isOrigin && text(leg.from_name) ? h("span", { class: "leg-from", text: `${leg.from_name}에서 출발` }) : null,
        h("span", { class: "leg-main", text: [minutes, meters].filter(Boolean).join(" · ") }),
        h("span", { class: `leg-tag${verified ? " is-verified" : ""}`, text: label }),
        h("span", { class: "leg-live", "aria-live": "polite" })
      )
    );
  }

  function stopDomId(course, stop) {
    return `stop-${course.course_id}-${stop.order}`;
  }

  function renderPhoto(stop) {
    const src = safeImageUrl(stop.image_url);
    if (!src) return null;
    const type = text(stop.image_copyright_type);
    const isType1 = type === "Type1";
    const caption = type === "Type3"
      ? "사진: 한국관광공사 · 공공누리 제3유형(변경금지)"
      : isType1 ? "사진: 한국관광공사 · 공공누리 제1유형" : "사진: 한국관광공사";
    const figure = h("figure", { class: `spot-figure${isType1 ? "" : " is-original"}` });
    const img = h("img", {
      class: isType1 ? "spot-photo" : "spot-photo spot-photo-type3",
      src,
      alt: `${text(stop.name)} 사진`,
      loading: "lazy",
      decoding: "async",
      referrerpolicy: "no-referrer",
      onerror: () => figure.remove(),
    });
    appendChildren(figure, [h("div", { class: "spot-photo-frame" }, img), h("figcaption", { class: "spot-caption", text: caption })]);
    return figure;
  }

  function renderStop(course, stop) {
    const directions = safeUrl(stop.kakao_directions_url);
    const detail = safeUrl(stop.detail_url);
    const indoorLabel = stop.indoor === true ? "실내" : stop.indoor === false ? "실외" : "";
    const stay = isNum(stop.stay_min) ? `${stop.stay_min}분` : "";
    const feeTag = { official: "공식 요금", estimated: "추정", check_required: "확인 필요" }[stop.fee_type] || "";

    return h("li", { class: "stop", id: stopDomId(course, stop) },
      h("span", { class: "stop-order", "aria-hidden": "true", text: String(stop.order) }),
      h("article", { class: "stop-card", "aria-label": `${stop.order}번 스팟 ${text(stop.name)}` },
        renderPhoto(stop),
        h("div", { class: "stop-body" },
          h("p", { class: "stop-time" },
            h("span", { class: "visually-hidden", text: `${stop.order}번 스팟, ` }),
            h("b", { text: timeRange(stop.start_time, stop.end_time) }),
            stay ? h("span", { class: "stop-stay", text: `${stay} 머무름` }) : null
          ),
          h("h3", { class: "stop-name", text: text(stop.name) }),
          h("ul", { class: "badge-row" },
            text(stop.category_label) ? h("li", { class: "badge", text: stop.category_label }) : null,
            indoorLabel ? h("li", { class: `badge ${stop.indoor ? "badge-indoor" : "badge-outdoor"}`, text: indoorLabel }) : null,
            stop.source === "seoul_event" ? h("li", { class: "badge badge-event", text: "서울시 문화행사" }) : null
          ),
          renderSpotSummary(stop, false),
          h("dl", { class: "stop-facts" },
            text(stop.address) ? h("div", null, h("dt", { text: "주소" }), h("dd", null, renderMultilineText(stop.address))) : null,
            text(stop.fee_label) ? h("div", null, h("dt", { text: "비용" }), h("dd", null, renderMultilineText(stop.fee_label), feeTag && !singleLineText(stop.fee_label).includes(feeTag) ? h("span", { class: "fee-tag", text: feeTag }) : null)) : null,
            text(stop.hours_note) ? h("div", null, h("dt", { text: "운영" }), h("dd", null, renderMultilineText(stop.hours_note))) : null
          ),
          detail ? h("a", { class: "detail-link", href: detail, target: "_blank", rel: "noopener noreferrer", text: "방문 전 영업시간·상세 확인" }) : null,
          h("div", { class: "stop-actions" },
            directions
              ? h("a", { class: "btn btn-kakao", href: directions, target: "_blank", rel: "noopener noreferrer" }, h("span", { class: "btn-icon", "aria-hidden": "true", text: "➜" }), "카카오맵 길찾기")
              : null,
            h("button", { type: "button", class: "btn btn-ghost", onclick: () => copySpotChange(course, stop) },
              h("span", { class: "btn-icon", "aria-hidden": "true", text: "↻" }), "이 장소 변경 요청 복사")
          ),
          renderPlanB(stop)
        )
      )
    );
  }

  let spotSummaryBoxSeq = 0;

  function renderSpotSummary(stop, compact) {
    const summary = text(stop.spot_summary);
    const overview = text(stop.spot_overview);
    const hasOverview = Boolean(overview) && overview !== summary;
    if (!summary && !hasOverview) return null;
    const tag = compact ? "span" : "div";
    const wrapClass = compact ? "spot-summary spot-summary-compact" : "spot-summary";
    if (!hasOverview) return h(tag, { class: wrapClass }, h("span", { class: "spot-summary-box", text: summary }));
    spotSummaryBoxSeq += 1;
    const boxId = `spot-summary-box-${spotSummaryBoxSeq}`;
    const box = h("span", { class: "spot-summary-box", id: boxId, text: summary, hidden: !summary });
    const toggle = h("button", { type: "button", class: "summary-toggle", "aria-expanded": "false", "aria-controls": boxId, text: "소개 더보기" });
    toggle.addEventListener("click", (event) => {
      event.stopPropagation();
      const expanded = toggle.getAttribute("aria-expanded") !== "true";
      box.classList.toggle("is-expanded", expanded);
      box.hidden = !expanded && !summary;
      if (expanded) {
        box.setAttribute("tabindex", "0");
        box.setAttribute("role", "region");
        box.setAttribute("aria-label", `${text(stop.name)} 소개 전체`);
        mount(box, renderMultilineText(stop.spot_overview));
        box.scrollTop = 0;
      } else {
        box.removeAttribute("tabindex");
        box.removeAttribute("role");
        box.removeAttribute("aria-label");
        mount(box, summary);
      }
      toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
      toggle.textContent = expanded ? "접기" : "소개 더보기";
    });
    return h(tag, { class: `${wrapClass} has-overview` }, box, toggle);
  }

  function renderPlanB(stop) {
    const planB = stop.plan_b;
    if (!planB || !text(planB.name)) return null;
    const directions = safeUrl(planB.kakao_directions_url);
    return h("details", { class: "planb" },
      h("summary", { class: "planb-summary" },
        h("span", { text: "근처 대안(플랜 B) 보기" }),
        h("span", { class: "planb-chevron", "aria-hidden": "true" })
      ),
      h("div", { class: "planb-body" },
        h("p", { class: "planb-lead", text: "줄이 길거나 문이 닫혔다면 동선을 유지한 채 바로 갈아탈 수 있어요." }),
        h("h4", { class: "planb-name", text: planB.name }),
        h("ul", { class: "badge-row" },
          text(planB.category_label) ? h("li", { class: "badge", text: planB.category_label }) : null,
          isNum(planB.walk_min_estimate) ? h("li", { class: "badge badge-soft", text: `현재 스팟에서 도보 약 ${planB.walk_min_estimate}분 (추정)` }) : null
        ),
        h("dl", { class: "stop-facts" },
          text(planB.fee_label) ? h("div", null, h("dt", { text: "비용" }), h("dd", null, renderMultilineText(planB.fee_label))) : null,
          text(planB.address) ? h("div", null, h("dt", { text: "주소" }), h("dd", null, renderMultilineText(planB.address))) : null
        ),
        directions ? h("a", { class: "btn btn-kakao btn-small", href: directions, target: "_blank", rel: "noopener noreferrer" }, h("span", { class: "btn-icon", "aria-hidden": "true", text: "➜" }), "근처 대안 카카오맵 길찾기") : null
      )
    );
  }

  function renderRelaxed(plan) {
    const alternatives = Array.isArray(plan.relaxed_alternatives) ? plan.relaxed_alternatives : [];
    if (!alternatives.length) return null;
    return h("section", { class: "relaxed", "aria-labelledby": "relaxed-title" },
      h("div", { class: "relaxed-head" },
        h("p", { class: "eyebrow eyebrow-muted", text: "정상 추천과 별도" }),
        h("h2", { class: "relaxed-title", id: "relaxed-title", text: "조건을 조금 넓힌 참고 대안" }),
        h("p", { class: "relaxed-lead", text: "절대 상한을 모두 만족하는 정상 코스가 부족해, 완화한 조건을 밝히고 보충으로 보여 드리는 코스예요." })
      ),
      alternatives.map((course, index) => {
        const stops = Array.isArray(course.stops) ? course.stops : [];
        const costs = [totalCostLabel(course), perPersonCostLabel(course)].filter(Boolean).join(" · ");
        const selected = isRelaxedOnMap() && state.mapSelection.index === index;
        const titleId = `${relaxedCardDomId(index)}-title`;
        return h("article", {
          class: `relaxed-card${selected ? " is-active" : ""}`,
          id: relaxedCardDomId(index),
          "aria-labelledby": titleId,
          dataset: { relaxedIndex: String(index) },
        },
          h("header", { class: "relaxed-card-head", onclick: () => selectRelaxed(index, false) },
            h("div", { class: "relaxed-card-heading" },
              h("span", { class: "relaxed-tag", text: relaxedLabel(course, index) }),
              h("h3", { class: "relaxed-card-title", id: titleId, text: relaxedTitle(course) })
            ),
            h("button", {
              type: "button",
              class: "relaxed-map-btn",
              "aria-pressed": selected ? "true" : "false",
              "aria-controls": "map-aside",
              "aria-label": `${relaxedLabel(course, index)} 지도에서 동선 보기`,
            },
              h("span", { class: "relaxed-map-btn-icon", "aria-hidden": "true", text: "◎" }),
              h("span", { class: "relaxed-map-btn-text", text: selected ? "지도 표시 중" : "지도에서 동선 보기" })
            )
          ),
          text(course.relaxed_note) ? h("p", { class: "relaxed-note" }, h("b", { text: "완화된 조건 " }), course.relaxed_note) : null,
          h("p", { class: "relaxed-meta" },
            [timeRange(course.start_time, course.end_time), costs, text(course.district_name)].filter(Boolean).join(" · ")
          ),
          stops.length ? h("ol", { class: "relaxed-stops" }, stops.map((stop) => {
            const directions = safeUrl(stop.kakao_directions_url);
            return h("li", { id: relaxedStopDomId(index, stop) },
              h("span", { class: "relaxed-stop-order", text: String(stop.order) }),
              h("span", { class: "relaxed-stop-text" },
                h("b", { text: text(stop.name) }),
                h("small", { text: [timeRange(stop.start_time, stop.end_time), text(stop.category_label), singleLineText(stop.fee_label)].filter(Boolean).join(" · ") }),
                renderSpotSummary(stop, true)
              ),
              directions ? h("a", { class: "relaxed-stop-link", href: directions, target: "_blank", rel: "noopener noreferrer", text: "길찾기" }) : null
            );
          })) : null
        );
      })
    );
  }

  function renderDisclaimers(plan) {
    const items = Array.isArray(plan.disclaimers) ? plan.disclaimers.map(text).filter(Boolean) : [];
    if (!items.length) return null;
    return h("section", { class: "disclaimers", "aria-labelledby": "disclaimers-title" },
      h("h2", { class: "disclaimers-title", id: "disclaimers-title", text: "확인해 주세요" }),
      h("ul", null, items.map((item) => h("li", { text: item })))
    );
  }

  function renderMapAside() {
    return h("aside", { class: "board-map", id: "map-aside", "aria-label": "코스 지도" },
      h("div", { class: "map-frame" },
        h("div", { class: "map-canvas", id: "map", role: "region", "aria-label": "카카오맵 코스 지도" }),
        h("div", { class: "map-badge", id: "map-badge", hidden: true, "aria-live": "polite" }),
        h("div", { class: "map-fallback", id: "map-fallback", hidden: true },
          h("span", { class: "map-fallback-icon", "aria-hidden": "true", text: "◎" }),
          h("p", { class: "map-fallback-title", id: "map-fallback-title", text: "지도를 불러오지 못했어요" }),
          h("p", { class: "map-fallback-body", text: "스팟 카드의 카카오맵 길찾기·근처 대안·복사 버튼은 그대로 이용할 수 있어요." })
        ),
        h("div", { class: "map-loading", id: "map-loading", "aria-hidden": "true" })
      ),
      h("p", { class: "map-legend", text: "번호는 방문 순서예요. 실시간 도보 경로는 화면 표시용으로만 1회 조회하며 저장하지 않아요." })
    );
  }

  function toggleMap() {
    state.mapOpen = !state.mapOpen;
    syncMapOpen();
    if (state.mapOpen) refreshMapLayout();
  }

  function syncMapOpen() {
    const aside = document.getElementById("map-aside");
    const toggle = document.getElementById("map-toggle");
    if (!aside || !toggle) return;
    aside.classList.toggle("is-collapsed", !state.mapOpen);
    toggle.setAttribute("aria-expanded", state.mapOpen ? "true" : "false");
    const label = toggle.querySelector(".map-toggle-text");
    if (label) label.textContent = state.mapOpen ? "지도 접기" : "지도 보기";
  }

  function refreshMapLayout() {
    if (!state.map) return;
    requestAnimationFrame(() => {
      if (!state.map) return;
      state.map.relayout();
      fitActiveBounds();
    });
  }

  function loadKakaoSdk(key) {
    return new Promise((resolve, reject) => {
      if (!key) {
        reject(new Error("missing_key"));
        return;
      }
      const ready = () => window.kakao && window.kakao.maps && typeof window.kakao.maps.load === "function";
      if (ready()) {
        window.kakao.maps.load(() => resolve(window.kakao));
        return;
      }
      let settled = false;
      const finish = (fn, value) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        fn(value);
      };
      const timer = setTimeout(() => finish(reject, new Error("timeout")), SDK_TIMEOUT_MS);
      const script = document.createElement("script");
      script.src = `https://dapi.kakao.com/v2/maps/sdk.js?appkey=${encodeURIComponent(key)}&autoload=false`;
      script.async = true;
      script.onload = () => {
        if (!ready()) {
          finish(reject, new Error("sdk_unavailable"));
          return;
        }
        try {
          window.kakao.maps.load(() => finish(resolve, window.kakao));
        } catch (error) {
          finish(reject, error);
        }
      };
      script.onerror = () => finish(reject, new Error("load_error"));
      document.head.append(script);
    });
  }

  function initMap() {
    const canvas = document.getElementById("map");
    if (!canvas) return;
    if (state.mapStatus === "ready" && state.kakao) {
      createMap(state.kakao);
      return;
    }
    if (state.mapStatus === "failed") {
      showMapFallback(state.config.kakaoJsKey ? "load" : "missing");
      return;
    }
    if (state.mapStatus === "loading") return;
    state.mapStatus = "loading";
    loadKakaoSdk(state.config.kakaoJsKey)
      .then((kakao) => {
        state.kakao = kakao;
        state.mapStatus = "ready";
        createMap(kakao);
      })
      .catch((error) => {
        state.mapStatus = "failed";
        showMapFallback(error && error.message === "missing_key" ? "missing" : "load");
      });
  }

  function createMap(kakao) {
    const canvas = document.getElementById("map");
    if (!canvas) return;
    hideMapLoading();
    try {
      const course = mapCourse();
      const first = course && validStops(course)[0];
      const center = first ? new kakao.maps.LatLng(first.lat, first.lng) : new kakao.maps.LatLng(37.5665, 126.978);
      mount(canvas);
      state.map = new kakao.maps.Map(canvas, { center, level: 5 });
      state.map.addControl(new kakao.maps.ZoomControl(), kakao.maps.ControlPosition.RIGHT);
      drawActiveCourseOnMap();
    } catch (error) {
      state.map = null;
      showMapFallback("load");
    }
  }

  function hideMapLoading() {
    const loading = document.getElementById("map-loading");
    if (loading) loading.hidden = true;
  }

  function showMapFallback(reason) {
    hideMapLoading();
    const fallback = document.getElementById("map-fallback");
    const title = document.getElementById("map-fallback-title");
    if (title) title.textContent = reason === "missing" ? "이 환경에서는 지도를 표시하지 않아요" : "지도를 불러오지 못했어요";
    if (fallback) fallback.hidden = false;
    setMapBadge(null);
  }

  function validStops(course) {
    return (Array.isArray(course.stops) ? course.stops : []).filter((stop) => isNum(stop.lat) && isNum(stop.lng));
  }

  function resetMapLayers() {
    state.walkToken += 1;
    if (state.walkController) {
      state.walkController.abort();
      state.walkController = null;
    }
    for (const overlay of state.overlays) overlay.setMap(null);
    state.overlays = [];
    if (state.polyline) {
      state.polyline.setMap(null);
      state.polyline = null;
    }
    setMapBadge(null);
  }

  function drawActiveCourseOnMap() {
    resetMapLayers();
    const kakao = state.kakao;
    const course = mapCourse();
    if (!state.map || !kakao || !course) return;
    const isRelaxed = isRelaxedOnMap();
    const relaxedIndex = state.mapSelection.index;
    const label = isRelaxed ? relaxedLabel(course, relaxedIndex) : "";
    const stops = validStops(course);
    for (const stop of stops) {
      const marker = h("button", {
        type: "button",
        class: "map-marker",
        "aria-label": `${label ? `${label} ` : ""}${stop.order}번 스팟 ${text(stop.name)} 카드로 이동`,
        onclick: () => focusStopCard(course, stop, isRelaxed ? relaxedIndex : null),
      }, h("span", { class: "map-marker-num", text: String(stop.order) }), h("span", { class: "map-marker-name", text: text(stop.name) }));
      const overlay = new kakao.maps.CustomOverlay({
        position: new kakao.maps.LatLng(stop.lat, stop.lng),
        content: marker,
        xAnchor: 0.5,
        yAnchor: 1,
        clickable: true,
        zIndex: 10 + Number(stop.order || 0),
      });
      overlay.setMap(state.map);
      state.overlays.push(overlay);
    }
    fitActiveBounds();
    if (!stops.length) setMapBadge("muted", `${label ? `${label} · ` : ""}지도에 표시할 위치 정보가 없어요`);
    else if (isRelaxed) setMapBadge("muted", `${label} 지도 표시 중`);
    requestWalkRoute(course, stops, label);
  }

  function fitActiveBounds() {
    const kakao = state.kakao;
    const course = mapCourse();
    if (!state.map || !kakao || !course) return;
    const stops = validStops(course);
    if (!stops.length) return;
    if (stops.length === 1) {
      state.map.setLevel(4);
      state.map.setCenter(new kakao.maps.LatLng(stops[0].lat, stops[0].lng));
      return;
    }
    const bounds = new kakao.maps.LatLngBounds();
    for (const stop of stops) bounds.extend(new kakao.maps.LatLng(stop.lat, stop.lng));
    state.map.setBounds(bounds, 56, 40, 48, 40);
  }

  function focusStopCard(course, stop, relaxedIndex) {
    const card = document.getElementById(relaxedIndex === null ? stopDomId(course, stop) : relaxedStopDomId(relaxedIndex, stop));
    if (!card) return;
    card.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "center" });
    card.classList.remove("is-flash");
    void card.offsetWidth;
    card.classList.add("is-flash");
  }

  function setMapBadge(tone, message) {
    const badge = document.getElementById("map-badge");
    if (!badge) return;
    if (!message) {
      badge.hidden = true;
      badge.textContent = "";
      badge.className = "map-badge";
      return;
    }
    badge.className = `map-badge${tone ? ` is-${tone}` : ""}`;
    badge.textContent = message;
    badge.hidden = false;
  }

  async function requestWalkRoute(course, stops, relaxedName) {
    if (stops.length < 2 || stops.length > 6) return;
    const isRelaxed = Boolean(relaxedName);
    const token = ++state.walkToken;
    const controller = new AbortController();
    state.walkController = controller;
    const prefix = isRelaxed ? `${relaxedName} · ` : "";
    setMapBadge("loading", `${prefix}실시간 도보 경로 확인 중…`);
    try {
      const response = await fetch("/api/walk-route", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ points: stops.map((stop) => ({ lat: stop.lat, lng: stop.lng, name: text(stop.name) })) }),
        cache: "no-store",
        credentials: "omit",
        signal: controller.signal,
      });
      const route = response.ok ? await response.json() : null;
      if (token !== state.walkToken || course !== mapCourse() || !state.map) return;
      const path = route && route.status === "OK" && Array.isArray(route.polyline)
        ? route.polyline.filter((pair) => Array.isArray(pair) && isNum(pair[0]) && isNum(pair[1]))
        : [];
      if (path.length < 2) {
        setMapBadge("muted", `${prefix}실시간 도보 경로를 불러오지 못했어요 · 카드의 추정 이동 시간을 참고해 주세요`);
        return;
      }
      const kakao = state.kakao;
      state.polyline = new kakao.maps.Polyline({
        path: path.map((pair) => new kakao.maps.LatLng(pair[0], pair[1])),
        strokeWeight: 5,
        strokeColor: "#c2410c",
        strokeOpacity: 0.88,
        strokeStyle: "solid",
      });
      state.polyline.setMap(state.map);
      const minutes = isNum(route.total_time_s) ? Math.max(1, Math.round(route.total_time_s / 60)) : null;
      const meters = isNum(route.total_distance_m) ? formatMeters(route.total_distance_m) : "";
      const summary = [minutes ? `약 ${minutes}분` : "", meters ? `(${meters})` : ""].filter(Boolean).join(" ");
      setMapBadge("live", `${prefix}실시간 도보 경로 표시 중${summary ? ` · ${summary}` : ""}`);
      if (!isRelaxed) showLiveLegs(route.legs);
    } catch (error) {
      if (error && error.name === "AbortError") return;
      if (token === state.walkToken) setMapBadge("muted", `${prefix}실시간 도보 경로를 불러오지 못했어요 · 카드의 추정 이동 시간을 참고해 주세요`);
    } finally {
      if (state.walkController === controller) state.walkController = null;
    }
  }

  function showLiveLegs(liveLegs) {
    if (!Array.isArray(liveLegs)) return;
    liveLegs.forEach((leg, index) => {
      const node = document.querySelector(`#course-panel .leg[data-leg-index="${index}"] .leg-live`);
      if (!node || !leg) return;
      const minutes = isNum(leg.time_s) ? `약 ${Math.max(1, Math.round(leg.time_s / 60))}분` : "";
      const meters = isNum(leg.distance_m) ? formatMeters(leg.distance_m) : "";
      const value = [minutes, meters].filter(Boolean).join(" · ");
      if (value) node.textContent = `실시간 ${value}`;
    });
  }

  function buildSpotChangeText(plan, course, stop) {
    return `[보드참조 · ${course.course_id}안 ${stop.order}번 스팟 변경] 보드: ${boardUrl()} (코스 코드: ${plan.course_code}) / 대상: ${stop.name} → (변경 사유를 적어주세요. 예: 줄이 길어서 근처 다른 곳으로 바꿔줘)`;
  }

  function buildContextSnapshot(plan, course) {
    const request = plan.request || {};
    const applied = plan.applied_assumptions || {};
    const date = text(applied.date_confirmed) || text(request.date);
    const start = text(applied.start_time_confirmed) || text(request.start_time);
    const endLimit = text(request.end_time_limit);
    const region = text(request.region_or_origin) || "권역 위임";
    const regionNotes = [];
    if (request.is_origin_specific) regionNotes.push("출발지 기준");
    if (request.delegate_district) regionNotes.push("권역 위임");
    const prefs = listLabel(request.preferences);
    const excl = listLabel(request.exclusions);
    const lines = [
      `[코스 컨텍스트 스냅샷 · 코스 코드: ${plan.course_code}]`,
      `보드: ${boardUrl()} (코스 코드: ${plan.course_code})`,
      `확정 일시: ${formatDateWithDay(date)}${start ? ` ${start} 시작` : ""} (KST)${endLimit ? ` · 종료 제한 ${endLimit}` : ""}`,
      `지역: ${region}${regionNotes.length ? ` (${regionNotes.join(", ")})` : ""}${text(applied.meeting_basis) ? ` · 집결 기준: ${applied.meeting_basis}` : ""}`,
      `소요 시간: ${formatHours(request.duration_hours) || "미지정"}`,
      `동행: ${companionLabel(request) || "미지정"}`,
      `예산: ${budgetLabel(request)}`,
      `이동 수단: ${transportLabel(request)}`,
      `선호: ${prefs || "없음"} / 제외: ${excl || "없음"}`,
    ];
    if (course) {
      lines.push(`현재 코스: ${courseLabel(course)} · ${courseSummary(course)}`, ...stopLines(course));
    } else {
      lines.push("현재 코스: 외출 조건을 모두 충족하는 완성형 코스 없음");
      const alternatives = Array.isArray(plan.relaxed_alternatives) ? plan.relaxed_alternatives : [];
      alternatives.forEach((alternative, index) => {
        lines.push(`${relaxedLabel(alternative, index)}: ${text(alternative.title) ? `${alternative.title} · ` : ""}${courseSummary(alternative)}`);
        if (text(alternative.relaxed_note)) lines.push(`  완화된 조건: ${alternative.relaxed_note}`);
        lines.push(...stopLines(alternative));
      });
    }
    if (text(plan.edit_template_line)) lines.push(`한 줄 수정 템플릿: ${plan.edit_template_line}`);
    lines.push("요청: (바꾸고 싶은 점을 자유롭게 적어주세요. 예: 전체 시간을 3시간으로 줄이고 전시 대신 실내 체험으로 바꿔줘)");
    return lines.join("\n");
  }

  function courseSummary(course) {
    const costs = [totalCostLabel(course), perPersonCostLabel(course)].filter(Boolean).join(", ");
    return [[text(course.axis_label), text(course.district_name)].filter(Boolean).join(" · "), timeRange(course.start_time, course.end_time), costs].filter(Boolean).join(" · ");
  }

  function stopLines(course) {
    const stops = Array.isArray(course.stops) ? course.stops : [];
    return stops.map((stop) => `  ${stop.order}. ${timeRange(stop.start_time, stop.end_time)} ${text(stop.name)}${text(stop.category_label) ? ` (${stop.category_label})` : ""}`);
  }

  function copySpotChange(course, stop) {
    copyText(buildSpotChangeText(state.plan, course, stop), `${courseLabel(course)} ${stop.order}번 스팟 변경 요청을 복사했어요`);
  }

  function copyFullContext() {
    if (!state.plan) return;
    const course = activeCourse();
    copyText(buildContextSnapshot(state.plan, course), course ? `${courseLabel(course)} 코스 컨텍스트를 복사했어요` : "참고 대안을 포함한 코스 컨텍스트를 복사했어요");
  }

  async function shareBoard() {
    const url = boardUrl();
    const course = activeCourse();
    const title = `오늘뭐해? 코스 보드${course ? ` · ${courseLabel(course)} ${text(course.title)}` : ""}`;
    if (navigator.share) {
      try {
        await navigator.share({ title, text: "같이 볼 외출 코스 보드예요.", url });
        return;
      } catch (error) {
        if (error && error.name === "AbortError") return;
      }
    }
    copyText(url, "코스 보드 링크를 복사했어요. 동행자에게 붙여 넣어 공유하세요");
  }

  async function copyText(value, successMessage) {
    let copied = false;
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function" && window.isSecureContext !== false) {
      try {
        await navigator.clipboard.writeText(value);
        copied = true;
      } catch (error) {
        copied = false;
      }
    }
    if (copied) showToast(successMessage);
    else openCopyModal(value);
  }

  function showToast(message) {
    const toast = document.getElementById("toast");
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add("is-visible");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 2600);
  }

  function modalParts() {
    const modal = document.getElementById("copy-modal");
    return {
      modal,
      textarea: document.getElementById("copy-modal-text"),
      close: document.getElementById("copy-modal-close"),
      select: document.getElementById("copy-modal-select"),
    };
  }

  function selectModalText() {
    const { textarea } = modalParts();
    if (!textarea) return;
    textarea.focus();
    textarea.select();
    try {
      textarea.setSelectionRange(0, textarea.value.length);
    } catch (error) {
      textarea.select();
    }
  }

  function openCopyModal(value) {
    const { modal, textarea } = modalParts();
    if (!modal || !textarea) return;
    state.lastFocus = document.activeElement;
    textarea.value = value;
    modal.hidden = false;
    document.body.classList.add("has-modal");
    requestAnimationFrame(selectModalText);
  }

  function closeCopyModal() {
    const { modal, textarea } = modalParts();
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    if (textarea) textarea.value = "";
    document.body.classList.remove("has-modal");
    if (state.lastFocus && typeof state.lastFocus.focus === "function") state.lastFocus.focus();
    state.lastFocus = null;
  }

  function bindModal() {
    const { modal, close, select } = modalParts();
    if (!modal) return;
    if (close) close.addEventListener("click", closeCopyModal);
    if (select) select.addEventListener("click", selectModalText);
    modal.addEventListener("click", (event) => {
      if (event.target instanceof Element && event.target.hasAttribute("data-close-modal")) closeCopyModal();
    });
    document.addEventListener("keydown", (event) => {
      if (modal.hidden) return;
      if (event.key === "Escape") {
        event.preventDefault();
        closeCopyModal();
        return;
      }
      if (event.key !== "Tab") return;
      const focusables = Array.from(modal.querySelectorAll("textarea, button")).filter((el) => !el.disabled);
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });
  }

  function bindViewport() {
    if (!window.matchMedia) return;
    const query = window.matchMedia(DESKTOP_QUERY);
    const onChange = () => {
      if (query.matches && !state.mapOpen) {
        state.mapOpen = true;
        syncMapOpen();
      }
      refreshMapLayout();
    };
    if (typeof query.addEventListener === "function") query.addEventListener("change", onChange);
    else if (typeof query.addListener === "function") query.addListener(onChange);
  }

  function bindPageLifecycle() {
    window.addEventListener("pagehide", () => {
      resetMapLayers();
    });
    window.addEventListener("hashchange", () => {
      const id = decodeHash();
      if (state.plan && id && state.plan.courses.some((course) => course.course_id === id)) selectCourse(id, false);
    });
  }

  function buildDemoPlan() {
    const origin = location.origin;
    const stop = (order, name, category, categoryLabel, indoor, lat, lng, start, end, stay, feeType, feeLabel, min, max, planB, summary, overview) => ({
      order,
      place_id: `demo_${order}_${name}`,
      source: category === "exhibition" ? "seoul_event" : "tour_api",
      name,
      category,
      category_label: categoryLabel,
      indoor,
      address: "서울 성동구 성수동 일대 (예시 주소)",
      lat,
      lng,
      start_time: start,
      end_time: end,
      stay_min: stay,
      fee_type: feeType,
      fee_label: feeLabel,
      cost_per_person_min: min,
      cost_per_person_max: max,
      hours_note: "방문 전 영업시간·휴무 확인 필요",
      detail_url: `https://map.kakao.com/link/search/${encodeURIComponent(name)}`,
      kakao_directions_url: `https://map.kakao.com/link/to/${encodeURIComponent(name)},${lat},${lng}`,
      image_url: null,
      image_copyright_type: "unknown",
      plan_b: planB,
      spot_summary: summary || null,
      spot_overview: overview || null,
    });
    const planB = (name, categoryLabel, lat, lng, walk, feeLabel) => ({
      place_id: `demo_b_${name}`,
      source: "tour_api",
      name,
      category_label: categoryLabel,
      address: "서울 성동구 성수동 일대 (예시 주소)",
      lat,
      lng,
      walk_min_estimate: walk,
      fee_label: feeLabel,
      kakao_directions_url: `https://map.kakao.com/link/to/${encodeURIComponent(name)},${lat},${lng}`,
    });
    const leg = (from, to, min, meters, verified) => ({
      from_name: from.name,
      to_name: to.name,
      from_lat: from.lat,
      from_lng: from.lng,
      to_lat: to.lat,
      to_lng: to.lng,
      walk_min_estimate: min,
      walk_m_estimate: meters,
      verification_status: verified ? "verified_walk_route" : "estimated_fallback",
      verification_label: verified ? "도보 실제 경로 조회" : "도보 추정",
    });

    const a1 = stop(1, "예시 전시 공간", "exhibition", "전시·행사", true, 37.5447, 127.0557, "14:00", "15:30", 90, "official", "인당 1.2만 원 (공식 요금)", 12000, 12000, planB("예시 갤러리", "전시", 37.5452, 127.0571, 4, "무료"), "성수동 창고 건물을 개조한 기획 전시 공간 · 진행 행사: 겨울 빛 미디어아트전 (예시)", "1960년대 신발 공장으로 쓰이던 붉은 벽돌 창고를 개조한 복합 전시 공간이에요. 층고가 높은 원형 그대로의 골조를 살려 대형 미디어아트와 설치 작품을 주로 선보여요.<br>겨울 시즌에는 빛과 소리를 주제로 한 몰입형 전시가 열리며, 관람 동선은 약 60~90분 정도예요. 2층 라운지에서는 성수동 일대 풍경을 내려다볼 수 있고, 주말 오후에는 입장 대기가 생길 수 있어요.\n전시 일정과 운영 시간은 회차마다 달라질 수 있으니 방문 전 공식 안내를 확인해 주세요. (예시)");
    const a2 = stop(2, "예시 카페", "cafe", "카페", true, 37.5432, 127.0532, "15:45", "17:00", 75, "estimated", "인당 0.6~1.2만 원 (추정)", 6000, 12000, planB("예시 디저트 카페", "카페", 37.5428, 127.0545, 3, "인당 0.6~1.2만 원 (추정)"), "1970년대 오래된 건물을 리모델링한 성수동 베이커리 카페 · 대표 메뉴: 아메리카노, 팡도르, 앙버터 (예시)", "1970년대 인쇄소로 쓰이던 2층 건물을 리모델링해 노출 콘크리트와 오래된 목재 창틀을 그대로 살린 베이커리 카페예요. 매일 아침 매장에서 직접 굽는 팡도르와 앙버터가 대표 메뉴이며, 오후 늦게는 인기 빵이 일찍 소진되기도 해요.\n1층은 베이커리 진열대와 바 좌석, 2층은 넓은 테이블 좌석으로 나뉘어 있어 둘이서 천천히 이야기 나누기 좋아요. 주말에는 좌석 회전이 느린 편이라 조금 여유 있게 방문하는 것을 추천해요. (예시)");
    const a3 = stop(3, "예시 식당", "restaurant", "음식점", true, 37.5418, 127.0569, "17:15", "18:45", 90, "estimated", "인당 1.8~3만 원 (추정)", 18000, 30000, planB("예시 비스트로", "음식점", 37.5411, 127.0582, 5, "인당 2~3.5만 원 (추정)"), "제철 재료로 코스를 내는 성수동 이탈리안 레스토랑 · 대표 메뉴: 생면 파스타, 화덕 피자 (예시)");
    const b1 = stop(1, "예시 숲길 산책로", "attraction", "관광지", false, 37.5444, 127.0374, "14:00", "15:10", 70, "official", "무료", 0, 0, planB("예시 정원", "관광지", 37.5437, 127.0398, 5, "무료"), "한강과 이어지는 숲길을 따라 걷는 도심 산책 명소 · 겨울철 일몰 전 방문 추천 (예시)", "옛 정수장 부지를 숲으로 가꾼 도심 공원 안의 산책로로, 한강 방향으로 완만하게 이어져 천천히 걷기 좋아요. 사슴 방사장과 생태 연못, 계절 꽃밭이 곳곳에 있어 걷는 동안 풍경이 자주 바뀌어요.\n겨울에는 해가 빨리 지므로 일몰 전에 방문하는 것을 추천하며, 바람이 강한 날에는 강변 쪽 구간이 꽤 쌀쌀할 수 있어요. (예시)");
    const b2 = stop(2, "예시 공방 체험", "activity", "체험", true, 37.5466, 127.0436, "15:30", "17:00", 90, "estimated", "인당 2~3만 원 (추정)", 20000, 30000, planB("예시 체험 스튜디오", "체험", 37.5472, 127.0449, 4, "인당 2.5~3.5만 원 (추정)"), "가죽·도자기 원데이 클래스를 운영하는 성수동 공방 · 체험 프로그램: 가죽 카드지갑 만들기 (예시)");
    const b3 = stop(3, "예시 한식당", "restaurant", "음식점", true, 37.5449, 127.0468, "17:15", "18:40", 85, "estimated", "인당 1.5~2.5만 원 (추정)", 15000, 25000, null, "솥밥과 제철 반찬을 내는 성수동 한식당 · 대표 메뉴: 전복 솥밥, 보리굴비 정식 (예시)");

    const course = (id, title, axis, stops, legs, walkMin, walkM, costMin, costMax, note) => ({
      course_id: id,
      title,
      axis_label: axis,
      district_name: "성수",
      start_time: stops[0].start_time,
      end_time: stops[stops.length - 1].end_time,
      total_duration_min: 280,
      total_walk_min_estimate: walkMin,
      total_walk_m_estimate: walkM,
      cost_total_min: costMin * 2,
      cost_total_max: costMax * 2,
      cost_per_person_min: costMin,
      cost_per_person_max: costMax,
      cost_basis_note: "업종별 예상 비용 범위 + 공공데이터 공식 요금 합산",
      weather_fit_note: note,
      relaxed_note: null,
      stops,
      legs,
    });

    const courseA = course("A", "성수 전시와 카페 코스", "실내 위주", [a1, a2, a3], [leg(a1, a2, 6, 420, true), leg(a2, a3, 7, 480, false)], 13, 900, 30000, 48000, "실내 위주 구성");
    const courseB = course("B", "성수 산책과 체험 코스", "체험 중심", [b1, b2, b3], [leg(b1, b2, 9, 650, true), leg(b2, b3, 5, 340, true)], 14, 990, 32000, 48000, "실내·실외 균형 구성");
    const relaxed = Object.assign(course("R1", "성수 루프톱 저녁 코스", "예산 소폭 초과", [a1, a2, b3], [], 15, 1050, 48000, 62000, "실내 위주 구성"), {
      relaxed_note: "총예산 10만 원을 약 2.4만 원 넘을 수 있어요.",
    });

    return {
      course_code: "demo_preview",
      created_at_kst: "2026-12-11T22:45:00+09:00",
      board_url: `${origin}/`,
      parent_course_code: null,
      request: {
        region_or_origin: "성수",
        is_origin_specific: false,
        delegate_district: false,
        date: "2026-12-19",
        start_time: "14:00",
        end_time_limit: null,
        duration_hours: 5,
        companion_type: "couple",
        party_size: 2,
        budget_amount: 100000,
        budget_scope: "total",
        budget_is_hard_cap: true,
        transport: "walk",
        preferences: ["전시", "카페"],
        exclusions: ["해산물"],
        variant: 0,
      },
      applied_assumptions: {
        date_confirmed: "2026-12-19",
        start_time_confirmed: "14:00",
        meeting_basis: "성수 첫 스팟 집결 기준",
        defaults_applied: [],
        start_time_notice: null,
        weather_base_time_kst: "2026-12-11 20:00",
        sunset_time_kst: "17:16",
      },
      weather: {
        status: "normal",
        label: "보통 기상",
        temperature_c: 6,
        precipitation_prob: 10,
        precipitation_type: "없음",
        wind_ms: 2.4,
        base_time_kst: "2026-12-11 20:00",
        adjustment_note: null,
      },
      top_pick: { course_id: "A", reason: "요청하신 전시와 카페를 총예산 10만 원 이내로 모두 담은 코스입니다." },
      courses: [courseA, courseB],
      relaxed_alternatives: [relaxed],
      edit_template_line: "[지역: 성수 / 일시: 2026-12-19 14:00 / 소요시간: 5시간 / 동행: 연인 2명 / 예산: 총 10만원 이내 / 이동: 도보 / 선호·제외: 전시·카페 선호, 해산물 제외]",
      disclaimers: [
        "식사·카페 등 메뉴에 따라 달라지는 비용은 업종별 추정 범위이며 실제 금액과 다를 수 있습니다.",
        "영업시간·휴무·행사 일정은 공공데이터 기준이므로 방문 전 확인 링크로 재확인해 주세요.",
        "제외 조건은 키워드 기준 배제이며 알레르기·식재료 안전을 의학적으로 보장하지 않으므로 매장에 재확인해 주세요.",
      ],
      diff_summary: null,
    };
  }

  function start() {
    state.config = readConfig();
    bindModal();
    bindViewport();
    bindPageLifecycle();
    if (state.config.courseCode) loadPlan(state.config.courseCode);
    else renderLanding();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
