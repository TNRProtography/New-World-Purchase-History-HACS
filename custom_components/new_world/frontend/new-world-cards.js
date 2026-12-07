/*
 * New World shopping (unofficial): dashboard cards.
 * Loaded by Home Assistant itself; add them with "Add card" and search for "New World".
 * Plain web components, no build step. Data comes from the integration over Home Assistant's websocket.
 */

const VERSION = "0.4.0";

const money = (v) => (v === null || v === undefined ? "–" : `$${Number(v).toFixed(2)}`);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const productKey = (p) => `${p.list_id}|${p.store_id}|${p.product_id}`;
const label = (p) => `${p.name || p.product_id}${p.size ? " " + p.size : ""}`;
const perText = (p) => (p.per === "kg" ? " / kg" : "");
const shortStore = (s) => String(s || "").replace(/^New World /, "");
const day = (iso) => {
  const d = new Date(iso + (iso.length === 10 ? "T00:00:00" : ""));
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
};

const STYLE = `
  :host { display: block; }
  ha-card { padding: 16px; box-sizing: border-box; height: 100%; }
  .title { font-size: 1.15em; font-weight: 500; margin: 0 0 12px; color: var(--primary-text-color); }
  .muted { color: var(--secondary-text-color); }
  .small { font-size: 0.85em; }
  .row { display: flex; align-items: center; gap: 12px; }
  .grow { flex: 1; min-width: 0; }
  .ellip { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .thumb { width: 44px; height: 44px; object-fit: contain; border-radius: 8px; background: #fff; flex: none; }
  .price { font-weight: 600; font-size: 1.05em; white-space: nowrap; }
  .chip { display: inline-block; font-size: 0.75em; padding: 2px 8px; border-radius: 10px; margin: 2px 4px 0 0;
          background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.15); color: var(--primary-color); white-space: nowrap; }
  .chip.deal { background: rgba(230, 30, 60, 0.15); color: #e61e3c; }
  .chip.low { background: rgba(40, 170, 80, 0.15); color: #28aa50; }
  .chip.club { background: rgba(250, 170, 0, 0.18); color: #d68a00; }
  .list > .row { padding: 8px 0; border-bottom: 1px solid var(--divider-color, rgba(127,127,127,.2)); }
  .list > .row:last-child { border-bottom: none; }
  .clickable { cursor: pointer; }
  .empty { padding: 12px 0; color: var(--secondary-text-color); }
  .err { color: var(--error-color, #db4437); padding: 8px 0; }
  select, input { box-sizing: border-box; max-width: 100%; font: inherit; color: var(--primary-text-color); background: var(--secondary-background-color, rgba(127,127,127,.1));
                  border: 1px solid var(--divider-color, rgba(127,127,127,.3)); border-radius: 8px; padding: 8px 10px; }
  button { font: inherit; cursor: pointer; border: none; border-radius: 16px; padding: 6px 14px;
           background: var(--primary-color); color: var(--text-primary-color, #fff); }
  button.flat { background: transparent; color: var(--primary-color); padding: 4px 8px; }
  button.on { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  button:disabled { opacity: .5; cursor: default; }
`;

/* ------------------------------------------------------------------ shared data */

const cache = { products: null, at: 0, pending: null };

async function getProducts(hass, fresh = false) {
  if (!fresh && cache.products && Date.now() - cache.at < 30000) return cache.products;
  if (!cache.pending) {
    cache.pending = hass
      .callWS({ type: "new_world/products" })
      .then((r) => {
        cache.products = r;
        cache.at = Date.now();
        return r;
      })
      .finally(() => (cache.pending = null));
  }
  return cache.pending;
}

