(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const state = {
    report: null,
    filter: "all",
    mode: "text",
    imageFile: null,
    busy: false,
    activeStore: null,
    storeBusy: false,
  };

  const STATUS = {
    buy: { label: "Можно покупать", short: "Можно покупать" },
    maybe: { label: "Нужно проверить", short: "Проверить" },
    out: { label: "Нет в наличии", short: "Нет в наличии" },
    not_found: { label: "Не найдено", short: "Не найдено" },
    error: { label: "Ошибка проверки", short: "Ошибка" },
  };
  const MAIN_STATUSES = ["buy", "maybe", "out", "not_found"];
  const STATUS_ORDER = { buy: 0, maybe: 1, out: 2, not_found: 3, error: 4 };

  const dom = {
    storeName: $("#storeName"),
    shopCode: $("#shopCode"),
    checkedAt: $("#checkedAt"),
    heroDiscount: $("#heroDiscount"),
    orbCaption: $("#orbCaption"),
    stats: $("#stats"),
    filters: $("#filters"),
    items: $("#items"),
    emptyState: $("#emptyState"),
    formSection: $("#formSection"),
    newCheckBtn: $("#newCheckBtn"),
    emptyCheckBtn: $("#emptyCheckBtn"),
    closeFormBtn: $("#closeFormBtn"),
    refreshBtn: $("#refreshBtn"),
    formError: $("#formError"),
    submitBtn: $("#submitBtn"),
    discountSelect: $("#discountSelect"),
    listText: $("#listText"),
    imageInput: $("#imageInput"),
    dropzone: $("#dropzone"),
    dropTitle: $("#dropTitle"),
    dropSub: $("#dropSub"),
    busyOverlay: $("#busyOverlay"),
    toast: $("#toast"),
    disclaimer: $("#disclaimer"),
    changeStoreBtn: $("#changeStoreBtn"),
    storeModal: $("#storeModal"),
    storeModalBackdrop: $("#storeModalBackdrop"),
    storeModalClose: $("#storeModalClose"),
    modalCurrentStore: $("#modalCurrentStore"),
    storeSearchForm: $("#storeSearchForm"),
    storeSearchInput: $("#storeSearchInput"),
    storeSearchBtn: $("#storeSearchBtn"),
    storeResults: $("#storeResults"),
    storeSearchError: $("#storeSearchError"),
    storeCodeInput: $("#storeCodeInput"),
    storeCodeBtn: $("#storeCodeBtn"),
  };

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = String(value);
      else if (key === "dataset") Object.assign(node.dataset, value);
      else if (key.startsWith("on") && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (value === true) node.setAttribute(key, "");
      else node.setAttribute(key, String(value));
    }
    for (const child of children.flat(3)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function money(kopecks) {
    if (kopecks === null || kopecks === undefined) return "—";
    const value = Number(kopecks) / 100;
    const fraction = Math.abs(Number(kopecks)) % 100 ? 2 : 0;
    return value.toLocaleString("ru-RU", {
      minimumFractionDigits: fraction,
      maximumFractionDigits: 2,
    }) + " ₽";
  }

  function priceText(candidate) {
    return candidate.price_display || money(candidate.price_kopecks);
  }

  function stockText(candidate) {
    if (candidate.in_stock === true) {
      return candidate.stock_qty !== null && candidate.stock_qty !== undefined
        ? `в наличии ${candidate.stock_qty} шт`
        : "в наличии";
    }
    if (candidate.in_stock === false) return "нет в наличии";
    return "наличие не указано";
  }

  function isCardPrice(candidate) {
    return candidate.price_kind === "card" || candidate.price_label === "по карте Магнит Плюс";
  }

  function sourcePills(item) {
    const pills = [];
    if (item.source_price_kopecks !== null && item.source_price_kopecks !== undefined) {
      pills.push(el("span", { class: "meta-pill source" }, `В источнике: ${item.source_price_label || money(item.source_price_kopecks)}`));
    }
    if (item.source_qty !== null && item.source_qty !== undefined) {
      pills.push(el("span", { class: "meta-pill source" }, `${item.source_qty} шт в источнике`));
    }
    return pills;
  }

  function makeThumb(candidate) {
    const wrap = el("div", { class: "item-thumb" });
    if (candidate && candidate.image) {
      const img = el("img", { src: candidate.image, alt: "", loading: "lazy", referrerpolicy: "no-referrer" });
      img.addEventListener("error", () => {
        img.remove();
        wrap.textContent = "М";
      });
      wrap.append(img);
    } else {
      wrap.textContent = "М";
    }
    return wrap;
  }

  function externalLink(url, text, cls) {
    return el("a", { class: cls, href: url || "#", target: "_blank", rel: "noopener noreferrer" }, text);
  }

  function noteNode(text) {
    if (!text) return null;
    // The card-price fact is already repeated in the meta row.
    if (text.toLowerCase().startsWith("цена магнита указана по карте")) return null;
    return el("p", { class: "item-note" }, text);
  }

  function statusPill(item) {
    const status = item.status || "error";
    return el("span", { class: "status-pill" }, item.status_label || (STATUS[status] && STATUS[status].label) || status);
  }

  function itemHead(item, options = {}) {
    const product = item.product || {};
    const children = [el("div", { class: "item-index" }, String(item.position || "•"))];
    if (options.thumb) children.push(makeThumb(product));
    const mainChildren = [];
    if (options.sourceLabel) {
      mainChildren.push(el("div", { class: "source-label" }, options.sourceLabel));
    }
    if (options.titleLink && product.url) {
      mainChildren.push(el("h3", { class: "item-title" }, externalLink(product.url, product.name || item.source_name, "")));
    } else {
      mainChildren.push(el("h3", { class: "item-title" }, options.title || item.source_name || "Товар"));
    }
    children.push(el("div", { class: "item-main" }, ...mainChildren));
    children.push(statusPill(item));
    return el("div", { class: "item-head" }, ...children);
  }

  function renderBuy(item) {
    const product = item.product || {};
    const discount = item.discount_percent || 0;
    const card = el("article", { class: "item status-buy" });
    card.append(itemHead(item, {
      thumb: true,
      sourceLabel: `Из списка: ${item.source_name}`,
      titleLink: true,
    }));

    const priceMain = el("div", { class: "price-main" },
      el("small", {}, discount > 0 ? `после скидки ${discount}%` : "цена"),
      el("strong", {}, product.final_price_label || money(product.price_kopecks)),
    );

    const meta = el("div", { class: "price-meta" });
    meta.append(el("span", { class: "meta-pill stock-ok" }, `✓ ${stockText(product)}`));
    meta.append(el("span", { class: `meta-pill${isCardPrice(product) ? " card-price" : ""}` },
      `${priceText(product)}${product.price_label ? ` · ${product.price_label}` : ""}`));
    for (const pill of sourcePills(item)) meta.append(pill);

    const link = externalLink(product.url, "Открыть в Магните", "item-link");
    link.append(el("span", {}, "↗"));
    card.append(el("div", { class: "price-row" }, priceMain, meta, link));
    const note = noteNode(item.note);
    if (note) card.append(note);
    return card;
  }

  function renderMaybe(item) {
    const discount = item.discount_percent || 0;
    const card = el("article", { class: "item status-maybe" });
    card.append(itemHead(item, {
      thumb: false,
      sourceLabel: "Из списка",
      title: item.source_name,
    }));

    const meta = el("div", { class: "price-meta", style: "margin-top:12px" });
    for (const pill of sourcePills(item)) meta.append(pill);
    if (meta.childElementCount) card.append(meta);
    const note = noteNode(item.note || "Точное совпадение не подтверждено. Проверь название и вес или пришли карточку «Покупка».");
    if (note) card.append(note);

    const list = el("div", { class: "candidates" });
    for (const candidate of (item.candidates || []).slice(0, 3)) {
      const inStock = candidate.in_stock === true;
      const row = el("div", { class: `candidate ${inStock ? "in-stock" : "out-stock"}` });
      const main = el("div", { class: "candidate-main" },
        externalLink(candidate.url, candidate.name, "candidate-name"),
        el("span", { class: "candidate-sub" },
          `${stockText(candidate)}${candidate.score !== undefined ? ` · совпадение ${Math.round(candidate.score * 100)}%` : ""}`),
      );
      let priceNode;
      if (inStock && candidate.price_kopecks !== null && candidate.price_kopecks !== undefined) {
        const final = discount > 0 && candidate.final_price_label ? candidate.final_price_label : priceText(candidate);
        const detail = discount > 0
          ? `${priceText(candidate)}${candidate.price_label ? ` · ${candidate.price_label}` : ""}`
          : (candidate.price_label || "");
        priceNode = el("div", { class: "candidate-price" },
          el("strong", {}, final),
          el("small", {}, discount > 0 ? `после скидки ${discount}% · ${detail}` : detail),
        );
      } else {
        priceNode = el("div", { class: "candidate-price" },
          el("span", { class: "candidate-no" }, inStock ? "цена не указана" : "сейчас нет"),
        );
      }
      const arrow = externalLink(candidate.url, "↗", "candidate-arrow");
      row.append(main, priceNode, arrow);
      list.append(row);
    }
    card.append(list);
    return card;
  }

  function renderOut(item) {
    const product = item.product || {};
    const card = el("article", { class: "item status-out" });
    card.append(itemHead(item, {
      thumb: true,
      sourceLabel: `Из списка: ${item.source_name}`,
      titleLink: true,
    }));
    card.append(el("p", { class: "item-message" }, "Сейчас нет в наличии в этом магазине — по данным сайта Магнита."));
    const meta = el("div", { class: "price-meta", style: "margin-top:12px" });
    for (const pill of sourcePills(item)) meta.append(pill);
    if (meta.childElementCount) card.append(meta);
    return card;
  }

  function renderNotFound(item) {
    const card = el("article", { class: "item status-not_found" });
    card.append(itemHead(item, {
      thumb: false,
      sourceLabel: "Из списка",
      title: item.source_name,
    }));
    const meta = el("div", { class: "price-meta", style: "margin-top:12px" });
    for (const pill of sourcePills(item)) meta.append(pill);
    if (meta.childElementCount) card.append(meta);
    const note = noteNode(item.note || "В каталоге этого магазина не найдено достаточно близкого товара. Пришли карточку «Покупка» из бота для точной проверки.");
    if (note) card.append(note);
    return card;
  }

  function renderError(item) {
    const card = el("article", { class: "item status-error" });
    card.append(itemHead(item, {
      thumb: false,
      sourceLabel: "Из списка",
      title: item.source_name,
    }));
    card.append(el("p", { class: "item-message" }, item.error || item.note || "Не удалось проверить товар."));
    return card;
  }

  const RENDERERS = { buy: renderBuy, maybe: renderMaybe, out: renderOut, not_found: renderNotFound, error: renderError };

  function availableFilters() {
    const summary = (state.report && state.report.summary) || {};
    const filters = [{ key: "all", label: "Все", count: summary.total || 0 }];
    for (const key of MAIN_STATUSES) {
      if ((summary[key] || 0) > 0) filters.push({ key, label: key === "maybe" ? "Проверить" : STATUS[key].label, count: summary[key] });
    }
    if ((summary.error || 0) > 0) filters.push({ key: "error", label: "Ошибки", count: summary.error });
    return filters;
  }

  function renderStats() {
    const report = state.report;
    const summary = (report && report.summary) || {};
    const container = dom.stats;
    container.replaceChildren();
    const defs = [
      ["buy", "Можно покупать", "stat-buy"],
      ["maybe", "Нужно проверить", "stat-maybe"],
      ["out", "Нет в наличии", "stat-out"],
      ["not_found", "Не найдено", "stat-not_found"],
    ];
    if ((summary.error || 0) > 0) defs.push(["error", "Ошибки", "stat-out"]);
    for (const [key, label, cls] of defs) {
      const value = report ? (summary[key] || 0) : "—";
      const btn = el("button", {
        type: "button",
        class: `stat ${cls}${state.filter === key ? " active" : ""}`,
        "aria-pressed": state.filter === key ? "true" : "false",
        onclick: () => {
          if (!report) return;
          setFilter(state.filter === key ? "all" : key);
        },
      },
      el("span", { class: "stat-dot" }),
      el("small", {}, label),
      el("strong", {}, String(value)));
      container.append(btn);
    }
  }

  function renderFilters() {
    const container = dom.filters;
    container.replaceChildren();
    if (!state.report) return;
    for (const filter of availableFilters()) {
      const btn = el("button", {
        type: "button",
        role: "tab",
        "aria-selected": state.filter === filter.key ? "true" : "false",
        class: `filter-chip${state.filter === filter.key ? " active" : ""}`,
        onclick: () => setFilter(filter.key),
      }, filter.label, el("span", { class: "n" }, String(filter.count)));
      container.append(btn);
    }
  }

  function renderItems() {
    const container = dom.items;
    container.replaceChildren();
    if (!state.report) return;
    const all = state.report.items || [];
    const ordered = [...all].sort((a, b) => (
      (STATUS_ORDER[a.status] ?? 9) - (STATUS_ORDER[b.status] ?? 9)
      || (a.position || 0) - (b.position || 0)
    ));
    const items = state.filter === "all" ? ordered : ordered.filter((item) => item.status === state.filter);
    if (!items.length) {
      container.append(el("div", { class: "mini-empty" },
        el("strong", {}, "В этой категории пока ничего нет"),
        "Попробуй другой фильтр или проверь новый список."));
      return;
    }
    items.forEach((item, index) => {
      const renderer = RENDERERS[item.status] || renderError;
      const card = renderer(item);
      card.style.animationDelay = `${Math.min(index * 35, 280)}ms`;
      container.append(card);
    });
  }

  function setFilter(next) {
    state.filter = next;
    renderStats();
    renderFilters();
    renderItems();
  }

  function normalizeActiveStore(store) {
    if (!store) return null;
    return {
      code: store.code || "",
      address: store.address || "",
      format: store.format || "Магазин Магнита",
      type_code: store.type_code || "",
      format_confirmed: store.format_confirmed !== false,
      label: store.label || [store.format, store.address].filter(Boolean).join(" · "),
    };
  }

  function renderStoreHeader() {
    const store = state.activeStore || (state.report && state.report.store);
    if (!store) return;
    const label = store.label || [store.format, store.address].filter(Boolean).join(" · ") || "Магазин не выбран";
    if (label) dom.storeName.textContent = label;
    dom.shopCode.textContent = store.code || "—";
    if (dom.modalCurrentStore) {
      dom.modalCurrentStore.textContent = store.code ? `${label} · код ${store.code}` : "Магазин не выбран";
    }
  }

  async function fetchActiveStore() {
    try {
      const response = await fetch("/api/store", { cache: "no-store" });
      const data = await response.json();
      if (response.ok && data.ok && data.store) {
        state.activeStore = normalizeActiveStore(data.store);
        renderStoreHeader();
      }
    } catch (error) {
      console.error(error);
    }
  }

  function renderReport(report) {
    state.report = report;
    if (!state.activeStore && report.store) {
      state.activeStore = normalizeActiveStore(report.store);
    }
    const available = new Set(availableFilters().map((f) => f.key));
    if (!available.has(state.filter)) state.filter = "all";

    renderStoreHeader();
    dom.checkedAt.textContent = report.created_at_label || "—";

    const discount = report.discount_percent;
    dom.heroDiscount.textContent = discount === null || discount === undefined ? "—" : (discount === 0 ? "0%" : `−${discount}%`);
    dom.orbCaption.textContent = discount === null || discount === undefined ? "разные" : (discount === 0 ? "без скидки" : "скидки");

    if (report.disclaimer) dom.disclaimer.textContent = report.disclaimer;
    dom.emptyState.hidden = true;
    renderStats();
    renderFilters();
    renderItems();
  }

  function renderEmpty() {
    state.report = null;
    state.filter = "all";
    renderStoreHeader();
    dom.items.replaceChildren();
    dom.filters.replaceChildren();
    dom.checkedAt.textContent = "—";
    dom.heroDiscount.textContent = "—";
    dom.orbCaption.textContent = "источника";
    dom.emptyState.hidden = false;
    renderStats();
  }

  function renderFailure(message) {
    dom.items.replaceChildren(el("div", { class: "mini-empty" },
      el("strong", {}, "Не удалось загрузить сводку"),
      message || "Попробуй обновить страницу."));
    dom.emptyState.hidden = true;
  }

  function showToast(message, isError = false) {
    dom.toast.textContent = message;
    dom.toast.className = `toast${isError ? " error" : ""}`;
    dom.toast.hidden = false;
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => { dom.toast.hidden = true; }, 4200);
  }

  function setBusy(busy) {
    state.busy = busy;
    dom.busyOverlay.hidden = !busy;
    dom.submitBtn.disabled = busy;
    dom.refreshBtn.disabled = busy;
    dom.newCheckBtn.disabled = busy;
  }

  async function fetchLatest(showSuccess = false) {
    try {
      const [storeRes, response] = await Promise.all([
        fetch("/api/store", { cache: "no-store" }).catch(() => null),
        fetch("/api/latest", { cache: "no-store" }),
      ]);
      if (storeRes && storeRes.ok) {
        const storeData = await storeRes.json().catch(() => null);
        if (storeData && storeData.ok && storeData.store) {
          state.activeStore = normalizeActiveStore(storeData.store);
          renderStoreHeader();
        }
      }
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || "Ошибка загрузки");
      if (data.report) {
        renderReport(data.report);
      } else {
        renderEmpty();
      }
      if (showSuccess) showToast("Данные обновлены");
    } catch (error) {
      if (showSuccess) showToast("Не удалось обновить данные", true);
      else console.error(error);
    }
  }

  async function loadInitial() {
    try {
      const [storeRes, latestRes] = await Promise.all([
        fetch("/api/store", { cache: "no-store" }).catch(() => null),
        fetch("/api/latest", { cache: "no-store" }),
      ]);
      if (storeRes && storeRes.ok) {
        const storeData = await storeRes.json().catch(() => null);
        if (storeData && storeData.ok && storeData.store) {
          state.activeStore = normalizeActiveStore(storeData.store);
          renderStoreHeader();
        }
      }
      const data = await latestRes.json();
      if (!latestRes.ok || !data.ok) throw new Error(data.error || "Ошибка загрузки");
      if (data.report) renderReport(data.report);
      else renderEmpty();
    } catch (error) {
      await fetchActiveStore();
      renderEmpty();
      showToast("Не удалось загрузить последнюю проверку", true);
    }
  }

  // ------------------------------------------------------------------ form
  function setFormVisible(visible) {
    dom.formSection.hidden = !visible;
    if (visible) {
      dom.formError.hidden = true;
      setTimeout(() => {
        dom.formSection.scrollIntoView({ behavior: "smooth", block: "start" });
        if (state.mode === "text") dom.listText.focus({ preventScroll: true });
      }, 40);
    }
  }

  function setMode(mode) {
    state.mode = mode;
    document.querySelectorAll(".mode-btn").forEach((btn) => {
      const active = btn.dataset.mode === mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("#modeText").hidden = mode !== "text";
    $("#modeImage").hidden = mode !== "image";
    dom.formError.hidden = true;
  }

  function setImageFile(file) {
    state.imageFile = file || null;
    if (file) {
      dom.dropzone.classList.add("has-file");
      dom.dropTitle.textContent = file.name;
      dom.dropSub.textContent = "Файл выбран. Нажми, чтобы заменить.";
    } else {
      dom.dropzone.classList.remove("has-file");
      dom.dropTitle.textContent = "Перетащи скриншот сюда";
      dom.dropSub.textContent = "или нажми, чтобы выбрать файл";
    }
  }

  function showFormError(message) {
    dom.formError.textContent = message;
    dom.formError.hidden = false;
  }

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("Не удалось прочитать файл."));
      reader.readAsDataURL(file);
    });
  }

  async function submitCheck() {
    if (state.busy) return;
    dom.formError.hidden = true;
    if (state.mode === "text") {
      const text = dom.listText.value.trim();
      if (!text) {
        showFormError("Вставь список товаров или переключись на скриншот.");
        dom.listText.focus();
        return;
      }
      await runCheckRequest("/api/check", {
        text,
        discount: Number(dom.discountSelect.value),
      });
    } else {
      if (!state.imageFile) {
        showFormError("Выбери скриншот со списком.");
        return;
      }
      if (state.imageFile.size > 12 * 1024 * 1024) {
        showFormError("Скриншот слишком большой. Максимум 12 МБ.");
        return;
      }
      try {
        const imageBase64 = await readFileAsBase64(state.imageFile);
        await runCheckRequest("/api/check-image", {
          image_base64: imageBase64,
          discount: Number(dom.discountSelect.value),
        });
      } catch (error) {
        showFormError(error.message || "Не удалось прочитать изображение.");
      }
    }
  }

  async function runCheckRequest(url, payload) {
    setBusy(true);
    try {
      const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      let data = null;
      try {
        data = await response.json();
      } catch (_) {
        data = null;
      }
      if (!response.ok || !data || !data.ok) {
        throw new Error((data && data.error) || "Не удалось проверить список.");
      }
      renderReport(data.report);
      dom.formSection.hidden = true;
      state.imageFile = null;
      dom.imageInput.value = "";
      setImageFile(null);
      window.scrollTo({ top: 0, behavior: "smooth" });
      const buy = data.report.summary ? data.report.summary.buy : 0;
      showToast(`Готово: можно покупать — ${buy}`);
    } catch (error) {
      showFormError(error.message || "Не удалось проверить список.");
    } finally {
      setBusy(false);
    }
  }

  // ------------------------------------------------------------ store modal
  function setStoreError(message) {
    dom.storeSearchError.textContent = message;
    dom.storeSearchError.hidden = false;
  }

  function openStoreModal() {
    dom.storeModal.hidden = false;
    document.body.style.overflow = "hidden";
    dom.storeSearchError.hidden = true;
    dom.storeResults.replaceChildren();
    dom.storeSearchInput.value = "";
    renderStoreHeader();
    setTimeout(() => dom.storeSearchInput.focus(), 40);
  }

  function closeStoreModal() {
    dom.storeModal.hidden = true;
    document.body.style.overflow = "";
  }

  function renderStoreResults(results, query) {
    dom.storeResults.replaceChildren();
    if (!results || !results.length) {
      dom.storeResults.append(el("div", { class: "store-empty" },
        `По запросу «${query}» магазины не нашлись. Уточни дом или попробуй только улицу — например, «Примерная 10 к 1».`));
      return;
    }
    for (const result of results) {
      const meta = `${result.format}${result.format_confirmed ? "" : " · формат по коду"} · код ${result.code}`;
      const btn = el("button", {
        type: "button",
        class: "store-result",
        onclick: () => saveStore({
          code: result.code,
          address: result.address,
          type_code: result.type_code,
        }, btn),
      },
      el("span", { class: "store-result-main" },
        el("span", { class: "store-result-address" }, result.address),
        el("span", { class: "store-result-meta" }, meta)),
      el("span", { class: "store-result-code" }, result.type_code || "—"),
      el("span", { class: "store-result-go" }, "Выбрать →"));
      dom.storeResults.append(btn);
    }
  }

  async function searchStores(event) {
    event.preventDefault();
    dom.storeSearchError.hidden = true;
    const query = dom.storeSearchInput.value.trim();
    if (query.length < 3) {
      setStoreError("Введи улицу и дом — хотя бы 3 символа.");
      return;
    }
    const button = dom.storeSearchBtn;
    button.disabled = true;
    const oldLabel = button.textContent;
    button.textContent = "Ищу…";
    dom.storeResults.replaceChildren(el("div", { class: "store-empty" }, "Ищу магазины по адресу…"));
    try {
      const response = await fetch(`/api/stores/search?q=${encodeURIComponent(query)}`, { cache: "no-store" });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || !data.ok) {
        throw new Error((data && data.error) || "Не удалось найти магазины.");
      }
      renderStoreResults(data.results || [], query);
    } catch (error) {
      dom.storeResults.replaceChildren();
      setStoreError(error.message || "Не удалось найти магазины.");
    } finally {
      button.disabled = false;
      button.textContent = oldLabel;
    }
  }

  async function saveStore(payload, button) {
    if (state.storeBusy) return;
    state.storeBusy = true;
    dom.storeSearchError.hidden = true;
    if (button) button.disabled = true;
    dom.storeCodeBtn.disabled = true;
    try {
      const response = await fetch("/api/store", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || !data.ok) {
        throw new Error((data && data.error) || "Не удалось выбрать магазин.");
      }
      state.activeStore = normalizeActiveStore(data.store);
      renderStoreHeader();
      closeStoreModal();
      await fetchLatest(false);
      window.scrollTo({ top: 0, behavior: "smooth" });
      showToast(`Магазин выбран: ${state.activeStore.format}`);
    } catch (error) {
      setStoreError(error.message || "Не удалось выбрать магазин.");
    } finally {
      state.storeBusy = false;
      if (button) button.disabled = false;
      dom.storeCodeBtn.disabled = false;
    }
  }

  async function applyStoreCode() {
    const value = dom.storeCodeInput.value.trim();
    if (!value) {
      setStoreError("Введи код магазина или ссылку с shopCode=…");
      return;
    }
    await saveStore({ value });
  }

  // --------------------------------------------------------------- listeners
  dom.changeStoreBtn.addEventListener("click", openStoreModal);
  dom.storeModalClose.addEventListener("click", closeStoreModal);
  dom.storeModalBackdrop.addEventListener("click", closeStoreModal);
  dom.storeSearchForm.addEventListener("submit", searchStores);
  dom.storeCodeBtn.addEventListener("click", applyStoreCode);
  dom.storeCodeInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      applyStoreCode();
    }
  });
  dom.refreshBtn.addEventListener("click", async () => {
    if (state.busy) return;
    dom.refreshBtn.disabled = true;
    await fetchLatest(true);
    dom.refreshBtn.disabled = false;
  });
  dom.newCheckBtn.addEventListener("click", () => setFormVisible(dom.formSection.hidden));
  dom.emptyCheckBtn.addEventListener("click", () => setFormVisible(true));
  dom.closeFormBtn.addEventListener("click", () => setFormVisible(false));

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => setMode(btn.dataset.mode));
  });

  dom.dropzone.addEventListener("click", () => dom.imageInput.click());
  dom.dropzone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      dom.imageInput.click();
    }
  });
  dom.imageInput.addEventListener("change", () => {
    const file = dom.imageInput.files && dom.imageInput.files[0];
    setImageFile(file || null);
    dom.formError.hidden = true;
  });
  ["dragenter", "dragover"].forEach((eventName) => {
    dom.dropzone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dom.dropzone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    dom.dropzone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dom.dropzone.classList.remove("dragover");
    });
  });
  dom.dropzone.addEventListener("drop", (event) => {
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    if (file && file.type && file.type.startsWith("image/")) {
      setImageFile(file);
      dom.formError.hidden = true;
    } else if (file) {
      showFormError("Нужен файл-изображение: PNG или JPG.");
    }
  });

  dom.submitBtn.addEventListener("click", submitCheck);

  window.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || state.busy) return;
    if (!dom.storeModal.hidden) {
      closeStoreModal();
    } else if (!dom.formSection.hidden) {
      setFormVisible(false);
    }
  });

  loadInitial().finally(() => {
    if (window.location.hash === "#check") {
      setFormVisible(true);
    } else if (window.location.hash === "#store") {
      openStoreModal();
    }
  });
})();
