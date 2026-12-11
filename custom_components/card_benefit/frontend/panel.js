const CHANNEL_LABELS = {
  offline: "오프라인",
  app: "앱",
  smart_order: "스마트오더",
  inapp: "앱내결제",
  auto_pay: "자동납부",
};

const FLAG_LABELS = {
  interest_free: "무이자할부",
  point_use: "포인트 사용",
  promo: "타 프로모션",
  no_benefit: "혜택 제외",
};

const TAG_LABELS = {
  ...FLAG_LABELS,
};

const WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"];

const SERVICE_LABELS = {
  time_plan: "타임플랜",
  daily_plan: "데일리플랜",
  monthly_plan: "먼슬리플랜",
  movie: "영화",
};

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// Cards that share a 한도 공유 그룹 share one benefit screen. The group is
// represented by its first card (the backend evaluates the group there), so any
// member slug is mapped back to that card before loading panel data.
function groupLeader(groups, slug) {
  const group = (groups || []).find((item) =>
    (item.members || []).some((member) => member.slug === slug)
  );
  return group ? group.slug : slug;
}

// Category lists are shown in Korean 가나다 order of their label. The panel
// asks the backend for that order, but override ids and hand-typed categories
// join the list afterwards, so every render sorts again.
function sortCategories(categories) {
  return [...(categories || [])].sort((a, b) =>
    categoryLabel(a).localeCompare(categoryLabel(b), "ko")
  );
}

function categoryLabel(category) {
  if (category && typeof category === "object") {
    return String(category.name ?? category.id ?? "");
  }
  return String(category ?? "");
}

