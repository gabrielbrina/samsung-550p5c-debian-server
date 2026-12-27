(function () {
  "use strict";

  const DB_NAME = "fantasma-db";
  const DB_VERSION = 1;
  const STORE_NAME = "templates";
  const CATEGORIES = ["Mochila", "Gaveta", "Cabos/TV", "Viagem", "Outro"];
  const TINT_MODES = [
    { key: "normal", label: "Normal", cls: "tint-normal" },
    { key: "ghost", label: "Fantasma", cls: "tint-ghost" },
    { key: "invert", label: "Inverter", cls: "tint-invert" },
  ];
  const DEFAULT_OPACITY = 45;
  const BLINK_LOW = 0;
  const BLINK_HIGH = 65;
  const BLINK_INTERVAL_MS = 650;
  const MAX_IMAGE_DIM = 1600;
  const MAX_THUMB_DIM = 480;
  const BACKUP_VERSION = 1;

  const state = {
    db: null,
    items: [],
    activeCategory: "Todas",
    search: "",
    editingId: null,
    draftImage: "",
    draftThumb: "",
    activeItem: null,
    stream: null,
    opacity: DEFAULT_OPACITY,
    savedOpacityBeforeHold: null,
    blinkTimer: null,
    blinkHigh: true,
    tintIndex: 0,
    fitMode: "cover",
    rotation: 0,
    hudHidden: false,
    toastTimer: null,
  };

  const els = {};

  function cacheElements() {
    const ids = [
      "library-view",
      "item-count",
      "open-backup-btn",
      "search-input",
      "category-chips",
      "storage-warning",
      "template-grid",
      "empty-state",
      "empty-title",
      "empty-text",
      "empty-add-btn",
      "fab-add-btn",
      "overlay-view",
      "camera-video",
      "ghost-image",
      "camera-fallback",
      "fallback-title",
      "fallback-message",
      "retry-camera-btn",
      "fallback-back-btn",
      "overlay-hud-top",
      "overlay-hud-bottom",
      "overlay-back-btn",
      "overlay-title",
      "overlay-category",
      "overlay-homebox-link",
      "overlay-hide-hud-btn",
      "opacity-slider",
      "opacity-value",
      "blink-btn",
      "hold-compare-btn",
      "tint-btn",
      "fit-btn",
      "rotate-btn",
      "editor-modal",
      "editor-title",
      "close-editor-btn",
      "editor-form",
      "photo-preview-wrap",
      "photo-preview-img",
      "input-camera",
      "input-gallery",
      "field-name",
      "field-category",
      "field-homebox",
      "field-notes",
      "editor-error",
      "delete-item-btn",
      "cancel-editor-btn",
      "save-item-btn",
      "backup-modal",
      "close-backup-btn",
      "backup-count",
      "backup-size",
      "export-json-btn",
      "import-mode",
      "import-json-input",
      "backup-status",
      "toast",
    ];
    for (const id of ids) {
      els[id] = document.getElementById(id);
    }
  }

  // ---------- Helpers ----------

  function generateId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "tpl-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 9);
  }

  function sanitizeUrl(raw) {
    const value = String(raw || "").trim();
    if (!value) return "";
    try {
      const parsed = new URL(value);
      if (parsed.protocol === "https:" || parsed.protocol === "http:") {
        return parsed.href;
      }
    } catch (_err) {
      return "";
    }
    return "";
  }

  function isSafeImageDataUrl(value) {
    return typeof value === "string" && /^data:image\/(jpeg|jpg|png|webp);base64,[A-Za-z0-9+/=]+$/i.test(value);
  }

  function formatDate(iso) {
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return "";
      return d.toLocaleDateString("pt-BR", { day: "2-digit", month: "short" });
    } catch (_err) {
      return "";
    }
  }

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes <= 0) return "0 KB";
    if (bytes < 1024 * 1024) {
      return Math.max(1, Math.round(bytes / 1024)) + " KB";
    }
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  function showToast(message) {
    if (!els.toast) return;
    els.toast.textContent = message;
    els.toast.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      els.toast.classList.add("hidden");
    }, 2400);
  }

  function normalizeCategory(value) {
    return CATEGORIES.includes(value) ? value : "Outro";
  }

  // ---------- IndexedDB ----------

  function openDatabase() {
    return new Promise((resolve, reject) => {
      if (!("indexedDB" in window)) {
        reject(new Error("IndexedDB não suportado neste navegador."));
        return;
      }
      const req = window.indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = (event) => {
        const db = event.target.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          const store = db.createObjectStore(STORE_NAME, { keyPath: "id" });
          store.createIndex("category", "category", { unique: false });
          store.createIndex("updatedAt", "updatedAt", { unique: false });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("Falha ao abrir IndexedDB."));
    });
  }

  function dbGetAll() {
    return new Promise((resolve, reject) => {
      if (!state.db) {
        resolve([...state.items]);
        return;
      }
      const tx = state.db.transaction(STORE_NAME, "readonly");
      const req = tx.objectStore(STORE_NAME).getAll();
      req.onsuccess = () => {
        const list = Array.isArray(req.result) ? req.result : [];
        list.sort((a, b) => (b.updatedAt || "").localeCompare(a.updatedAt || ""));
        resolve(list);
      };
      req.onerror = () => reject(req.error);
    });
  }

  function dbPut(item) {
    return new Promise((resolve, reject) => {
      if (!state.db) {
        const idx = state.items.findIndex((i) => i.id === item.id);
        if (idx >= 0) state.items[idx] = item;
        else state.items.unshift(item);
        resolve(item);
        return;
      }
      const tx = state.db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).put(item);
      tx.oncomplete = () => resolve(item);
      tx.onerror = () => reject(tx.error);
    });
  }

  function dbDelete(id) {
    return new Promise((resolve, reject) => {
      if (!state.db) {
        state.items = state.items.filter((i) => i.id !== id);
        resolve();
        return;
      }
      const tx = state.db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).delete(id);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  function dbClearAndPutMany(items, mode) {
    return new Promise((resolve, reject) => {
      if (!state.db) {
        state.items = mode === "replace" ? [...items] : mergeItems(state.items, items);
        resolve();
        return;
      }
      const tx = state.db.transaction(STORE_NAME, "readwrite");
      const store = tx.objectStore(STORE_NAME);
      if (mode === "replace") {
        store.clear();
      }
      for (const item of items) {
        store.put(item);
      }
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  function mergeItems(existing, incoming) {
    const map = new Map(existing.map((item) => [item.id, item]));
    for (const item of incoming) {
      map.set(item.id, item);
    }
    return Array.from(map.values()).sort((a, b) =>
      (b.updatedAt || "").localeCompare(a.updatedAt || "")
    );
  }

  // ---------- Image Compression ----------

  function loadImageFromFile(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => reject(new Error("Não foi possível ler a imagem."));
        img.src = reader.result;
      };
      reader.onerror = () => reject(new Error("Falha ao carregar o arquivo."));
      reader.readAsDataURL(file);
    });
  }

  function renderResizedDataUrl(img, maxDim, quality) {
    const srcW = img.naturalWidth || img.width;
    const srcH = img.naturalHeight || img.height;
    let width = srcW;
    let height = srcH;
    if (width > maxDim || height > maxDim) {
      if (width >= height) {
        height = Math.round((height * maxDim) / width);
        width = maxDim;
      } else {
        width = Math.round((width * maxDim) / height);
        height = maxDim;
      }
    }
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, width);
    canvas.height = Math.max(1, height);
    const ctx = canvas.getContext("2d");
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/jpeg", quality);
  }

  async function processPhotoFile(file) {
    if (!file || !file.type.startsWith("image/")) {
      throw new Error("Selecione um arquivo de imagem válido.");
    }
    const img = await loadImageFromFile(file);
    return {
      imageData: renderResizedDataUrl(img, MAX_IMAGE_DIM, 0.85),
      thumbData: renderResizedDataUrl(img, MAX_THUMB_DIM, 0.78),
    };
  }

  // ---------- Library Rendering ----------

  function getFilteredItems() {
    const query = state.search.trim().toLowerCase();
    return state.items.filter((item) => {
      const catOk = state.activeCategory === "Todas" || item.category === state.activeCategory;
      if (!catOk) return false;
      if (!query) return true;
      const haystack = [item.name, item.category, item.notes].join(" ").toLowerCase();
      return haystack.includes(query);
    });
  }

  function renderLibrary() {
    els["item-count"].textContent = String(state.items.length);
    const filtered = getFilteredItems();
    const grid = els["template-grid"];
    grid.innerHTML = "";

    if (filtered.length === 0) {
      els["empty-state"].classList.remove("hidden");
      if (state.items.length > 0) {
        els["empty-title"].textContent = "Nada encontrado";
        els["empty-text"].textContent = "Tente limpar a busca ou escolher outra categoria.";
        els["empty-add-btn"].classList.add("hidden");
      } else {
        els["empty-title"].textContent = "Nenhuma referência salva";
        els["empty-text"].textContent =
          "Fotografe sua mochila, gaveta ou cabeamento da TV. Tudo fica salvo localmente no IndexedDB do seu dispositivo.";
        els["empty-add-btn"].classList.remove("hidden");
      }
      return;
    }

    els["empty-state"].classList.add("hidden");
    const frag = document.createDocumentFragment();

    for (const item of filtered) {
      const card = document.createElement("article");
      card.className = "card";

      const mediaBtn = document.createElement("button");
      mediaBtn.type = "button";
      mediaBtn.className = "card-media";
      mediaBtn.setAttribute("aria-label", "Abrir " + item.name + " no modo fantasma");
      mediaBtn.addEventListener("click", () => openOverlay(item));

      const img = document.createElement("img");
      img.src = item.thumbData || item.imageData;
      img.alt = item.name;
      img.loading = "lazy";
      mediaBtn.appendChild(img);

      const badge = document.createElement("span");
      badge.className = "card-badge";
      badge.textContent = item.category;
      mediaBtn.appendChild(badge);

      const body = document.createElement("div");
      body.className = "card-body";

      const title = document.createElement("h3");
      title.className = "card-title";
      title.textContent = item.name;

      const meta = document.createElement("div");
      meta.className = "card-meta";
      const dateStr = formatDate(item.updatedAt || item.createdAt);
      meta.textContent = dateStr ? "Atualizada em " + dateStr : "Salva localmente";

      const actions = document.createElement("div");
      actions.className = "card-actions";

      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "card-open-btn";
      openBtn.textContent = "Sobrepor";
      openBtn.addEventListener("click", () => openOverlay(item));
      actions.appendChild(openBtn);

      const safeHomebox = sanitizeUrl(item.homeboxUrl);
      if (safeHomebox) {
        const hbLink = document.createElement("a");
        hbLink.className = "card-mini-btn";
        hbLink.href = safeHomebox;
        hbLink.target = "_blank";
        hbLink.rel = "noopener noreferrer";
        hbLink.title = "Abrir no Homebox";
        hbLink.setAttribute("aria-label", "Abrir " + item.name + " no Homebox");
        hbLink.textContent = "↗";
        actions.appendChild(hbLink);
      }

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "card-mini-btn";
      editBtn.title = "Editar";
      editBtn.setAttribute("aria-label", "Editar " + item.name);
      editBtn.textContent = "✎";
      editBtn.addEventListener("click", () => openEditor(item));
      actions.appendChild(editBtn);

      body.appendChild(title);
      body.appendChild(meta);
      body.appendChild(actions);

      card.appendChild(mediaBtn);
      card.appendChild(body);
      frag.appendChild(card);
    }

    grid.appendChild(frag);
  }

  // ---------- Editor Modal ----------

  function openEditor(item) {
    state.editingId = item ? item.id : null;
    state.draftImage = item ? item.imageData : "";
    state.draftThumb = item ? item.thumbData || item.imageData : "";

    els["editor-title"].textContent = item ? "Editar referência" : "Nova referência";
    els["field-name"].value = item ? item.name : "";
    els["field-category"].value = item ? normalizeCategory(item.category) : "Mochila";
    els["field-homebox"].value = item ? item.homeboxUrl || "" : "";
    els["field-notes"].value = item ? item.notes || "" : "";
    els["editor-error"].classList.add("hidden");
    els["delete-item-btn"].classList.toggle("hidden", !item);
    els["input-camera"].value = "";
    els["input-gallery"].value = "";

    updateDraftPreview();
    els["editor-modal"].classList.remove("hidden");
  }

  function closeEditor() {
    els["editor-modal"].classList.add("hidden");
    state.editingId = null;
    state.draftImage = "";
    state.draftThumb = "";
  }

  function updateDraftPreview() {
    if (state.draftImage) {
      els["photo-preview-img"].src = state.draftImage;
      els["photo-preview-wrap"].classList.remove("empty");
    } else {
      els["photo-preview-img"].removeAttribute("src");
      els["photo-preview-wrap"].classList.add("empty");
    }
  }

  async function handleFileInput(event) {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    els["editor-error"].classList.add("hidden");
    try {
      const processed = await processPhotoFile(file);
      state.draftImage = processed.imageData;
      state.draftThumb = processed.thumbData;
      updateDraftPreview();
    } catch (err) {
      showEditorError(err.message || "Falha ao processar a foto.");
    }
  }

  function showEditorError(msg) {
    els["editor-error"].textContent = msg;
    els["editor-error"].classList.remove("hidden");
  }

  async function handleSaveForm(event) {
    event.preventDefault();
    const name = els["field-name"].value.trim();
    const category = normalizeCategory(els["field-category"].value);
    const rawUrl = els["field-homebox"].value.trim();
    const notes = els["field-notes"].value.trim();

    if (!state.draftImage) {
      showEditorError("Tire ou importe uma foto de referência antes de salvar.");
      return;
    }
    if (!name) {
      showEditorError("Informe um nome para esta referência.");
      return;
    }
    if (rawUrl && !sanitizeUrl(rawUrl)) {
      showEditorError("A URL do Homebox precisa começar com http:// ou https://.");
      return;
    }

    const now = new Date().toISOString();
    const existing = state.editingId
      ? state.items.find((i) => i.id === state.editingId)
      : null;

    const record = {
      id: existing ? existing.id : generateId(),
      name,
      category,
      homeboxUrl: rawUrl ? sanitizeUrl(rawUrl) : "",
      notes,
      imageData: state.draftImage,
      thumbData: state.draftThumb || state.draftImage,
      createdAt: existing ? existing.createdAt : now,
      updatedAt: now,
    };

    try {
      await dbPut(record);
      state.items = await dbGetAll();
      renderLibrary();
      closeEditor();
      showToast(existing ? "Referência atualizada." : "Referência salva localmente.");
    } catch (err) {
      showEditorError("Não foi possível salvar no IndexedDB: " + (err.message || "erro"));
    }
  }

  async function handleDeleteCurrent() {
    if (!state.editingId) return;
    const item = state.items.find((i) => i.id === state.editingId);
    const label = item ? item.name : "esta referência";
    if (!window.confirm('Excluir "' + label + '" deste dispositivo?')) return;
    try {
      await dbDelete(state.editingId);
      state.items = await dbGetAll();
      renderLibrary();
      closeEditor();
      showToast("Referência excluída.");
    } catch (err) {
      showEditorError("Falha ao excluir: " + (err.message || "erro"));
    }
  }

  // ---------- Ghost Overlay & Camera ----------

  function applyOverlayVisuals() {
    const img = els["ghost-image"];
    img.style.opacity = String(state.opacity / 100);
    els["opacity-slider"].value = String(state.opacity);
    els["opacity-value"].textContent = state.opacity + "%";

    img.classList.remove("fit-cover", "fit-contain");
    img.classList.add(state.fitMode === "contain" ? "fit-contain" : "fit-cover");
    els["fit-btn"].textContent = "Ajuste: " + (state.fitMode === "contain" ? "Contain" : "Cover");

    for (const mode of TINT_MODES) {
      img.classList.remove(mode.cls);
    }
    const tint = TINT_MODES[state.tintIndex];
    img.classList.add(tint.cls);
    els["tint-btn"].textContent = "Filtro: " + tint.label;
    els["tint-btn"].classList.toggle("active", tint.key !== "normal");

    img.style.transform = state.rotation ? "rotate(" + state.rotation + "deg)" : "";
    els["rotate-btn"].textContent = "Girar " + state.rotation + "°";
    els["rotate-btn"].classList.toggle("active", state.rotation !== 0);
  }

  function stopBlink() {
    if (state.blinkTimer) {
      clearInterval(state.blinkTimer);
      state.blinkTimer = null;
    }
    els["blink-btn"].classList.remove("active");
    els["blink-btn"].setAttribute("aria-pressed", "false");
  }

  function toggleBlink() {
    if (state.blinkTimer) {
      stopBlink();
      state.opacity = DEFAULT_OPACITY;
      applyOverlayVisuals();
      return;
    }
    state.blinkHigh = state.opacity < 30;
    els["blink-btn"].classList.add("active");
    els["blink-btn"].setAttribute("aria-pressed", "true");
    const step = () => {
      state.opacity = state.blinkHigh ? BLINK_HIGH : BLINK_LOW;
      state.blinkHigh = !state.blinkHigh;
      applyOverlayVisuals();
    };
    step();
    state.blinkTimer = setInterval(step, BLINK_INTERVAL_MS);
  }

  function startHoldCompare() {
    if (state.blinkTimer) {
      stopBlink();
    }
    if (state.savedOpacityBeforeHold === null) {
      state.savedOpacityBeforeHold = state.opacity;
    }
    state.opacity = state.savedOpacityBeforeHold >= 30 ? BLINK_LOW : BLINK_HIGH;
    els["hold-compare-btn"].classList.add("active");
    applyOverlayVisuals();
  }

  function endHoldCompare() {
    if (state.savedOpacityBeforeHold === null) return;
    state.opacity = state.savedOpacityBeforeHold;
    state.savedOpacityBeforeHold = null;
    els["hold-compare-btn"].classList.remove("active");
    applyOverlayVisuals();
  }

  function stopCamera() {
    if (state.stream) {
      for (const track of state.stream.getTracks()) {
        track.stop();
      }
      state.stream = null;
    }
    els["camera-video"].srcObject = null;
  }

  function showCameraFallback(title, message) {
    els["fallback-title"].textContent = title;
    els["fallback-message"].textContent = message;
    els["camera-fallback"].classList.remove("hidden");
  }

  async function startCamera() {
    stopCamera();
    els["camera-fallback"].classList.add("hidden");

    if (!window.isSecureContext) {
      showCameraFallback(
        "HTTPS necessário",
        "A câmera ao vivo exige contexto seguro (HTTPS). Abra https://ghost.home.gabrielbrina.com.br/ pelo Tailscale."
      );
      return;
    }

    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      showCameraFallback(
        "Câmera não suportada",
        "Este navegador não expõe getUserMedia() para câmera traseira. Tente usar o Chrome/Samsung Internet atualizado."
      );
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: {
          facingMode: { ideal: "environment" },
          width: { ideal: 1920 },
          height: { ideal: 1080 },
        },
        audio: false,
      });
      state.stream = stream;
      els["camera-video"].srcObject = stream;
      await els["camera-video"].play().catch(() => {});
    } catch (err) {
      const name = err && err.name ? err.name : "";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        showCameraFallback(
          "Permissão de câmera negada",
          "Libere o acesso à câmera nas configurações do navegador e toque em Tentar novamente."
        );
      } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        showCameraFallback(
          "Nenhuma câmera encontrada",
          "Não foi possível encontrar uma câmera disponível neste dispositivo."
        );
      } else {
        showCameraFallback(
          "Erro ao abrir a câmera",
          "Não foi possível iniciar o vídeo ao vivo (" + (name || "erro desconhecido") + ")."
        );
      }
    }
  }

  function openOverlay(item) {
    state.activeItem = item;
    state.opacity = DEFAULT_OPACITY;
    state.tintIndex = 0;
    state.fitMode = "cover";
    state.rotation = 0;
    state.hudHidden = false;
    stopBlink();
    els["overlay-hud-bottom"].classList.remove("hud-hidden");

    els["ghost-image"].src = item.imageData;
    els["ghost-image"].alt = item.name;
    els["overlay-title"].textContent = item.name;
    els["overlay-category"].textContent = item.category;

    const safeHomebox = sanitizeUrl(item.homeboxUrl);
    if (safeHomebox) {
      els["overlay-homebox-link"].href = safeHomebox;
      els["overlay-homebox-link"].classList.remove("hidden");
    } else {
      els["overlay-homebox-link"].classList.add("hidden");
      els["overlay-homebox-link"].removeAttribute("href");
    }

    applyOverlayVisuals();
    els["overlay-view"].classList.remove("hidden");
    els["overlay-view"].setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
    startCamera();
  }

  function closeOverlay() {
    stopBlink();
    endHoldCompare();
    stopCamera();
    els["overlay-view"].classList.add("hidden");
    els["overlay-view"].setAttribute("aria-hidden", "true");
    els["camera-fallback"].classList.add("hidden");
    document.body.style.overflow = "";
    state.activeItem = null;
  }

  // ---------- Backup Export / Import ----------

  function estimateBackupBytes() {
    try {
      return new Blob([JSON.stringify(state.items)]).size;
    } catch (_err) {
      return 0;
    }
  }

  function openBackupModal() {
    els["backup-count"].textContent = String(state.items.length);
    els["backup-size"].textContent = formatBytes(estimateBackupBytes());
    els["backup-status"].classList.add("hidden");
    els["backup-status"].classList.remove("error");
    els["import-json-input"].value = "";
    els["backup-modal"].classList.remove("hidden");
  }

  function closeBackupModal() {
    els["backup-modal"].classList.add("hidden");
  }

  function setBackupStatus(message, isError) {
    els["backup-status"].textContent = message;
    els["backup-status"].classList.remove("hidden");
    els["backup-status"].classList.toggle("error", Boolean(isError));
  }

  function exportBackup() {
    const payload = {
      app: "fantasma",
      version: BACKUP_VERSION,
      exportedAt: new Date().toISOString(),
      items: state.items,
    };
    const json = JSON.stringify(payload);
    const blob = new Blob([json], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const dateStamp = new Date().toISOString().slice(0, 10);
    const a = document.createElement("a");
    a.href = url;
    a.download = "fantasma-backup-" + dateStamp + ".json";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    setBackupStatus("Backup exportado (" + state.items.length + " referências).", false);
  }

  async function importBackupFile(event) {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const rawItems = Array.isArray(parsed) ? parsed : parsed.items;
      if (!Array.isArray(rawItems)) {
        throw new Error("Formato de JSON inválido.");
      }

      const validItems = [];
      for (const raw of rawItems) {
        if (!raw || typeof raw !== "object") continue;
        if (!isSafeImageDataUrl(raw.imageData)) continue;
        const name = String(raw.name || "").trim().slice(0, 80);
        if (!name) continue;
        const now = new Date().toISOString();
        validItems.push({
          id: typeof raw.id === "string" && raw.id.trim() ? raw.id.trim() : generateId(),
          name,
          category: normalizeCategory(raw.category),
          homeboxUrl: sanitizeUrl(raw.homeboxUrl),
          notes: String(raw.notes || "").trim().slice(0, 280),
          imageData: raw.imageData,
          thumbData: isSafeImageDataUrl(raw.thumbData) ? raw.thumbData : raw.imageData,
          createdAt: typeof raw.createdAt === "string" ? raw.createdAt : now,
          updatedAt: typeof raw.updatedAt === "string" ? raw.updatedAt : now,
        });
      }

      if (validItems.length === 0) {
        throw new Error("Nenhuma referência válida encontrada no arquivo.");
      }

      const mode = els["import-mode"].value === "replace" ? "replace" : "merge";
      await dbClearAndPutMany(validItems, mode);
      state.items = await dbGetAll();
      renderLibrary();
      els["backup-count"].textContent = String(state.items.length);
      els["backup-size"].textContent = formatBytes(estimateBackupBytes());
      setBackupStatus(
        "Importado com sucesso: " + validItems.length + " referências (" + (mode === "replace" ? "substituídas" : "mescladas") + ").",
        false
      );
      showToast(validItems.length + " referências importadas.");
    } catch (err) {
      setBackupStatus("Falha na importação: " + (err.message || "arquivo inválido"), true);
    } finally {
      els["import-json-input"].value = "";
    }
  }

  // ---------- Event Wiring ----------

  function bindEvents() {
    els["search-input"].addEventListener("input", (e) => {
      state.search = e.target.value;
      renderLibrary();
    });

    els["category-chips"].addEventListener("click", (e) => {
      const btn = e.target.closest(".chip");
      if (!btn) return;
      state.activeCategory = btn.dataset.category || "Todas";
      for (const chip of els["category-chips"].querySelectorAll(".chip")) {
        const active = chip === btn;
        chip.classList.toggle("active", active);
        chip.setAttribute("aria-selected", active ? "true" : "false");
      }
      renderLibrary();
    });

    els["fab-add-btn"].addEventListener("click", () => openEditor(null));
    els["empty-add-btn"].addEventListener("click", () => openEditor(null));
    els["close-editor-btn"].addEventListener("click", closeEditor);
    els["cancel-editor-btn"].addEventListener("click", closeEditor);
    els["editor-form"].addEventListener("submit", handleSaveForm);
    els["delete-item-btn"].addEventListener("click", handleDeleteCurrent);
    els["input-camera"].addEventListener("change", handleFileInput);
    els["input-gallery"].addEventListener("change", handleFileInput);

    els["editor-modal"].addEventListener("click", (e) => {
      if (e.target === els["editor-modal"]) closeEditor();
    });

    els["open-backup-btn"].addEventListener("click", openBackupModal);
    els["close-backup-btn"].addEventListener("click", closeBackupModal);
    els["export-json-btn"].addEventListener("click", exportBackup);
    els["import-json-input"].addEventListener("change", importBackupFile);

    els["backup-modal"].addEventListener("click", (e) => {
      if (e.target === els["backup-modal"]) closeBackupModal();
    });

    els["overlay-back-btn"].addEventListener("click", closeOverlay);
    els["fallback-back-btn"].addEventListener("click", closeOverlay);
    els["retry-camera-btn"].addEventListener("click", startCamera);

    els["overlay-hide-hud-btn"].addEventListener("click", () => {
      state.hudHidden = !state.hudHidden;
      els["overlay-hud-bottom"].classList.toggle("hud-hidden", state.hudHidden);
    });

    els["opacity-slider"].addEventListener("input", (e) => {
      stopBlink();
      state.opacity = Number(e.target.value);
      applyOverlayVisuals();
    });

    els["blink-btn"].addEventListener("click", toggleBlink);

    const holdBtn = els["hold-compare-btn"];
    holdBtn.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      startHoldCompare();
    });
    holdBtn.addEventListener("pointerup", endHoldCompare);
    holdBtn.addEventListener("pointercancel", endHoldCompare);
    holdBtn.addEventListener("pointerleave", endHoldCompare);

    els["tint-btn"].addEventListener("click", () => {
      state.tintIndex = (state.tintIndex + 1) % TINT_MODES.length;
      applyOverlayVisuals();
    });

    els["fit-btn"].addEventListener("click", () => {
      state.fitMode = state.fitMode === "cover" ? "contain" : "cover";
      applyOverlayVisuals();
    });

    els["rotate-btn"].addEventListener("click", () => {
      state.rotation = (state.rotation + 90) % 360;
      applyOverlayVisuals();
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!els["overlay-view"].classList.contains("hidden")) closeOverlay();
        else if (!els["editor-modal"].classList.contains("hidden")) closeEditor();
        else if (!els["backup-modal"].classList.contains("hidden")) closeBackupModal();
      }
    });

    document.addEventListener("visibilitychange", () => {
      if (document.hidden && state.stream) {
        stopCamera();
      } else if (!document.hidden && state.activeItem && !els["overlay-view"].classList.contains("hidden")) {
        startCamera();
      }
    });

    window.addEventListener("pagehide", stopCamera);
  }

  // ---------- Boot ----------

  async function init() {
    cacheElements();
    bindEvents();
    try {
      state.db = await openDatabase();
      state.items = await dbGetAll();
    } catch (err) {
      els["storage-warning"].textContent =
        "IndexedDB indisponível (" + (err.message || "modo restrito") + "). As fotos não persistirão ao fechar a aba.";
      els["storage-warning"].classList.remove("hidden");
    }
    renderLibrary();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