/* Base: a card that loads its data once, and again when a tracked price sensor changes. */
class NWCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._sig = "";
  }
  setConfig(config) {
    this._config = config || {};
    if (this._hass) this._load();
  }
  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    const sig = this._signature(hass);
    if (first || sig !== this._sig) {
      this._sig = sig;
      this._load(!first);
    }
  }
  get hass() {
    return this._hass;
  }
  _signature(hass) {
    // the tracker's sensors change when prices are checked or the lists change
    const ids = (cache.products?.products || []).map((p) => p.entity_id).filter(Boolean);
    return ids.map((id) => hass.states[id]?.last_updated || "").join("|") + `#${ids.length}`;
  }
  async _load(fresh = false) {
    try {
      this._data = await this.fetch(fresh);
      this._error = null;
    } catch (e) {
      this._error = e?.message || String(e);
    }
    this.render();
  }
  async fetch(fresh) {
    return getProducts(this._hass, fresh);
  }
  frame(body, title) {
    const t = title ?? this._config.title;
    this.shadowRoot.innerHTML = `<style>${STYLE}${this.css || ""}</style>
      <ha-card>${t ? `<div class="title">${esc(t)}</div>` : ""}${
        this._error ? `<div class="err">${esc(this._error)}</div>` : body
      }</ha-card>`;
  }
  moreInfo(entityId) {
    if (!entityId) return;
    this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true }));
  }
  getCardSize() {
    return 3;
  }
}

/* ------------------------------------------------------------------ the graph */