function groupLabel(group) {
  if (!group) return "";
  const members = group.members || [];
  if (!group.shared) {
    const only = members[0];
    return `${only ? only.name : group.slug} (${group.slug})`;
  }
  const names = members.map((member) => member.name).join(" + ");
  return `${group.group || "공유 그룹"} · ${names} (${members.length}장)`;
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("ko-KR", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

// A datetime-local input carries the browser's wall clock. It is turned into an
// absolute ISO timestamp so the integration reads it in the card's timezone.
function toLocalInput(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (number) => String(number).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(
    date.getDate()
  )}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fromLocalInput(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toISOString();
}

// 해외 결제의 혜택 확정은 할인율 하나로 양방향 계산한다. 혜택은 원 단위로
// 버림(엔진의 int 처리와 같다), 사용금액은 반올림한다. 할인율이 없으면 0원.
function benefitFromCharge(charge, rate) {
  const value = Number(charge || 0);
  const ratio = Number(rate || 0);
  if (!(value > 0) || !(ratio > 0)) return 0;
  return Math.floor(value * ratio);
}

function chargeFromBenefit(benefit, rate) {
  const value = Number(benefit || 0);
  const ratio = Number(rate || 0);
  if (!(value > 0) || !(ratio > 0)) return 0;
  return Math.round(value / ratio);
}

class CardBenefitPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._cards = [];
    this._groups = [];
    this._categories = [];
    this._transactions = [];
    this._card = "";
    this._selected = null;
    this._status = "";
    this._loaded = false;
    this._tab = "overview";
    this._overview = [];
    this._overviewStatus = "";
    this._rules = null;
    this._serviceDefs = [];
    this._templates = [];
    this._cardSettings = {};
    this._rulesStatus = "";
    // Month view, filters and the add/edit sheets of the transaction tab.
    this._month = "";
    this._months = [];
    this._currentMonth = "";
    this._stats = { count: 0, uncategorized: 0, zero_benefit: 0 };
    this._search = "";
    this._onlyUncategorized = false;
    this._onlyZero = false;
    this._adding = null;
    this._confirmDelete = false;
    this._logs = null;
    this._logsStatus = "";
    this._logsOpen = false;
    this._testResults = {};
    this._quoteResult = null;
    this._quoteStatus = "";
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._load();
  }

  set panel(panel) {
    this._panel = panel;
  }

  async _ws(message) {
    return this._hass.callWS(message);
  }

  async _load() {
    try {
      const data = await this._ws({ type: "card_benefit/cards" });
      this._cards = data.cards || [];
      this._groups = data.groups || [];
      this._categories = sortCategories(data.categories || []);
      if (!this._card) {
        this._card = this._groups.length
          ? this._groups[0].slug
          : this._cards[0]?.slug || "";
      }
      this._card = this._leader(this._card);
      await this._loadOverview();
    } catch (err) {
      this._status = `불러오기 실패: ${err.message || err}`;
      this._render();
    }
  }

  _leader(slug) {
    return groupLeader(this._groups, slug);
  }

  _group(slug) {
    const leader = this._leader(slug);
    return this._groups.find((group) => group.slug === leader) || null;
  }

  _cardTag(slug) {
    // Family cards often share one product name, so the last digits of the
    // slug are shown next to it to say which physical card paid.
    const parts = String(slug || "").split("_");
    const tail = parts[parts.length - 1];
    return /^\d{2,}$/.test(tail) ? tail : "";
  }

  _cardName(slug) {
    for (const group of this._groups) {
      const member = (group.members || []).find((item) => item.slug === slug);
      if (member) return member.name;
    }
    const card = this._cards.find((item) => item.slug === slug);
    return card ? card.name : slug || "";
  }

  async _loadOverview() {
    this._card = this._leader(this._card);
    if (!this._card) {
      this._overview = [];
      this._overviewStatus = "카드를 먼저 추가하세요.";
      this._render();
      return;
    }
    this._overviewStatus = "현황을 불러오는 중...";
    this._render();
    try {
      const data = await this._ws({ type: "card_benefit/overview" });
      this._overview = data.cards || [];
      this._overviewStatus = "";
    } catch (err) {
      this._overviewStatus = `현황 불러오기 실패: ${err.message || err}`;
    }
    this._render();
  }

  _currentOverview() {
    const leader = this._leader(this._card);
    return (
      (this._overview || []).find((card) => card.slug === leader) || null
    );
  }

  async _loadTransactions(month) {
    this._card = this._leader(this._card);
    if (!this._card) {
      this._transactions = [];
      this._selected = null;
      this._render();
      return;
    }
    if (month !== undefined && month !== null) this._month = month;
    try {
      const data = await this._ws({
        type: "card_benefit/transactions",
        card: this._card,
        ...(this._month ? { month: this._month } : {}),
      });
      this._transactions = data.transactions || [];
      this._month = data.month || this._month;
      this._months = data.months || [];
      this._currentMonth = data.current_month || this._month;
      this._stats = data.stats || { count: 0, uncategorized: 0, zero_benefit: 0 };
      this._selected = null;
      this._confirmDelete = false;
      this._render();
    } catch (err) {
      this._status = `거래 불러오기 실패: ${err.message || err}`;
      this._render();
    }
  }

  async _refreshOverviewQuiet() {
    // The status cards and the 미분류 badge live on the other tab, so they are
    // refreshed after an edit without switching the screen.
    try {
      const data = await this._ws({ type: "card_benefit/overview" });
      this._overview = data.cards || [];
    } catch (err) {
      /* the transaction view already shows its own status */
    }
  }

  _categoryName(category) {
    const item = this._categories.find((entry) => entry.id === category);
    return item ? item.name : category;
  }

  _sortedCategories() {
    return sortCategories(this._categories);
  }

  _channel(tx) {
    if (tx.channel) return tx.channel;
    const tags = tx.tags || [];
    for (const channel of Object.keys(CHANNEL_LABELS)) {
      if (channel !== "offline" && tags.includes(channel)) return channel;
    }
    return "offline";
  }

  _flags(tx) {
    const tags = tx.tags || [];
    return tags.filter((tag) => tag in FLAG_LABELS);
  }

  _summary(tx) {
    const parts = [CHANNEL_LABELS[this._channel(tx)]];
    for (const flag of this._flags(tx)) {
      parts.push(FLAG_LABELS[flag]);
    }
    return parts.join(" · ");
  }

  _won(value) {
    return `${Number(value || 0).toLocaleString("ko-KR")}원`;
  }

  _amount(tx) {
    const amount = Number(tx?.amount || 0).toLocaleString("ko-KR", {
      maximumFractionDigits: 2,
    });
    const currency = tx?.currency || "KRW";
    if (currency === "KRW") return `${amount}원`;
    const label = `${amount} ${escapeHtml(currency)}`;
    const krw = Number(tx?.krw_amount || 0);
    return krw > 0
      ? `${label} <span class="approx">(≈${this._won(krw)})</span>`
      : label;
  }

  _exchangeNote(tx) {
    const currency = tx?.currency || "KRW";
    const rate = Number(tx?.exchange_rate || 0);
    if (currency === "KRW" || !(rate > 0)) return "";
    const code = escapeHtml(currency);
    const manual = tx?.exchange_rate_source === "manual";
    const pct = Number(tx?.fx_markup_pct || 0);
    const base = Number(tx?.krw_base_amount || 0);
    const krw = Number(tx?.krw_amount || 0);
    if (manual) {
      const parts = [`1 ${code} = ${this._won(rate)} 기준`];
      if (base > 0) parts.push(`매매기준율 ${this._won(base)}`);
      if (krw > 0) {
        parts.push(
          tx?.benefit_confirmed
            ? `카드사 청구 ${this._won(krw)} (혜택 확정 기준)`
            : `카드사 청구 ${this._won(krw)} 직접 입력`
        );
      }
      return `<div class="rate">${parts.join(" · ")}</div>`;
    }
    const parts = [`적용 환율 1 ${code} = ${this._won(rate)}`];
    if (pct > 0) parts.push(`전신환·수수료 +${this._percent(pct)}`);
    if (base > 0 && pct > 0) parts.push(`기준 환산 ${this._won(base)}`);
    if (krw > 0) parts.push(`원화 환산 ${this._won(krw)}`);
    return `<div class="rate">${parts.join(" · ")}</div>`;
  }

  _signedWon(value) {
    const amount = Number(value || 0);
    return `${amount > 0 ? "+" : ""}${this._won(amount)}`;
  }

  _percent(value) {
    return `${Number(value || 0).toLocaleString("ko-KR", {
      maximumFractionDigits: 1,
    })}%`;
  }

  _tabs(active) {
    const items = [
      ["overview", "현황"],
      ["transactions", "거래"],
      ["rules", "규칙 편집"],
    ];
    return `<nav class="tabs">${items
      .map(
        ([id, label]) =>
          `<button data-tab="${id}"${
            active === id ? ' class="active"' : ""
          }>${label}</button>`
      )
      .join("")}</nav>`;
  }

  _attachTabs() {
    this.shadowRoot
      .querySelectorAll("nav.tabs button[data-tab]")
      .forEach((button) => {
        button.addEventListener("click", async () => {
          const tab = button.dataset.tab;
          if (tab === this._tab) return;
          this._tab = tab;
          this._status = "";
          this._rulesStatus = "";
          this._selected = null;
          this._adding = null;
          this._confirmDelete = false;
          if (tab === "overview") {
            await this._loadOverview();
          } else if (tab === "rules") {
            await this._loadRules();
          } else {
            await this._loadTransactions();
          }
        });
      });
  }

  _shortDate(value) {
    const parts = String(value || "").split("-");
    return parts.length === 3
      ? `${Number(parts[1])}.${Number(parts[2])}`
      : String(value || "");
  }

  _renderOverviewService(service) {
    const limit = Number(service.limit || 0);
    const used = Number(service.used || 0);
    const spent = Number(service.used_spend || 0);
    const remaining = Number(service.remaining || 0);
    const manualBenefit = Number(service.manual_discount || 0);
    const autoBenefit = Number(service.detected_discount || 0);
    const totalBenefit = Number(service.discount || 0);
    const benefitDiff = totalBenefit - autoBenefit;
    const rate = limit > 0 ? Math.min(100, Math.max(0, (used * 100) / limit)) : 0;
    const areas = Object.values(service.areas || {});
    const suggestions = Array.isArray(service.suggestions)
      ? service.suggestions
      : [];

    const areaRows = areas
      .map((area) => {
        const details = [];
        if (area.remaining_daily !== null && area.remaining_daily !== undefined) {
          details.push(`오늘 ${area.remaining_daily}회`);
        }
        if (
          area.remaining_monthly !== null &&
          area.remaining_monthly !== undefined
        ) {
          details.push(`이번 달 ${area.remaining_monthly}회`);
        }
        if (Number(area.spendable || 0) > 0) {
          details.push(`환산 ${this._won(area.spendable)}`);
        }
        return `<div class="area-row">
          <div>
            <strong>${escapeHtml(area.name || area.area)}</strong>
            <small>${this._percent(
              Number(area.rate || 0) * 100
            )} 적립 · ${this._won(area.discount)} 혜택 · ${this._won(
              area.used_spend
            )} 이용</small>
          </div>
          <div class="area-side">${escapeHtml(details.join(" · ")) || "한도 내 사용 가능"}</div>
        </div>`;
      })
      .join("");

    const suggestionRows = suggestions
      .map(
        (item) => `<div class="suggestion">
          <div><strong>${escapeHtml(item.merchant)}</strong><small>${this._won(
            item.amount
          )} · ${escapeHtml(formatTime(item.occurred_at))}</small></div>
          <div class="suggestion-side">
            <span>${escapeHtml(item.area_name || item.area)} 영역</span>
            <strong>+${this._won(item.expected_discount)}</strong>
            <small>${escapeHtml(
              sortCategories(
                (item.categories || [item.category]).map((category) =>
                  this._categoryName(category)
                )
              )
                .slice(0, 3)
                .join(" / ")
            )}${(item.categories || []).length > 3 ? " 외" : ""}</small>
            <small>${item.exact ? "차이 일치" : `남는 차이 ${this._signedWon(item.difference)}`}</small>
          </div>
        </div>`
      )
      .join("");
    const suggestionBlock = `<div class="benefit-diff">
        <span>계산 ${this._won(autoBenefit)}</span>
        <span>보정 ${this._signedWon(manualBenefit)}</span>
        <strong>적용 ${this._won(totalBenefit)}</strong>
      </div>
      ${
        manualBenefit !== 0 && benefitDiff > 0
          ? `<div class="suggestions">
              <div class="suggestions-title">역추적 추천 · 미배정 거래로 차이를 맞춰보기</div>
              ${
                suggestionRows ||
                '<div class="suggestion-empty">차이를 만들 수 있는 미배정 거래가 없습니다. 거래 탭에서 직접 카테고리를 지정하세요.</div>'
              }
            </div>`
          : manualBenefit !== 0 && benefitDiff < 0
            ? '<div class="suggestion-note">자동 계산이 보정보다 큽니다. 미배정 거래를 더 배정해서는 차이를 줄일 수 없습니다.</div>'
            : ""
      }`;
    const serviceId = escapeHtml(service.service || service.id || "");
    const adjustBlock = `<form class="service-adjust" data-service="${serviceId}">
        <input type="number" step="1" inputmode="numeric" placeholder="혜택 보정" aria-label="${escapeHtml(
          service.name || service.service
        )} 혜택 보정 금액" data-service-amount>
        <button type="submit">보정 적용</button>
        <button type="button" data-service-reset${
          manualBenefit === 0 ? " disabled" : ""
        }>초기화</button>
      </form>
      <p class="service-hint">보정은 계산된 혜택에 더하는 값입니다. 음수는 차감, 초기화는 0원으로 되돌립니다.</p>`;

    return `<article class="service-card">
      <div class="service-head">
        <div><span class="badge">서비스</span><h3>${escapeHtml(
          service.name || service.service
        )}</h3></div>
        <div class="service-remain"><strong>${this._won(
          remaining
        )}</strong><span>남은 혜택한도</span></div>
      </div>
      <div class="service-meta">혜택 <strong>${this._won(
        used
      )}</strong> / 혜택한도 ${this._won(limit)} · 이용 ${this._won(
        spent
      )}${
        manualBenefit !== 0
          ? ` · 혜택 보정 ${this._signedWon(manualBenefit)}`
          : ""
      }</div>
      <div class="progress small"><span style="width:${rate}%"></span></div>
      <div class="service-sub">받은 혜택 ${this._won(
        totalBenefit
      )} · 이용 ${this._won(spent)} · 소진 ${this._percent(rate)}</div>
      ${suggestionBlock}
      <div class="areas">${
        areaRows || '<div class="empty small">영역이 없습니다.</div>'
      }</div>
      ${adjustBlock}
    </article>`;
  }

  _renderOverview() {
    if (!this._hass) return;
    const card = this._currentOverview();
    const options = this._cardOptions();
    const group = this._group(this._card);
    const shared = Boolean(group && group.shared);
    const groupNote = shared
      ? `<div class="group-banner">
          <div><strong>한도 공유 그룹 · ${escapeHtml(
            group.group || ""
          )}</strong><span>${group.members.length}장이 한도·실적·혜택을 함께 씁니다.</span></div>
          <div class="group-members">${group.members
            .map(
              (member) =>
                `<span class="group-chip" title="${escapeHtml(
                  member.slug
                )}">${escapeHtml(member.name)}${
                  member.holder ? ` · ${escapeHtml(member.holder)}` : ""
                }</span>`
            )
            .join("")}</div>
        </div>`
      : "";
    const benefit = Number(card?.month_benefit || 0);
    const limit = Number(card?.month_benefit_limit || 0);
    const remaining = Number(card?.month_benefit_remaining || 0);
    const rate = Math.min(100, Math.max(0, Number(card?.benefit_rate || 0)));
    const transactions = Number(card?.discount_count || 0);
    const unparsed = Number(card?.unparsed || 0);
    const noMatch = Number(card?.unparsed_no_match || 0);
    const logCount = unparsed + noMatch;
    const uncategorized = Number(card?.uncategorized || 0);
    const previous = Number(card?.previous_month_spend || 0);
    const tierMin = Number(card?.tier_min_spend || 0);
    const qualified = Boolean(card?.qualified);
    const assumed = Boolean(card?.previous_month_assumed);
    const last = card?.last_transaction;
    const lastText = last
      ? `${
          shared && last.card_slug
            ? `${this._cardName(last.card_slug)} · `
            : ""
        }${escapeHtml(last.merchant || "-")} · ${this._amount(
          last
        )} · ${escapeHtml(formatTime(last.occurred_at))}${
          last.benefit !== undefined
            ? ` · 혜택 ${this._won(last.benefit)}`
            : ""
        }`
      : "아직 거래가 없습니다.";
    const services = Object.values(card?.services || {});
    const serviceCards = services
      .map((service) => this._renderOverviewService(service))
      .join("");
    const quoteChannels = [
      `<option value="">자동 추정</option>`,
      ...Object.entries(CHANNEL_LABELS).map(
        ([value, label]) => `<option value="${value}">${label}</option>`
      ),
    ].join("");
    const computedBenefit = Math.min(
      limit,
      services.reduce(
        (total, service) => total + Number(service.detected_discount || 0),
        0
      )
    );
    const totalBenefitDiff = benefit - computedBenefit;
    const period = card
      ? `${this._shortDate(card.period_start)} – ${this._shortDate(
          card.period_end
        )}`
      : "";

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          width: 100%;
          max-width: 100%;
          min-width: 0;
          box-sizing: border-box;
          min-height: 100vh;
          background: var(--primary-background-color);
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
        }
        .wrap { box-sizing: border-box; width: 100%; max-width: 1180px; margin: 0 auto; padding: 24px 16px 64px; }
        h1 { font-size: 24px; font-weight: 500; margin: 0 0 4px; }
        .page-head { display: flex; flex-wrap: wrap; gap: 16px; justify-content: space-between; align-items: flex-start; margin-bottom: 16px; }
        .hint { color: var(--secondary-text-color); font-size: 13px; margin: 0; }
        .toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
        select, button {
          font: inherit; color: var(--primary-text-color);
          background: var(--card-background-color);
          border: 1px solid var(--divider-color);
          border-radius: 8px; padding: 8px 12px;
          max-width: 100%;
        }
        button { cursor: pointer; }
        button.primary { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        .tabs { display: flex; gap: 4px; max-width: 100%; overflow-x: auto; width: fit-content; margin: 0 0 20px; padding: 4px; background: var(--secondary-background-color); border-radius: 8px; }
        .tabs button { border: 0; background: transparent; padding: 8px 16px; border-radius: 6px; color: var(--secondary-text-color); white-space: nowrap; }
        .tabs button.active { background: var(--card-background-color); color: var(--primary-text-color); box-shadow: 0 1px 2px rgb(0 0 0 / 12%); font-weight: 500; }
        .status { min-height: 20px; color: var(--secondary-text-color); font-size: 13px; margin: 8px 0; }
        .group-banner { display: flex; flex-wrap: wrap; gap: 10px 16px; justify-content: space-between; align-items: center; margin-top: 14px; padding: 14px 16px; border-radius: 12px; background: var(--card-background-color); border: 1px solid var(--divider-color); border-left: 4px solid var(--primary-color); }
        .group-banner strong { display: block; font-size: 14px; font-weight: 500; }
        .group-banner span { display: block; color: var(--secondary-text-color); font-size: 12px; margin-top: 2px; }
        .group-members { display: flex; flex-wrap: wrap; gap: 6px; }
        .group-chip { display: inline-block; padding: 4px 9px; border-radius: 999px; background: var(--secondary-background-color); font-size: 12px; white-space: nowrap; }
        .hero { padding: 24px; border-radius: 16px; background: var(--primary-color); color: var(--text-primary-color); box-shadow: 0 2px 8px rgb(0 0 0 / 16%); }
        .hero-top { display: flex; flex-wrap: wrap; gap: 12px; justify-content: space-between; align-items: flex-start; }
        .eyebrow { font-size: 13px; opacity: 0.8; margin-bottom: 4px; }
        .hero-value { font-size: 34px; font-weight: 600; line-height: 1.15; }
        .hero-value span { font-size: 16px; font-weight: 400; opacity: 0.8; }
        .hero-rate { font-size: 24px; font-weight: 500; }
        .hero-foot { display: flex; flex-wrap: wrap; gap: 8px 20px; justify-content: space-between; font-size: 13px; opacity: 0.9; margin-top: 10px; }
        .hero-foot strong { font-size: 16px; }
        .hero-diff { border-top: 1px solid rgb(255 255 255 / 20%); padding-top: 8px; margin-top: 8px; opacity: 0.95; }
        .progress { height: 8px; margin-top: 18px; border-radius: 999px; overflow: hidden; background: var(--divider-color); }
        .progress > span { display: block; height: 100%; border-radius: 999px; background: var(--primary-color); }
        .hero .progress { background: rgb(255 255 255 / 24%); }
        .hero .progress > span { background: var(--text-primary-color); }
        .progress.small { height: 6px; margin-top: 10px; }
        .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin: 16px 0 24px; }
        .stat { padding: 16px; border-radius: 12px; background: var(--card-background-color); border: 1px solid var(--divider-color); }
        .stat > span { display: block; color: var(--secondary-text-color); font-size: 12px; }
        .stat strong { display: block; margin: 6px 0 3px; font-size: 22px; font-weight: 500; }
        .stat small { display: block; color: var(--secondary-text-color); font-size: 12px; line-height: 1.4; }
        .stat .adjust { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-top: 10px; }
        .stat .adjust input {
          font: inherit; color: var(--primary-text-color); min-width: 0;
          background: var(--secondary-background-color); border: 1px solid var(--divider-color);
          border-radius: 8px; padding: 6px 8px; font-size: 12px;
        }
        .stat .adjust input#adjust-amount { width: 96px; }
        .stat .adjust input#adjust-month { width: 118px; }
        .stat .adjust button { padding: 6px 10px; font-size: 12px; }
        .service-adjust { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--divider-color); }
        .service-adjust input {
          font: inherit; color: var(--primary-text-color); min-width: 0; width: 132px;
          background: var(--secondary-background-color); border: 1px solid var(--divider-color);
          border-radius: 8px; padding: 6px 8px; font-size: 12px;
        }
        .service-adjust button { padding: 6px 10px; font-size: 12px; }
        .service-adjust button:disabled { opacity: 0.45; cursor: default; }
        .service-hint { color: var(--secondary-text-color); font-size: 10px; line-height: 1.5; margin: 6px 0 0; }
        .section-head { display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; align-items: baseline; margin: 24px 0 12px; }
        .section-head h2 { font-size: 18px; font-weight: 500; margin: 0; }
        .section-head span { color: var(--secondary-text-color); font-size: 12px; }
        .services-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; }
        .service-card { padding: 18px; border-radius: 12px; background: var(--card-background-color); border: 1px solid var(--divider-color); border-left: 4px solid var(--primary-color); }
        .service-head { display: flex; gap: 12px; justify-content: space-between; align-items: flex-start; }
        .service-head h3 { display: inline; margin: 0 0 0 6px; font-size: 16px; font-weight: 500; }
        .badge { display: inline-block; padding: 2px 6px; border-radius: 999px; background: var(--secondary-background-color); color: var(--secondary-text-color); font-size: 10px; vertical-align: middle; }
        .service-remain { text-align: right; white-space: nowrap; }
        .service-remain strong { display: block; font-size: 21px; font-weight: 500; }
        .service-remain span { color: var(--secondary-text-color); font-size: 11px; }
        .service-meta { margin-top: 12px; font-size: 13px; }
        .service-meta strong { font-weight: 500; }
        .service-sub { color: var(--secondary-text-color); font-size: 11px; margin-top: 5px; }
        .benefit-diff { display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: baseline; margin-top: 10px; padding: 7px 9px; border-radius: 8px; background: var(--secondary-background-color); color: var(--secondary-text-color); font-size: 11px; }
        .benefit-diff strong { margin-left: auto; color: var(--primary-text-color); font-size: 12px; font-weight: 500; }
        .suggestions { margin-top: 10px; padding-top: 8px; border-top: 1px dashed var(--divider-color); }
        .suggestions-title { color: var(--secondary-text-color); font-size: 10px; font-weight: 500; letter-spacing: 0.04em; text-transform: uppercase; margin-bottom: 4px; }
        .suggestion { display: flex; flex-wrap: wrap; gap: 6px 12px; justify-content: space-between; padding: 7px 0; border-bottom: 1px solid var(--divider-color); }
        .suggestion:last-child { border-bottom: 0; }
        .suggestion strong { display: block; font-size: 12px; font-weight: 500; }
        .suggestion small { display: block; color: var(--secondary-text-color); font-size: 10px; margin-top: 1px; }
        .suggestion-side { text-align: right; }
        .suggestion-side span { display: block; color: var(--secondary-text-color); font-size: 10px; }
        .suggestion-side strong { color: var(--primary-color); }
        .suggestion-empty, .suggestion-note { color: var(--secondary-text-color); font-size: 10px; line-height: 1.5; margin-top: 7px; }
        .areas { margin-top: 12px; border-top: 1px solid var(--divider-color); }
        .area-row { display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; padding: 9px 0; border-bottom: 1px solid var(--divider-color); }
        .area-row:last-child { border-bottom: 0; }
        .area-row strong { display: block; font-size: 13px; font-weight: 500; }
        .area-row small { display: block; color: var(--secondary-text-color); font-size: 11px; margin-top: 2px; }
        .area-side { color: var(--secondary-text-color); font-size: 12px; text-align: right; }
        .last-card { margin-top: 20px; padding: 18px; border-radius: 12px; background: var(--card-background-color); border: 1px solid var(--divider-color); }
        .last-card h2 { font-size: 16px; font-weight: 500; margin: 0 0 6px; }
        .last-card p { margin: 0; color: var(--secondary-text-color); font-size: 13px; }
        .approx { color: var(--secondary-text-color); }
        .empty { padding: 28px; border-radius: 12px; background: var(--card-background-color); color: var(--secondary-text-color); }
        .empty.small { padding: 8px 0; background: transparent; }
        .badge-alert { display: flex; flex-wrap: wrap; gap: 2px 14px; justify-content: space-between; align-items: baseline; width: 100%; margin-top: 14px; padding: 14px 16px; border: 1px solid var(--warning-color, #ffa600); border-left-width: 4px; border-radius: 12px; background: var(--card-background-color); color: var(--primary-text-color); text-align: left; cursor: pointer; }
        .badge-alert strong { font-size: 14px; font-weight: 500; }
        .badge-alert span { color: var(--secondary-text-color); font-size: 12px; }
        .quote-card { margin-top: 14px; border: 1px solid var(--divider-color); border-radius: 12px; background: var(--card-background-color); overflow: hidden; }
        .quote-card > summary { cursor: pointer; padding: 14px 16px; background: var(--secondary-background-color); display: flex; flex-wrap: wrap; gap: 4px 14px; align-items: baseline; }
        .quote-card > summary strong { font-size: 14px; font-weight: 500; }
        .quote-card > summary span { color: var(--secondary-text-color); font-size: 12px; }
        .quote-card form { display: flex; flex-wrap: wrap; gap: 8px; padding: 14px 16px 0; }
        .quote-card form input, .quote-card form select { flex: 1 1 140px; min-width: 0; font: inherit; color: var(--primary-text-color); background: var(--card-background-color); border: 1px solid var(--divider-color); border-radius: 8px; padding: 8px 10px; }
        .quote-card form button { flex: 0 0 auto; padding: 8px 14px; border-radius: 8px; border: 1px solid var(--primary-color); background: var(--primary-color); color: var(--text-primary-color); cursor: pointer; }
        .quote-card form .check { display: inline-flex; align-items: center; gap: 6px; padding: 8px 2px; font-size: 13px; flex: 0 0 auto; white-space: nowrap; }
        .quote-card form .check input { flex: none; width: auto; min-width: 0; padding: 0; margin: 0; }
        .quote-result { padding: 12px 16px 16px; }
        .quote-line { display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: baseline; }
        .quote-line strong { font-size: 20px; font-weight: 600; color: var(--primary-color); }
        .quote-line span { color: var(--secondary-text-color); font-size: 12px; }
        @media (max-width: 760px) {
          .wrap { padding: 16px 10px 48px; }
          .hero-value { font-size: 28px; }
          .area-side { text-align: left; }
        }
      </style>
      <div class="wrap">
        <div class="page-head">
          <div><h1>카드 혜택 현황</h1><p class="hint">이번 달 혜택과 서비스별 남은 한도를 한눈에 확인합니다.</p></div>
          <div class="toolbar">
            <select id="card">${options}</select>
            <button id="refresh">새로고침</button>
            <button class="primary" id="rules">규칙 편집</button>
          </div>
        </div>
        ${this._tabs("overview")}
        <div class="status">${escapeHtml(this._overviewStatus || this._status)}</div>
        ${
          !this._cards.length
            ? '<div class="empty">설정된 카드가 없습니다. 통합에서 카드를 먼저 추가하세요.</div>'
            : !card
              ? '<div class="empty">현황을 불러오지 못했습니다. 새로고침을 눌러 주세요.</div>'
              : `<section class="hero">
                  <div class="hero-top">
                    <div><div class="eyebrow">이번 달 받은 혜택</div><div class="hero-value">${this._won(
                      benefit
                    )} <span>/ ${this._won(limit)}</span></div></div>
                    <div class="hero-rate">${this._percent(rate)}</div>
                  </div>
                  <div class="progress"><span style="width:${rate}%"></span></div>
                  <div class="hero-foot"><span>남은 혜택 <strong>${this._won(
                    remaining
                  )}</strong></span><span>${period}</span></div>
                  ${
                    totalBenefitDiff !== 0
                      ? `<div class="hero-foot hero-diff">
                          <span>계산 ${this._won(computedBenefit)}</span>
                          <span>수동 입력 ${this._won(benefit)}</span>
                          <span>차이 <strong>${this._signedWon(
                            totalBenefitDiff
                          )}</strong></span>
                        </div>`
                      : ""
                  }
                </section>
                ${groupNote}
                ${
                  uncategorized > 0
                    ? `<button class="badge-alert" id="go-uncategorized">
                        <strong>미분류 거래 ${uncategorized}건</strong>
                        <span>카테고리를 지정하면 혜택이 더 정확해집니다 · 눌러서 정리</span>
                      </button>`
                    : ""
                }
                <details class="quote-card" open>
                  <summary><strong>결제 전 예상 조회</strong><span>가맹점과 금액으로 지금 결제할 때의 혜택을 계산합니다</span></summary>
                  <form id="quote-form">
                    <input id="quote-merchant" type="text" placeholder="가맹점" aria-label="가맹점">
                    <input id="quote-amount" type="number" inputmode="decimal" step="any" placeholder="금액" aria-label="금액">
                    <input id="quote-currency" type="text" maxlength="3" placeholder="KRW" aria-label="통화 (해외면 USD)">
                    <select id="quote-channel" aria-label="채널">${quoteChannels}</select>
                    <label class="check"><input type="checkbox" id="quote-no-benefit">혜택 제외</label>
                    <button type="submit">조회</button>
                  </form>
                  <div class="quote-result" id="quote-result">${this._quoteResultHtml()}</div>
                </details>
                <div class="stats">
                  <div class="stat"><span>전월 실적</span><strong>${this._won(
                    previous
                  )}</strong><small>${
                    tierMin > 0
                      ? `${this._won(tierMin)} 구간 · ${
                          qualified ? "충족" : "미달"
                        }`
                      : "실적 구간 없음"
                  }${assumed ? " · 추정" : ""}</small>
                    <form class="adjust" id="adjust-spend">
                      <input id="adjust-amount" type="number" inputmode="numeric" placeholder="금액" aria-label="전월 실적 보정 금액">
                      <input id="adjust-month" type="month" aria-label="보정할 월 (비우면 전월)">
                      <button type="submit">보정</button>
                      <button type="button" id="adjust-reset">초기화</button>
                    </form>
                  </div>
                  <div class="stat"><span>이번 달 혜택 거래</span><strong>${transactions.toLocaleString(
                    "ko-KR"
                  )}건</strong><small>${escapeHtml(lastText)}</small></div>
                  <div class="stat"><span>인식 실패 알림</span><strong>${logCount.toLocaleString(
                    "ko-KR"
                  )}건</strong><small>${escapeHtml(
                    card.last_error || "최근 오류 없음"
                  )}</small>
                    <div class="adjust"><button id="go-logs">로그 보기</button></div>
                  </div>
                </div>
                <div class="section-head"><h2>서비스별 한도</h2><span>${escapeHtml(
                  card.brand || ""
                )} ${escapeHtml(card.name || "")}${
                  shared ? ` · ${group.members.length}장 공유` : ""
                }</span></div>
                <div class="services-grid">${serviceCards || '<div class="empty">서비스가 없습니다.</div>'}</div>
                <div class="last-card"><h2>마지막 거래</h2><p>${escapeHtml(
                  lastText
                )}</p></div>`
        }
      </div>
    `;

    const cardSelect = this.shadowRoot.getElementById("card");
    if (cardSelect) {
      cardSelect.addEventListener("change", async (event) => {
        this._card = this._leader(event.target.value);
        this._status = "";
        this._selected = null;
        this._adding = null;
        await this._loadOverview();
      });
    }
    const refresh = this.shadowRoot.getElementById("refresh");
    if (refresh) {
      refresh.addEventListener("click", async () => {
        this._status = "";
        await this._loadOverview();
      });
    }
    const rules = this.shadowRoot.getElementById("rules");
    if (rules) {
      rules.addEventListener("click", async () => {
        this._tab = "rules";
        this._rulesStatus = "";
        await this._loadRules();
      });
    }
    const adjust = this.shadowRoot.getElementById("adjust-spend");
    if (adjust) {
      adjust.addEventListener("submit", async (event) => {
        event.preventDefault();
        await this._adjustSpend();
      });
    }
    const adjustReset = this.shadowRoot.getElementById("adjust-reset");
    if (adjustReset) {
      adjustReset.addEventListener("click", () => this._resetSpendAdjustment());
    }
    this.shadowRoot.querySelectorAll("form.service-adjust").forEach((form) => {
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        await this._applyServiceBenefit(form);
      });
      const reset = form.querySelector("[data-service-reset]");
      if (reset) {
        reset.addEventListener("click", () => this._applyServiceBenefit(form, true));
      }
    });
    const quoteForm = this.shadowRoot.getElementById("quote-form");
    if (quoteForm) {
      quoteForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        await this._quote();
      });
    }
    const goUncategorized = this.shadowRoot.getElementById("go-uncategorized");
    if (goUncategorized) {
      goUncategorized.addEventListener("click", () =>
        this._goTransactions({ uncategorized: true })
      );
    }
    const goLogs = this.shadowRoot.getElementById("go-logs");
    if (goLogs) {
      goLogs.addEventListener("click", () =>
        this._goTransactions({ logs: true })
      );
    }
    this._attachTabs();
  }

  async _adjustSpend() {
    const amountInput = this.shadowRoot.getElementById("adjust-amount");
    const monthInput = this.shadowRoot.getElementById("adjust-month");
    const amount = Number(amountInput?.value || 0);
    const month = String(monthInput?.value || "").trim();
    if (!this._card) return;
    if (!Number.isFinite(amount) || amount === 0) {
      this._status = "보정할 금액을 입력하세요. (음수는 차감)";
      this._render();
      return;
    }

    try {
      await this._hass.callService("card_benefit", "adjust_spend", {
        card: this._card,
        amount,
        ...(month ? { month } : {}),
      });
      this._status = `${this._won(amount)} 전월 실적 보정을 ${
        month || "전월"
      }에 추가했습니다.`;
    } catch (err) {
      this._status = `보정 실패: ${err.message || err}`;
    }
    await this._loadOverview();
  }

  async _resetSpendAdjustment() {
    if (!this._card) return;
    const monthInput = this.shadowRoot.getElementById("adjust-month");
    const month = String(monthInput?.value || "").trim();
    try {
      const result = await this._ws({
        type: "card_benefit/reset_spend_adjustment",
        card: this._card,
        ...(month ? { month } : {}),
      });
      this._status = result.removed
        ? `${month || "전월"} 실적 보정 ${result.removed}건을 지웠습니다.`
        : `${month || "전월"}에 지울 실적 보정이 없습니다.`;
    } catch (err) {
      this._status = `초기화 실패: ${err.message || err}`;
    }
    await this._loadOverview();
  }

  async _applyServiceBenefit(form, reset = false) {
    if (!this._card) return;
    const service = form.dataset.service;
    const input = form.querySelector("[data-service-amount]");
    const amount = Number(input?.value || 0);
    if (!reset && (!Number.isFinite(amount) || amount === 0)) {
      this._status = "보정할 금액을 입력하세요. (음수는 차감)";
      this._render();
      return;
    }

    try {
      const result = await this._ws({
        type: "card_benefit/set_service_benefit",
        card: this._card,
        service,
        ...(reset ? { reset: true } : { amount }),
      });
      if (reset) {
        this._status = "혜택 보정을 초기화했습니다. 계산된 혜택으로 돌아갑니다.";
      } else {
        this._status = `혜택 보정 ${this._signedWon(
          amount
        )}을 적용했습니다. 적용 혜택 ${this._won(result.discount)} · 남은 한도 ${this._won(
          result.remaining
        )}`;
      }
    } catch (err) {
      this._status = `보정 실패: ${err.message || err}`;
    }
    await this._loadOverview();
  }

  _visibleTransactions() {
    const term = String(this._search || "").trim().toLowerCase();
    return this._transactions.filter((tx) => {
      if (term && !String(tx.merchant || "").toLowerCase().includes(term)) {
        return false;
      }
      const categories = tx.categories || [];
      const adjustment = (tx.tags || []).includes("adjustment");
      if (this._onlyUncategorized && (categories.length || adjustment)) {
        return false;
      }
      if (this._onlyZero && Number(tx.benefit || 0) > 0) return false;
      return true;
    });
  }

  _renderRow(tx, shared) {
    const categories = sortCategories(
      (tx.categories || []).map((category) => this._categoryName(category))
    ).join(", ");
    const uncategorized = !(tx.categories || []).length;
    return `<tr data-id="${escapeHtml(tx.id)}"${
      uncategorized ? ' class="warn"' : ""
    }>
          <td>${escapeHtml(formatTime(tx.occurred_at))}</td>
          ${
            shared
              ? `<td>${escapeHtml(
                  tx.card_name || this._cardName(tx.card_slug || this._card)
                )}${
                  this._cardTag(tx.card_slug)
                    ? ` <span class="muted">${escapeHtml(
                        this._cardTag(tx.card_slug)
                      )}</span>`
                    : ""
                }</td>`
              : ""
          }
          <td>${escapeHtml(tx.merchant)}${
            (tx.tags || []).includes("no_benefit")
              ? ' <span class="tag-badge">혜택 제외</span>'
              : ""
          }</td>
          <td class="amount">${this._amount(tx)}</td>
          <td class="amount">${this._won(tx.benefit_base)}</td>
          <td class="amount benefit">${this._won(tx.benefit)}${
            tx.benefit_confirmed || tx.confirmed_benefit != null
              ? ' <span class="tag-badge">확정</span>'
              : ""
          }</td>
          <td>${
            escapeHtml(categories) || '<span class="muted">미분류</span>'
          }</td>
          <td>${escapeHtml(this._summary(tx))}</td>
        </tr>`;
  }

  _renderFilterSummary(count) {
    const stats = this._stats || {};
    const parts = [
      `전체 ${Number(stats.count || 0)}건`,
      `표시 ${count}건`,
    ];
    if (Number(stats.uncategorized || 0) > 0) {
      parts.push(`미분류 ${stats.uncategorized}건`);
    }
    if (Number(stats.zero_benefit || 0) > 0) {
      parts.push(`혜택 0원 ${stats.zero_benefit}건`);
    }
    return parts.join(" · ");
  }

  _renderRows() {
    const tbody = this.shadowRoot.getElementById("tx-body");
    if (!tbody) return;
    const shared = Boolean(this._group(this._card)?.shared);
    const rows = this._visibleTransactions();
    tbody.innerHTML = rows.length
      ? rows.map((tx) => this._renderRow(tx, shared)).join("")
      : `<tr class="empty-row"><td colspan="${
          shared ? 8 : 7
        }">조건에 맞는 거래가 없습니다.</td></tr>`;
    const summary = this.shadowRoot.getElementById("tx-summary");
    if (summary) summary.textContent = this._renderFilterSummary(rows.length);
  }

  _monthLabel() {
    const label = this._month || this._currentMonth;
    if (!label) return "-";
    const [year, month] = String(label).split("-");
    return `${year}-${String(month).padStart(2, "0")}`;
  }

  _monthStep(delta) {
    const index = this._months.indexOf(this._month);
    if (index < 0) return;
    const next = index + delta;
    if (next < 0 || next >= this._months.length) return;
    this._loadTransactions(this._months[next]);
  }

  _render() {
    if (!this._hass) return;
    if (this._tab === "overview") {
      this._renderOverview();
      return;
    }
    if (this._tab === "rules") {
      this._renderRules();
      return;
    }

    const options = this._cardOptions();
    const group = this._group(this._card);
    const shared = Boolean(group && group.shared);
    const monthIndex = this._months.indexOf(this._month);
    const older = monthIndex >= 0 && monthIndex < this._months.length - 1;
    const newer = monthIndex > 0;
    const rows = this._visibleTransactions();

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          width: 100%;
          max-width: 100%;
          min-width: 0;
          box-sizing: border-box;
          min-height: 100vh;
          background: var(--primary-background-color);
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
        }
        .wrap { box-sizing: border-box; width: 100%; max-width: 1100px; margin: 0 auto; padding: 24px 16px 64px; }
        h1 { font-size: 24px; font-weight: 500; margin: 0 0 16px; }
        .toolbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 10px; }
        select, button, input, textarea {
          font: inherit; color: var(--primary-text-color);
          background: var(--card-background-color);
          border: 1px solid var(--divider-color);
          border-radius: 6px; padding: 8px 12px;
          max-width: 100%;
        }
        button { cursor: pointer; }
        button:disabled { opacity: 0.4; cursor: default; }
        button.primary { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        button.danger { color: var(--error-color); }
        button.icon { padding: 2px 10px; border-color: transparent; background: transparent; font-size: 22px; line-height: 1; }
        .tabs { display: flex; gap: 4px; max-width: 100%; overflow-x: auto; margin: 0 0 20px; padding: 4px; background: var(--secondary-background-color); border-radius: 8px; }
        .tabs button { border: 0; background: transparent; padding: 8px 16px; border-radius: 6px; color: var(--secondary-text-color); white-space: nowrap; }
        .tabs button.active { background: var(--card-background-color); color: var(--primary-text-color); box-shadow: 0 1px 2px rgb(0 0 0 / 12%); font-weight: 500; }
        .hint { color: var(--secondary-text-color); font-size: 13px; margin: 8px 0 16px; }
        .status { min-height: 20px; color: var(--secondary-text-color); font-size: 13px; margin: 8px 0; }
        .month-nav { display: inline-flex; align-items: center; gap: 6px; padding: 3px; border-radius: 8px; background: var(--secondary-background-color); }
        .month-nav button { border: 0; background: transparent; padding: 6px 10px; border-radius: 6px; }
        .month-nav button:not(:disabled):hover { background: var(--card-background-color); }
        .month-nav strong { font-size: 14px; font-weight: 500; min-width: 74px; text-align: center; }
        .filters { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 12px; }
        .filters input[type="search"] { flex: 1 1 200px; box-sizing: border-box; }
        label.chip { display: inline-flex; align-items: center; gap: 6px; padding: 7px 12px; border-radius: 999px; border: 1px solid var(--divider-color); background: var(--card-background-color); font-size: 13px; cursor: pointer; white-space: nowrap; }
        label.chip.on { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        label.chip input { margin: 0; }
        .table-wrap { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; overscroll-behavior-x: contain; margin-bottom: 4px; }
        table { width: 100%; min-width: 780px; border-collapse: collapse; background: var(--card-background-color); border-radius: 8px; }
        th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--divider-color); font-size: 14px; white-space: nowrap; }
        th { color: var(--secondary-text-color); font-weight: 500; background: var(--secondary-background-color); }
        tbody tr { cursor: pointer; }
        tbody tr:hover { background: var(--secondary-background-color); }
        tbody tr.selected { background: var(--secondary-background-color); }
        tbody tr.warn td:first-child { box-shadow: inset 3px 0 0 var(--warning-color, #ffa600); }
        .tag-badge {
          display: inline-block; margin-left: 4px; padding: 1px 6px;
          border-radius: 10px; font-size: 11px; line-height: 1.5;
          color: var(--secondary-text-color);
          background: var(--secondary-background-color);
          white-space: nowrap;
        }
        tr.empty-row td { color: var(--secondary-text-color); cursor: default; }
        .amount { text-align: right; white-space: nowrap; }
        .benefit { color: var(--success-color, #43a047); font-weight: 500; }
        .muted { color: var(--secondary-text-color); }
        .empty { padding: 24px; color: var(--secondary-text-color); }
        .empty.small { padding: 12px 0; }
        .approx { color: var(--secondary-text-color); font-size: 13px; }
        .field { display: flex; flex-wrap: wrap; gap: 8px 16px; margin: 12px 0; align-items: center; }
        .field > span { width: 80px; color: var(--secondary-text-color); font-size: 14px; }
        .field.column { align-items: flex-start; }
        .field textarea { flex: 1 1 240px; width: 100%; box-sizing: border-box; resize: vertical; }
        .field > input, .field > select { flex: 0 1 220px; min-width: 0; }
        .field .checks { flex: 1 1 auto; min-width: 0; display: flex; flex-wrap: wrap; gap: 6px 14px; }
        label.check { display: inline-flex; align-items: center; gap: 6px; font-size: 14px; white-space: nowrap; }
        label.check input { flex: none; width: auto; padding: 0; margin: 0; }
        .checks { display: flex; flex-wrap: wrap; gap: 6px 14px; }
        .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
        .scroll-hint { display: none; color: var(--secondary-text-color); font-size: 12px; margin: 0 0 6px; }
        .diag { margin-top: 26px; border: 1px solid var(--divider-color); border-radius: 10px; background: var(--card-background-color); overflow: hidden; }
        .diag > summary { cursor: pointer; padding: 14px 16px; font-weight: 500; display: flex; gap: 10px; justify-content: space-between; align-items: center; background: var(--secondary-background-color); }
        .diag > summary small { color: var(--secondary-text-color); font-weight: 400; }
        .diag-body { padding: 14px 16px; }
        .diag-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
        .diag-actions button { padding: 6px 10px; font-size: 13px; }
        .log-row { padding: 12px 0; border-bottom: 1px solid var(--divider-color); }
        .log-row:last-child { border-bottom: 0; }
        .log-head { display: flex; flex-wrap: wrap; gap: 8px; align-items: baseline; }
        .log-head small { color: var(--secondary-text-color); font-size: 12px; }
        .log-raw { margin: 6px 0 8px; padding: 8px 10px; border-radius: 8px; background: var(--secondary-background-color); font-size: 12px; line-height: 1.5; white-space: pre-wrap; word-break: break-all; }
        .log-actions { display: flex; flex-wrap: wrap; gap: 6px; }
        .log-actions button { padding: 6px 10px; font-size: 12px; }
        .badge { display: inline-block; padding: 2px 7px; border-radius: 999px; background: var(--secondary-background-color); color: var(--secondary-text-color); font-size: 11px; }
        .overlay {
          position: fixed; inset: 0; z-index: 120;
          display: flex; align-items: flex-end; justify-content: center;
          background: rgb(0 0 0 / 45%);
        }
        .sheet {
          box-sizing: border-box; width: 100%; max-width: 620px; max-height: 90vh;
          overflow-y: auto; -webkit-overflow-scrolling: touch;
          background: var(--card-background-color); color: var(--primary-text-color);
          border-radius: 16px 16px 0 0; padding: 18px 16px calc(18px + env(safe-area-inset-bottom)); box-shadow: 0 -4px 24px rgb(0 0 0 / 24%);
        }
        .sheet-head { display: flex; gap: 12px; justify-content: space-between; align-items: flex-start; }
        .sheet-head h2 { font-size: 18px; font-weight: 500; margin: 0; }
        .sheet-sub { color: var(--secondary-text-color); font-size: 13px; margin-top: 4px; }
        .sheet-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 18px; }
        .sheet-actions .grow { flex: 1 1 auto; }
        .danger-box { width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--error-color); background: var(--secondary-background-color); font-size: 13px; }
        .danger-box div { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
        .segmented { display: inline-flex; gap: 4px; padding: 3px; border-radius: 8px; background: var(--secondary-background-color); margin: 6px 0 -4px; }
        .segmented button { border: 0; background: transparent; padding: 7px 14px; border-radius: 6px; color: var(--secondary-text-color); }
        .segmented button.active { background: var(--card-background-color); color: var(--primary-text-color); font-weight: 500; }
        .preview { margin: 4px 0 8px; }
        .preview-card { display: grid; gap: 3px; padding: 10px 12px; border-radius: 8px; background: var(--secondary-background-color); font-size: 13px; }
        .preview-card div { display: flex; gap: 10px; justify-content: space-between; align-items: baseline; }
        .preview-card small { color: var(--secondary-text-color); font-size: 12px; }
        .benefit-box { margin: 12px 0 4px; padding: 12px; border: 1px solid var(--divider-color); border-radius: 10px; background: var(--secondary-background-color); }
        .benefit-state { display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: baseline; font-size: 13px; margin-bottom: 4px; }
        .benefit-state strong { font-weight: 600; }
        .benefit-state button { padding: 4px 10px; font-size: 12px; }
        .benefit-box .field { margin: 8px 0; }
        .benefit-box .actions { margin-top: 6px; }
        .benefit-box .hint { margin: 8px 0 0; font-size: 12px; }
        .preview-note { color: var(--secondary-text-color); font-size: 12px; line-height: 1.5; padding: 4px 0; }
        .preview-note.error { color: var(--error-color); }
        @media (min-width: 761px) {
          .overlay { align-items: center; padding: 24px; }
          .sheet { border-radius: 16px; }
        }
        @media (max-width: 760px) {
          .wrap { padding: 16px 10px 48px; }
          .scroll-hint { display: block; }
          .field > span { width: 100%; }
          .field input, .field select { flex: 1 1 100%; }
        }
      </style>
      <div class="wrap">
        <h1>카드 혜택 거래</h1>
        ${this._tabs("transactions")}
        <div class="toolbar">
          <select id="card">${options}</select>
          <div class="month-nav">
            <button id="month-prev" title="이전 달"${older ? "" : " disabled"}>◀</button>
            <strong id="month-label">${escapeHtml(this._monthLabel())}</strong>
            <button id="month-next" title="다음 달"${newer ? "" : " disabled"}>▶</button>
          </div>
          <button class="primary" id="add-transaction">+ 누락 거래 추가</button>
          <button id="refresh">새로고침</button>
        </div>
        <p class="hint">행을 눌러 채널·태그·카테고리를 바꾸거나 삭제합니다. 카테고리를 바꾸면 같은 가맹점 거래에 함께 적용되고, 그 가맹점은 이후 알림에서도 그 카테고리로 분류됩니다.${
          shared
            ? " 한도 공유 그룹의 거래는 카드 열에서 어느 카드로 결제했는지 보여줍니다."
            : ""
        }</p>
        <div class="filters">
          <input id="search" type="search" value="${escapeHtml(
            this._search
          )}" placeholder="가맹점 검색" aria-label="가맹점 검색">
          <label class="chip${this._onlyUncategorized ? " on" : ""}"><input type="checkbox" id="only-uncategorized"${
            this._onlyUncategorized ? " checked" : ""
          }>미분류만</label>
          <label class="chip${this._onlyZero ? " on" : ""}"><input type="checkbox" id="only-zero"${
            this._onlyZero ? " checked" : ""
          }>혜택 0원만</label>
        </div>
        <div class="status" id="tx-summary">${escapeHtml(
          this._renderFilterSummary(rows.length)
        )}</div>
        <div class="status">${escapeHtml(this._status)}</div>
        ${
          this._cards.length
            ? `<div class="scroll-hint">좌우로 밀어 모든 열을 볼 수 있습니다.</div>
               <div class="table-wrap"><table><thead><tr><th>일시</th>${
                 shared ? "<th>카드</th>" : ""
               }<th>가맹점</th><th class="amount">금액</th><th class="amount">혜택적용금액</th><th class="amount">혜택</th><th>카테고리</th><th>태그</th></tr></thead>
               <tbody id="tx-body">${
                 rows.length
                   ? rows.map((tx) => this._renderRow(tx, shared)).join("")
                   : `<tr class="empty-row"><td colspan="${
                       shared ? 8 : 7
                     }">${this._monthLabel()}에 저장된 거래가 없습니다. “+ 누락 거래 추가”로 알림을 붙여넣거나 직접 입력하세요.</td></tr>`
               }</tbody></table></div>`
            : '<div class="empty">설정된 카드가 없습니다. 통합에서 카드를 먼저 추가하세요.</div>'
        }
        ${
          this._cards.length
            ? `<details class="diag" id="diagnostics"${
                this._logsOpen ? " open" : ""
              }>
                <summary><span>진단 · 인식 실패 알림</span><small id="diag-count">${
                  this._logs ? `${this._logs.length}건` : ""
                }</small></summary>
                <div class="diag-body">
                  <p class="hint">카드 문자를 읽지 못해 저장되지 않은 최근 알림입니다. 원문 그대로 거래를 추가하거나, 템플릿이 읽는지 시험해 보세요.</p>
                  <div class="diag-actions">
                    <button id="diag-refresh">로그 새로고침</button>
                    <button id="diag-clear" class="danger">로그 비우기</button>
                  </div>
                  <div id="diag-list">${this._renderLogList()}</div>
                </div>
              </details>`
            : ""
        }
        ${this._selected ? this._renderEditorModal(this._selected) : ""}
        ${this._adding ? this._renderAddModal() : ""}
      </div>
    `;

    this._attachTransactionsEvents();
  }

  _attachTransactionsEvents() {
    const root = this.shadowRoot;
    const cardSelect = root.getElementById("card");
    if (cardSelect) {
      cardSelect.addEventListener("change", async (event) => {
        this._card = this._leader(event.target.value);
        this._status = "";
        this._selected = null;
        this._adding = null;
        this._logs = null;
        this._month = "";
        await this._loadTransactions();
      });
    }

    const refresh = root.getElementById("refresh");
    if (refresh) {
      refresh.addEventListener("click", async () => {
        this._status = "";
        await this._loadTransactions();
      });
    }

    const prev = root.getElementById("month-prev");
    if (prev) {
      prev.addEventListener("click", () => this._monthStep(1));
    }
    const next = root.getElementById("month-next");
    if (next) {
      next.addEventListener("click", () => this._monthStep(-1));
    }

    const add = root.getElementById("add-transaction");
    if (add) {
      add.addEventListener("click", () => this._openAdd("paste"));
    }

    const search = root.getElementById("search");
    if (search) {
      search.addEventListener("input", (event) => {
        this._search = event.target.value;
        this._renderRows();
      });
    }

    const onlyUncat = root.getElementById("only-uncategorized");
    if (onlyUncat) {
      onlyUncat.addEventListener("change", (event) => {
        this._onlyUncategorized = event.target.checked;
        const chip = event.target.closest("label.chip");
        if (chip) chip.classList.toggle("on", this._onlyUncategorized);
        this._renderRows();
      });
    }

    const onlyZero = root.getElementById("only-zero");
    if (onlyZero) {
      onlyZero.addEventListener("change", (event) => {
        this._onlyZero = event.target.checked;
        const chip = event.target.closest("label.chip");
        if (chip) chip.classList.toggle("on", this._onlyZero);
        this._renderRows();
      });
    }

    const table = root.querySelector(".table-wrap");
    if (table) {
      table.addEventListener("click", (event) => {
        const row = event.target.closest("tr[data-id]");
        if (!row) return;
        this._selected =
          this._transactions.find((tx) => tx.id === row.dataset.id) || null;
        this._confirmDelete = false;
        this._status = "";
        this._render();
      });
    }

    const diag = root.getElementById("diagnostics");
    if (diag) {
      diag.addEventListener("toggle", () => {
        this._logsOpen = diag.open;
        if (diag.open && this._logs === null) this._loadLogs();
      });
    }

    const diagRefresh = root.getElementById("diag-refresh");
    if (diagRefresh) {
      diagRefresh.addEventListener("click", () => this._loadLogs());
    }

    const diagClear = root.getElementById("diag-clear");
    if (diagClear) {
      diagClear.addEventListener("click", () => this._clearLogs());
    }

    const diagList = root.getElementById("diag-list");
    if (diagList) {
      diagList.addEventListener("click", (event) => {
        const addButton = event.target.closest("[data-log-add]");
        if (addButton) {
          this._addFromLog(addButton.dataset.logAdd);
          return;
        }
        const testButton = event.target.closest("[data-log-test]");
        if (testButton) {
          this._testLogTemplate(testButton.dataset.logTest);
        }
      });
    }

    this._attachEditorEvents();
    this._attachAddEvents();
    this._attachTabs();
  }

  _attachEditorEvents() {
    const root = this.shadowRoot;
    if (!this._selected) return;
    const save = root.getElementById("save");
    if (save) {
      save.addEventListener("click", async () => {
        await this._save();
      });
    }
    const cancel = root.getElementById("cancel");
    if (cancel) {
      cancel.addEventListener("click", () => {
        this._selected = null;
        this._confirmDelete = false;
        this._status = "";
        this._render();
      });
    }
    const close = root.getElementById("editor-close");
    if (close) {
      close.addEventListener("click", () => {
        this._selected = null;
        this._confirmDelete = false;
        this._render();
      });
    }
    const overlay = root.getElementById("editor-overlay");
    if (overlay) {
      overlay.addEventListener("click", (event) => {
        if (event.target !== overlay) return;
        this._selected = null;
        this._confirmDelete = false;
        this._render();
      });
    }
    const remove = root.getElementById("delete");
    if (remove) {
      remove.addEventListener("click", () => {
        this._confirmDelete = true;
        this._render();
      });
    }
    const confirm = root.getElementById("delete-confirm");
    if (confirm) {
      confirm.addEventListener("click", () => this._deleteTransaction());
    }
    const confirmBenefit = root.getElementById("confirm-benefit");
    if (confirmBenefit) {
      confirmBenefit.addEventListener("click", () =>
        this._confirmBenefit("from-benefit")
      );
    }
    const confirmKrw = root.getElementById("confirm-krw");
    if (confirmKrw) {
      confirmKrw.addEventListener("click", () =>
        this._confirmBenefit("from-krw")
      );
    }
    const resetBenefit = root.getElementById("reset-benefit");
    if (resetBenefit) {
      resetBenefit.addEventListener("click", () => this._confirmBenefit("reset"));
    }
    this._attachBenefitPreview();
  }

  _attachBenefitPreview() {
    const root = this.shadowRoot;
    const rate = Number(this._selected?.applied_rate || 0);
    const krwInput = root.getElementById("edit-krw-amount");
    const benefitInput = root.getElementById("edit-confirmed-benefit");
    const krwPreview = root.getElementById("edit-krw-preview");
    const benefitPreview = root.getElementById("edit-benefit-preview");

    const showKrwPreview = () => {
      if (!krwInput || !krwPreview) return;
      const charge = Number(krwInput.value || 0);
      krwPreview.textContent = charge > 0
        ? rate > 0
          ? this._won(benefitFromCharge(charge, rate))
          : "적용 할인율 없음"
        : "-";
    };
    const showBenefitPreview = (reflect) => {
      if (!benefitInput || !benefitPreview) return;
      const benefit = Number(benefitInput.value || 0);
      if (benefit <= 0 || rate <= 0) {
        benefitPreview.textContent = rate > 0 ? "-" : "적용 할인율 없음";
        return;
      }
      const charge = chargeFromBenefit(benefit, rate);
      benefitPreview.textContent = this._won(charge);
      // Editing the benefit previews the charge in the field that will be
      // saved, so confirming and saving agree on the same number.
      if (reflect && krwInput) {
        krwInput.value = String(charge);
        showKrwPreview();
      }
    };

    showKrwPreview();
    showBenefitPreview(false);
    if (krwInput) krwInput.addEventListener("input", showKrwPreview);
    if (benefitInput) {
      benefitInput.addEventListener("input", () => showBenefitPreview(true));
    }
  }

  async _confirmBenefit(mode) {
    if (!this._selected) return;
    const root = this.shadowRoot;
    const payload = {
      type: "card_benefit/update_transaction",
      card: this._selected.card_slug || this._card,
      transaction_id: this._selected.id,
    };

    if (mode === "from-krw") {
      const charge = Number(root.getElementById("edit-krw-amount")?.value || 0);
      if (!(charge > 0)) {
        this._status = "청구 원화 금액을 입력하세요.";
        this._render();
        return;
      }
      payload.krw_amount = charge;
      payload.confirm_benefit_from_krw = true;
    } else if (mode === "from-benefit") {
      const benefit = Number(
        root.getElementById("edit-confirmed-benefit")?.value || 0
      );
      if (!(benefit > 0)) {
        this._status = "실제 받은 혜택 금액을 입력하세요.";
        this._render();
        return;
      }
      payload.confirmed_benefit = benefit;
      payload.recalculate_krw = true;
    } else {
      payload.reset_benefit_confirmation = true;
    }

    try {
      const result = (await this._ws(payload)) || {};
      if (result.warning) {
        this._status = result.warning;
      } else if (mode === "from-krw") {
        this._status = `사용금액 ${this._won(
          result.krw_amount
        )} 기준으로 혜택 ${this._won(result.confirmed_benefit)}을 확정했습니다.`;
      } else if (mode === "from-benefit") {
        this._status = `혜택 ${this._won(
          result.confirmed_benefit
        )}으로 사용금액 ${this._won(result.krw_amount)}을 역계산했습니다.`;
      } else {
        this._status = "혜택 확정을 해제했습니다. 예측 혜택으로 돌아갑니다.";
      }
    } catch (err) {
      this._status = `확정 실패: ${err.message || err}`;
    }
    await this._loadTransactions();
  }

  _renderEditorModal(tx) {
    const channel = this._channel(tx);
    const flags = new Set(this._flags(tx));
    const categories = new Set(tx.categories || []);
    const cardName = tx.card_name || this._cardName(tx.card_slug || this._card);
    const shared = Boolean(this._group(this._card)?.shared);

    const channelOptions = Object.entries(CHANNEL_LABELS)
      .map(
        ([value, label]) =>
          `<option value="${value}"${
            value === channel ? " selected" : ""
          }>${label}</option>`
      )
      .join("");

    const flagInputs = Object.entries(FLAG_LABELS)
      .map(
        ([value, label]) =>
          `<label class="check"><input type="checkbox" data-flag="${value}"${
            flags.has(value) ? " checked" : ""
          }>${label}</label>`
      )
      .join("");

    const categoryInputs = this._sortedCategories()
      .map(
        (category) =>
          `<label class="check"><input type="checkbox" data-category="${escapeHtml(
            category.id
          )}"${
            categories.has(category.id) ? " checked" : ""
          }>${escapeHtml(category.name)}</label>`
      )
      .join("");

    const deleteBlock = this._confirmDelete
      ? `<div class="danger-box">
          이 거래를 원장에서 삭제할까요? 되돌릴 수 없습니다.
          <div>
            <button class="danger" id="delete-confirm">삭제 확정</button>
            <button id="delete-cancel">취소</button>
          </div>
        </div>`
      : `<button class="danger" id="delete">삭제</button>`;

    const foreign = (tx.currency || "KRW") !== "KRW";
    const appliedRate = Number(tx.applied_rate || 0);
    const confirmedBenefit =
      tx.confirmed_benefit === null || tx.confirmed_benefit === undefined
        ? null
        : Number(tx.confirmed_benefit);
    const benefitState =
      confirmedBenefit === null
        ? `예측 ${this._won(tx.benefit)}`
        : `확정 ${this._won(confirmedBenefit)}`;
    // A foreign charge is an estimate until the card app shows what was
    // billed. Either side can be entered: the charge confirms the benefit it
    // earns, and the real benefit derives the charge with the applied rate.
    const benefitBlock = foreign
      ? `<div class="benefit-box">
          <div class="benefit-state">
            <span>적용 할인율 <strong>${this._percent(
              appliedRate * 100
            )}</strong></span>
            <span id="edit-benefit-state">현재 ${escapeHtml(benefitState)}</span>
            ${
              confirmedBenefit === null
                ? ""
                : '<button type="button" id="reset-benefit">확정 해제</button>'
            }
          </div>
          <div class="field"><span>청구 원화 금액</span><input type="number" inputmode="numeric" step="1" id="edit-krw-amount" value="${escapeHtml(
            Number(tx.krw_amount || 0) || ""
          )}" placeholder="카드사 앱의 청구 금액"></div>
          <div class="preview-card"><div><span>이 금액의 예상 혜택</span><strong id="edit-krw-preview">-</strong></div></div>
          <div class="actions"><button type="button" id="confirm-krw">사용금액 확정 → 혜택 확정</button></div>
          <div class="field"><span>실제 받은 혜택</span><input type="number" inputmode="numeric" step="1" id="edit-confirmed-benefit" value="${escapeHtml(
            confirmedBenefit === null ? "" : confirmedBenefit
          )}" placeholder="카드사 앱의 혜택 금액"></div>
          <div class="preview-card"><div><span>역계산 사용금액</span><strong id="edit-benefit-preview">-</strong></div></div>
          <div class="actions"><button type="button" id="confirm-benefit">혜택 확정 → 사용금액 역계산</button></div>
          <p class="hint">청구 금액을 넣고 확정하면 그 금액의 예측 혜택이 확정되고, 실제 혜택을 넣고 확정하면 적용 할인율로 청구 금액을 역계산합니다. 확정한 거래는 환율이 바뀌어도 혜택이 흔들리지 않습니다.</p>
        </div>`
      : "";
    const amountField = foreign
      ? ""
      : `<div class="field"><span>금액</span><input type="number" inputmode="decimal" step="any" id="edit-amount" value="${escapeHtml(
          Number(tx.amount || 0) || ""
        )}"></div>`;

    return `
      <div class="overlay" id="editor-overlay">
        <div class="sheet" role="dialog" aria-modal="true" aria-label="거래 편집">
          <div class="sheet-head">
            <div>
              <h2>${escapeHtml(tx.merchant)}</h2>
              <div class="sheet-sub">${
                shared ? `${escapeHtml(cardName)} · ` : ""
              }${escapeHtml(formatTime(tx.occurred_at))} · ${this._amount(
                tx
              )} · 혜택 ${this._won(tx.benefit)}${
                confirmedBenefit === null ? "" : " (확정)"
              }</div>
            </div>
            <button class="icon" id="editor-close" aria-label="닫기">×</button>
          </div>
          ${this._exchangeNote(tx)}
          ${benefitBlock}
          ${amountField}
          <div class="field"><span>채널</span><select id="channel">${channelOptions}</select></div>
          <div class="field"><span>태그</span><div class="checks">${flagInputs}</div></div>
          <div class="field"><span>카테고리</span><div class="checks">${
            categoryInputs || '<span class="muted">카테고리가 없습니다.</span>'
          }</div></div>
          <div class="sheet-actions">
            <button class="primary grow" id="save">저장</button>
            <button id="cancel">취소</button>
            ${deleteBlock}
          </div>
        </div>
      </div>
    `;
  }

  _openAdd(mode = "paste", prefill = {}) {
    if (!this._cards.length) {
      this._status = "카드를 먼저 추가하세요.";
      this._render();
      return;
    }
    const members = (this._group(this._card)?.members || []).map(
      (member) => member.slug
    );
    const fallback =
      this._cards.find((card) => members.includes(card.slug)) || this._cards[0];
    this._adding = {
      mode,
      card: prefill.card || (fallback ? fallback.slug : this._card),
      message: prefill.message || "",
      posted_at: toLocalInput(prefill.posted_at),
      merchant: prefill.merchant || "",
      amount: prefill.amount || "",
      currency: prefill.currency || "",
      at: toLocalInput(new Date().toISOString()),
      channel: "offline",
      categories: [],
      flags: [],
      preview: null,
      previewStatus: "",
      status: "",
      busy: false,
    };
    this._status = "";
    this._render();
  }

  _closeAdd() {
    this._adding = null;
    this._render();
  }

  _renderAddModal() {
    const adding = this._adding;
    const cardOptions = this._cards
      .map((card) => {
        const tag = this._cardTag(card.slug);
        return `<option value="${escapeHtml(card.slug)}"${
          card.slug === adding.card ? " selected" : ""
        }>${escapeHtml(card.name)}${tag ? ` (${escapeHtml(tag)})` : ""}</option>`;
      })
      .join("");
    const modeButtons = [
      ["paste", "알림 원문"],
      ["manual", "직접 입력"],
    ]
      .map(
        ([value, label]) =>
          `<button type="button" class="seg${
            adding.mode === value ? " active" : ""
          }" data-add-mode="${value}">${label}</button>`
      )
      .join("");
    const channelOptions = Object.entries(CHANNEL_LABELS)
      .map(
        ([value, label]) =>
          `<option value="${value}"${
            value === adding.channel ? " selected" : ""
          }>${label}</option>`
      )
      .join("");
    const flagInputs = Object.entries(FLAG_LABELS)
      .map(
        ([value, label]) =>
          `<label class="check"><input type="checkbox" data-add-flag="${value}"${
            adding.flags.includes(value) ? " checked" : ""
          }>${label}</label>`
      )
      .join("");
    const categoryInputs = this._sortedCategories()
      .map(
        (category) =>
          `<label class="check"><input type="checkbox" data-add-category="${escapeHtml(
            category.id
          )}"${
            adding.categories.includes(category.id) ? " checked" : ""
          }>${escapeHtml(category.name)}</label>`
      )
      .join("");

    const pasteBody = `
      <div class="field"><span>카드</span><select id="add-card">${cardOptions}</select></div>
      <div class="field column"><span>알림 원문</span><textarea id="add-message" rows="4" placeholder="신한카드(0330)승인 김*욱 8,700원(일시불) 12/03 16:28 서울아동병원 누적585,154원">${escapeHtml(
        adding.message
      )}</textarea></div>
      <div class="field"><span>알림 시각</span><input type="datetime-local" id="add-posted" value="${escapeHtml(
        adding.posted_at
      )}"></div>
      <div class="actions"><button type="button" id="add-preview-btn">파싱 미리보기</button></div>
      <div class="preview" id="add-preview">${this._renderPreviewHtml()}</div>
    `;

    const manualBody = `
      <div class="field"><span>카드</span><select id="add-card">${cardOptions}</select></div>
      <div class="field"><span>가맹점</span><input type="text" id="add-merchant" value="${escapeHtml(
        adding.merchant
      )}" placeholder="가맹점 이름"></div>
      <div class="field"><span>금액</span><input type="number" inputmode="decimal" step="any" id="add-amount" value="${escapeHtml(
        adding.amount
      )}" placeholder="금액"></div>
      <div class="field"><span>통화</span><input type="text" id="add-currency" maxlength="3" value="${escapeHtml(
        adding.currency || ""
      )}" placeholder="KRW (해외면 USD)"></div>
      <div class="field"><span>일시</span><input type="datetime-local" id="add-at" value="${escapeHtml(
        adding.at
      )}"></div>
      <div class="field"><span>채널</span><select id="add-channel">${channelOptions}</select></div>
      <div class="field"><span>태그</span><div class="checks">${flagInputs}</div></div>
      <div class="field"><span>카테고리</span><div class="checks">${
        categoryInputs || '<span class="muted">카테고리가 없습니다.</span>'
      }</div></div>
      <p class="hint">카테고리를 비우면 가맹점 이름으로 자동 분류합니다. 추가한 가맹점은 이후 알림에서도 같은 카테고리로 분류됩니다.</p>
    `;

    return `
      <div class="overlay" id="add-overlay">
        <div class="sheet" role="dialog" aria-modal="true" aria-label="누락 거래 추가">
          <div class="sheet-head">
            <div>
              <h2>누락 거래 추가</h2>
              <div class="sheet-sub">알림을 못 받았거나 인식되지 않은 결제를 원장에 넣습니다.</div>
            </div>
            <button class="icon" id="add-close" aria-label="닫기">×</button>
          </div>
          <div class="segmented">${modeButtons}</div>
          ${adding.mode === "paste" ? pasteBody : manualBody}
          <div class="status" id="add-status">${escapeHtml(adding.status)}</div>
          <div class="sheet-actions">
            <button class="primary grow" id="add-save"${
              adding.busy ? " disabled" : ""
            }>저장</button>
            <button id="add-close-bottom">취소</button>
          </div>
        </div>
      </div>
    `;
  }

  _attachAddEvents() {
    const root = this.shadowRoot;
    const overlay = root.getElementById("add-overlay");
    if (!overlay) return;
    overlay.addEventListener("click", (event) => {
      if (event.target === overlay) this._closeAdd();
    });
    root.querySelectorAll("[data-add-mode]").forEach((button) => {
      button.addEventListener("click", () => {
        if (!this._adding) return;
        this._syncAddingFromDom();
        this._adding.mode = button.dataset.addMode;
        this._adding.status = "";
        this._render();
      });
    });

    const bind = (id, field, event = "input") => {
      const element = root.getElementById(id);
      if (!element) return;
      element.addEventListener(event, (change) => {
        if (!this._adding) return;
        this._adding[field] = change.target.value;
      });
    };
    // Editing the text invalidates the preview, so it is cleared at once.
    const messageInput = root.getElementById("add-message");
    if (messageInput) {
      messageInput.addEventListener("input", (change) => {
        if (!this._adding) return;
        this._adding.message = change.target.value;
        this._adding.preview = null;
        this._adding.previewStatus = "";
        this._renderAddPreview();
      });
    }
    bind("add-posted", "posted_at");
    bind("add-merchant", "merchant");
    bind("add-amount", "amount");
    bind("add-currency", "currency");
    bind("add-at", "at");
    bind("add-card", "card", "change");
    bind("add-channel", "channel", "change");

    root.querySelectorAll("[data-add-flag]").forEach((element) => {
      element.addEventListener("change", () => this._syncAddingFromDom());
    });
    root.querySelectorAll("[data-add-category]").forEach((element) => {
      element.addEventListener("change", () => this._syncAddingFromDom());
    });

    const preview = root.getElementById("add-preview-btn");
    if (preview) {
      preview.addEventListener("click", () => this._previewMessage());
    }
    const save = root.getElementById("add-save");
    if (save) {
      save.addEventListener("click", () => {
        if (!this._adding) return;
        if (this._adding.mode === "paste") this._savePastedMessage();
        else this._saveManualEntry();
      });
    }
    for (const id of ["add-close", "add-close-bottom"]) {
      const close = root.getElementById(id);
      if (close) close.addEventListener("click", () => this._closeAdd());
    }
  }

  _syncAddingFromDom() {
    if (!this._adding) return;
    const root = this.shadowRoot;
    const value = (id) => {
      const element = root.getElementById(id);
      return element ? element.value : undefined;
    };
    for (const [id, field] of [
      ["add-card", "card"],
      ["add-message", "message"],
      ["add-posted", "posted_at"],
      ["add-merchant", "merchant"],
      ["add-amount", "amount"],
      ["add-currency", "currency"],
      ["add-at", "at"],
      ["add-channel", "channel"],
    ]) {
      const next = value(id);
      if (next !== undefined) this._adding[field] = next;
    }
    this._adding.flags = Array.from(
      root.querySelectorAll("[data-add-flag]:checked")
    ).map((element) => element.dataset.addFlag);
    this._adding.categories = Array.from(
      root.querySelectorAll("[data-add-category]:checked")
    ).map((element) => element.dataset.addCategory);
  }

  _renderPreviewHtml() {
    const adding = this._adding;
    if (!adding) return "";
    if (adding.previewStatus) {
      return `<div class="preview-note">${escapeHtml(
        adding.previewStatus
      )}</div>`;
    }
    const preview = adding.preview;
    if (!preview) return "";
    const parsed = preview.parsed || {};
    if (!preview.ok) {
      const reason =
        parsed.error === "no_match"
          ? "카드 문자 형식을 읽지 못했습니다. 직접 입력 모드로 옮기거나 규칙 탭에서 정규식을 고쳐 보세요."
          : `인식 실패 (${parsed.error || "원인 미상"})`;
      return `<div class="preview-note error">${escapeHtml(reason)}</div>`;
    }
    const quote = preview.quote || null;
    const categories =
      sortCategories(
        (parsed.categories || []).map((category) => this._categoryName(category))
      ).join(", ") || "미분류";
    let benefit = "예상 혜택 없음";
    if (quote) {
      benefit = quote.eligible
        ? `예상 혜택 ${this._won(quote.discount)}${
            quote.area_name ? ` · ${escapeHtml(quote.area_name)}` : ""
          }${quote.plan_day ? " · 플랜데이 2배" : ""}`
        : escapeHtml(quote.reason || "예상 혜택 없음");
    }
    const amountText = parsed.foreign && parsed.krw_amount
      ? `${Number(parsed.amount || 0).toLocaleString("ko-KR")} ${escapeHtml(
          parsed.currency || ""
        )} · ${this._won(parsed.krw_amount)}`
      : this._won(parsed.amount);
    return `<div class="preview-card">
      <div><strong>${escapeHtml(parsed.merchant || "-")}</strong><span>${amountText}</span></div>
      <small>${escapeHtml(formatTime(parsed.occurred_at))} · ${escapeHtml(
        categories
      )}</small>
      <small>${benefit}</small>
    </div>`;
  }

  _renderAddPreview() {
    const element = this.shadowRoot.getElementById("add-preview");
    if (element) element.innerHTML = this._renderPreviewHtml();
  }

  _renderAddStatus() {
    if (!this._adding) return;
    const element = this.shadowRoot.getElementById("add-status");
    if (element) element.textContent = this._adding.status;
    const save = this.shadowRoot.getElementById("add-save");
    if (save) save.disabled = Boolean(this._adding.busy);
  }

  async _previewMessage() {
    this._syncAddingFromDom();
    const adding = this._adding;
    if (!adding) return;
    const message = String(adding.message || "").trim();
    if (!message) {
      adding.previewStatus = "알림 원문을 붙여넣으세요.";
      this._renderAddPreview();
      return;
    }
    adding.previewStatus = "파싱 중...";
    this._renderAddPreview();
    try {
      const data = await this._ws({
        type: "card_benefit/preview_message",
        card: adding.card,
        message,
        ...(adding.posted_at
          ? { posted_at: fromLocalInput(adding.posted_at) }
          : {}),
      });
      adding.preview = data;
      adding.previewStatus = "";
    } catch (err) {
      adding.preview = null;
      adding.previewStatus = `미리보기 실패: ${err.message || err}`;
    }
    this._renderAddPreview();
  }

  async _savePastedMessage() {
    this._syncAddingFromDom();
    const adding = this._adding;
    if (!adding) return;
    const message = String(adding.message || "").trim();
    if (!message) {
      adding.status = "알림 원문을 붙여넣으세요.";
      this._renderAddStatus();
      return;
    }
    adding.busy = true;
    adding.status = "저장 중...";
    this._renderAddStatus();
    try {
      const data = await this._ws({
        type: "card_benefit/parse_message",
        card: adding.card,
        message,
        ...(adding.posted_at
          ? { posted_at: fromLocalInput(adding.posted_at) }
          : {}),
        save: true,
      });
      if (!data.saved) {
        adding.busy = false;
        adding.status =
          data.error === "no_match"
            ? "이 원문을 읽지 못해 저장하지 않았습니다. 직접 입력 모드로 추가하거나 규칙을 확인하세요."
            : `저장하지 못했습니다: ${data.error || "인식 실패"}`;
        this._renderAddStatus();
        return;
      }
      const name = this._cardName(adding.card);
      this._adding = null;
      await this._reloadAfterChange(
        `${name}에 ${data.merchant || "거래"} ${this._won(data.amount)}을 추가했습니다.`
      );
    } catch (err) {
      adding.busy = false;
      adding.status = `저장 실패: ${err.message || err}`;
      this._renderAddStatus();
    }
  }

  async _saveManualEntry() {
    this._syncAddingFromDom();
    const adding = this._adding;
    if (!adding) return;
    const merchant = String(adding.merchant || "").trim();
    const amount = Number(String(adding.amount || "").replace(/,/g, ""));
    if (!merchant) {
      adding.status = "가맹점을 입력하세요.";
      this._renderAddStatus();
      return;
    }
    if (!Number.isFinite(amount) || amount <= 0) {
      adding.status = "금액을 0보다 크게 입력하세요.";
      this._renderAddStatus();
      return;
    }
    adding.busy = true;
    adding.status = "저장 중...";
    this._renderAddStatus();
    try {
      await this._ws({
        type: "card_benefit/add_transaction",
        card: adding.card,
        merchant,
        amount,
        ...(adding.at ? { at: fromLocalInput(adding.at) } : {}),
        channel: adding.channel || "offline",
        tags: adding.flags || [],
        categories: adding.categories || [],
        ...(String(adding.currency || "").trim()
          ? { currency: String(adding.currency).trim().toUpperCase() }
          : {}),
      });
      const name = this._cardName(adding.card);
      const code = String(adding.currency || "").trim().toUpperCase();
      const label = code
        ? `${amount.toLocaleString("ko-KR")} ${code}`
        : this._won(amount);
      this._adding = null;
      await this._reloadAfterChange(
        `${name}에 ${merchant} ${label}을 추가했습니다.`
      );
    } catch (err) {
      adding.busy = false;
      adding.status = `저장 실패: ${err.message || err}`;
      this._renderAddStatus();
    }
  }

  async _deleteTransaction() {
    const tx = this._selected;
    if (!tx) return;
    try {
      await this._ws({
        type: "card_benefit/remove_transaction",
        card: tx.card_slug || this._card,
        transaction_id: tx.id,
      });
      const name = tx.merchant;
      this._selected = null;
      this._confirmDelete = false;
      await this._reloadAfterChange(`${name} 거래를 삭제했습니다.`);
    } catch (err) {
      this._status = `삭제 실패: ${err.message || err}`;
      this._render();
    }
  }

  async _reloadAfterChange(status) {
    this._status = status;
    await this._loadTransactions();
    await this._refreshOverviewQuiet();
    this._render();
  }

  async _loadLogs() {
    if (!this._card) return;
    this._logsStatus = "로그를 불러오는 중...";
    this._renderDiagnosticsBody();
    try {
      const data = await this._ws({
        type: "card_benefit/unparsed_logs",
        card: this._card,
      });
      this._logs = data.logs || [];
      this._logsStatus = this._logs.length
        ? ""
        : "최근에 인식하지 못한 알림이 없습니다.";
    } catch (err) {
      this._logs = null;
      this._logsStatus = `로그 불러오기 실패: ${err.message || err}`;
    }
    this._renderDiagnosticsBody();
  }

  async _clearLogs() {
    try {
      await this._ws({
        type: "card_benefit/clear_unparsed_logs",
        card: this._card,
      });
      this._logs = [];
      this._testResults = {};
      this._logsStatus = "로그를 비웠습니다.";
    } catch (err) {
      this._logsStatus = `비우기 실패: ${err.message || err}`;
    }
    this._renderDiagnosticsBody();
  }

  _renderLogList() {
    if (this._logsStatus) {
      return `<div class="preview-note">${escapeHtml(this._logsStatus)}</div>`;
    }
    if (!this._logs) return "";
    if (!this._logs.length) {
      return `<div class="empty small">최근에 인식하지 못한 알림이 없습니다.</div>`;
    }
    return this._logs
      .map((log) => {
        const when = formatTime(log.posted_at || log.recorded_at);
        const reason = log.reason === "parse_error" ? "파싱 오류" : "인식 실패";
        const cardName =
          log.card_name || (log.card ? this._cardName(log.card) : "카드 미확인");
        const test = this._testResults[log.id];
        return `<div class="log-row">
          <div class="log-head"><span class="badge">${reason}</span><strong>${escapeHtml(
            cardName
          )}</strong><small>${escapeHtml(when)}</small></div>
          <div class="log-raw">${escapeHtml(log.raw)}</div>
          <div class="log-actions">
            <button data-log-add="${escapeHtml(log.id)}">원문으로 추가</button>
            <button data-log-test="${escapeHtml(log.id)}">템플릿 테스트</button>
          </div>
          ${
            test
              ? `<div class="preview-note${test.error ? " error" : ""}">${escapeHtml(
                  test.text
                )}</div>`
              : ""
          }
        </div>`;
      })
      .join("");
  }

  _renderDiagnosticsBody() {
    const list = this.shadowRoot.getElementById("diag-list");
    if (list) list.innerHTML = this._renderLogList();
    const count = this.shadowRoot.getElementById("diag-count");
    if (count) count.textContent = this._logs ? `${this._logs.length}건` : "";
  }

  _addFromLog(id) {
    const log = (this._logs || []).find((item) => item.id === id);
    if (!log) return;
    this._openAdd("paste", {
      card: log.card || this._card,
      message: log.raw,
      posted_at: log.posted_at,
    });
  }

  async _testLogTemplate(id) {
    const log = (this._logs || []).find((item) => item.id === id);
    if (!log) return;
    this._testResults[id] = { text: "템플릿을 시험하는 중..." };
    this._renderDiagnosticsBody();
    try {
      const response = await this._hass.callService(
        "card_benefit",
        "test_template",
        { card: log.card || this._card, message: log.raw },
        undefined,
        false
      );
      const parsed = (response && response.parsed) || {};
      if (parsed.matched) {
        this._testResults[id] = {
          text: `정규식 일치 · ${parsed.merchant || "가맹점 없음"} ${this._won(
            parsed.amount
          )}${parsed.error ? ` (${parsed.error})` : ""}`,
        };
      } else {
        this._testResults[id] = {
          text: `일치하지 않음 (${parsed.error || "no_match"})`,
          error: true,
        };
      }
    } catch (err) {
      this._testResults[id] = {
        text: `테스트 실패: ${err.message || err}`,
        error: true,
      };
    }
    this._renderDiagnosticsBody();
  }

  _quoteResultHtml() {
    if (this._quoteStatus) {
      return `<div class="preview-note">${escapeHtml(this._quoteStatus)}</div>`;
    }
    const quote = this._quoteResult;
    if (!quote) return "";
    if (!quote.eligible) {
      return `<div class="quote-line"><strong>${this._won(
        quote.discount
      )}</strong><span>${escapeHtml(
        quote.reason || "예상 혜택 없음"
      )}</span></div>`;
    }
    const parts = [];
    if (quote.area_name) {
      parts.push(
        `${escapeHtml(quote.area_name)} ${this._percent(
          Number(quote.rate || 0) * 100
        )}`
      );
    }
    if (Number(quote.spendable || 0) > 0) {
      parts.push(`결제 후 이 영역 사용 가능 ${this._won(quote.spendable)}`);
    }
    if (Number(quote.won_amount || 0) > 0) {
      parts.push(
        `환산 ${this._won(quote.won_amount)}${
          Number(quote.fx_markup_pct) > 0
            ? ` (기준 ${this._won(quote.base_won_amount)} + ${this._percent(
                quote.fx_markup_pct
              )})`
            : ""
        }`
      );
    }
    if (quote.count_remaining !== null && quote.count_remaining !== undefined) {
      parts.push(`결제 후 남은 횟수 ${quote.count_remaining}회`);
    }
    parts.push(`결제 후 남은 한도 ${this._won(quote.remaining)}`);
    if (quote.plan_day) parts.push("플랜데이 2배 적용");
    return `<div class="quote-line"><strong>${this._won(
      quote.discount
    )}</strong><span>${parts.join(" · ")}</span></div>`;
  }

  _renderQuoteResult() {
    const element = this.shadowRoot.getElementById("quote-result");
    if (element) element.innerHTML = this._quoteResultHtml();
  }

  async _quote() {
    const root = this.shadowRoot;
    const merchant = String(
      root.getElementById("quote-merchant")?.value || ""
    ).trim();
    const amount = Number(root.getElementById("quote-amount")?.value || 0);
    const currency = String(
      root.getElementById("quote-currency")?.value || ""
    )
      .trim()
      .toUpperCase();
    const channel = root.getElementById("quote-channel")?.value || "";
    if (!this._card) return;
    if (!merchant) {
      this._quoteStatus = "가맹점을 입력하세요.";
      this._quoteResult = null;
      this._renderQuoteResult();
      return;
    }
    if (!Number.isFinite(amount) || amount <= 0) {
      this._quoteStatus = "금액을 입력하세요.";
      this._quoteResult = null;
      this._renderQuoteResult();
      return;
    }
    this._quoteStatus = "계산 중...";
    this._renderQuoteResult();
    try {
      this._quoteResult = await this._ws({
        type: "card_benefit/quote",
        card: this._card,
        merchant,
        amount,
        channel: channel || undefined,
        currency: currency || undefined,
        no_benefit: Boolean(root.getElementById("quote-no-benefit")?.checked),
        at: new Date().toISOString(),
      });
      this._quoteStatus = "";
    } catch (err) {
      this._quoteResult = null;
      this._quoteStatus = `조회 실패: ${err.message || err}`;
    }
    this._renderQuoteResult();
  }

  async _goTransactions({ uncategorized = false, logs = false } = {}) {
    this._tab = "transactions";
    this._status = "";
    this._selected = null;
    this._adding = null;
    this._search = "";
    this._onlyUncategorized = uncategorized;
    this._onlyZero = false;
    const key = String(this._currentOverview()?.period_key || "");
    this._month = /^\d{4}-\d{2}$/.test(key)
      ? key
      : this._currentMonth || "";
    if (logs) {
      this._logsOpen = true;
      this._logs = null;
      this._logsStatus = "";
    }
    await this._loadTransactions();
    if (logs) await this._loadLogs();
  }

  _cardOptions() {
    const groups = this._groups.length
      ? this._groups
      : this._cards.map((card) => ({
          slug: card.slug,
          group: card.group || "",
          shared: false,
          members: [card],
        }));
    const selected = this._leader(this._card);
    return groups
      .map(
        (group) =>
          `<option value="${escapeHtml(group.slug)}"${
            group.slug === selected ? " selected" : ""
          }>${escapeHtml(groupLabel(group))}</option>`
      )
      .join("");
  }

  _serviceName(serviceId) {
    const item = this._serviceDefs.find((entry) => entry.id === serviceId);
    return SERVICE_LABELS[serviceId] || (item ? item.name : serviceId);
  }

  _checkedGroup(values, options, kind, attrs = "", numeric = false, labeler = null) {
    const selected = new Set((values || []).map(String));
    return options
      .map((option) => {
        const value = typeof option === "string" ? option : String(option.id);
        const label =
          typeof option === "string"
            ? labeler
              ? labeler(value)
              : value
            : String(option.name || value);
        return `<label class="check"><input type="checkbox" data-kind="${kind}" ${attrs} data-value="${escapeHtml(
          value
        )}"${numeric ? ' data-numeric="1"' : ""}${
          selected.has(value) ? " checked" : ""
        }>${escapeHtml(label)}</label>`;
      })
      .join("");
  }

  async _loadRules() {
    this._card = this._leader(this._card);
    if (!this._card) {
      this._rules = null;
      this._rulesStatus = "카드를 먼저 추가하세요.";
      this._renderRules();
      return;
    }
    this._rules = null;
    this._rulesStatus = "규칙을 불러오는 중...";
    this._renderRules();
    try {
      const data = await this._ws({
        type: "card_benefit/rules",
        card: this._card,
      });
      this._rules = data.rules || null;
      this._serviceDefs = data.services || [];
      this._templates = data.templates || [];
      this._cardSettings = data.card || {};
      this._rulesStatus = "";
      this._renderRules();
    } catch (err) {
      this._rulesStatus = `규칙 불러오기 실패: ${err.message || err}`;
      this._renderRules();
    }
  }

  _renderRules() {
    if (!this._hass) return;
    const rules = this._rules;
    const tiers = rules && Array.isArray(rules.tiers) ? rules.tiers : [];
    const services = rules && Array.isArray(rules.services) ? rules.services : [];
    const exclusions =
      rules && Array.isArray(rules.exclusions) ? rules.exclusions : [];
    const overrides =
      rules && typeof rules.category_overrides === "object" &&
      rules.category_overrides
        ? rules.category_overrides
        : {};

    const serviceIds = Array.from(
      new Set([
        ...this._serviceDefs.map((service) => service.id),
        ...tiers.flatMap((tier) => Object.keys(tier.limits || {})),
      ])
    );

    const settings = this._cardSettings || {};
    const templateOptions = Array.from(
      new Map(
        [
          ...this._templates,
          {
            id: settings.template_id || "shinhan",
            name: settings.template_id || "shinhan",
          },
        ].map((template) => [template.id, template])
      ).values()
    );
    const templateSelect = templateOptions
      .map(
        (template) =>
          `<option value="${escapeHtml(template.id)}"${
            template.id === settings.template_id ? " selected" : ""
          }>${escapeHtml(template.name)} (${escapeHtml(template.id)})</option>`
      )
      .join("");
    const settingsSection = `<details class="section" open id="rule-recognition">
      <summary><span class="step">1</span>카드 인식·정규식</summary>
      <div class="section-body">
        <div class="grid">
          <label>템플릿<select data-kind="settings" data-field="template_id">${templateSelect}</select></label>
          <label class="wide">정규식 (비우면 선택한 템플릿 사용)<textarea rows="4" data-kind="settings" data-field="template">${escapeHtml(
            settings.template || ""
          )}</textarea></label>
          <label class="wide">탐지 문구 (쉼표 구분)<input type="text" value="${escapeHtml(
            (settings.detect_keywords || []).join(", ")
          )}" data-kind="settings" data-field="detect_keywords"></label>
          <label class="wide">제외 문구 (쉼표 구분)<input type="text" value="${escapeHtml(
            (settings.exclude_keywords || []).join(", ")
          )}" data-kind="settings" data-field="exclude_keywords"></label>
          <label>해외 환율 보정 (%)<input type="number" min="0" max="50" step="0.01" value="${escapeHtml(
            settings.fx_markup_pct ?? 2.18
          )}" data-kind="settings" data-field="fx_markup_pct"></label>
        </div>
        <p class="hint">사용자 정규식에는 <code>(?P&lt;amount&gt;...)</code>와 <code>(?P&lt;merchant&gt;...)</code> 이름 그룹이 꼭 필요합니다. JSON의 백슬래시는 이 입력란에 그대로 넣으세요.</p>
      </div>
    </details>`;

    const tierRows = tiers
      .map((tier, i) => {
        const limits = tier.limits || {};
        const limitInputs = serviceIds
          .map(
            (serviceId) =>
              `<label class="limit"><span>${escapeHtml(
                this._serviceName(serviceId)
              )}</span><input type="number" min="0" step="100" value="${escapeHtml(
                limits[serviceId] ?? 0
              )}" data-kind="tier-limit" data-i="${i}" data-service="${escapeHtml(
                serviceId
              )}"></label>`
          )
          .join("");
        return `<tr>
          <td><input type="number" min="0" step="10000" value="${escapeHtml(
            tier.min_spend ?? 0
          )}" data-kind="tier" data-i="${i}" data-field="min_spend"></td>
          <td><div class="limits">${limitInputs}</div></td>
          <td><input type="number" min="0" step="1000" value="${escapeHtml(
            tier.monthly_cap ?? 0
          )}" data-kind="tier" data-i="${i}" data-field="monthly_cap"></td>
          <td><input type="number" min="0" step="1000" value="${escapeHtml(
            tier.reward ?? 0
          )}" data-kind="tier" data-i="${i}" data-field="reward"></td>
          <td><button class="icon" data-action="del-tier" data-i="${i}" title="구간 삭제">×</button></td>
        </tr>`;
      })
      .join("");

    const serviceBlocks = services
      .map((service, s) => {
        const areas = Array.isArray(service.areas) ? service.areas : [];
        const areaBlocks = areas
          .map((area, a) => {
            const attrs = `data-s="${s}" data-a="${a}"`;
            const categoryChecks = this._checkedGroup(
              area.categories,
              this._sortedCategories(),
              "area-category",
              attrs
            );
            const channelChecks = this._checkedGroup(
              area.channels,
              Object.keys(CHANNEL_LABELS),
              "area-channel",
              attrs,
              false,
              (value) => CHANNEL_LABELS[value]
            );
            const weekdayChecks = this._checkedGroup(
              area.weekdays,
              WEEKDAYS.map((name, index) => ({ id: index, name })),
              "area-weekday",
              attrs,
              true
            );
            const optional = (value) =>
              value === null || value === undefined ? "" : value;
            return `<div class="area">
              <div class="area-head">
                <span class="level-badge">영역</span>
                <strong>${escapeHtml(area.name || area.id || "영역")}</strong>
                <button class="icon" data-action="del-area" data-s="${s}" data-a="${a}" title="영역 삭제">×</button>
              </div>
              <div class="group-label">한도·할인·시간</div>
              <div class="grid">
                <label>ID<input type="text" value="${escapeHtml(
                  area.id || ""
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="id"></label>
                <label>이름<input type="text" value="${escapeHtml(
                  area.name || ""
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="name"></label>
                <label>우선순위<input type="number" step="1" value="${escapeHtml(
                  area.priority ?? 0
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="priority"></label>
                <label>적립률 %<input type="number" min="0" step="0.1" value="${escapeHtml(
                  Number((Number(area.rate || 0) * 100).toFixed(2))
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="rate"></label>
                <label>고정 할인<input type="number" min="0" step="100" value="${escapeHtml(
                  optional(area.fixed_amount)
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="fixed_amount"></label>
                <label>1회 상한<input type="number" min="0" step="100" value="${escapeHtml(
                  optional(area.per_txn_cap)
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="per_txn_cap"></label>
                <label>최소 결제<input type="number" min="0" step="100" value="${escapeHtml(
                  optional(area.min_amount)
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="min_amount"></label>
                <label>일 횟수<input type="number" min="0" step="1" value="${escapeHtml(
                  optional(area.daily_count)
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="daily_count"></label>
                <label>월 횟수<input type="number" min="0" step="1" value="${escapeHtml(
                  optional(area.monthly_count)
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="monthly_count"></label>
                <label>시작<input type="time" value="${escapeHtml(
                  area.start || ""
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="start"></label>
                <label>종료<input type="time" value="${escapeHtml(
                  area.end || ""
                )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="end"></label>
              </div>
              <label class="wide">제외 문구 (쉼표 구분)<input type="text" value="${escapeHtml(
                (area.exclude_keywords || []).join(", ")
              )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="exclude_keywords"></label>
              <label class="wide">대상 가맹점 (쉼표 구분, 비우면 카테고리 전체)<input type="text" value="${escapeHtml(
                (area.merchants || []).join(", ")
              )}" data-kind="area" data-s="${s}" data-a="${a}" data-field="merchants"></label>
              <div class="group-label">적용 조건</div>
              <div class="checks"><span>카테고리</span>${categoryChecks}</div>
              <div class="checks"><span>채널</span>${channelChecks}</div>
              <div class="checks"><span>요일</span>${weekdayChecks}</div>
            </div>`;
          })
          .join("");

        return `<div class="service">
          <div class="service-head">
            <span class="level-badge">서비스</span>
            <label>ID<input type="text" value="${escapeHtml(
              service.id || ""
            )}" data-kind="service" data-s="${s}" data-field="id"></label>
            <label>이름<input type="text" value="${escapeHtml(
              service.name || ""
            )}" data-kind="service" data-s="${s}" data-field="name"></label>
            <button data-action="add-area" data-s="${s}">+ 영역 추가</button>
            <button class="danger" data-action="del-service" data-s="${s}">서비스 삭제</button>
          </div>
          ${areaBlocks || '<div class="empty small">영역이 없습니다.</div>'}
        </div>`;
      })
      .join("");

    const exclusionBlocks = exclusions
      .map((rule, i) => {
        const attrs = `data-i="${i}"`;
        const tagChecks = this._checkedGroup(
          rule.tags,
          Object.keys(TAG_LABELS),
          "exclusion-tag",
          attrs,
          false,
          (value) => TAG_LABELS[value]
        );
        const categoryChecks = this._checkedGroup(
          rule.categories,
          this._sortedCategories(),
          "exclusion-category",
          attrs
        );
        return `<div class="rule-row">
          <div class="service-head">
            <label>ID<input type="text" value="${escapeHtml(
              rule.id || ""
            )}" data-kind="exclusion" data-i="${i}" data-field="id"></label>
            <label>이름<input type="text" value="${escapeHtml(
              rule.name || ""
            )}" data-kind="exclusion" data-i="${i}" data-field="name"></label>
            <button class="icon" data-action="del-exclusion" data-i="${i}" title="제외 규칙 삭제">×</button>
          </div>
          <div class="grid">
            <label class="wide">문구 키워드 (쉼표 구분)<input type="text" value="${escapeHtml(
              (rule.keywords || []).join(", ")
            )}" data-kind="exclusion" data-i="${i}" data-field="keywords"></label>
            <label class="wide">거래 종류 (쉼표 구분)<input type="text" value="${escapeHtml(
              (rule.kinds || []).join(", ")
            )}" data-kind="exclusion" data-i="${i}" data-field="kinds"></label>
          </div>
          <div class="checks"><span>태그</span>${tagChecks}</div>
          <div class="checks"><span>카테고리</span>${categoryChecks}</div>
          <div class="checks"><span>제외</span>
            <label class="check"><input type="checkbox" data-kind="exclusion" data-i="${i}" data-field="exclude_qualifying"${rule.exclude_qualifying ? " checked" : ""}>전월 실적 제외</label>
            <label class="check"><input type="checkbox" data-kind="exclusion" data-i="${i}" data-field="exclude_discount"${rule.exclude_discount ? " checked" : ""}>혜택 할인 제외</label>
          </div>
        </div>`;
      })
      .join("");

    const overrideCategories = sortCategories(
      Array.from(
        new Map(
          [
            ...this._categories,
            ...Object.keys(overrides).map((id) => ({
              id,
              name: this._categoryName(id),
            })),
          ].map((category) => [category.id, category])
        ).values()
      )
    );
    const overrideBlocks = sortCategories(
      Object.entries(overrides).map(([category, targets]) => ({
        id: category,
        name: this._categoryName(category),
        targets,
      }))
    )
      .map((entry, i) => {
        const category = entry.id;
        const targets = entry.targets;
        const options = overrideCategories
          .map(
            (item) =>
              `<option value="${escapeHtml(item.id)}"${
                item.id === category ? " selected" : ""
              }>${escapeHtml(item.name)} (${escapeHtml(item.id)})</option>`
          )
          .join("");
        const checks = this._checkedGroup(
          targets,
          this._sortedCategories(),
          "override-category",
          `data-o="${i}"`
        );
        return `<div class="rule-row">
          <div class="service-head">
            <label>가맹점 카테고리<select data-kind="override" data-i="${i}" data-field="category">${options}</select></label>
            <button class="icon" data-action="del-override" data-category="${escapeHtml(
              category
            )}" title="보정 삭제">×</button>
          </div>
          <div class="checks"><span>이 거래에 적용할 카테고리</span>${checks}</div>
        </div>`;
      })
      .join("");

    const ruleNav = `<nav class="rule-nav">
      <div class="nav-title">설정 순서</div>
      <a href="#rule-recognition" data-rule-section="rule-recognition"><span class="num">1</span><span><b>카드 인식</b><small>문자 → 카드 판별</small></span></a>
      <a href="#rule-tiers" data-rule-section="rule-tiers"><span class="num">2</span><span><b>전월 실적</b><small>${tiers.length}개 구간 → 한도·월 혜택</small></span></a>
      <a href="#rule-services" data-rule-section="rule-services"><span class="num">3</span><span><b>서비스와 영역</b><small>${services.length}개 서비스 → 조건</small></span></a>
      <a href="#rule-exclusions" data-rule-section="rule-exclusions"><span class="num">4</span><span><b>제외 규칙</b><small>${exclusions.length}개 제외</small></span></a>
      <a href="#rule-overrides" data-rule-section="rule-overrides"><span class="num">5</span><span><b>카테고리 보정</b><small>${Object.keys(overrides).length}개 보정</small></span></a>
    </nav>`;

    const body = rules
      ? `
        ${settingsSection}
        <details class="section" open id="rule-tiers">
          <summary><span class="step">2</span>전월 실적과 서비스 한도</summary>
          <div class="section-body">
            <p class="flow">전월 실적 → 서비스별 월 한도 → 월 최대 혜택/리워드</p>
            <div class="table-wrap"><table class="tiers"><thead><tr><th>최소 실적</th><th>서비스별 월 한도</th><th>월 최대 혜택</th><th>리워드</th><th></th></tr></thead><tbody>${tierRows}</tbody></table></div>
            <button data-action="add-tier">+ 구간 추가</button>
          </div>
        </details>
        <details class="section" open id="rule-services">
          <summary><span class="step">3</span>서비스 · 영역 · 적용 조건</summary>
          <div class="section-body">
            <p class="flow">서비스 → 영역 → 카테고리·채널·시간·횟수</p>
            ${serviceBlocks || '<div class="empty small">서비스가 없습니다. 아래 버튼으로 추가하세요.</div>'}
            <button data-action="add-service">+ 서비스 추가</button>
          </div>
        </details>
        <details class="section" id="rule-exclusions">
          <summary><span class="step">4</span>제외 규칙</summary>
          <div class="section-body">
            ${exclusionBlocks || '<div class="empty small">제외 규칙이 없습니다.</div>'}
            <button data-action="add-exclusion">+ 제외 규칙 추가</button>
          </div>
        </details>
        <details class="section" id="rule-overrides">
          <summary><span class="step">5</span>카테고리 보정</summary>
          <div class="section-body">
            <p class="hint">가맹점 자동 분류가 어려울 때, 특정 카테고리 가맹점을 다른 카테고리로 취급합니다.</p>
            ${overrideBlocks || '<div class="empty small">카테고리 보정이 없습니다.</div>'}
            <button data-action="add-override">+ 카테고리 보정 추가</button>
          </div>
        </details>`
      : `<div class="empty">${escapeHtml(
          this._rulesStatus || "규칙이 없습니다."
        )}</div>`;

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          width: 100%;
          max-width: 100%;
          min-width: 0;
          box-sizing: border-box;
          min-height: 100vh;
          background: var(--primary-background-color);
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
        }
        .wrap { box-sizing: border-box; width: 100%; max-width: 1180px; margin: 0 auto; padding: 24px 16px 64px; }
        h1 { font-size: 24px; font-weight: 500; margin: 0 0 16px; }
        .toolbar { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-bottom: 8px; }
        select, button, input, textarea {
          font: inherit; color: var(--primary-text-color);
          background: var(--card-background-color);
          border: 1px solid var(--divider-color);
          border-radius: 6px; padding: 8px 10px;
        }
        button { cursor: pointer; }
        button.primary { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        .tabs { display: flex; gap: 4px; width: fit-content; margin: 0 0 20px; padding: 4px; background: var(--secondary-background-color); border-radius: 8px; }
        .tabs button { border: 0; background: transparent; padding: 8px 16px; border-radius: 6px; color: var(--secondary-text-color); }
        .tabs button.active { background: var(--card-background-color); color: var(--primary-text-color); box-shadow: 0 1px 2px rgb(0 0 0 / 12%); font-weight: 500; }
        button.danger { color: var(--error-color); }
        button.icon { padding: 4px 9px; border-color: transparent; background: transparent; font-size: 18px; }
        .hint { color: var(--secondary-text-color); font-size: 13px; margin: 8px 0 20px; }
        .group-hint { padding: 10px 12px; border-radius: 8px; background: var(--secondary-background-color); color: var(--primary-text-color); margin: 0 0 16px; }
        .status { min-height: 20px; color: var(--secondary-text-color); font-size: 13px; margin: 8px 0; }
        .section { background: var(--card-background-color); border-radius: 8px; margin: 16px 0; overflow: hidden; }
        .section summary { cursor: pointer; padding: 14px 16px; font-weight: 500; background: var(--secondary-background-color); }
        .section-body { padding: 16px; }
        .table-wrap { overflow-x: auto; }
        table { width: 100%; min-width: 620px; border-collapse: collapse; }
        th, td { text-align: left; padding: 8px; border-bottom: 1px solid var(--divider-color); vertical-align: top; }
        th { color: var(--secondary-text-color); font-weight: 500; font-size: 13px; }
        td input { width: 100%; box-sizing: border-box; }
        .limits { display: flex; flex-wrap: wrap; gap: 6px 12px; }
        .limit { display: inline-flex; flex-direction: column; gap: 2px; font-size: 12px; color: var(--secondary-text-color); }
        .limit input { width: 90px; }
        .rules-layout { display: grid; grid-template-columns: 230px minmax(0, 1fr); gap: 24px; align-items: start; }
        .rule-nav { position: sticky; top: 16px; display: flex; flex-direction: column; gap: 4px; padding: 14px; background: var(--card-background-color); border-radius: 8px; }
        .nav-title { color: var(--secondary-text-color); font-size: 12px; font-weight: 500; letter-spacing: 0.04em; margin: 0 8px 6px; text-transform: uppercase; }
        .rule-nav a { display: flex; gap: 10px; align-items: flex-start; padding: 9px 8px; border-radius: 6px; color: var(--primary-text-color); text-decoration: none; }
        .rule-nav a:hover { background: var(--secondary-background-color); }
        .rule-nav .num { display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; flex: none; border-radius: 50%; background: var(--secondary-background-color); color: var(--secondary-text-color); font-size: 12px; }
        .rule-nav b { display: block; font-size: 14px; font-weight: 500; }
        .rule-nav small { display: block; margin-top: 2px; color: var(--secondary-text-color); font-size: 11px; line-height: 1.3; }
        .rule-main { min-width: 0; }
        .step { display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; margin-right: 8px; border-radius: 50%; background: var(--secondary-background-color); color: var(--secondary-text-color); font-size: 12px; font-weight: 500; }
        .flow { color: var(--secondary-text-color); font-size: 12px; margin: 0 0 12px; }
        .group-label { margin: 14px 0 6px; color: var(--secondary-text-color); font-size: 11px; font-weight: 500; letter-spacing: 0.04em; text-transform: uppercase; }
        .level-badge { display: inline-block; padding: 2px 7px; border-radius: 999px; background: var(--secondary-background-color); color: var(--secondary-text-color); font-size: 11px; font-weight: 500; }
        .service, .rule-row, .area { border: 1px solid var(--divider-color); border-radius: 8px; padding: 12px; margin: 12px 0; }
        .service { background: var(--secondary-background-color); border-left: 4px solid var(--primary-color); }
        .area { background: var(--card-background-color); margin-left: 18px; border-left: 3px solid var(--divider-color); }
        .service-head, .area-head { display: flex; flex-wrap: wrap; gap: 8px; align-items: flex-end; margin-bottom: 12px; }
        .service-head label { display: flex; flex-direction: column; gap: 2px; font-size: 12px; color: var(--secondary-text-color); }
        .area-head { justify-content: space-between; align-items: center; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px 14px; }
        .grid label, .wide { display: flex; flex-direction: column; gap: 3px; font-size: 12px; color: var(--secondary-text-color); }
        .grid input, .wide input { width: 100%; box-sizing: border-box; }
        .wide { margin-top: 10px; }
        .checks { display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: center; margin-top: 10px; }
        .checks > span { min-width: 70px; color: var(--secondary-text-color); font-size: 13px; }
        label.check { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: var(--primary-text-color); }
        label.check input { padding: 0; }
        textarea { width: 100%; box-sizing: border-box; font-family: monospace; resize: vertical; }
        .empty { padding: 24px; color: var(--secondary-text-color); }
        .empty.small { padding: 12px 0; }
        .actions { display: flex; gap: 8px; margin-top: 24px; }
        @media (max-width: 900px) {
          .rules-layout { grid-template-columns: 1fr; }
          .rule-nav { position: static; flex-direction: row; flex-wrap: wrap; }
          .rule-nav a { flex: 1 1 150px; }
        }
        @media (max-width: 760px) {
          .wrap { padding: 16px 10px 48px; }
          .area { margin-left: 0; }
        }
      </style>
      <div class="wrap">
        <h1>카드 혜택 규칙</h1>
        ${this._tabs("rules")}
        <div class="toolbar">
          <select id="card">${this._cardOptions()}</select>
          <button id="refresh">새로고침</button>
          <button class="primary" id="save-rules">규칙 저장</button>
        </div>
        <p class="hint">전월 실적 구간, 서비스별 한도, 카테고리·채널·시간·횟수, 제외 규칙과 카테고리 보정을 폼에서 바로 수정합니다. 저장하면 즉시 다시 계산됩니다.</p>
        ${
          this._group(this._card)?.shared
            ? `<p class="hint group-hint">한도 공유 그룹·${escapeHtml(
                this._group(this._card).group || ""
              )} — ${this._group(this._card).members.length}장이 이 화면의 한도·실적을 함께 씁니다. 규칙은 그룹 대표 카드(${escapeHtml(
                this._cardName(this._card)
              )}) 기준으로 저장됩니다.</p>`
            : ""
        }
        <div class="status">${escapeHtml(this._rulesStatus)}</div>
        ${
          rules
            ? `<div class="rules-layout">${ruleNav}<div class="rule-main">${body}</div></div>`
            : body
        }
        <div class="actions"><button class="primary" id="save-rules-bottom">규칙 저장</button></div>
      </div>
    `;

    this._attachRulesEvents();
  }

  _attachRulesEvents() {
    const card = this.shadowRoot.getElementById("card");
    if (card) {
      card.addEventListener("change", async (event) => {
        this._card = this._leader(event.target.value);
        this._rules = null;
        this._rulesStatus = "";
        await this._loadRules();
      });
    }

    const refresh = this.shadowRoot.getElementById("refresh");
    if (refresh) {
      refresh.addEventListener("click", async () => {
        this._rulesStatus = "";
        await this._loadRules();
      });
    }

    const back = this.shadowRoot.getElementById("back");
    if (back) {
      back.addEventListener("click", () => {
        this._tab = "transactions";
        this._rulesStatus = "";
        this._render();
      });
    }

    for (const id of ["save-rules", "save-rules-bottom"]) {
      const save = this.shadowRoot.getElementById(id);
      if (save) {
        save.addEventListener("click", async () => {
          await this._saveRules();
        });
      }
    }

    this.shadowRoot.querySelectorAll("button[data-action]").forEach((button) => {
      button.addEventListener("click", () => {
        this._ruleAction(button.dataset.action, button);
      });
    });

    this.shadowRoot.querySelectorAll("[data-rule-section]").forEach((link) => {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const section = this.shadowRoot.getElementById(
          link.dataset.ruleSection
        );
        if (!section) return;
        if ("open" in section) section.open = true;
        section.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
    this._attachTabs();
  }

  _collectRules() {
    if (!this._rules) return null;
    const root = this.shadowRoot;
    const rules = JSON.parse(JSON.stringify(this._rules));
    const number = (value) => {
      const parsed = Number(value);
      return Number.isFinite(parsed) ? parsed : 0;
    };
    const optional = (value) => {
      const text = String(value ?? "").trim();
      if (!text) return null;
      const parsed = Number(text);
      return Number.isFinite(parsed) ? parsed : null;
    };
    const list = (value) =>
      String(value ?? "")
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean);
    const checked = (selector) =>
      Array.from(root.querySelectorAll(selector)).map(
        (element) => element.dataset.value
      );
    const field = (kind, attrs, name) => {
      const element = root.querySelector(
        `[data-kind="${kind}"]${attrs}[data-field="${name}"]`
      );
      return element ? element.value : "";
    };

    rules.tiers = (rules.tiers || []).map((tier, i) => {
      const attrs = `[data-i="${i}"]`;
      const limits = {};
      root
        .querySelectorAll(`[data-kind="tier-limit"]${attrs}`)
        .forEach((element) => {
          limits[element.dataset.service] = number(element.value);
        });
      return {
        ...tier,
        min_spend: number(field("tier", attrs, "min_spend")),
        monthly_cap: number(field("tier", attrs, "monthly_cap")),
        reward: number(field("tier", attrs, "reward")),
        limits,
      };
    });

    rules.services = (rules.services || []).map((service, s) => ({
      ...service,
      id: String(field("service", `[data-s="${s}"]`, "id")).trim(),
      name: String(field("service", `[data-s="${s}"]`, "name")).trim(),
      areas: (service.areas || []).map((area, a) => {
        const attrs = `[data-s="${s}"][data-a="${a}"]`;
        const next = {
          ...area,
          id: String(field("area", attrs, "id")).trim(),
          name: String(field("area", attrs, "name")).trim(),
          rate: number(field("area", attrs, "rate")) / 100,
          priority: number(field("area", attrs, "priority")),
          categories: checked(
            `[data-kind="area-category"]${attrs}:checked`
          ),
          channels: checked(`[data-kind="area-channel"]${attrs}:checked`),
          weekdays: checked(
            `[data-kind="area-weekday"]${attrs}:checked`
          ).map(Number),
          exclude_keywords: list(field("area", attrs, "exclude_keywords")),
          merchants: list(field("area", attrs, "merchants")),
        };
        for (const key of [
          "fixed_amount",
          "per_txn_cap",
          "min_amount",
          "daily_count",
          "monthly_count",
        ]) {
          const value = optional(field("area", attrs, key));
          if (value === null) delete next[key];
          else next[key] = value;
        }
        for (const key of ["start", "end"]) {
          const value = String(field("area", attrs, key)).trim();
          if (!value) delete next[key];
          else next[key] = value;
        }
        if (!next.categories.length) delete next.categories;
        if (!next.channels.length) delete next.channels;
        if (!next.weekdays.length) delete next.weekdays;
        if (!next.merchants.length) delete next.merchants;
        return next;
      }),
    }));

    rules.exclusions = (rules.exclusions || []).map((rule, i) => {
      const attrs = `[data-i="${i}"]`;
      const checkbox = (name) => {
        const element = root.querySelector(
          `[data-kind="exclusion"]${attrs}[data-field="${name}"]`
        );
        return Boolean(element && element.checked);
      };
      return {
        ...rule,
        id: String(field("exclusion", attrs, "id")).trim(),
        name: String(field("exclusion", attrs, "name")).trim(),
        keywords: list(field("exclusion", attrs, "keywords")),
        kinds: list(field("exclusion", attrs, "kinds")),
        tags: checked(`[data-kind="exclusion-tag"]${attrs}:checked`),
        categories: checked(
          `[data-kind="exclusion-category"]${attrs}:checked`
        ),
        exclude_qualifying: checkbox("exclude_qualifying"),
        exclude_discount: checkbox("exclude_discount"),
      };
    });

    const overrides = {};
    root
      .querySelectorAll(
        '[data-kind="override"][data-field="category"]'
      )
      .forEach((select) => {
        if (!select.value) return;
        overrides[select.value] = checked(
          `[data-kind="override-category"][data-o="${select.dataset.i}"]:checked`
        );
      });
    rules.category_overrides = overrides;

    return rules;
  }

  _ruleAction(action, button) {
    const rules = this._collectRules();
    if (!rules) return;
    const i = Number(button.dataset.i);
    const s = Number(button.dataset.s);
    const a = Number(button.dataset.a);

    switch (action) {
      case "add-tier":
        rules.tiers.push({
          min_spend:
            Number(rules.tiers[rules.tiers.length - 1]?.min_spend || 0) +
            100000,
          monthly_cap: 0,
          reward: 0,
          limits: Object.fromEntries(
            (rules.services || []).map((service) => [service.id, 0])
          ),
        });
        break;
      case "del-tier":
        if (rules.tiers.length <= 1) {
          this._rulesStatus = "전월 실적 구간은 최소 1개가 필요합니다.";
          break;
        }
        rules.tiers.splice(i, 1);
        break;
      case "add-service": {
        const ids = new Set((rules.services || []).map((service) => service.id));
        let number = 1;
        while (ids.has(`service_${number}`)) number += 1;
        rules.services.push({
          id: `service_${number}`,
          name: "새 서비스",
          areas: [],
        });
        break;
      }
      case "del-service": {
        const service = rules.services[s];
        if (!service) break;
        rules.services.splice(s, 1);
        for (const tier of rules.tiers) {
          if (tier.limits) delete tier.limits[service.id];
        }
        break;
      }
      case "add-area": {
        const service = rules.services[s];
        if (!service) break;
        const ids = new Set((service.areas || []).map((area) => area.id));
        let number = 1;
        while (ids.has(`area_${number}`)) number += 1;
        service.areas = Array.isArray(service.areas) ? service.areas : [];
        service.areas.push({
          id: `area_${number}`,
          name: "새 영역",
          categories: [],
          rate: 0.05,
          per_txn_cap: 50000,
          channels: ["offline"],
          priority: 10,
        });
        break;
      }
      case "del-area":
        if (rules.services[s]?.areas) rules.services[s].areas.splice(a, 1);
        break;
      case "add-exclusion": {
        rules.exclusions = Array.isArray(rules.exclusions)
          ? rules.exclusions
          : [];
        const ids = new Set(rules.exclusions.map((rule) => rule.id));
        let number = 1;
        while (ids.has(`exclusion_${number}`)) number += 1;
        rules.exclusions.push({
          id: `exclusion_${number}`,
          name: "새 제외 규칙",
          keywords: [],
          kinds: [],
          tags: [],
          categories: [],
          exclude_qualifying: false,
          exclude_discount: true,
        });
        break;
      }
      case "del-exclusion":
        rules.exclusions.splice(i, 1);
        break;
      case "add-override": {
        // The first category in 가나다 order keeps the new block predictable.
        const category = this._sortedCategories().find(
          (item) => !(item.id in (rules.category_overrides || {}))
        );
        if (!category) {
          this._rulesStatus = "추가할 카테고리가 없습니다.";
          break;
        }
        rules.category_overrides[category.id] = [];
        break;
      }
      case "del-override":
        delete rules.category_overrides[button.dataset.category];
        break;
      default:
        return;
    }

    this._rules = rules;
    this._renderRules();
  }

  _collectSettings() {
    const field = (name) => {
      const element = this.shadowRoot.querySelector(
        `[data-kind="settings"][data-field="${name}"]`
      );
      return element ? element.value : "";
    };
    const keywords = (value) =>
      String(value ?? "")
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean);
    return {
      template_id: String(field("template_id")).trim(),
      template: String(field("template")),
      detect_keywords: keywords(field("detect_keywords")),
      exclude_keywords: keywords(field("exclude_keywords")),
      fx_markup_pct:
        String(field("fx_markup_pct")).trim() === ""
          ? ""
          : Number(field("fx_markup_pct")),
    };
  }

  async _saveRules() {
    const rules = this._collectRules();
    if (!rules) return;
    this._rulesStatus = "저장 중...";
    this._renderRules();
    try {
      await this._ws({
        type: "card_benefit/update_rules",
        card: this._card,
        rules,
        settings: this._collectSettings(),
      });
      const data = await this._ws({
        type: "card_benefit/rules",
        card: this._card,
      });
      this._rules = data.rules || null;
      this._serviceDefs = data.services || [];
      this._templates = data.templates || [];
      this._cardSettings = data.card || {};
      this._rulesStatus = "저장했습니다. 새 규칙으로 다시 계산됩니다.";
      this._renderRules();
    } catch (err) {
      this._rulesStatus = `저장 실패: ${err.message || err}`;
      this._renderRules();
    }
  }

  async _save() {
    if (!this._selected) return;
    const channel = this.shadowRoot.getElementById("channel").value;
    const tags = Array.from(
      this.shadowRoot.querySelectorAll("input[data-flag]:checked")
    ).map((input) => input.dataset.flag);
    const categories = Array.from(
      this.shadowRoot.querySelectorAll("input[data-category]:checked")
    ).map((input) => input.dataset.category);

    const payload = {
      type: "card_benefit/update_transaction",
      card: this._selected.card_slug || this._card,
      transaction_id: this._selected.id,
      channel,
      tags,
      categories,
    };
    // An amount is sent only when it was actually edited, so saving a category
    // never turns a rate-priced foreign row into a hand-typed charge.
    const krwInput = this.shadowRoot.getElementById("edit-krw-amount");
    if (krwInput) {
      const value = Number(krwInput.value || 0);
      if (value > 0 && value !== Number(this._selected.krw_amount || 0)) {
        payload.krw_amount = value;
      }
    }
    const wonInput = this.shadowRoot.getElementById("edit-amount");
    if (wonInput) {
      const value = Number(wonInput.value || 0);
      if (value > 0 && value !== Number(this._selected.amount || 0)) {
        payload.amount = value;
      }
    }

    try {
      await this._ws(payload);
      this._status = "저장했습니다.";
      await this._loadTransactions();
    } catch (err) {
      this._status = `저장 실패: ${err.message || err}`;
      this._render();
    }
  }
}

customElements.define("card-benefit-panel", CardBenefitPanel);
