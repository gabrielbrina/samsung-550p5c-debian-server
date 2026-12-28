(function () {
  "use strict";

  // O mesmo arquivo também é o service worker do app estático.
  if (typeof ServiceWorkerGlobalScope !== "undefined" && self instanceof ServiceWorkerGlobalScope) {
    const cacheName = "maestro-v1";
    const files = ["./", "index.html", "styles.css", "app.js", "manifest.webmanifest"]
      .map((path) => new URL(path, self.location.href).href);
    self.addEventListener("install", (event) => {
      event.waitUntil(caches.open(cacheName).then((cache) => cache.addAll(files)));
    });
    self.addEventListener("activate", (event) => {
      event.waitUntil(caches.keys().then((keys) => Promise.all(keys
        .filter((key) => key.startsWith("maestro-") && key !== cacheName)
        .map((key) => caches.delete(key)))));
    });
    self.addEventListener("fetch", (event) => {
      const request = event.request;
      if (request.method !== "GET" || !files.includes(request.url)) return;
      event.respondWith(fetch(request).catch(() => caches.match(request)));
    });
    return;
  }

  const MINUTE = 60000;
  const MAX_STEPS = 100;
  const DB_NAME = "maestro-db";
  const STORE_NAME = "plans";
  const LOCAL_KEY = "maestro-state";
  const CATEGORIES = ["Proteína", "Acompanhamento", "Molho", "Salada", "Sobremesa", "Outro"];
  const TEMPLATES = [
    {
      name: "Jantar de Domingo",
      steps: [
        ["Preaquecer forno", 15, 5],
        ["Frango assado", 75, 0, [0]],
        ["Batatas rústicas", 45, 1, [0]],
        ["Arroz branco", 30, 1],
        ["Farofa", 20, 1],
        ["Salada verde", 10, 3],
      ],
    },
    {
      name: "Noite da Massa",
      steps: [
        ["Refogar a carne", 10, 0],
        ["Molho bolonhesa", 40, 2, [0]],
        ["Ferver água", 12, 5],
        ["Cozinhar a massa", 10, 1, [2]],
        ["Pão de alho", 15, 1],
        ["Salada verde", 8, 3],
      ],
    },
    {
      name: "Bife à Parmegiana",
      steps: [
        ["Empanar os bifes", 12, 0],
        ["Fritar os bifes", 10, 0, [0]],
        ["Molho de tomate", 20, 2],
        ["Gratinar a parmegiana", 15, 0, [1, 2]],
        ["Arroz branco", 25, 1],
        ["Cozinhar batatas", 20, 1],
        ["Preparar purê", 8, 1, [5]],
        ["Salada", 10, 3],
      ],
    },
    {
      name: "Churrasco de Varanda",
      steps: [
        ["Marinar a carne", 60, 0],
        ["Aquecer a grelha", 15, 5],
        ["Grelhar a carne", 25, 0, [0, 1]],
        ["Vinagrete", 15, 2],
        ["Farofa", 12, 1],
        ["Pão de alho", 8, 1, [1]],
      ],
    },
  ];

  const $ = (id) => document.getElementById(id);
  const pad = (n) => String(n).padStart(2, "0");
  let state;
  let schedule;
  let db;
  let editingId;
  let lastTick;
  let renderedDay;
  let audio;
  let wakeLock;
  let keepAwake = false;
  const rows = new Map();

  function generateId() {
    return globalThis.crypto?.randomUUID?.() || "etapa-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
  }

  function templatePlan(template) {
    const ids = template.steps.map(generateId);
    return {
      name: template.name,
      steps: template.steps.map(([name, durationMinutes, category, deps = []], index) => ({
        id: ids[index], name, category: CATEGORIES[category], durationMinutes,
        dependsOn: deps.map((i) => ids[i]), note: "", completed: false,
      })),
    };
  }

  // ---------- Cronograma ----------

  function buildSchedule(steps, target) {
    const nodes = steps.map((step) => ({
      ...step, successors: [], pending: step.dependsOn?.length || 0, critical: false,
    }));
    const byId = new Map(nodes.map((node) => [node.id, node]));
    if (byId.size !== nodes.length) throw new Error("Há etapas com IDs repetidos.");
    for (const node of nodes) {
      for (const id of node.dependsOn || []) {
        const parent = byId.get(id);
        if (!parent) throw new Error("Uma dependência aponta para uma etapa inexistente.");
        parent.successors.push(node);
      }
    }

    // Kahn: a fila também guarda a ordem topológica.
    const order = nodes.filter((node) => !node.pending);
    for (const node of order) {
      for (const child of node.successors) {
        if (--child.pending === 0) order.push(child);
      }
    }
    if (order.length !== nodes.length) throw new Error("Ciclo nas dependências. Revise a ordem das etapas.");

    let first = target;
    for (let i = order.length - 1; i >= 0; i--) {
      const node = order[i];
      node.endTime = node.successors.length ? Math.min(...node.successors.map((s) => s.startTime)) : target;
      node.startTime = node.endTime - node.durationMinutes * MINUTE;
      first = Math.min(first, node.startTime);
    }
    // Propaga o caminho crítico por todas as ramificações sem folga.
    for (const node of order) {
      if (node.startTime === first) node.critical = true;
      if (!node.critical) continue;
      for (const child of node.successors) {
        if (child.startTime === node.endTime) child.critical = true;
      }
    }
    const chronological = [...nodes].sort((a, b) => a.startTime - b.startTime);
    return { nodes, byId, chronological, first, span: (target - first) / MINUTE };
  }

  function descendants(id) {
    const blocked = new Set([id]);
    for (const key of blocked) {
      for (const child of schedule.byId.get(key).successors) blocked.add(child.id);
    }
    return blocked;
  }

  function delayedTarget(target) {
    return target + 5 * MINUTE;
  }

  // ---------- Formato do plano e persistência ----------

  function validatePlan(data) {
    function validText(value, max) {
      return typeof value === "string" && value.trim() && value.length <= max;
    }
    if (data?.version !== 1 || !validText(data.name, 80) ||
        typeof data.targetTime !== "string" || !/^([01]\d|2[0-3]):[0-5]\d$/.test(data.targetTime) ||
        !Array.isArray(data.steps) || data.steps.length > MAX_STEPS) {
      throw new Error("Plano inválido. Use um JSON do Maestro com até 100 etapas.");
    }
    const steps = data.steps.map((step, index) => {
      if (!validText(step?.id, 100) || !validText(step.name, 80) ||
          !CATEGORIES.includes(step.category) || typeof step.completed !== "boolean" ||
          !Number.isInteger(step.durationMinutes) || step.durationMinutes < 1 || step.durationMinutes > 1440 ||
          (step.note !== undefined && (typeof step.note !== "string" || step.note.length > 500)) ||
          (step.dependsOn !== undefined && (!Array.isArray(step.dependsOn) ||
            step.dependsOn.length > MAX_STEPS || !step.dependsOn.every((id) => validText(id, 100)) ||
            new Set(step.dependsOn).size !== step.dependsOn.length))) {
        throw new Error("Dados inválidos na etapa " + (index + 1) + ". Confira nome, categoria, duração e dependências.");
      }
      return {
        id: step.id, name: step.name.trim(), category: step.category, durationMinutes: step.durationMinutes,
        note: step.note || "", completed: step.completed, dependsOn: step.dependsOn || [],
      };
    });
    buildSchedule(steps, 0);
    return { name: data.name.trim(), targetTime: data.targetTime, steps };
  }

  function asNewSteps(steps) {
    const ids = new Map(steps.map((step) => [step.id, generateId()]));
    return steps.map((step) => ({
      ...step, id: ids.get(step.id), dependsOn: step.dependsOn.map((id) => ids.get(id)),
    }));
  }

  function openDatabase() {
    return new Promise((resolve, reject) => {
      const request = indexedDB.open(DB_NAME, 1);
      request.onupgradeneeded = () => request.result.createObjectStore(STORE_NAME);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error("Banco de dados bloqueado."));
    });
  }

  function databaseState(value) {
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, value ? "readwrite" : "readonly");
      const store = tx.objectStore(STORE_NAME);
      const request = value ? store.put(value, "current") : store.get("current");
      tx.oncomplete = () => resolve(request.result);
      tx.onabort = tx.onerror = () => reject(tx.error);
    });
  }

  function banner(id, message) {
    const node = $(id);
    if (node.textContent !== message) node.textContent = message;
    node.hidden = !message;
  }

  async function save() {
    const snapshot = { ...state, targetTime: time(state.target), savedAt: Date.now() };
    if (db) {
      try {
        await databaseState(snapshot);
        return;
      } catch {
        db = null;
      }
    }
    try {
      localStorage.setItem(LOCAL_KEY, JSON.stringify(snapshot));
    } catch {
      banner("storage-warning", "Não foi possível salvar neste navegador. Exporte seu plano antes de sair.");
    }
  }

  async function restore() {
    let saved;
    try {
      db = await openDatabase();
      saved = await databaseState();
    } catch {
      db = null;
    }
    try {
      const fallback = JSON.parse(localStorage.getItem(LOCAL_KEY));
      if (fallback && (!saved || fallback.savedAt > saved.savedAt)) saved = fallback;
    } catch {
      // O armazenamento local também pode estar bloqueado.
    }
    if (saved) {
      try {
        const plan = validatePlan(saved);
        if (!Number.isSafeInteger(saved.target) || !Number.isFinite(new Date(saved.target).getTime()) ||
            !["idle", "running", "paused"].includes(saved.session) ||
            (saved.session === "paused" && !Number.isSafeInteger(saved.pausedAt))) {
          throw new Error("Horário ou sessão inválida.");
        }
        return {
          version: 1, ...plan, target: saved.target, session: saved.session,
          pausedAt: saved.pausedAt, muted: !!saved.muted,
        };
      } catch (error) {
        banner("storage-warning", "Falha ao restaurar o plano. " + error.message);
      }
    }
    const now = new Date();
    const dinner = new Date(now).setHours(20, 15, 0, 0);
    const target = Math.max(dinner, Math.ceil((now.getTime() + 100 * MINUTE) / (15 * MINUTE)) * 15 * MINUTE);
    return { version: 1, ...templatePlan(TEMPLATES[0]), target, session: "idle", muted: false };
  }

  // ---------- Interface ----------

  function time(ms) {
    const d = new Date(ms);
    return pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function dateKey(ms) {
    const d = new Date(ms);
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function dayLabel(ms) {
    const now = new Date();
    if (dateKey(ms) === dateKey(now)) return "";
    if (dateKey(ms) === dateKey(now.setDate(now.getDate() + 1))) return "Amanhã";
    return new Date(ms).toLocaleDateString("pt-BR");
  }

  function duration(minutes) {
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    if (!hours) return rest + " min";
    return hours + "h" + (rest ? " " + pad(rest) + "min" : "");
  }

  function countdown(ms) {
    const seconds = Math.max(0, Math.ceil(ms / 1000));
    const hours = Math.floor(seconds / 3600);
    return (hours ? pad(hours) + ":" : "") + pad(Math.floor(seconds / 60) % 60) + ":" + pad(seconds % 60);
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function icon(name, cls = "icon") {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", cls);
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#" + name);
    svg.append(use);
    return svg;
  }

  function button(cls, label, action) {
    const btn = el("button", cls);
    btn.type = "button";
    btn.setAttribute("aria-label", label);
    btn.addEventListener("click", action);
    return btn;
  }

  const timers = new Map();
  function notify(message, id = "toast") {
    const node = $(id);
    const modal = [...document.querySelectorAll("dialog[open]")].at(-1);
    if (node.parentElement !== (modal || document.body)) (modal || document.body).append(node);
    node.textContent = message;
    clearTimeout(timers.get(id));
    timers.set(id, setTimeout(() => { node.textContent = ""; }, id === "toast" ? 3200 : 6500));
  }

  function confirmAction(question, detail, label) {
    const dialog = $("confirm");
    $("question").textContent = question;
    $("detail").textContent = detail;
    $("accept").textContent = label;
    dialog.returnValue = "";
    dialog.showModal();
    return new Promise((resolve) => {
      dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
    });
  }

  function thumbnail(step) {
    const name = step.name.toLowerCase();
    if (/forno|grelha$/.test(name)) return "oven";
    if (/frango/.test(name)) return "chicken";
    if (/batata|purê/.test(name)) return "potato";
    if (/arroz/.test(name)) return "rice";
    if (/farofa|fritar|refogar/.test(name)) return "farofa";
    if (/salada|vinagrete/.test(name)) return "salad";
    return "pot";
  }

  function stamp(ms) {
    return [dayLabel(ms), time(ms)].filter(Boolean).join(" ");
  }

  function timeWindow(step) {
    return stamp(step.startTime) + " – " + stamp(step.endTime);
  }

  function updateWindow(step, row) {
    const interval = timeWindow(step);
    const label = step.name + ", " + interval + ", " + duration(step.durationMinutes);
    row.info.textContent = interval + " · " + duration(step.durationMinutes);
    row.line.title = label;
    row.line.setAttribute("aria-label", "Editar " + label + (step.critical ? ", caminho crítico" : ""));
    row.body.setAttribute("aria-label", "Editar " + label);
  }

  function makeRow(step) {
    const edit = () => openEditor(step.id);
    const line = button("line", step.name, edit);
    const description = el("span", "description");
    description.append(el("b", "", step.name), el("small", "", step.category));
    const track = el("span", "track");
    const bar = el("span", "bar");
    bar.style.left = (step.startTime - schedule.first) / MINUTE / schedule.span * 100 + "%";
    bar.style.width = step.durationMinutes / schedule.span * 100 + "%";
    const barText = el("span", "bar-text", step.durationMinutes + " min");
    if (step.critical) {
      line.classList.add("critical");
      barText.prepend(el("i", "diamond"));
    }
    bar.append(barText);
    track.append(bar);
    const food = thumbnail(step);
    line.append(icon(food, "food"), description, track);
    line.classList.toggle("done", step.completed);

    const item = el("div", "item");
    const check = button("check", "Concluir " + step.name, () => {
      const original = state.steps.find((s) => s.id === step.id);
      original.completed = !original.completed;
      commit();
      rows.get(step.id).check.focus({ preventScroll: true });
    });
    check.setAttribute("aria-pressed", step.completed);
    check.append(icon("check"));
    const body = button("item-body", step.name, edit);
    const info = el("small");
    const remaining = el("strong", "remaining");
    const meter = el("span", "meter");
    body.append(el("b", "", step.name), info);
    if (step.note) body.append(el("span", "note", step.note));
    body.append(remaining, meter);
    const more = button("icon-btn more", "Opções de " + step.name, edit);
    more.append(icon("dots"));
    item.append(check, body, more);
    const categoryColor = "var(--color-" + (CATEGORIES.indexOf(step.category) + 1) + ")";
    const dishColor = { rice: "#88c4ff", farofa: "#c1a4ff" }[food];
    const color = step.critical ? "var(--accent)" : dishColor || categoryColor;
    line.style.setProperty("--color", color);
    item.style.setProperty("--color", color);
    const row = { line, item, check, remaining, meter, bar, info, body };
    updateWindow(step, row);
    return row;
  }

  function render() {
    renderedDay = dateKey(Date.now());
    if (!state.steps.length) stopSession();
    schedule = buildSchedule(state.steps, state.target);
    $("plan-name").textContent = state.name;
    $("target").textContent = time(state.target);
    $("first").textContent = state.steps.length ? time(schedule.first) : "—";
    $("span").textContent = duration(schedule.span);
    $("run").disabled = !state.steps.length;
    const running = state.session === "running";
    $("run").querySelector("use").setAttribute("href", running ? "#pause" : "#play");
    $("run").querySelector("span").textContent = running ? "Pausar" : state.session === "paused" ? "Retomar" : "Iniciar";
    $("countdown").hidden = state.session === "idle";
    const done = state.steps.filter((step) => step.completed).length;
    $("count").textContent = done + " de " + state.steps.length;
    $("progress").max = state.steps.length || 1;
    $("progress").value = done;
    rows.clear();
    $("gantt").replaceChildren();
    $("groups").replaceChildren();
    if (state.steps.length) {
      const grid = el("div", "grid-lines");
      grid.id = "axis";
      const marker = el("div");
      marker.id = "marker";
      grid.append(marker);
      $("gantt").append(grid);
      for (const step of schedule.nodes) {
        const row = makeRow(step);
        rows.set(step.id, row);
        $("gantt").append(row.line);
      }
      drawAxis();
      for (const [id, title] of [["active", "Em andamento"], ["next", "Próximos passos"], ["done", "Concluídos"]]) {
        const group = el("section", "group");
        group.id = id;
        group.append(el("h4", "", title));
        $("groups").append(group);
      }
    } else {
      $("gantt").append(el("p", "empty", "Adicione uma etapa para calcular o cronograma."));
      $("groups").append(el("p", "empty", "Nenhuma etapa neste plano."));
    }
    lastTick = Date.now();
    tick();
  }

  function drawAxis() {
    const axis = $("axis");
    if (!axis) return;
    const width = axis.clientWidth;
    const limit = Math.max(1, Math.floor(width / 64));
    const divisions = [12, 10, 8, 6, 5, 4, 3, 2, 1].find((n) => n <= limit && schedule.span % n === 0);
    const count = divisions === 1 ? Math.min(limit, 4, schedule.span) : divisions;
    axis.replaceChildren($("marker"));
    for (let i = 0; i <= count; i++) {
      const offset = Math.round(schedule.span * i / count);
      const tick = el("span", "", time(schedule.first + offset * MINUTE));
      tick.style.left = offset / schedule.span * 100 + "%";
      axis.append(tick);
    }
    for (const [id, row] of rows) {
      const step = schedule.byId.get(id);
      const short = width * step.durationMinutes / schedule.span < (step.critical ? 84 : 65);
      row.bar.classList.toggle("outside", short);
      row.bar.classList.toggle("after", (step.startTime + step.endTime) / 2 < schedule.first + schedule.span * MINUTE / 2);
    }
  }

  function commit() {
    render();
    save();
  }

  // ---------- Sessão e alertas ----------

  function tick() {
    const now = Date.now();
    $("now").textContent = time(now) + ":" + pad(new Date(now).getSeconds());
    $("target-day").textContent = dayLabel(state.target);
    $("first-day").textContent = state.steps.length ? dayLabel(schedule.first) : "";
    const idle = state.session === "idle";
    const paused = state.session === "paused";
    const current = paused ? state.pausedAt : now;
    const pending = schedule.chronological.find((step) => !step.completed);
    const late = idle && pending && pending.startTime < current;
    banner("warning", late ? "O início previsto (" + stamp(pending.startTime) + ") já passou. Ajuste o horário de servir ou inicie agora." : "");
    if (!rows.size) return;

    const marker = $("marker");
    marker.hidden = current < schedule.first || current > state.target;
    if (!marker.hidden) marker.style.left = (current - schedule.first) / (schedule.span * MINUTE) * 100 + "%";

    let next;
    const day = dateKey(now);
    const messages = [];
    const sounds = new Set();
    for (const step of schedule.chronological) {
      const row = rows.get(step.id);
      if (day !== renderedDay) updateWindow(step, row);
      const active = !idle && !step.completed && current >= step.startTime;
      const group = step.completed ? $("done") : active ? $("active") : $("next");
      if (row.item.parentElement !== group) group.append(row.item);
      row.line.classList.toggle("active", active);
      if (!step.completed && step.startTime > current && !next) next = step;
      if (!active) continue;

      const left = step.endTime - current;
      const progress = Math.min(1, (current - step.startTime) / (step.durationMinutes * MINUTE));
      row.item.classList.toggle("expired", left <= 0);
      row.remaining.textContent = left > 0 ? countdown(left) + " restantes" : "Tempo esgotado";
      row.meter.style.setProperty("--progress", progress * 100 + "%");
      row.bar.style.setProperty("--progress", progress * 100 + "%");
      if (paused) continue;

      let event;
      if (left <= 0 && lastTick < step.endTime) event = "Finalizar";
      else if (step.startTime > lastTick) event = "Iniciar";
      else if (left > 0 && left <= MINUTE && lastTick < step.endTime - MINUTE) event = "Falta 1 min";
      if (event) {
        sounds.add(event);
        messages.push(event + " · " + step.name);
        for (const node of [row.line, row.item]) {
          node.classList.add("pulse");
          setTimeout(() => node.classList.remove("pulse"), 5000);
        }
      }
    }
    renderedDay = day;
    lastTick = now;
    for (const group of $("groups").children) group.hidden = group.childElementCount === 1;
    if (!idle) {
      const title = next ? "A seguir · " + next.name : pending ? "Servir em" : "Tudo pronto!";
      $("countdown").firstElementChild.textContent = (paused ? "Pausa · " : "") + title;
      $("countdown").lastElementChild.textContent = pending ? countdown((next?.startTime ?? state.target) - current) : "";
    }
    if (messages.length) {
      notify(messages.join("  •  "), "alerts");
      if (!state.muted) [...sounds].forEach((event, i) => beep(event, i * 0.65));
    }
  }

  async function unlockAudio() {
    try {
      if (!audio) audio = new (window.AudioContext || window.webkitAudioContext)();
      if (audio.state !== "running") await audio.resume();
      return audio.state === "running";
    } catch {
      notify("Som indisponível. Os avisos visuais continuam ativos.");
      return false;
    }
  }

  function beep(event, delay = 0) {
    if (audio?.state !== "running") return;
    const notes = event === "Finalizar" ? [880, 1100, 1320] : event === "Iniciar" ? [660, 880] : [550];
    notes.forEach((frequency, i) => {
      const start = audio.currentTime + delay + i * 0.18;
      const tone = audio.createOscillator();
      const volume = audio.createGain();
      tone.frequency.value = frequency;
      volume.gain.setValueAtTime(0, start);
      volume.gain.linearRampToValueAtTime(0.17, start + 0.015);
      volume.gain.exponentialRampToValueAtTime(0.001, start + 0.16);
      tone.connect(volume).connect(audio.destination);
      tone.start(start);
      tone.stop(start + 0.17);
    });
  }

  function renderSound() {
    $("sound").setAttribute("aria-pressed", !state.muted);
    $("sound").querySelector("use").setAttribute("href", state.muted ? "#mute" : "#volume");
  }

  async function updateWakeLock() {
    if (keepAwake && !document.hidden && !wakeLock) {
      try {
        wakeLock = await navigator.wakeLock.request("screen");
        wakeLock.addEventListener("release", () => {
          wakeLock = null;
          $("wake").setAttribute("aria-pressed", "false");
          if (!document.hidden && keepAwake) {
            keepAwake = false;
            notify("O sistema liberou o bloqueio de tela.");
          }
        });
      } catch {
        keepAwake = false;
        notify("Não foi possível manter a tela acesa neste navegador.");
      }
    }
    if (!keepAwake && wakeLock) await wakeLock.release();
    $("wake").setAttribute("aria-pressed", !!wakeLock);
  }

  function toggleSession() {
    const now = Date.now();
    if (state.session === "running") {
      tick();
      state.session = "paused";
      state.pausedAt = now;
    } else {
      if (!state.muted) unlockAudio();
      if (state.session === "paused") state.target += now - state.pausedAt;
      state.session = "running";
      state.pausedAt = null;
    }
    commit();
  }

  function stopSession() {
    state.session = "idle";
    state.pausedAt = null;
  }

  // ---------- Planos e etapas ----------

  async function replacePlan(plan, target = state.target) {
    if (!await confirmAction("Substituir o plano atual?",
      "O plano “" + plan.name + "” vai substituir todas as etapas e reiniciar a sessão para servir às " + time(target) + ".", "Substituir")) return;
    stopSession();
    state.name = plan.name;
    state.steps = plan.steps;
    state.target = target;
    $("plans-modal").close();
    $("options").close();
    commit();
    notify("Plano carregado.");
  }

  function openEditor(id) {
    editingId = id;
    const step = schedule.byId.get(id);
    $("editor-title").textContent = step ? "Editar etapa" : "Nova etapa";
    $("step-name").value = step?.name || "";
    $("category").value = step?.category || "Outro";
    $("minutes").value = step?.durationMinutes ?? 15;
    $("note").value = step?.note || "";
    $("editor-error").textContent = "";
    $("delete").hidden = $("duplicate").hidden = !step;
    const others = state.steps.filter((s) => s.id !== id);
    const blocked = step ? descendants(id) : new Set();
    $("position").replaceChildren(new Option("1 · Primeira", "0"));
    $("choices").replaceChildren();
    $("dependencies").hidden = !others.length;
    others.forEach((other, index) => {
      $("position").add(new Option((index + 2) + " · Após " + other.name, index + 1));
      const label = el("label", "choice");
      const input = el("input");
      input.type = "checkbox";
      input.value = other.id;
      input.disabled = blocked.has(other.id);
      input.checked = !!step?.dependsOn.includes(other.id);
      label.append(input, el("span", "", other.name + (input.disabled ? " (criaria um ciclo)" : "")));
      $("choices").append(label);
    });
    $("position").selectedIndex = step ? state.steps.findIndex((s) => s.id === id) : others.length;
    $("editor").showModal();
  }

  function saveStep(duplicate) {
    const original = schedule.byId.get(editingId);
    const copy = duplicate && original;
    const name = $("step-name").value.trim();
    if (!name) {
      $("editor-error").textContent = "Digite o nome da etapa.";
      return;
    }
    const step = {
      id: copy || !original ? generateId() : editingId,
      name: copy ? name.slice(0, 72) + " (cópia)" : name,
      category: $("category").value,
      durationMinutes: $("minutes").valueAsNumber,
      note: $("note").value.trim(),
      dependsOn: [...$("choices").querySelectorAll("input:checked")].map((input) => input.value),
      completed: copy ? false : original?.completed ?? false,
    };
    const steps = state.steps.filter((other) => other.id !== step.id);
    steps.splice(Number($("position").value) + (copy ? 1 : 0), 0, step);
    try {
      state.steps = validatePlan({ ...state, targetTime: time(state.target), steps }).steps;
    } catch (error) {
      $("editor-error").textContent = error.message;
      return;
    }
    $("editor").close();
    commit();
    notify(copy ? "Etapa duplicada." : "Etapa salva.");
  }

  async function deleteStep() {
    const step = schedule.byId.get(editingId);
    if (!await confirmAction("Excluir “" + step.name + "”?", "A etapa também será removida das dependências dos outros preparos.", "Excluir")) return;
    state.steps = state.steps.filter((other) => other.id !== step.id);
    for (const other of state.steps) other.dependsOn = other.dependsOn.filter((id) => id !== step.id);
    $("editor").close();
    commit();
    notify("Etapa excluída.");
  }

  function exportPlan() {
    const plan = { version: 1, name: state.name, targetTime: time(state.target), steps: state.steps };
    const blob = new Blob([JSON.stringify(plan, null, 2)], { type: "application/json" });
    const link = el("a");
    link.href = URL.createObjectURL(blob);
    link.download = "maestro-plano-" + dateKey(Date.now()) + ".json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  }

  async function importPlan() {
    const file = $("file").files[0];
    $("file").value = "";
    if (!file) return;
    $("backup-error").textContent = "";
    try {
      if (file.size > 2 * 1024 * 1024) throw new Error("Arquivo maior que 2 MB.");
      const plan = validatePlan(JSON.parse(await file.text()));
      if ($("mode").value === "replace") {
        const target = new Date(dateKey(state.target) + "T" + plan.targetTime).getTime();
        await replacePlan(plan, target);
      } else {
        if (plan.steps.length + state.steps.length > MAX_STEPS) throw new Error("A mesclagem ultrapassa o limite de 100 etapas.");
        state.steps.push(...asNewSteps(plan.steps));
        $("options").close();
        commit();
        notify("Etapas importadas. Horário de servir mantido.");
      }
    } catch (error) {
      $("backup-error").textContent = error instanceof SyntaxError ? "Arquivo JSON inválido." : error.message;
    }
  }

  function bindEvents() {
    for (const heading of document.querySelectorAll(".dialog-heading")) {
      const close = button("icon-btn", "Fechar", () => heading.closest("dialog").close());
      close.append(icon("close"));
      heading.append(close);
    }
    for (const category of CATEGORIES) $("category").add(new Option(category, category));
    for (const template of TEMPLATES) {
      const btn = button("template", template.name, () => replacePlan(templatePlan(template)));
      btn.append(icon(thumbnail({ name: template.steps[1][0] }), "food"),
        el("span", "", template.name), el("small", "", template.steps.length + " etapas"));
      $("templates").append(btn);
    }
    $("plans").onclick = () => {
      $("name").value = state.name;
      $("plans-modal").showModal();
    };
    $("name-form").onsubmit = (event) => {
      event.preventDefault();
      if (!$("name").value.trim()) return;
      state.name = $("name").value.trim();
      $("plans-modal").close();
      commit();
    };
    $("clear").onclick = () => replacePlan({ name: "Meu jantar", steps: [] });
    $("serve").onclick = () => {
      $("hour").value = time(state.target);
      $("day").value = dateKey(state.target);
      $("time-modal").showModal();
    };
    $("time-form").onsubmit = (event) => {
      event.preventDefault();
      state.target = new Date($("day").value + "T" + $("hour").value).getTime();
      if (state.session === "paused") state.pausedAt = Date.now();
      $("time-modal").close();
      commit();
    };
    $("delay").onclick = () => {
      state.target = delayedTarget(state.target);
      commit();
      notify("+5 min de atraso · Servir às " + time(state.target));
    };
    $("run").onclick = toggleSession;
    $("reset-session").onclick = async () => {
      if (!await confirmAction("Reiniciar sessão?", "Os contadores e as marcações serão zerados. As etapas e o horário de servir serão mantidos.", "Reiniciar")) return;
      stopSession();
      for (const step of state.steps) step.completed = false;
      commit();
    };
    $("add").onclick = () => openEditor(null);
    $("edit-form").onsubmit = (event) => {
      event.preventDefault();
      saveStep(false);
    };
    $("duplicate").onclick = () => {
      if ($("edit-form").reportValidity()) saveStep(true);
    };
    $("delete").onclick = deleteStep;
    $("settings").onclick = () => {
      $("backup-error").textContent = "";
      $("options").showModal();
    };
    $("export").onclick = exportPlan;
    $("import").onclick = () => $("file").click();
    $("file").onchange = importPlan;
    $("test").onclick = async () => {
      if (await unlockAudio()) beep("Finalizar");
    };
    $("sound").onclick = () => {
      state.muted = !state.muted;
      if (!state.muted) unlockAudio();
      renderSound();
      save();
      notify(state.muted ? "Alertas silenciados." : "Alertas de som ativados.");
    };
    $("wake").onclick = async () => {
      keepAwake = !keepAwake;
      await updateWakeLock();
      if (wakeLock) notify("Tela sempre acesa.");
    };
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        tick();
        updateWakeLock();
      }
    });
    window.addEventListener("pagehide", () => wakeLock?.release());
    window.addEventListener("resize", drawAxis);
    document.addEventListener("click", () => {
      if (!state.muted && state.session === "running" && audio?.state !== "running") unlockAudio();
    });
  }

  async function init() {
    state = await restore();
    bindEvents();
    renderSound();
    render();
    document.querySelector("main").inert = false;
    if (state.session === "running" && !state.muted) notify("Toque na tela para reativar o som.");
    setInterval(tick, 1000);
    if ("serviceWorker" in navigator && location.protocol !== "file:") {
      navigator.serviceWorker.register("./app.js").catch(() => {
        notify("Cache offline indisponível neste navegador.");
      });
    }
  }

  init();
})();