function graph(points, height = 140) {
  const pts = points.filter((p) => p.pay !== null || p.shelf !== null);
  if (pts.length < 2) {
    return `<div class="empty small">The graph fills in as prices are checked each day${
      pts.length ? " (1 day so far)" : ""
    }.</div>`;
  }
  const W = 320, H = height, L = 38, R = 8, T = 8, B = 20;
  const vals = pts.flatMap((p) => [p.pay, p.shelf]).filter((v) => v !== null);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (hi - lo < 0.5) { lo -= 0.25; hi += 0.25; }
  const x = (i) => L + (i * (W - L - R)) / (pts.length - 1);
  const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  const line = (k) =>
    pts.map((p, i) => (p[k] === null ? null : `${x(i).toFixed(1)},${y(p[k]).toFixed(1)}`)).filter(Boolean).join(" ");
  const dots = pts
    .map((p, i) =>
      p.pay === null ? "" :
      `<circle cx="${x(i).toFixed(1)}" cy="${y(p.pay).toFixed(1)}" r="5" fill="transparent"><title>${day(p.day)}: you pay ${money(p.pay)}${
        p.shelf !== null ? `, shelf ${money(p.shelf)}` : ""
      }</title></circle>`
    ).join("");
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" preserveAspectRatio="none" style="display:block;overflow:visible">
    <g fill="var(--secondary-text-color)" font-size="10">
      <text x="${L - 4}" y="${y(hi) + 3}" text-anchor="end">${money(hi)}</text>
      <text x="${L - 4}" y="${y(lo) + 3}" text-anchor="end">${money(lo)}</text>
      <text x="${L}" y="${H - 4}">${day(pts[0].day)}</text>
      <text x="${W - R}" y="${H - 4}" text-anchor="end">${day(pts[pts.length - 1].day)}</text>
    </g>
    <line x1="${L}" x2="${W - R}" y1="${y(hi)}" y2="${y(hi)}" stroke="var(--divider-color, rgba(127,127,127,.25))"/>
    <line x1="${L}" x2="${W - R}" y1="${y(lo)}" y2="${y(lo)}" stroke="var(--divider-color, rgba(127,127,127,.25))"/>
    <polyline points="${line("shelf")}" fill="none" stroke="var(--secondary-text-color)" stroke-width="2" stroke-dasharray="5 4"/>
    <polyline points="${line("pay")}" fill="none" stroke="var(--primary-color)" stroke-width="2.5" stroke-linejoin="round"/>
    ${dots}
  </svg>`;
}

/* ------------------------------------------------------------------ 1. Product */

class ProductCard extends NWCard {
  get css() {
    return `
      .hero { display: flex; gap: 16px; align-items: flex-start; }
      .pic { width: 96px; height: 96px; object-fit: contain; border-radius: 12px; background: #fff; flex: none; }
      .name { font-size: 1.15em; font-weight: 500; }
      .big { font-size: 2em; font-weight: 600; line-height: 1.1; margin-top: 6px; }
      .shelf { text-decoration: line-through; margin-left: 6px; font-size: .9em; }
      .figs { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin: 14px 0 6px; text-align: center; }
      .figs div { background: var(--secondary-background-color, rgba(127,127,127,.08)); border-radius: 10px; padding: 6px 4px; }
      .figs b { display: block; font-size: 1.05em; }
      .ranges { display: flex; gap: 6px; justify-content: flex-end; margin: 8px 0 4px; }
      .legend { display: flex; gap: 14px; font-size: .8em; margin-top: 6px; }
      .key { display: inline-block; width: 16px; height: 0; border-top: 2.5px solid var(--primary-color); vertical-align: middle; margin-right: 4px; }
      .key.shelf2 { border-top: 2px dashed var(--secondary-text-color); }
      select { width: 100%; margin-bottom: 12px; }
    `;
  }
  static getStubConfig() {
    return { picker: true };
  }
  static getConfigElement() {
    return document.createElement("new-world-product-card-editor");
  }
  async fetch(fresh) {
    const data = await getProducts(this._hass, fresh);
    const all = data.products;
    const key = this._chosen || this._config.product;
    const p = all.find((x) => productKey(x) === key) || all[0];
    this._days = this._days || this._config.days || 31;
    const hist = p
      ? await this._hass.callWS({ type: "new_world/history", store_id: p.store_id, product_id: p.product_id, days: this._days })
      : { points: [] };
    return { all, p, hist };
  }
  render() {
    if (!this._data) return this.frame(`<div class="empty">Loading…</div>`);
    const { all, p, hist } = this._data;
    if (!p) return this.frame(`<div class="empty">No products are being tracked yet. Add some with the New World search card.</div>`);
    const picker =
      this._config.picker !== false && all.length > 1
        ? `<select id="pick">${all
            .map((x) => `<option value="${esc(productKey(x))}" ${x === p ? "selected" : ""}>${esc(label(x))} · ${esc(shortStore(x.store))}</option>`)
            .join("")}</select>`
        : "";
    const struck = p.shelf !== null && p.price !== null && p.shelf > p.price;
    const chips = [
      p.deal ? `<span class="chip deal">${esc(p.deal)}</span>` : "",
      p.club && p.price_without_club > p.price ? `<span class="chip club">Club+ saves ${money(p.price_without_club - p.price)}</span>` : "",
      p.lowest_in_31_days ? `<span class="chip low">Lowest in 31 days</span>` : "",
      !p.sold_here ? `<span class="chip">Not sold here now</span>` : "",
    ].join("");
    const ranges = [31, 90, 365]
      .map((d) => `<button class="flat ${d === this._days ? "on" : ""}" data-days="${d}">${d === 365 ? "1 year" : d + " days"}</button>`)
      .join("");
    this.frame(`
      ${picker}
      <div class="hero clickable" id="hero">
        ${p.image ? `<img class="pic" src="${esc(p.image)}" alt="">` : ""}
        <div class="grow">
          <div class="name">${esc(p.name || p.product_id)}</div>
          <div class="muted small">${esc([p.brand, p.size, shortStore(p.store)].filter(Boolean).join(" · "))}</div>
          <div class="big">${money(p.price)}<span class="muted small">${perText(p)}</span>${
            struck ? `<span class="muted shelf">${money(p.shelf)}</span>` : ""
          }</div>
          <div>${chips}</div>
          ${p.unit_price ? `<div class="muted small">${esc(p.unit_price)}</div>` : ""}
        </div>
      </div>
      <div class="figs">
        <div><span class="muted small">31-day low</span><b>${money(p.lowest_31_days)}</b></div>
        <div><span class="muted small">Average</span><b>${money(p.average_31_days)}</b></div>
        <div><span class="muted small">High</span><b>${money(p.highest_31_days)}</b></div>
      </div>
      <div class="ranges">${ranges}</div>
      ${graph(hist.points || [])}
      <div class="legend muted"><span><span class="key"></span>You pay${hist.club ? " (Club+)" : ""}</span><span><span class="key shelf2"></span>Shelf price</span></div>
    `);
    this.shadowRoot.getElementById("pick")?.addEventListener("change", (e) => {
      this._chosen = e.target.value;
      this._load();
    });
    this.shadowRoot.getElementById("hero")?.addEventListener("click", () => this.moreInfo(p.entity_id));
    this.shadowRoot.querySelectorAll("[data-days]").forEach((b) =>
      b.addEventListener("click", () => {
        this._days = Number(b.dataset.days);
        this._load();
      })
    );
  }
  getCardSize() {
    return 6;
  }
}

/* ------------------------------------------------------------------ 2. Search */

class SearchCard extends NWCard {
  get css() {
    return `
      form { display: flex; gap: 8px; margin-bottom: 12px; }
      form input { flex: 1; min-width: 0; }
      .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 10px; }
      .tile { border: 1px solid var(--divider-color, rgba(127,127,127,.25)); border-radius: 12px; padding: 8px; cursor: pointer;
              display: flex; flex-direction: column; gap: 4px; position: relative; transition: border-color .15s; }
      .tile:hover { border-color: var(--primary-color); }
      .tile img { width: 100%; aspect-ratio: 1; object-fit: contain; background: #fff; border-radius: 8px; }
      .tile .n { font-size: .85em; line-height: 1.25; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
      .tile .act { margin-top: auto; font-size: .8em; font-weight: 600; color: var(--primary-color); }
      .tile .chip { white-space: normal; }
      .tile.on { border-color: #28aa50; cursor: default; }
      .tile.on .act { color: #28aa50; }
      .lists { margin-bottom: 8px; width: 100%; }
    `;
  }
  static getStubConfig() {
    return { title: "Find a product" };
  }
  async fetch(fresh) {
    return getProducts(this._hass, fresh);
  }
  render() {
    const lists = this._data?.lists || [];
    if (this._data && !lists.length) return this.frame(`<div class="empty">Add the price tracker first (Settings → Devices and services → New World → Add service).</div>`);
    const lid = this._list || this._config.list_id || lists[0]?.id;
    const results = this._results;
    const tiles = results
      ? results.results.length
        ? `<div class="grid">${results.results
            .map(
              (r, i) => `<div class="tile ${r.on_list ? "on" : ""}" data-i="${i}">
                ${r.image ? `<img src="${esc(r.image)}" alt="" loading="lazy">` : ""}
                <div class="n">${esc(r.name)}</div>
                <div class="muted small">${esc(r.size || "")}</div>
                <div><span class="price">${money(r.price)}</span><span class="muted small">${perText(r)}</span></div>
                ${r.deal ? `<div><span class="chip deal">${esc(r.deal)}</span></div>` : ""}
                <div class="act">${r.on_list ? "✓ Tracking" : r.busy ? "Adding…" : "+ Track"}</div>
              </div>`
            )
            .join("")}</div>`
        : `<div class="empty">Nothing at ${esc(results.store)} matched. Try other words.</div>`
      : `<div class="empty small">Search by name, or paste a product link from newworld.co.nz. Click a product to track it.</div>`;
    this.frame(`
      ${lists.length > 1 ? `<select class="lists" id="list">${lists.map((l) => `<option value="${esc(l.id)}" ${l.id === lid ? "selected" : ""}>Add to: ${esc(l.name)}</option>`).join("")}</select>` : ""}
      <form id="f"><input id="q" placeholder="Search New World…" value="${esc(this._q || "")}"><button ${this._busy ? "disabled" : ""}>${this._busy ? "…" : "Search"}</button></form>
      ${this._searchError ? `<div class="err">${esc(this._searchError)}</div>` : ""}
      ${tiles}
    `);
    const root = this.shadowRoot;
    root.getElementById("list")?.addEventListener("change", (e) => {
      this._list = e.target.value;
      this._results = null;
      this.render();
    });
    root.getElementById("f").addEventListener("submit", async (e) => {
      e.preventDefault();
      this._q = root.getElementById("q").value.trim();
      if (!this._q) return;
      this._busy = true;
      this._searchError = null;
      this.render();
      try {
        this._results = await this._hass.callWS({ type: "new_world/search", list_id: lid, query: this._q });
      } catch (err) {
        this._searchError = err?.message || String(err);
      }
      this._busy = false;
      this.render();
    });
    root.querySelectorAll(".tile").forEach((t) =>
      t.addEventListener("click", async () => {
        const r = this._results.results[Number(t.dataset.i)];
        if (r.on_list || r.busy) return;
        r.busy = true;
        this.render();
        try {
          await this._hass.callWS({ type: "new_world/add", list_id: lid, product_id: r.product_id });
          r.on_list = true;
          cache.at = 0;
        } catch (err) {
          this._searchError = err?.message || String(err);
        }
        r.busy = false;
        this.render();
      })
    );
  }
  getCardSize() {
    return 5;
  }
}

/* ------------------------------------------------------------------ 3. Prices */

function filtered(products, config) {
  return products.filter(
    (p) => (!config.list_id || p.list_id === config.list_id) && (!config.store_id || p.store_id === config.store_id)
  );
}

function priceRow(p, extra = "") {
  return `<div class="row clickable" data-entity="${esc(p.entity_id || "")}">
    ${p.image ? `<img class="thumb" src="${esc(p.image)}" alt="" loading="lazy">` : `<div class="thumb"></div>`}
    <div class="grow">
      <div class="ellip">${esc(label(p))}</div>
      <div class="muted small ellip">${esc(shortStore(p.store))}${extra}</div>
      <div>${p.deal ? `<span class="chip deal">${esc(p.deal)}</span>` : ""}${
        p.lowest_in_31_days ? `<span class="chip low">31-day low</span>` : ""
      }${!p.sold_here ? `<span class="chip">Not sold here now</span>` : ""}</div>
    </div>
    <div class="price">${money(p.price)}<span class="muted small">${perText(p)}</span></div>
  </div>`;
}

class PricesCard extends NWCard {
  static getStubConfig() {
    return { title: "Tracked prices" };
  }
  render() {
    if (!this._data) return this.frame(`<div class="empty">Loading…</div>`);
    let rows = filtered(this._data.products, this._config);
    const sort = this._config.sort || "name";
    rows = [...rows].sort((a, b) =>
      sort === "price" ? (a.price ?? 1e9) - (b.price ?? 1e9) :
      sort === "deals" ? (!!b.deal - !!a.deal) || (!!b.lowest_in_31_days - !!a.lowest_in_31_days) || label(a).localeCompare(label(b)) :
      label(a).localeCompare(label(b)) || String(a.store).localeCompare(b.store)
    );
    this.frame(rows.length ? `<div class="list">${rows.map((p) => priceRow(p)).join("")}</div>` : `<div class="empty">Nothing tracked yet.</div>`);
    this.shadowRoot.querySelectorAll("[data-entity]").forEach((r) => r.addEventListener("click", () => this.moreInfo(r.dataset.entity)));
  }
  getCardSize() {
    return 2 + Math.ceil((this._data?.products?.length || 3) * 0.8);
  }
}

/* ------------------------------------------------------------------ 4. Specials */

class SpecialsCard extends NWCard {
  static getStubConfig() {
    return { title: "On special now" };
  }
  render() {
    if (!this._data) return this.frame(`<div class="empty">Loading…</div>`);
    const rows = filtered(this._data.products, this._config)
      .filter((p) => p.sold_here && (p.deal || p.lowest_in_31_days || (p.shelf && p.price < p.shelf)))
      .sort((a, b) => (b.shelf - b.price || 0) - (a.shelf - a.price || 0));
    const total = rows.reduce((t, p) => t + Math.max(0, (p.shelf ?? p.price) - p.price), 0);
    this.frame(
      rows.length
        ? `<div class="muted small" style="margin:-6px 0 6px">Save ${money(total)} on ${rows.length} product${rows.length === 1 ? "" : "s"} compared with shelf prices</div>
           <div class="list">${rows
             .map((p) => priceRow(p, p.shelf > p.price ? ` · <span style="color:#28aa50">save ${money(p.shelf - p.price)}</span> on ${money(p.shelf)}` : ""))
             .join("")}</div>`
        : `<div class="empty">Nothing you track is on special right now.</div>`
    );
    this.shadowRoot.querySelectorAll("[data-entity]").forEach((r) => r.addEventListener("click", () => this.moreInfo(r.dataset.entity)));
  }
}

/* ------------------------------------------------------------------ 5. Basket */

class BasketCard extends NWCard {
  get css() {
    return `
      .bar { height: 10px; border-radius: 5px; background: var(--primary-color); opacity: .35; margin-top: 4px; }
      .best .bar { background: #28aa50; opacity: 1; }
      .best .price { color: #28aa50; }
      .list > div { padding: 8px 0; }
      h4 { margin: 10px 0 2px; font-weight: 500; }
    `;
  }
  static getStubConfig() {
    return { title: "Basket by store" };
  }
  render() {
    if (!this._data) return this.frame(`<div class="empty">Loading…</div>`);
    const lists = this._data.lists.filter((l) => !this._config.list_id || l.id === this._config.list_id);
    const parts = lists.map((l) => {
      const mine = this._data.products.filter((p) => p.list_id === l.id && p.sold_here && p.price !== null);
      // only products every store has, so the totals compare like with like
      const ids = [...new Set(mine.map((p) => p.product_id))].filter((id) => l.stores.every((s) => mine.some((p) => p.product_id === id && p.store_id === s.id)));
      if (l.stores.length < 2) return `<h4>${esc(l.name)}</h4><div class="muted small">Add another store to this list to compare.</div>`;
      const rows = l.stores
        .map((s) => ({ s, total: ids.reduce((t, id) => t + mine.find((p) => p.product_id === id && p.store_id === s.id).price, 0) }))
        .sort((a, b) => a.total - b.total);
      const max = Math.max(...rows.map((r) => r.total), 0.01);
      return `<h4>${esc(l.name)}</h4><div class="muted small">${ids.length} product${ids.length === 1 ? "" : "s"} every store sells</div>
        <div class="list">${rows
          .map((r, i) => `<div class="${i === 0 ? "best" : ""}"><div class="row"><div class="grow">${esc(shortStore(r.s.name))}${
            r.s.club ? ` <span class="chip club">Club+</span>` : ""}${i === 0 ? ` <span class="chip low">Cheapest</span>` : ` <span class="muted small">+${money(r.total - rows[0].total)}</span>`}</div>
            <div class="price">${money(r.total)}</div></div><div class="bar" style="width:${(100 * r.total) / max}%"></div></div>`)
          .join("")}</div>`;
    });
    this.frame(parts.join("") || `<div class="empty">No watch lists yet.</div>`);
  }
}

/* ------------------------------------------------------------------ 6. Summary */

class SummaryCard extends NWCard {
  get css() {
    return `
      .tiles { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
      .tile { background: var(--secondary-background-color, rgba(127,127,127,.08)); border-radius: 12px; padding: 12px; }
      .tile b { display: block; font-size: 1.8em; font-weight: 600; margin-top: 2px; }
      .good b { color: #28aa50; } .bad b { color: #e61e3c; }
      .people { margin-top: 12px; }
      .people .row { padding: 4px 0; }
    `;
  }
  static getStubConfig() {
    return { title: "Last 30 days", days: 30 };
  }
  async fetch() {
    return this._hass.callWS({ type: "new_world/summary", days: this._config.days || 30 });
  }
  _signature(hass) {
    // the accounts' "Shops kept" sensors change when a new shop arrives
    return Object.keys(hass.states).filter((id) => id.startsWith("sensor.new_world_") && id.endsWith("_shops_kept")).map((id) => hass.states[id].state).join("|");
  }
  render() {
    if (!this._data) return this.frame(`<div class="empty">Loading…</div>`);
    const { spent, saved } = this._data;
    const s = saved?.total;
    const names = [...new Set([...Object.keys(spent.people), ...Object.keys(saved?.people || {})])];
    this.frame(`
      <div class="tiles">
        <div class="tile"><span class="muted small">Spent</span><b>${money(spent.total)}</b></div>
        <div class="tile ${s > 0 ? "good" : s < 0 ? "bad" : ""}"><span class="muted small">${s < 0 ? "Paid over average" : "Saved"}</span><b>${saved ? money(Math.abs(s)) : "–"}</b>
          <span class="muted small">${saved ? `on ${saved.items} tracked item${saved.items === 1 ? "" : "s"}` : "add the price tracker"}</span></div>
      </div>
      ${names.length > 1 ? `<div class="people">${names
        .map((n) => `<div class="row"><div class="grow">${esc(n)}</div><div class="muted">${money(spent.people[n] || 0)} spent</div>${
          saved ? `<div style="min-width:90px;text-align:right">${money(saved.people[n] || 0)} saved</div>` : ""}</div>`)
        .join("")}</div>` : ""}
      <div class="muted small" style="margin-top:10px">Saved compares what you paid for tracked products with their average price in the 31 days before.</div>
    `);
  }
}

/* ------------------------------------------------------------------ 7. Last shop */

class LastShopCard extends NWCard {
  get css() {
    return `
      .shop { padding: 4px 0 10px; }
      .shop + .shop { border-top: 1px solid var(--divider-color, rgba(127,127,127,.2)); padding-top: 12px; }
      .items { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
      .items img { width: 38px; height: 38px; object-fit: contain; background: #fff; border-radius: 8px; }
      .more { font-size: .8em; align-self: center; }
      details summary { cursor: pointer; font-size: .85em; color: var(--primary-color); margin-top: 6px; }
      details .row { padding: 3px 0; font-size: .9em; }
    `;
  }
  static getStubConfig() {
    return { title: "Last shop" };
  }
  async fetch() {
    return this._hass.callWS({ type: "new_world/shops" });
  }
  _signature(hass) {
    return Object.keys(hass.states).filter((id) => id.startsWith("sensor.new_world_") && id.endsWith("_last_shop")).map((id) => hass.states[id].state).join("|");
  }
  render() {
    if (!this._data) return this.frame(`<div class="empty">Loading…</div>`);
    const people = this._data.people.filter((p) => !this._config.account || p.account.toLowerCase() === String(this._config.account).toLowerCase());
    this.frame(
      people.length
        ? people
            .map((s) => {
              const when = s.time ? new Date(s.time) : null;
              const pics = s.items.filter((i) => i.image).slice(0, 12);
              return `<div class="shop">
                <div class="row"><div class="grow"><b>${esc(s.account)}</b> <span class="muted small">${esc(shortStore(s.store) || "")}${
                  s.source === "ONLINE" ? " · online" : ""}</span><div class="muted small">${
                  when ? when.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }) : ""
                } · ${s.items.length} item${s.items.length === 1 ? "" : "s"}</div></div><div class="price">${money(s.total)}</div></div>
                <div class="items">${pics.map((i) => `<img src="${esc(i.image)}" title="${esc(i.name)}" alt="">`).join("")}${
                  s.items.length > pics.length ? `<span class="muted more">+${s.items.length - pics.length}</span>` : ""}</div>
                ${s.items.length ? `<details><summary>Show items</summary>${s.items
                  .map((i) => `<div class="row"><div class="grow ellip">${esc(i.name)}</div><div class="muted small">${
                    i.quantity ?? ""}${i.unit === "kg" ? " kg" : i.quantity > 1 ? "×" : ""}</div><div>${money(i.price)}</div></div>`)
                  .join("")}</details>` : ""}
              </div>`;
            })
            .join("")
        : `<div class="empty">No shops yet. Add a person's account under Settings → Devices and services → New World.</div>`
    );
  }
}

/* ------------------------------------------------------------------ card settings */

class ProductEditor extends HTMLElement {
  setConfig(config) {
    this._config = { ...config };
    this.render();
  }
  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) getProducts(hass).then((d) => { this._products = d.products; this.render(); });
  }
  render() {
    if (!this._config) return;
    const opts = (this._products || [])
      .map((p) => `<option value="${esc(productKey(p))}" ${productKey(p) === this._config.product ? "selected" : ""}>${esc(label(p))} · ${esc(shortStore(p.store))}</option>`)
      .join("");
    this.innerHTML = `<div style="display:grid;gap:12px;padding:8px 0">
      <label>Product<br><select id="p" style="width:100%;padding:8px"><option value="">First on the list</option>${opts}</select></label>
      <label><input type="checkbox" id="k" ${this._config.picker !== false ? "checked" : ""}> Show a product picker on the card</label>
      <label>Graph covers<br><select id="d" style="padding:8px">${[31, 90, 365].map((d) => `<option value="${d}" ${(this._config.days || 31) === d ? "selected" : ""}>${d === 365 ? "1 year" : d + " days"}</option>`).join("")}</select></label>
    </div>`;
    const set = (k, v) => {
      this._config = { ...this._config, [k]: v };
      if (v === "" || v === undefined) delete this._config[k];
      this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: this._config }, bubbles: true, composed: true }));
    };
    this.querySelector("#p").addEventListener("change", (e) => set("product", e.target.value));
    this.querySelector("#k").addEventListener("change", (e) => set("picker", e.target.checked));
    this.querySelector("#d").addEventListener("change", (e) => set("days", Number(e.target.value)));
  }
}

