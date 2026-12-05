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
};

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("ko-KR", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

class CardBenefitPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._cards = [];
    this._categories = [];
    this._transactions = [];
    this._card = "";
    this._selected = null;
    this._status = "";
    this._loaded = false;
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
      this._categories = data.categories || [];
      if (!this._card && this._cards.length) {
        this._card = this._cards[0].slug;
      }
      await this._loadTransactions();
    } catch (err) {
      this._status = `불러오기 실패: ${err.message || err}`;
      this._render();
    }
  }

  async _loadTransactions() {
    if (!this._card) {
      this._transactions = [];
      this._selected = null;
      this._render();
      return;
    }
    try {
      const data = await this._ws({
        type: "card_benefit/transactions",
        card: this._card,
      });
      this._transactions = data.transactions || [];
      this._selected = null;
      this._render();
    } catch (err) {
      this._status = `거래 불러오기 실패: ${err.message || err}`;
      this._render();
    }
  }

  _categoryName(category) {
    const item = this._categories.find((entry) => entry.id === category);
    return item ? item.name : category;
  }

  _channel(tx) {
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

  _render() {
    if (!this._hass) return;
    const options = this._cards
      .map(
        (card) =>
          `<option value="${escapeHtml(card.slug)}"${
            card.slug === this._card ? " selected" : ""
          }>${escapeHtml(card.name)} (${escapeHtml(card.slug)})</option>`
      )
      .join("");

    const rows = this._transactions
      .map((tx) => {
        const categories = (tx.categories || [])
          .map((category) => this._categoryName(category))
          .join(", ");
        return `<tr data-id="${escapeHtml(tx.id)}"${
          this._selected && this._selected.id === tx.id ? ' class="selected"' : ""
        }>
          <td>${escapeHtml(formatTime(tx.occurred_at))}</td>
          <td>${escapeHtml(tx.merchant)}</td>
          <td class="amount">${Number(tx.amount || 0).toLocaleString("ko-KR")}원</td>
          <td>${escapeHtml(categories) || "-"}</td>
          <td>${escapeHtml(this._summary(tx))}</td>
        </tr>`;
      })
      .join("");

    const editor = this._selected ? this._renderEditor(this._selected) : "";

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          min-height: 100vh;
          background: var(--primary-background-color);
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
        }
        .wrap { max-width: 1100px; margin: 0 auto; padding: 24px 16px 64px; }
        h1 { font-size: 24px; font-weight: 500; margin: 0 0 16px; }
        .toolbar { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-bottom: 8px; }
        select, button {
          font: inherit; color: var(--primary-text-color);
          background: var(--card-background-color);
          border: 1px solid var(--divider-color);
          border-radius: 6px; padding: 8px 12px;
        }
        button { cursor: pointer; }
        button.primary { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        .hint { color: var(--secondary-text-color); font-size: 13px; margin: 8px 0 20px; }
        .status { min-height: 20px; color: var(--secondary-text-color); font-size: 13px; margin: 8px 0; }
        table { width: 100%; border-collapse: collapse; background: var(--card-background-color); border-radius: 8px; overflow: hidden; }
        th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--divider-color); font-size: 14px; }
        th { color: var(--secondary-text-color); font-weight: 500; background: var(--secondary-background-color); }
        tbody tr { cursor: pointer; }
        tbody tr:hover { background: var(--secondary-background-color); }
        tbody tr.selected { background: var(--secondary-background-color); }
        .amount { text-align: right; white-space: nowrap; }
        .empty { padding: 24px; color: var(--secondary-text-color); }
        .editor { margin-top: 24px; padding: 20px; background: var(--card-background-color); border-radius: 8px; }
        .editor h2 { font-size: 18px; font-weight: 500; margin: 0 0 4px; }
        .editor .merchant { color: var(--secondary-text-color); margin-bottom: 16px; }
        .field { display: flex; flex-wrap: wrap; gap: 8px 16px; margin: 12px 0; }
        .field > span { width: 80px; color: var(--secondary-text-color); font-size: 14px; }
        label.check { display: inline-flex; align-items: center; gap: 6px; font-size: 14px; }
        .actions { display: flex; gap: 8px; margin-top: 16px; }
        @media (max-width: 760px) {
          th:nth-child(1), td:nth-child(1), th:nth-child(4), td:nth-child(4) { display: none; }
        }
      </style>
      <div class="wrap">
        <h1>카드 혜택 거래</h1>
        <div class="toolbar">
          <select id="card">${options}</select>
          <button id="refresh">새로고침</button>
        </div>
        <p class="hint">행을 선택해 채널·태그·카테고리를 바꿉니다. 카테고리를 바꾸면 가맹점 자동 분류 대신 이 거래에만 적용됩니다.</p>
        <div class="status">${escapeHtml(this._status)}</div>
        ${
          this._cards.length
            ? `<table><thead><tr><th>일시</th><th>가맹점</th><th class="amount">금액</th><th>카테고리</th><th>태그</th></tr></thead>
               <tbody>${rows}</tbody></table>
               ${rows ? "" : '<div class="empty">저장된 거래가 없습니다. 알림을 받거나 누락 알림을 입력하세요.</div>'}`
            : '<div class="empty">설정된 카드가 없습니다. 통합에서 카드를 먼저 추가하세요.</div>'
        }
        ${editor}
      </div>
    `;

    const cardSelect = this.shadowRoot.getElementById("card");
    if (cardSelect) {
      cardSelect.addEventListener("change", async (event) => {
        this._card = event.target.value;
        this._status = "";
        await this._loadTransactions();
      });
    }

    const refresh = this.shadowRoot.getElementById("refresh");
    if (refresh) {
      refresh.addEventListener("click", async () => {
        this._status = "";
        await this._loadTransactions();
      });
    }

    this.shadowRoot.querySelectorAll("tbody tr").forEach((row) => {
      row.addEventListener("click", () => {
        this._selected = this._transactions.find(
          (transaction) => transaction.id === row.dataset.id
        );
        this._status = "";
        this._render();
      });
    });

    const save = this.shadowRoot.getElementById("save");
    if (save) {
      save.addEventListener("click", async () => {
        await this._save();
      });
    }

    const cancel = this.shadowRoot.getElementById("cancel");
    if (cancel) {
      cancel.addEventListener("click", () => {
        this._selected = null;
        this._status = "";
        this._render();
      });
    }
  }

  _renderEditor(tx) {
    const channel = this._channel(tx);
    const flags = new Set(this._flags(tx));
    const categories = new Set(tx.categories || []);

    const channelOptions = Object.entries(CHANNEL_LABELS)
      .map(
        ([value, label]) =>
          `<option value="${value}"${value === channel ? " selected" : ""}>${label}</option>`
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

    const categoryInputs = this._categories
      .map(
        (category) =>
          `<label class="check"><input type="checkbox" data-category="${escapeHtml(
            category.id
          )}"${categories.has(category.id) ? " checked" : ""}>${escapeHtml(
            category.name
          )}</label>`
      )
      .join("");

    return `
      <div class="editor">
        <h2>${escapeHtml(tx.merchant)}</h2>
        <div class="merchant">${escapeHtml(formatTime(tx.occurred_at))} · ${Number(
          tx.amount || 0
        ).toLocaleString("ko-KR")}원</div>
        <div class="field"><span>채널</span><select id="channel">${channelOptions}</select></div>
        <div class="field"><span>태그</span>${flagInputs}</div>
        <div class="field"><span>카테고리</span>${categoryInputs}</div>
        <div class="actions">
          <button class="primary" id="save">저장</button>
          <button id="cancel">취소</button>
        </div>
      </div>
    `;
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

    try {
      await this._ws({
        type: "card_benefit/update_transaction",
        card: this._card,
        transaction_id: this._selected.id,
        channel,
        tags,
        categories,
      });
      this._status = "저장했습니다.";
      await this._loadTransactions();
    } catch (err) {
      this._status = `저장 실패: ${err.message || err}`;
      this._render();
    }
  }
}

customElements.define("card-benefit-panel", CardBenefitPanel);