/* ------------------------------------------------------------------ register */

const CARDS = [
  ["new-world-product-card", ProductCard, "New World product", "A product's picture, price, deal and 31-day figures, with a graph of the shelf price and what you pay."],
  ["new-world-search-card", SearchCard, "New World search", "Search New World and click a product's picture to track it."],
  ["new-world-prices-card", PricesCard, "New World prices", "Every tracked product with today's price, specials and 31-day lows."],
  ["new-world-specials-card", SpecialsCard, "New World specials", "Only what you track that is on special or at its lowest in 31 days."],
  ["new-world-basket-card", BasketCard, "New World basket", "What a watch list costs at each of its stores, cheapest first."],
  ["new-world-summary-card", SummaryCard, "New World spent and saved", "Spent, and saved compared with average prices, over the last 30 days."],
  ["new-world-last-shop-card", LastShopCard, "New World last shop", "Each person's latest shop, with its items."],
];

for (const [tag, cls] of CARDS) if (!customElements.get(tag)) customElements.define(tag, cls);
if (!customElements.get("new-world-product-card-editor")) customElements.define("new-world-product-card-editor", ProductEditor);

window.customCards = window.customCards || [];
for (const [type, , name, description] of CARDS) {
  if (!window.customCards.some((c) => c.type === type)) window.customCards.push({ type, name, description, preview: false });
}
console.info(`%c NEW WORLD CARDS %c ${VERSION} `, "background:#e61e3c;color:#fff", "background:#333;color:#fff");
