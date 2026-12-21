if ("serviceWorker" in navigator && window.isSecureContext) {
  const workerUrl = new URL("service-worker.js", document.currentScript.src);
  window.addEventListener("load", () => {
    navigator.serviceWorker.register(workerUrl).catch((error) => {
      console.warn("Não foi possível preparar a página de indisponibilidade.", error);
    });
  });
}

const dialog = document.querySelector("#orderDialog");
const dialogForm = document.querySelector("#dialogForm");
const ordersBody = document.querySelector("#ordersTableBody");
const maintainerQueueBody = document.querySelector("#maintainerQueueBody");
const searchInput = document.querySelector("#searchInput");
const kpiMonthInput = document.querySelector("#kpiMonthInput");
const toast = document.querySelector("#toast");
const publicOrdersBody = document.querySelector("#publicOrdersBody");
const orderLookupForm = document.querySelector("#orderLookupForm");
const orderLookupBody = document.querySelector("#orderLookupBody");
const orderLookupStatus = document.querySelector("#orderLookupStatus");
let orders = [];
let activeFilter = "todas";
let toastTimer;
let config = {};
let analysis = null;
let preventives = [];
let backups = [];
let authState = null;
let authProfile = null;
let authOptions = null;
let activeAnalysisTab = "overview";
let activeMainTab = "opening";
let requestedMainTab = null;
let publicOrdersRequest = 0;
let workerSessionStartedHere = false;
let activeOrderImageUrls = [];
let lookupResults = [];
let activeReportUrl = null;
let serverUnavailable = false;

function apiUrl(path) {
  if (!path.startsWith("/api/")) throw new Error("Endereço da API inválido.");
  const configuredOrigin = document.querySelector('meta[name="reicon-api-origin"]').content.trim();
  if (!configuredOrigin && location.hostname.endsWith(".github.io")) {
    throw new Error("A API online ainda não foi configurada.");
  }
  let url;
  try {
    url = new URL(configuredOrigin || location.origin);
  } catch (error) {
    throw new Error("A configuração da API é inválida.");
  }
  if (url.username || url.password || url.pathname !== "/" || url.search || url.hash ||
      (configuredOrigin && url.protocol !== "https:")) {
    throw new Error("Configure somente a origem HTTPS da API.");
  }
  return new URL(path, url.origin).href;
}

const maxOrderImages = 5;
const maxOrderImageBytes = 5 * 1024 * 1024;

const statusLabels = {
  aberta: "Aguardando",
  aguardando_retomada: "Aguardando retomada",
  em_andamento: "Em execução",
  fechada: "Encerrada",
};

function escapeHtml(value = "") {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function fileAsDataUrl(file) {
  if (!["image/jpeg", "image/png"].includes(file.type)) {
    throw new Error(`${file.name}: anexe somente imagens JPEG ou PNG.`);
  }
  if (file.size > maxOrderImageBytes) {
    throw new Error(`${file.name}: cada imagem pode ter no máximo 5 MB.`);
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => {
      if (typeof reader.result !== "string") {
        reject(new Error(`Não foi possível converter ${file.name}.`));
        return;
      }
      resolve({ nome: file.name, data_url: reader.result });
    });
    reader.addEventListener("error", () => reject(new Error(`Não foi possível ler ${file.name}.`)));
    reader.readAsDataURL(file);
  });
}

function orderImageFields(id, name, label) {
  return `<div class="field field-full">
    <label for="${id}">${label} (opcional)</label>
    <input id="${id}" name="${name}" type="file" accept="image/jpeg,image/png" multiple>
    <input class="camera-input" id="${id}Camera" type="file" accept="image/jpeg,image/png" capture="environment" data-camera-for="${name}">
    <label class="camera-button" for="${id}Camera">Usar câmera</label>
    <div class="camera-images" data-camera-list="${name}" aria-live="polite"></div>
    <span class="form-hint">Até ${maxOrderImages} imagens no total, JPEG ou PNG, com no máximo 5 MB cada. A câmera depende do aparelho e navegador.</span>
  </div>`;
}

function formatDate(value) {
  if (!value) return "—";
  const [year, month, day] = value.split("-");
  return `${day}/${month}/${year}`;
}

function localDateInput() {
  const now = new Date();
  const date = new Date(now.getTime() - now.getTimezoneOffset() * 60000);
  return date.toISOString().slice(0, 10);
}

function localTimeInput(offsetMinutes = 0) {
  return new Date(Date.now() + offsetMinutes * 60000).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", hour12: false });
}

function markServerUnavailable() {
  serverUnavailable = true;
  applyProfileAccess();
  const retry = dialogForm.querySelector("[data-retry-connection]");
  if (retry && dialog.open) {
    retry.hidden = false;
    dialogForm.querySelector('[type="submit"]').disabled = true;
  } else if (dialog.open) {
    dialog.close();
  }
}

async function request(path, data) {
  const url = apiUrl(path);
  const headers = {};
  const token = sessionStorage.getItem("reicon-session-token");
  const isOrderAction = /^\/api\/orders\/[^/]+\/(start|handoff|close|delete)$/.test(path);
  const isWorkerAction = /^\/api\/orders\/[^/]+\/(start|handoff|close)$/.test(path);
  const protectedMutation = ["/api/orders", "/api/preventives", "/api/auth/profiles", "/api/auth/profiles/update", "/api/auth/profiles/delete"].includes(path) || isOrderAction;
  if (data !== undefined && token && authProfile && protectedMutation && !(isWorkerAction && authProfile.nivel === "manutentor")) {
    const confirmation = await confirmCredential();
    data = { ...data, confirmacao_credencial: confirmation };
  }
  if (token) headers.Authorization = `Bearer ${token}`;
  if (data !== undefined) headers["Content-Type"] = "application/json";
  const options = data === undefined ? { redirect: "error" } : {
    method: "POST",
    headers,
    body: JSON.stringify(data),
    redirect: "error",
  };
  if (data === undefined && Object.keys(headers).length) options.headers = headers;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 30000);
  options.signal = controller.signal;
  let response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    markServerUnavailable();
    throw new Error(data === undefined
      ? "Servidor indisponível. Verifique a conexão."
      : "O servidor não confirmou a operação. Verifique o resultado antes de tentar novamente.");
  } finally {
    clearTimeout(timeout);
  }
  if (response.status >= 500) {
    markServerUnavailable();
    let message = `Servidor indisponível (${response.status}).`;
    try {
      const failure = await response.json();
      if (failure.erro) message = failure.erro;
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
    }
    throw new Error(message);
  }
  if (response.status === 401 && token && token === sessionStorage.getItem("reicon-session-token")) {
    sessionStorage.removeItem("reicon-session-token");
    authProfile = null;
    orders = [];
    lookupResults = [];
    if (dialog.open) dialog.close();
    applyProfileAccess();
  }
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.erro || "Não foi possível concluir a operação.");
    error.status = response.status;
    throw error;
  }
  return result;
}

function confirmCredential() {
  const confirmationDialog = document.querySelector("#confirmationDialog");
  const form = document.querySelector("#confirmationForm");
  const input = document.querySelector("#confirmationCode");
  input.value = "";
  return new Promise((resolve, reject) => {
    let confirmed = false;
    form.onsubmit = (event) => {
      event.preventDefault();
      const code = input.value;
      confirmed = true;
      confirmationDialog.close();
      resolve(code);
    };
    confirmationDialog.onclose = () => {
      input.value = "";
      if (!confirmed) reject(new Error("Alteração cancelada."));
    };
    document.querySelector("#cancelConfirmation").onclick = () => confirmationDialog.close();
    confirmationDialog.showModal();
    input.focus();
  });
}

function endWorkerSession() {
  const token = sessionStorage.getItem("reicon-session-token");
  sessionStorage.removeItem("reicon-session-token");
  if (token) {
    fetch(apiUrl("/api/auth/logout"), { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` }, body: "{}", keepalive: true, redirect: "error" }).catch(() => {});
  }
  clearWorkerSession();
}

function clearWorkerSession() {
  authProfile = null;
  authState = null;
  workerSessionStartedHere = false;
  orders = [];
  activeMainTab = "opening";
  maintainerQueueBody.innerHTML = "";
  applyProfileAccess();
}

async function endWorkerSessionAndWait() {
  try {
    if (sessionStorage.getItem("reicon-session-token")) {
      await request("/api/auth/logout", {});
    }
  } catch (error) {
    if (error.status !== 401) throw error;
  } finally {
    sessionStorage.removeItem("reicon-session-token");
    clearWorkerSession();
  }
}

function notify(message, isError = false) {
  clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.toggle("is-error", isError);
  toast.classList.add("is-visible");
  toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 3600);
}

function currentMonthKey() {
  return localDateInput().slice(0, 7);
}

function formatWaitingTime(order) {
  if (order.status === "em_andamento") return "Em atendimento";
  const start = new Date(order.aguardando_desde || "").getTime();
  if (!Number.isFinite(start)) return "Indisponível";
  const elapsed = Date.now() - start;
  if (elapsed < 0) return "Horário futuro";
  const minutes = Math.floor(elapsed / 60000);
  if (!minutes) return "Menos de 1 min";
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  return [days ? `${days}d` : "", hours ? `${hours}h` : "", `${minutes % 60}min`].filter(Boolean).join(" ");
}

async function refreshPublicOrders() {
  const requestNumber = ++publicOrdersRequest;
  const status = document.querySelector("#publicQueueStatus");
  if (!authProfile || !["view_queue", "view_history", "open_os"].some((permission) => authProfile.permissoes.includes(permission))) {
    status.textContent = "Consulta indisponível para este perfil";
    setTableEmpty(publicOrdersBody, 8, "Entre com um perfil autorizado.");
    return;
  }
  try {
    const publicOrders = await request("/api/orders/public-open");
    if (requestNumber !== publicOrdersRequest) return;
    status.textContent = `${publicOrders.length} ${publicOrders.length === 1 ? "ordem em aberto" : "ordens em aberto"}`;
    if (!publicOrders.length) {
      setTableEmpty(publicOrdersBody, 8, "Nenhuma OS em aberto.");
      return;
    }
    publicOrdersBody.innerHTML = publicOrders.map((order) => {
      const requester = order.solicitante || order.aberta_por || "Não informado";
      const registeredBy = order.aberta_por && order.aberta_por !== requester ? `<span class="issue-summary">Registrada por ${escapeHtml(order.aberta_por)}</span>` : "";
      const maintainers = (order.manutentores || []).join(", ") || "Sem atuação registrada";
      return `<tr><td>${escapeHtml(order.id)}</td><td><span class="machine-name">${escapeHtml(order.maquina)}</span></td><td>${escapeHtml(requester)}${registeredBy}</td><td>${escapeHtml(order.natureza_manutencao || "Não informada")}</td><td class="date-cell">${formatDate(order.data_abertura)}<br>${escapeHtml(order.hora_abertura || "—")}</td><td><span class="status status-${escapeHtml(order.status)}">${escapeHtml(statusLabels[order.status] || "—")}</span></td><td>${escapeHtml(maintainers)}</td><td>${escapeHtml(formatWaitingTime(order))}</td></tr>`;
    }).join("");
  } catch (error) {
    if (requestNumber !== publicOrdersRequest) return;
    status.textContent = "Não foi possível atualizar";
    setTableEmpty(publicOrdersBody, 8, "Não foi possível carregar as ordens em aberto.");
  }
}

function applyProfileAccess() {
  const permissions = new Set(authProfile?.permissoes || []);
  const isWorker = authProfile?.nivel === "manutentor";
  const canSeeManagement = ["view_management", "view_history", "register_people", "manage_profiles", "delete_profiles"].some((permission) => permissions.has(permission));
  const canManagePeople = ["view_management", "register_people", "manage_profiles", "delete_profiles"].some((permission) => permissions.has(permission));
  const canSeeIndicators = isWorker || ["view_indicators", "view_backups", "schedule_preventives"].some((permission) => permissions.has(permission));
  const tabs = {
    maintainer: ["view_queue", "assume_os", "handoff_os", "close_os"].some((permission) => permissions.has(permission)),
    management: canSeeManagement,
    opening: true,
    indicators: canSeeIndicators,
  };
  for (const [name, visible] of Object.entries(tabs)) {
    const tab = document.querySelector(`[data-main-tab="${name}"]`);
    tab.hidden = Boolean(authProfile) && !visible;
  }
  if (!tabs[activeMainTab]) activeMainTab = Object.keys(tabs).find((name) => tabs[name]) || "opening";
  document.querySelectorAll(".main-tab").forEach((tab) => {
    const selected = tab.dataset.mainTab === activeMainTab;
    tab.classList.toggle("is-active", selected);
    tab.setAttribute("aria-selected", String(selected));
  });
  document.querySelectorAll("[data-main-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.mainPanel !== activeMainTab;
  });
  document.querySelector(".access-management").hidden = !permissions.has("view_management");
  document.querySelector(".profile-area").hidden = !permissions.has("view_management");
  document.querySelector("#schedulePreventiveButton").hidden = !permissions.has("schedule_preventives");
  document.querySelector("#exportOrdersButton").hidden = !permissions.has("view_history");
  document.querySelector(".access-management").hidden = !canManagePeople;
  document.querySelector(".profile-area").hidden = !permissions.has("view_management");
  document.querySelector("#createProfileButton").hidden = !permissions.has("register_people");
  document.querySelector('section.metrics[aria-label="Indicadores de manutenção"]').hidden = isWorker || !permissions.has("view_indicators");
  document.querySelector("#workerIndicators").hidden = !isWorker;
  document.querySelector(".analysis-area").hidden = isWorker;
  document.querySelector("#analysisTitle").closest(".analysis-toolbar").hidden = !permissions.has("view_indicators");
  const analysisTabPermissions = {
    overview: permissions.has("view_indicators"),
    machines: permissions.has("view_indicators"),
    shifts: permissions.has("view_indicators"),
    maintainers: permissions.has("view_indicators"),
    preventives: permissions.has("view_indicators") || permissions.has("schedule_preventives"),
    quality: permissions.has("view_indicators") || permissions.has("view_backups"),
  };
  document.querySelectorAll(".analysis-tab").forEach((tab) => { tab.hidden = !analysisTabPermissions[tab.dataset.analysisTab]; });
  if (!analysisTabPermissions[activeAnalysisTab]) activeAnalysisTab = Object.keys(analysisTabPermissions).find((key) => analysisTabPermissions[key]) || "overview";
  document.querySelectorAll(".analysis-tab").forEach((tab) => {
    const selected = tab.dataset.analysisTab === activeAnalysisTab;
    tab.classList.toggle("is-active", selected);
    tab.setAttribute("aria-selected", String(selected));
  });
  document.querySelectorAll("[data-analysis-panel]").forEach((panel) => {
    panel.hidden = !analysisTabPermissions[panel.dataset.analysisPanel] || panel.dataset.analysisPanel !== activeAnalysisTab;
  });
  document.querySelector("#activeProfileLabel").textContent = authProfile ? `Logado: ${authProfile.nome} · ${authProfile.nivel}` : "";
  document.querySelector("#activeProfileLabel").hidden = !authProfile;
  document.querySelector("#loggedMaintainer").textContent = authProfile ? `Logado: ${authProfile.nome}` : "";
  document.querySelector("#loggedMaintainer").hidden = !authProfile;
  document.querySelector("#logoutButton").hidden = !authProfile;
  document.querySelector("#createManagerButton").hidden = !permissions.has("register_people") || !permissions.has("manage_profiles") || authProfile?.nivel !== "gestor";
  const appShell = document.querySelector("#appShell");
  appShell.classList.toggle("is-locked", !authProfile || serverUnavailable);
  appShell.inert = !authProfile || serverUnavailable;
  document.querySelector("#loginScreen").hidden = Boolean(authProfile) || serverUnavailable;
  document.querySelector("#connectionScreen").hidden = !serverUnavailable;
  document.querySelector("#openOrderButton").hidden = !permissions.has("open_os");
}

function setAuthenticatedSession(result) {
  sessionStorage.setItem("reicon-session-token", result.token);
  authProfile = result.perfil;
  workerSessionStartedHere = authProfile.nivel === "manutentor";
  applyProfileAccess();
}

async function showAuthenticationForm() {
  if (requestedMainTab === "maintainer") {
    showForm({
      eyebrow: "ACESSO DO MANUTENTOR",
      title: "Entrar na manutenção",
      submitText: "Entrar",
      fields: `<div class="field field-full"><label for="workerCode">Código de liberação *</label><input id="workerCode" name="codigo" type="password" inputmode="numeric" autocomplete="off" minlength="3" maxlength="12" required></div>`,
      onSubmit: async (data) => {
        const session = await request("/api/auth/worker-login", data);
        activeMainTab = "maintainer";
        setAuthenticatedSession(session);
        notify(`Olá, ${session.perfil.nome}.`);
      },
    });
    return;
  }
  if (!authOptions) authOptions = await request("/api/auth/options");
  if (authOptions.bootstrap_required) {
    showForm({
      eyebrow: "PRIMEIRO ACESSO",
      title: "Cadastrar Gestor",
      submitText: "Criar acesso de Gestão",
      fields: `
        <div class="field field-full"><span class="form-hint">Use o código único mostrado no terminal do servidor. Crie o PIN da Gestão; depois ela poderá cadastrar os demais perfis.</span></div>
        <div class="field field-full"><label for="setupToken">Código de primeiro acesso *</label><input id="setupToken" name="setup_token" type="password" autocomplete="one-time-code" required></div>
        <div class="field field-full"><label for="bootstrapName">Nome do Gestor *</label><input id="bootstrapName" name="nome" maxlength="120" required autocomplete="name"></div>
        <div class="field"><label for="bootstrapPin">PIN da Gestão *</label><input id="bootstrapPin" name="pin" type="password" inputmode="numeric" autocomplete="new-password" minlength="6" maxlength="12" required></div>
        <div class="field"><label for="bootstrapPinConfirm">Confirmar PIN *</label><input id="bootstrapPinConfirm" name="confirmacao_pin" type="password" inputmode="numeric" autocomplete="new-password" minlength="6" maxlength="12" required></div>`,
      onSubmit: async (data) => {
        await request("/api/auth/management/bootstrap", data);
        const session = await request("/api/auth/login", { nome: data.nome, pin: data.pin });
        activeMainTab = requestedMainTab || "opening";
        setAuthenticatedSession(session);
        notify("Acesso de Gestão criado.");
      },
    });
    return;
  }
  showForm({
    eyebrow: "ACESSO REICON",
    title: "Entrar no sistema",
    submitText: "Entrar",
    fields: `
      <div class="field field-full"><label for="loginName">Pessoa *</label><input id="loginName" name="nome" maxlength="120" required autocomplete="username"></div>
      <div class="field field-full"><label for="loginPin">Senha ou código pessoal *</label><input id="loginPin" name="pin" type="password" inputmode="numeric" autocomplete="current-password" minlength="3" maxlength="12" required></div>`,
    onSubmit: async (data) => {
      const session = await request("/api/auth/login", data);
      activeMainTab = requestedMainTab || "opening";
      setAuthenticatedSession(session);
      notify(`Olá, ${session.perfil.nome}.`);
    },
  });
}

function formatHours(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const totalMinutes = Math.round(Number(value) * 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return hours ? `${hours}h ${String(minutes).padStart(2, "0")}min` : `${minutes} min`;
}

function formatMinutes(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const total = Math.round(Number(value));
  const days = Math.floor(total / 1440);
  const hours = Math.floor((total % 1440) / 60);
  const minutes = total % 60;
  return [days ? `${days} d` : "", days || hours ? `${hours} h` : "", `${minutes} min`].filter(Boolean).join(" ");
}

function formatPercent(value) {
  return value === null || value === undefined || !Number.isFinite(Number(value))
    ? "—"
    : new Intl.NumberFormat("pt-BR", { style: "percent", maximumFractionDigits: 1 }).format(value);
}

function formatNumber(value, digits = 1) {
  return new Intl.NumberFormat("pt-BR", { maximumFractionDigits: digits }).format(Number(value || 0));
}

function currentPeriodLabel() {
  if (!kpiMonthInput.value) return "Ano completo";
  return new Date(`${kpiMonthInput.value}-01T12:00:00`).toLocaleDateString("pt-BR", { month: "long", year: "numeric" });
}

function setTableEmpty(body, columns, message) {
  body.innerHTML = `<tr><td class="report-empty" colspan="${columns}">${escapeHtml(message)}</td></tr>`;
}

function renderMonthlyChart(container, monthly, year) {
  const months = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"];
  const items = months.map((_, index) => monthly.find((item) => item.mes === index + 1) || {});
  const valid = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0;
  const values = items.flatMap((item) => [item.indice_parada, item.meta]).filter(valid);
  const maximum = Math.max(0.05, ...values) * 1.15;
  const rawStep = maximum / 4;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const step = [1, 2, 2.5, 5, 10].find((factor) => factor * magnitude >= rawStep) * magnitude;
  const axisMaximum = step * 4;
  const x = (index) => 62 + index * 58;
  const y = (value) => 222 - (value / axisMaximum) * 190;
  const grid = Array.from({ length: 5 }, (_, index) => {
    const value = index * step;
    return `<line x1="62" y1="${y(value)}" x2="700" y2="${y(value)}" class="chart-grid"/><text x="52" y="${y(value) + 4}" text-anchor="end" class="chart-label">${formatPercent(value)}</text>`;
  }).join("");
  const linesFor = (key, className) => {
    const segments = [];
    let points = [];
    items.forEach((item, index) => {
      if (valid(item[key])) points.push(`${x(index)},${y(item[key])}`);
      else if (points.length) { segments.push(points); points = []; }
    });
    if (points.length) segments.push(points);
    return segments.map((segment) => `<polyline points="${segment.join(" ")}" class="${className}"/>`).join("");
  };
  const points = items.map((item, index) => valid(item.indice_parada) ? `<circle cx="${x(index)}" cy="${y(item.indice_parada)}" r="4" class="chart-point"><title>${months[index]}: ${formatPercent(item.indice_parada)}</title></circle>` : "").join("");
  const labels = months.map((month, index) => `<text x="${x(index)}" y="245" text-anchor="middle" class="chart-label">${month}</text>`).join("");
  container.innerHTML = `<div class="chart-legend"><span><i class="chart-key chart-key-index"></i>Índice de parada</span><span><i class="chart-key chart-key-target"></i>Meta máxima</span></div><div class="chart-scroll"><svg viewBox="0 0 760 270" role="img" aria-label="Índice mensal de parada e meta máxima em ${escapeHtml(year)}. Os valores também estão na tabela a seguir.">${grid}${linesFor("meta", "chart-target")}${linesFor("indice_parada", "chart-index")}${points}${labels}</svg></div>`;
}

const chartColors = { green: "#167a4a", gold: "#c9ad5b", red: "#ad4134", blue: "#2f6f9f", violet: "#7a5aa6", gray: "#8a948d" };
const shortMonths = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"];

function niceScale(maximum, integer = false) {
  const rawStep = (maximum > 0 ? maximum * 1.1 : 1) / 4;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  let step = [1, 2, 2.5, 5, 10].find((factor) => factor * magnitude >= rawStep) * magnitude;
  if (integer) step = Math.max(1, Math.ceil(step));
  return { step, max: step * 4 };
}

// Gráfico SVG genérico: barras (agrupadas ou empilhadas) e linhas, com eixo direito opcional.
function renderChart(container, spec) {
  if (!container) return;
  const { labels, bars = [], lines = [], stacked = false, format = (value) => formatNumber(value, 1), integer = false, rightAxis = null,
    ariaLabel = "Gráfico", emptyMessage = "Sem dados nesta competência." } = spec;
  const axisFormat = spec.axisFormat || format;
  const isNumber = (value) => typeof value === "number" && Number.isFinite(value);
  const hasData = [...bars, ...lines].some((series) => series.values.some((value) => isNumber(value) && value > 0));
  if (!labels.length || !hasData) {
    container.innerHTML = `<p class="chart-empty">${escapeHtml(emptyMessage)}</p>`;
    return;
  }
  const count = labels.length;
  const rotate = count > 8 || labels.some((label) => String(label).length > 9);
  const width = 760, left = 66, right = rightAxis ? 66 : 18, top = 14, bottom = rotate ? 84 : 36, height = rotate ? 310 : 270;
  const plotWidth = width - left - right, plotHeight = height - top - bottom;
  const leftLines = lines.filter((line) => !line.right), rightLines = lines.filter((line) => line.right);
  const stackTotals = labels.map((_, index) => bars.reduce((total, series) => total + (isNumber(series.values[index]) ? series.values[index] : 0), 0));
  const leftMaximum = Math.max(0,
    ...(stacked ? stackTotals : bars.flatMap((series) => series.values.filter(isNumber))),
    ...leftLines.flatMap((line) => line.values.filter(isNumber)));
  const leftScale = niceScale(leftMaximum, integer);
  const rightScale = rightAxis
    ? (rightAxis.max ? { step: rightAxis.max / 4, max: rightAxis.max } : niceScale(Math.max(0, ...rightLines.flatMap((line) => line.values.filter(isNumber))), rightAxis.integer))
    : null;
  const yFor = (value, scale) => top + plotHeight - (Math.min(value, scale.max) / scale.max) * plotHeight;
  const slot = plotWidth / count;
  const xFor = (index) => left + slot * index + slot / 2;
  const grid = Array.from({ length: 5 }, (_, tick) => {
    const leftY = yFor(tick * leftScale.step, leftScale);
    const rightLabel = rightScale ? `<text x="${width - right + 8}" y="${leftY + 4}" class="chart-label">${escapeHtml(rightAxis.format(tick * rightScale.step))}</text>` : "";
    return `<line x1="${left}" y1="${leftY}" x2="${width - right}" y2="${leftY}" class="chart-grid"/><text x="${left - 8}" y="${leftY + 4}" text-anchor="end" class="chart-label">${escapeHtml(axisFormat(tick * leftScale.step))}</text>${rightLabel}`;
  }).join("");
  const showValues = !stacked && count * Math.max(bars.length, 1) <= 12;
  const groupWidth = Math.min(stacked ? 46 : 64, slot * 0.72);
  const barWidth = stacked ? groupWidth : groupWidth / Math.max(bars.length, 1);
  const barMarkup = bars.map((series, seriesIndex) => series.values.map((value, index) => {
    if (!isNumber(value) || value <= 0) return "";
    const base = stacked ? bars.slice(0, seriesIndex).reduce((total, previous) => total + (isNumber(previous.values[index]) ? previous.values[index] : 0), 0) : 0;
    const x = stacked ? xFor(index) - groupWidth / 2 : xFor(index) - groupWidth / 2 + seriesIndex * barWidth;
    const yTop = yFor(base + value, leftScale), yBottom = yFor(base, leftScale);
    const valueLabel = showValues ? `<text x="${x + barWidth / 2}" y="${yTop - 4}" text-anchor="middle" class="chart-value">${escapeHtml(axisFormat(value))}</text>` : "";
    return `<rect x="${x}" y="${yTop}" width="${Math.max(barWidth - 2, 1)}" height="${Math.max(yBottom - yTop, 0)}" fill="${series.color}"><title>${escapeHtml(`${labels[index]} · ${series.name}: ${format(value)}`)}</title></rect>${valueLabel}`;
  }).join("")).join("");
  const lineMarkup = lines.map((line) => {
    const scale = line.right && rightScale ? rightScale : leftScale;
    const segments = [];
    let current = [];
    line.values.forEach((value, index) => {
      if (isNumber(value) && value >= 0) current.push([xFor(index), yFor(value, scale), index, value]);
      else if (current.length) { segments.push(current); current = []; }
    });
    if (current.length) segments.push(current);
    const lineFormat = line.format || (line.right && rightAxis ? rightAxis.format : format);
    const paths = segments.map((segment) => `<polyline points="${segment.map((point) => `${point[0]},${point[1]}`).join(" ")}" fill="none" stroke="${line.color}" stroke-width="${line.dashed ? 2 : 3}" stroke-linejoin="round" stroke-linecap="round"${line.dashed ? ' stroke-dasharray="7 5"' : ""}/>`).join("");
    const points = line.dashed ? "" : segments.flat().map((point) => `<circle cx="${point[0]}" cy="${point[1]}" r="3.5" fill="${line.color}" stroke="#fff" stroke-width="1.5"><title>${escapeHtml(`${labels[point[2]]} · ${line.name}: ${lineFormat(point[3])}`)}</title></circle>`).join("");
    return paths + points;
  }).join("");
  const labelMarkup = labels.map((label, index) => {
    const text = String(label);
    const short = text.length > 16 ? `${text.slice(0, 15)}…` : text;
    const x = xFor(index), y = height - bottom + (rotate ? 14 : 18);
    return rotate
      ? `<text x="${x}" y="${y}" text-anchor="end" transform="rotate(-35 ${x} ${y})" class="chart-label"><title>${escapeHtml(text)}</title>${escapeHtml(short)}</text>`
      : `<text x="${x}" y="${y}" text-anchor="middle" class="chart-label">${escapeHtml(short)}</text>`;
  }).join("");
  const legend = [...bars.map((series) => ({ ...series, bar: true })), ...lines].map((series) =>
    `<span><i class="chart-key" style="background:${series.color};${series.bar ? "height:10px;width:14px" : ""}"></i>${escapeHtml(series.name)}</span>`).join("");
  container.innerHTML = `<div class="chart-legend">${legend}</div><div class="chart-scroll"><svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(ariaLabel)}. Os valores também estão nas tabelas.">${grid}${barMarkup}${lineMarkup}${labelMarkup}</svg></div>`;
}

const hoursAxis = (value) => `${formatNumber(value, value >= 10 ? 0 : 1)} h`;
const countAxis = (value) => formatNumber(value, 0);
const percentAxis = (value) => formatPercent(value);

function renderOverviewCharts() {
  const monthly = analysis.evolucao_mensal;
  const values = (key) => monthly.map((item) => item[key]);
  renderChart(document.querySelector("#chartOsMonthly"), {
    labels: shortMonths, integer: true, format: countAxis, ariaLabel: "OS abertas e encerradas por mês",
    bars: [{ name: "Abertas", values: values("os"), color: chartColors.green }, { name: "Encerradas", values: values("encerradas"), color: chartColors.gold }],
  });
  renderChart(document.querySelector("#chartComposition"), {
    labels: shortMonths, stacked: true, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Composição do tempo das OS por mês",
    bars: [
      { name: "Espera até o 1º atendimento", values: values("horas_espera_inicial"), color: chartColors.red },
      { name: "Espera entre turnos", values: values("horas_espera_turno"), color: chartColors.gold },
      { name: "Atuação efetiva", values: values("horas_atuacao"), color: chartColors.green },
    ],
  });
  renderChart(document.querySelector("#chartAverageTimes"), {
    labels: shortMonths, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Tempos médios por mês",
    lines: [
      { name: "Chegada", values: values("chegada_media_horas"), color: chartColors.red },
      { name: "Espera entre turnos", values: values("espera_turno_media_horas"), color: chartColors.gold },
      { name: "Atuação", values: values("atuacao_media_horas"), color: chartColors.green },
      { name: "Total até liberar", values: values("tempo_total_medio_horas"), color: chartColors.blue },
    ],
  });
  renderChart(document.querySelector("#chartStopHours"), {
    labels: shortMonths, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Horas de máquina parada por mês",
    bars: [{ name: "Horas paradas", values: values("horas_parada"), color: chartColors.red }],
  });
  const daily = analysis.evolucao_diaria || [];
  document.querySelector("#dailyChartTitle").textContent = `Movimento diário · ${currentPeriodLabel()}`;
  renderChart(document.querySelector("#chartDaily"), {
    labels: daily.map((item) => String(item.dia)), integer: true, format: countAxis, ariaLabel: "OS abertas, encerradas e horas paradas por dia",
    rightAxis: { format: hoursAxis },
    bars: [{ name: "Abertas", values: daily.map((item) => item.abertas), color: chartColors.green }, { name: "Encerradas", values: daily.map((item) => item.encerradas), color: chartColors.gold }],
    lines: [{ name: "Horas paradas (eixo direito)", values: daily.map((item) => item.horas_parada), color: chartColors.red, right: true, format: formatHours }],
  });
}

function renderMachineCharts(machines) {
  const top = machines.slice(0, 12);
  const names = top.map((item) => item.maquina);
  renderChart(document.querySelector("#chartPareto"), {
    labels: names, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Pareto das horas paradas por máquina",
    rightAxis: { max: 1, format: percentAxis },
    bars: [{ name: "Horas paradas", values: top.map((item) => item.horas_parada), color: chartColors.red }],
    lines: [{ name: "% acumulado (eixo direito)", values: top.map((item) => item.percentual_acumulado), color: chartColors.blue, right: true }],
  });
  const official = top.filter((item) => item.no_indice_oficial);
  renderChart(document.querySelector("#chartMachineIndex"), {
    labels: official.map((item) => item.maquina), format: percentAxis, ariaLabel: "Índice de parada por máquina",
    bars: [{ name: "Índice de parada", values: official.map((item) => item.indice_parada), color: chartColors.green }],
    lines: [{ name: "Meta", values: official.map(() => analysis.meta_indice_parada), color: chartColors.red, dashed: true }],
  });
  renderChart(document.querySelector("#chartMachineTimes"), {
    labels: names, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Chegada e atuação médias por máquina",
    bars: [{ name: "Chegada média", values: top.map((item) => item.chegada_media_horas), color: chartColors.red }, { name: "Atuação média", values: top.map((item) => item.atuacao_media_horas), color: chartColors.green }],
  });
}

function renderShiftCharts(annualShifts, comparison) {
  const summary = annualShifts.resumo;
  const names = summary.map((item) => item.turno);
  renderChart(document.querySelector("#chartShiftOs"), {
    labels: names, integer: true, format: countAxis, ariaLabel: "OS por turno de abertura",
    bars: [{ name: "OS", values: summary.map((item) => item.os), color: chartColors.green }, { name: "OS com parada", values: summary.map((item) => item.os_parada), color: chartColors.red }],
  });
  renderChart(document.querySelector("#chartShiftIndex"), {
    labels: names, format: percentAxis, ariaLabel: "Índice de parada por turno",
    bars: [{ name: "Índice de parada", values: summary.map((item) => item.indice_parada), color: chartColors.green }],
    lines: [{ name: "Meta", values: summary.map(() => analysis.meta_indice_parada), color: chartColors.red, dashed: true }],
  });
  renderChart(document.querySelector("#chartShiftTimes"), {
    labels: names, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Tempos médios por turno",
    bars: [
      { name: "Chegada", values: summary.map((item) => item.chegada_media_horas), color: chartColors.red },
      { name: "Espera entre turnos", values: summary.map((item) => item.espera_turno_media_horas), color: chartColors.gold },
      { name: "Atuação", values: summary.map((item) => item.atuacao_media_horas), color: chartColors.green },
    ],
  });
  renderChart(document.querySelector("#chartCycle"), {
    labels: names, integer: true, format: countAxis, ariaLabel: "OS por turno: ciclo anterior e novo",
    bars: [
      { name: "Ciclo anterior", values: names.map((_, index) => comparison.anterior[index]?.os ?? null), color: chartColors.gray },
      { name: "Ciclo novo", values: names.map((_, index) => comparison.novo[index]?.os ?? null), color: chartColors.green },
    ],
  });
  const weekdays = annualShifts.dias_semana;
  renderChart(document.querySelector("#chartWeekday"), {
    labels: weekdays.map((item) => item.dia), stacked: true, integer: true, format: countAxis, ariaLabel: "OS por dia da semana e turno",
    bars: [["1", "1º turno", chartColors.green], ["2", "2º turno", chartColors.gold], ["3", "3º turno", chartColors.blue]]
      .map(([id, name, color]) => ({ name, color, values: weekdays.map((item) => item.turnos[id] || 0) })),
  });
  renderChart(document.querySelector("#chartHours"), {
    labels: annualShifts.horas_abertura.map((item) => `${String(item.hora).padStart(2, "0")}h`), integer: true, format: countAxis, ariaLabel: "OS por hora de abertura",
    bars: [{ name: "OS abertas", values: annualShifts.horas_abertura.map((item) => item.os), color: chartColors.green }],
  });
}

function renderMaintainerCharts(team) {
  const names = team.map((item) => item.nome);
  renderChart(document.querySelector("#chartMaintainerTimes"), {
    labels: names, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Chegada e atuação médias por manutentor",
    bars: [{ name: "Chegada média", values: team.map((item) => item.chegada_media_horas), color: chartColors.red }, { name: "Atuação média", values: team.map((item) => item.atuacao_media_horas), color: chartColors.green }],
  });
  renderChart(document.querySelector("#chartMaintainerUtilization"), {
    labels: names, stacked: true, format: percentAxis, ariaLabel: "Utilização e ociosidade por manutentor",
    bars: [{ name: "Utilização", values: team.map((item) => item.utilizacao), color: chartColors.green }, { name: "Ociosidade", values: team.map((item) => item.ociosidade), color: chartColors.gray }],
  });
  renderChart(document.querySelector("#chartMaintainerOs"), {
    labels: names, integer: true, format: countAxis, ariaLabel: "OS atendidas por manutentor",
    bars: [{ name: "OS", values: team.map((item) => item.os), color: chartColors.green }],
  });
  renderChart(document.querySelector("#chartMaintainerHours"), {
    labels: names, stacked: true, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Horas ocupadas por manutentor",
    bars: [{ name: "OS", values: team.map((item) => item.horas_os_sem_sobreposicao), color: chartColors.green }, { name: "Preventiva", values: team.map((item) => item.horas_preventiva_liquida), color: chartColors.gold }],
  });
}

function renderMetrics() {
  if (!analysis) return;
  const summary = analysis.resumo;
  document.querySelector("#openCount").textContent = summary.os_no_periodo;
  document.querySelector("#progressCount").textContent = summary.os_pendentes_agora;
  document.querySelector("#closedCount").textContent = summary.os_encerradas_no_periodo;
  document.querySelector("#closedMonthLabel").textContent = currentPeriodLabel();
  document.querySelector("#stopIndex").textContent = formatPercent(summary.indice_parada);
  document.querySelector("#teamUtilization").textContent = formatPercent(summary.utilizacao_equipe);
  document.querySelector("#responseAverage").textContent = formatHours(summary.chegada_media_horas);
  document.querySelector("#executionAverage").textContent = formatHours(summary.atuacao_media_horas);
  document.querySelector("#cycleAverage").textContent = formatHours(summary.tempo_total_medio_horas);
  document.querySelector("#handoffAverage").textContent = formatHours(summary.espera_turno_media_horas);
  document.querySelector("#stopHours").textContent = formatHours(summary.horas_parada_total);
  document.querySelector("#waitingNow").textContent = summary.os_em_espera_agora ?? 0;
  document.querySelector("#waitingNowCaption").textContent = summary.os_em_espera_agora ? `maior espera: ${formatHours(summary.maior_espera_agora_horas)}` : "sem OS aguardando";
  document.querySelector("#qualityCount").textContent = summary.registros_revisar;
}

function renderOverview() {
  renderMonthlyChart(document.querySelector("#managementMonthlyChart"), analysis.evolucao_mensal, analysis.ano);
  renderOverviewCharts();
  const months = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"];
  const monthlyBody = document.querySelector("#monthlyKpiBody");
  const rows = analysis.evolucao_mensal.filter((item) => item.os > 0);
  if (!rows.length) setTableEmpty(monthlyBody, 6, "Sem OS cadastradas nesta competência.");
  else monthlyBody.innerHTML = rows.map((item) => {
    const aboveGoal = item.indice_parada !== null && item.indice_parada > item.meta;
    const barWidth = item.indice_parada === null ? 0 : Math.min(100, (item.indice_parada / (item.meta || 0.05)) * 100);
    return `<tr><td>${months[item.mes - 1]}</td><td>${item.os}</td><td>${item.os_parada}</td><td>${formatHours(item.horas_parada)}</td><td class="${aboveGoal ? "is-over-target" : ""}">${formatPercent(item.indice_parada)} / ${formatPercent(item.meta)}<div class="bar-track"><span class="${aboveGoal ? "is-over-target" : ""}" style="width:${barWidth}%"></span></div></td><td>${item.encerradas}</td></tr>`;
  }).join("");
  const recommendations = document.querySelector("#recommendationsList");
  recommendations.innerHTML = analysis.recomendacoes.length
    ? analysis.recomendacoes.map((item) => `<li>${escapeHtml(item)}</li>`).join("")
    : `<li>Sem pontos críticos identificados para o período.</li>`;
  const waitBody = document.querySelector("#topWaitBody");
  if (!analysis.maiores_esperas.length) setTableEmpty(waitBody, 4, "Sem tempos de espera completos neste período.");
  else waitBody.innerHTML = analysis.maiores_esperas.map((item) => `<tr><td>${escapeHtml(item.os)}</td><td>${escapeHtml(item.maquina)}</td><td>${escapeHtml(item.prioridade || "—")}</td><td>${formatHours(item.horas_espera)}</td></tr>`).join("");
}

function renderMachines() {
  const annualMachines = analysis.ano_completo?.maquinas || analysis.maquinas;
  const rankingBody = document.querySelector("#machineRankingBody");
  const machines = annualMachines.ranking;
  renderMachineCharts(machines);
  if (!machines.length) setTableEmpty(rankingBody, 13, "Sem registros de máquinas no ano.");
  else rankingBody.innerHTML = machines.map((item) => `<tr><td>${escapeHtml(item.maquina)}</td><td>${item.os}</td><td>${item.os_parada}</td><td>${formatHours(item.horas_parada)}</td><td>${formatPercent(item.percentual_total)}</td><td>${formatPercent(item.percentual_acumulado)}</td><td>${item.no_indice_oficial ? formatPercent(item.indice_parada) : "Fora do índice"}</td><td>${formatPercent(item.disponibilidade)}</td><td>${formatHours(item.atuacao_media_horas)}</td><td>${formatHours(item.chegada_media_horas)}</td><td>${formatNumber(item.os_por_mes, 1)}</td><td>${formatPercent(item.prioridade_alta_percentual)}</td><td>${escapeHtml(item.classificacao)}</td></tr>`).join("");
  const heatmapBody = document.querySelector("#machineHeatmapBody");
  if (!annualMachines.heatmap.length) setTableEmpty(heatmapBody, 13, "O mapa de calor será formado após os primeiros registros de parada.");
  else heatmapBody.innerHTML = annualMachines.heatmap.map((item) => `<tr><td>${escapeHtml(item.maquina)}</td>${item.meses.map((hours) => `<td>${hours ? formatHours(hours) : "—"}</td>`).join("")}</tr>`).join("");
}

function renderShifts() {
  const annualShifts = analysis.ano_completo?.turnos || analysis.turnos;
  const shiftBody = document.querySelector("#shiftSummaryBody");
  const shifts = annualShifts.resumo;
  renderShiftCharts(annualShifts, analysis.comparativo_ciclos);
  if (!shifts.length) setTableEmpty(shiftBody, 10, "Sem turnos configurados.");
  else shiftBody.innerHTML = shifts.map((item) => `<tr><td>${escapeHtml(item.turno)}</td><td>${item.os}</td><td>${formatPercent(item.percentual_os)}</td><td>${item.os_parada}</td><td>${formatHours(item.horas_parada)}</td><td>${formatHours(item.horas_disponiveis)}</td><td>${formatPercent(item.indice_parada)}</td><td>${formatHours(item.chegada_media_horas)}</td><td>${formatHours(item.atuacao_media_horas)}</td><td>${formatPercent(item.prioridade_alta_percentual)}</td></tr>`).join("");
  const weekdayBody = document.querySelector("#weekdaySummaryBody");
  weekdayBody.innerHTML = annualShifts.dias_semana.map((item) => `<tr><td>${escapeHtml(item.dia)}</td><td>${item.os}</td><td>${item.turnos["1"] || 0}</td><td>${item.turnos["2"] || 0}</td><td>${item.turnos["3"] || 0}</td><td>${formatNumber(item.media_por_dia, 2)}</td></tr>`).join("");
  const hourBody = document.querySelector("#hourSummaryBody");
  const peakHours = [...annualShifts.horas_abertura].filter((item) => item.os > 0).sort((left, right) => right.os - left.os || left.hora - right.hora).slice(0, 8);
  if (!peakHours.length) setTableEmpty(hourBody, 3, "Sem horários de abertura registrados.");
  else hourBody.innerHTML = peakHours.map((item) => `<tr><td>${String(item.hora).padStart(2, "0")}h</td><td>${item.os}</td><td>${escapeHtml(item.turnos.join(" / ") || "—")}</td></tr>`).join("");
  const shiftMonthlyBody = document.querySelector("#shiftMonthlyBody");
  const monthlyRows = annualShifts.mensal;
  if (!monthlyRows.some((item) => item.os)) setTableEmpty(shiftMonthlyBody, 9, "Sem registros de OS no ano.");
  else {
    const monthNames = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"];
    shiftMonthlyBody.innerHTML = monthNames.map((name, index) => {
      const month = index + 1;
      const rows = monthlyRows.filter((item) => item.mes === month);
      const shiftData = [1, 2, 3].map((id) => rows.find((item) => Number(item.turno.replace(/\D/g, "")) === id));
      const monthlyOrders = shiftData.reduce((total, item) => total + (item?.os || 0), 0);
      if (!monthlyOrders) return "";
      const stopHours = shiftData.reduce((total, item) => total + (item?.horas_parada || 0), 0);
      const availableHours = shiftData.reduce((total, item) => total + (item?.horas_disponiveis || 0), 0);
      return `<tr><td>${name}</td>${shiftData.map((item) => `<td>${item?.os || 0}</td>`).join("")}${shiftData.map((item) => `<td>${formatPercent(item?.indice_parada)}</td>`).join("")}<td>${formatPercent(availableHours ? stopHours / availableHours : null)}</td><td>${formatPercent(analysis.meta_indice_parada)}</td></tr>`;
    }).join("") || `<tr><td class="report-empty" colspan="9">Sem registros de OS no ano.</td></tr>`;
  }
  const cycleBody = document.querySelector("#cycleComparisonBody");
  const comparison = analysis.comparativo_ciclos;
  document.querySelector("#cycleEffectiveDate").textContent = comparison.vigencia ? `Novo ciclo vigente desde ${formatDate(comparison.vigencia)}.` : "Sem data de vigência configurada.";
  const cycleRows = [
    ...comparison.anterior.map((item) => ({ ...item, ciclo: "Anterior", faixa: config.turnos_ciclo_anterior?.find((turn) => turn.id === item.id) })),
    ...comparison.novo.map((item) => ({ ...item, ciclo: "Novo", faixa: config.turnos?.find((turn) => turn.id === item.id) })),
  ];
  if (!cycleRows.length) setTableEmpty(cycleBody, 7, "Sem configuração de ciclos.");
  else cycleBody.innerHTML = cycleRows.map((item) => `<tr><td>${item.ciclo}</td><td>${escapeHtml(item.turno)}</td><td>${escapeHtml(item.faixa ? `${item.faixa.inicio} - ${item.faixa.fim}` : "—")}</td><td>${item.os}</td><td>${item.os_parada}</td><td>${formatPercent(item.indice_parada)}</td><td>${formatHours(item.chegada_media_horas)}</td></tr>`).join("");
}

function renderMaintainers() {
  const annualTeam = analysis.ano_completo?.manutentores || analysis.manutentores;
  const maintainerBody = document.querySelector("#maintainerSummaryBody");
  const team = annualTeam.resumo;
  renderMaintainerCharts(team);
  if (!team.length) setTableEmpty(maintainerBody, 11, "Cadastre manutentores na configuração para calcular este painel.");
  else maintainerBody.innerHTML = team.map((item) => {
    const shifts = item.os_por_turno || {};
    const shiftLabel = `1º ${shifts["1"] || 0} · 2º ${shifts["2"] || 0} · 3º ${shifts["3"] || 0}`;
    return `<tr><td>${escapeHtml(item.nome)}</td><td>${escapeHtml(item.funcao)}</td><td>${item.os}</td><td>${shiftLabel}</td><td>${formatHours(item.chegada_media_horas)}</td><td>${formatHours(item.atuacao_media_horas)}</td><td>${formatPercent(item.aproveitamento_atendimento)}</td><td>${formatHours(item.horas_disponiveis)}</td><td>${formatHours(item.horas_ocupadas)}</td><td>${formatPercent(item.utilizacao)}</td><td>${formatPercent(item.ociosidade)}</td></tr>`;
  }).join("");
  const heatmapBody = document.querySelector("#maintainerHeatmapBody");
  heatmapBody.innerHTML = annualTeam.heatmap.map((item) => `<tr><td>${escapeHtml(item.nome)}</td>${item.utilizacao_mensal.map((value) => `<td>${formatPercent(value)}</td>`).join("")}</tr>`).join("");
  const select = document.querySelector("#maintainerDetailSelect");
  const selectedName = select.value;
  select.innerHTML = team.map((item) => `<option value="${escapeHtml(item.nome)}">${escapeHtml(item.nome)}</option>`).join("");
  if (team.some((item) => item.nome === selectedName)) select.value = selectedName;
  else if (team.length) select.value = team[0].nome;
  renderMaintainerTopFive();
}

function renderMaintainerTopFive() {
  if (!analysis) return;
  const annualTeam = analysis.ano_completo?.manutentores || analysis.manutentores;
  const worker = annualTeam.resumo.find((item) => item.nome === document.querySelector("#maintainerDetailSelect").value);
  const renderTop = (body, rows) => {
    if (!rows?.length) setTableEmpty(body, 4, "Sem tempos completos para classificar.");
    else body.innerHTML = rows.map((item) => `<tr><td>${escapeHtml(item.os)}</td><td>${escapeHtml(item.maquina)}</td><td>${escapeHtml(item.prioridade || "—")}</td><td>${formatHours(item.horas)}</td></tr>`).join("");
  };
  renderTop(document.querySelector("#maintainerWaitTopBody"), worker?.top_chegada);
  renderTop(document.querySelector("#maintainerExecutionTopBody"), worker?.top_atuacao);
}

function renderPreventives() {
  const [year, month] = (kpiMonthInput.value || currentMonthKey()).split("-").map(Number);
  const visible = preventives.filter((item) => item.data_inicio?.startsWith(`${year}-${String(month).padStart(2, "0")}`));
  const summary = analysis?.preventivas;
  document.querySelector("#preventiveSummary").textContent = `${summary?.quantidade ?? visible.length} atividades · ${formatHours(summary?.horas ?? 0)} líquidas nesta competência`;
  const preventiveMonths = summary?.por_mes || [];
  renderChart(document.querySelector("#chartPreventives"), {
    labels: shortMonths, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Horas líquidas de preventivas por mês",
    rightAxis: { format: countAxis, integer: true },
    bars: [{ name: "Horas líquidas", values: preventiveMonths.map((item) => item.horas), color: chartColors.green }],
    lines: [{ name: "Atividades (eixo direito)", values: preventiveMonths.map((item) => item.quantidade), color: chartColors.gold, right: true, format: countAxis }],
    emptyMessage: "Sem preventivas programadas no ano.",
  });
  const body = document.querySelector("#preventiveTableBody");
  if (!visible.length) {
    setTableEmpty(body, 8, "Nenhuma preventiva programada nesta competência.");
    return;
  }
  body.innerHTML = visible.map((item) => {
    const start = Date.parse(`${item.data_inicio}T${item.hora_inicio}:00`);
    const end = Date.parse(`${item.data_fim}T${item.hora_fim}:00`);
    const hours = Math.max(0, (end - start) / 3600000 - Number(item.desconto_intervalo_horas || 0));
    return `<tr><td>${escapeHtml(item.id)}</td><td>${escapeHtml(item.atividade)}</td><td>${escapeHtml(item.maquina_area || "—")}</td><td>${formatDate(item.data_inicio)} ${escapeHtml(item.hora_inicio)}</td><td>${formatDate(item.data_fim)} ${escapeHtml(item.hora_fim)}</td><td>${escapeHtml((item.executores || []).join(", "))}</td><td>${formatHours(hours)}</td><td>${escapeHtml(item.observacao || "—")}</td></tr>`;
  }).join("");
}

function renderQuality() {
  const qualityBody = document.querySelector("#qualityTableBody");
  const issues = analysis?.qualidade || [];
  const issueTypes = Object.entries(analysis?.qualidade_por_tipo || {}).sort((left, right) => right[1] - left[1]);
  renderChart(document.querySelector("#chartQuality"), {
    labels: issueTypes.map(([type]) => type), integer: true, format: countAxis, ariaLabel: "Registros a revisar por tipo",
    bars: [{ name: "Registros", values: issueTypes.map(([, total]) => total), color: chartColors.red }],
    emptyMessage: "Nenhum registro precisa de revisão neste período.",
  });
  if (!issues.length) setTableEmpty(qualityBody, 2, "Nenhum registro precisa de revisão neste período.");
  else qualityBody.innerHTML = issues.map((item) => `<tr><td>${escapeHtml(item.os)}</td><td>${escapeHtml(item.tipo)}</td></tr>`).join("");
  const backupBody = document.querySelector("#backupTableBody");
  if (!backups.length) setTableEmpty(backupBody, 3, "Os snapshots aparecerão após a primeira alteração de dados.");
  else backupBody.innerHTML = backups.slice(0, 12).map((item) => `<tr><td><code class="backup-path" title="${escapeHtml(item.arquivo)}">${escapeHtml(item.arquivo)}</code></td><td>${formatNumber(item.bytes / 1024, 1)} KB</td><td>${escapeHtml(new Date(item.modificado_em).toLocaleString("pt-BR"))}</td></tr>`).join("");
}

function renderAnalysis() {
  if (!analysis) return;
  if (authProfile?.nivel === "manutentor") {
    const worker = analysis.individual;
    renderMonthlyChart(document.querySelector("#workerMonthlyChart"), analysis.evolucao_mensal, analysis.ano);
    renderChart(document.querySelector("#workerChartTimes"), {
      labels: shortMonths, format: formatHours, axisFormat: hoursAxis, ariaLabel: "Tempos médios da equipe por mês",
      lines: [
        { name: "Chegada", values: analysis.evolucao_mensal.map((item) => item.chegada_media_horas), color: chartColors.red },
        { name: "Espera entre turnos", values: analysis.evolucao_mensal.map((item) => item.espera_turno_media_horas), color: chartColors.gold },
        { name: "Atuação", values: analysis.evolucao_mensal.map((item) => item.atuacao_media_horas), color: chartColors.green },
      ],
    });
    renderChart(document.querySelector("#workerChartUtilization"), {
      labels: shortMonths, format: percentAxis, ariaLabel: "Minha utilização por mês",
      bars: [{ name: "Utilização", values: shortMonths.map((_, index) => analysis.individual_anual?.mensal?.find((item) => item.mes === index + 1)?.utilizacao ?? null), color: chartColors.green }],
    });
    document.querySelector("#workerIndicatorName").textContent = authProfile.nome;
    document.querySelector("#workerOrders").textContent = worker?.os ?? "—";
    document.querySelector("#workerResponse").textContent = formatHours(worker?.chegada_media_horas);
    document.querySelector("#workerExecution").textContent = formatHours(worker?.atuacao_media_horas);
    document.querySelector("#workerUtilization").textContent = formatPercent(worker?.utilizacao);
    document.querySelector("#workerHours").textContent = formatHours(worker?.horas_ocupadas);
    document.querySelector("#workerTeamOrders").textContent = analysis.equipe.os;
    document.querySelector("#workerTeamClosed").textContent = analysis.equipe.encerradas;
    document.querySelector("#workerTeamUtilization").textContent = formatPercent(analysis.equipe.utilizacao);
    const months = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"];
    document.querySelector("#workerMonthlyTargetBody").innerHTML = analysis.evolucao_mensal.map((item) => {
      const available = item.indice_parada !== null && item.indice_parada !== undefined;
      const above = available && item.indice_parada > item.meta;
      return `<tr><td>${months[item.mes - 1]}</td><td class="${above ? "is-over-target" : ""}">${formatPercent(item.indice_parada)}</td><td>${formatPercent(item.meta)}</td><td>${available ? (above ? "Acima da meta" : "Dentro da meta") : "Sem dados"}</td></tr>`;
    }).join("");
    return;
  }
  renderMetrics();
  renderOverview();
  renderMachines();
  renderShifts();
  renderMaintainers();
  renderPreventives();
  renderQuality();
}

function actionMarkup(order) {
  const permissions = new Set(authProfile?.permissoes || []);
  if (order.status === "aberta" || order.status === "aguardando_retomada") {
    return permissions.has("assume_os") ? `<button type="button" class="row-action" data-action="start" data-id="${escapeHtml(order.id)}">Assumir OS</button>` : "";
  }
  if (order.status === "em_andamento") {
    const actions = [];
    if (permissions.has("assume_os")) actions.push(`<button type="button" class="row-action" data-action="start" data-id="${escapeHtml(order.id)}">Entrar na equipe</button>`);
    if (permissions.has("handoff_os")) actions.push(`<button type="button" class="row-action" data-action="handoff" data-id="${escapeHtml(order.id)}">Passar turno</button>`);
    if (permissions.has("close_os")) actions.push(`<button type="button" class="row-action row-action-primary" data-action="close" data-id="${escapeHtml(order.id)}">Dar baixa</button>`);
    return actions.length ? `<span class="row-action-group">${actions.join("")}</span>` : "";
  }
  return `<button type="button" class="row-action" data-action="details" data-id="${escapeHtml(order.id)}">Ver registro</button>`;
}

function renderOrders() {
  const query = searchInput.value.trim().toLocaleLowerCase("pt-BR");
  const filtered = orders.filter((order) => {
    const matchesStatus = activeFilter === "todas" || order.status === activeFilter;
    const searchable = [order.id, order.maquina, order.sintomas, order.manutentor, ...(order.manutentores || []), ...(order.eventos || []).map((item) => item.observacao), order.solicitante, order.atuacao, order.prioridade].join(" ").toLocaleLowerCase("pt-BR");
    return matchesStatus && searchable.includes(query);
  });
  document.querySelector("#recordCount").textContent = `${filtered.length} ${filtered.length === 1 ? "registro" : "registros"}`;
  if (!filtered.length) {
    ordersBody.innerHTML = `<tr><td colspan="6" class="empty-state">${orders.length ? "Nenhuma OS corresponde a este filtro." : "Nenhuma OS registrada. Abra a primeira ordem de serviço."}</td></tr>`;
    return;
  }
  ordersBody.innerHTML = filtered.map((order) => `
    <tr>
      <td><button type="button" class="order-link" data-action="details" data-id="${escapeHtml(order.id)}">${escapeHtml(order.id)}</button></td>
      <td><span class="machine-name">${escapeHtml(order.maquina)}</span><span class="issue-summary">${escapeHtml(order.sintomas)}</span></td>
      <td class="date-cell">${formatDate(order.data_abertura)}<br>${escapeHtml(order.hora_abertura || "")}</td>
      <td class="maintainer-cell">${escapeHtml((order.manutentores || []).join(", ") || order.solicitante || "Não assumida")}</td>
      <td><span class="status status-${escapeHtml(order.status)}">${statusLabels[order.status] || "—"}</span></td>
      <td><span class="row-action-group">${actionMarkup(order)}<button type="button" class="row-action" data-action="report" data-id="${escapeHtml(order.id)}">PDF</button>${authProfile?.nivel === "gestor" ? `<button type="button" class="row-action row-action-danger" data-action="delete" data-id="${escapeHtml(order.id)}">Excluir OS</button>` : ""}</span></td>
    </tr>`).join("");
}

function renderMaintainerQueue() {
  const queue = orders.filter((order) => order.status !== "fechada");
  document.querySelector("#maintainerQueueCount").textContent = queue.length;
  if (!queue.length) {
    maintainerQueueBody.innerHTML = `<tr><td colspan="7" class="empty-state">Nenhuma OS aguardando atendimento ou continuidade.</td></tr>`;
    return;
  }
  maintainerQueueBody.innerHTML = queue.map((order) => `
    <tr>
      <td><button type="button" class="order-link" data-action="details" data-id="${escapeHtml(order.id)}">${escapeHtml(order.id)}</button></td>
      <td><span class="machine-name">${escapeHtml(order.maquina)}</span><span class="issue-summary">${escapeHtml(order.sintomas)}</span></td>
      <td class="date-cell">${formatDate(order.data_abertura)}<br>${escapeHtml(order.hora_abertura || "")}</td>
      <td>${escapeHtml(order.proximo_turno || (order.turno_abertura ? `${order.turno_abertura}º turno` : "—"))}</td>
      <td class="maintainer-cell">${escapeHtml((order.manutentores || []).join(", ") || "Não assumida")}</td>
      <td><span class="status status-${escapeHtml(order.status)}">${statusLabels[order.status] || "—"}</span></td>
      <td><span class="row-action-group">${actionMarkup(order)}<button type="button" class="row-action" data-action="report" data-id="${escapeHtml(order.id)}">PDF</button></span></td>
    </tr>`).join("");
}

function renderAccessStatus() {
  if (!authState) return;
  const statusText = document.querySelector("#authStatusText");
  const setupButton = document.querySelector("#setupManagerPinButton");
  const createButton = document.querySelector("#createProfileButton");
  const isManager = authProfile?.nivel === "gestor";
  const canRegisterPeople = authProfile?.permissoes?.includes("register_people");
  statusText.textContent = `${authState.perfis.length} perfis cadastrados · ${authState.cadastrados} com credencial cadastrada.`;
  setupButton.hidden = true;
  createButton.hidden = !canRegisterPeople;
  if (isManager || authProfile?.permissoes?.includes("view_management")) renderProfiles();
}

function renderProfiles() {
  if (!authState || !authProfile?.permissoes?.includes("view_management")) return;
  const canEditProfiles = authProfile?.nivel === "gestor" && authProfile.permissoes.includes("manage_profiles");
  const canDeleteProfiles = authProfile?.nivel === "gestor" && authProfile.permissoes.includes("delete_profiles");
  const query = document.querySelector("#profileSearchInput").value.trim().toLocaleLowerCase("pt-BR");
  const specialty = document.querySelector("#profileSpecialtyFilter").value;
  const profiles = authState.perfis.filter((profile) => (!specialty || (profile.nivel === "manutentor" && profile.funcao === specialty)) && [profile.nome, profile.nivel, profile.funcao, profile.turno].join(" ").toLocaleLowerCase("pt-BR").includes(query)).sort((left, right) => (left.funcao || "").localeCompare(right.funcao || "", "pt-BR") || left.nome.localeCompare(right.nome, "pt-BR"));
  const body = document.querySelector("#profileTableBody");
  if (!profiles.length) {
    setTableEmpty(body, 7, "Nenhum perfil corresponde à busca.");
    return;
  }
  const roleLabels = { gestor: "Gestor", supervisor: "Supervisor", manutentor: "Manutentor" };
  body.innerHTML = profiles.map((profile) => {
    const permissionNames = (profile.permissoes || []).map((permission) => authState.permissoes[permission] || permission);
    const permissionSummary = permissionNames.slice(0, 3).join(", ") || "Sem acessos";
    const extraCount = Math.max(0, permissionNames.length - 3);
    const profileActions = [
      canEditProfiles && (!profile.principal || authProfile.principal) ? `<button class="row-action" type="button" data-profile-action="edit" data-name="${escapeHtml(profile.nome)}">${profile.pin_cadastrado ? "Editar acesso" : "Cadastrar acesso"}</button>` : "",
      canDeleteProfiles && !profile.principal && profile.nome !== authProfile.nome ? `<button class="row-action row-action-danger" type="button" data-profile-action="delete" data-name="${escapeHtml(profile.nome)}">Excluir</button>` : "",
    ].filter(Boolean);
    const actions = profileActions.length ? `<span class="row-action-group">${profileActions.join("")}</span>` : "Somente leitura";
    return `<tr><td>${escapeHtml(profile.nome)}</td><td>${escapeHtml(profile.principal ? "Gestor principal" : roleLabels[profile.nivel] || profile.nivel)}</td><td>${escapeHtml(profile.funcao || "—")}</td><td><span class="status ${profile.pin_cadastrado ? "status-em_andamento" : "status-aberta"}">${profile.pin_cadastrado ? "Cadastrado" : "Pendente"}</span></td><td class="profile-permission-cell" title="${escapeHtml(permissionNames.join(", "))}">${escapeHtml(permissionSummary)}${extraCount ? ` +${extraCount}` : ""}</td><td>${profile.ativo ? "Ativo" : "Inativo"}</td><td>${actions}</td></tr>`;
  }).join("");
}

async function refreshOrders() {
  try {
    orders = await request("/api/orders");
    renderOrders();
  } catch (error) {
    ordersBody.innerHTML = `<tr><td colspan="6" class="empty-state">${escapeHtml(error.message)}</td></tr>`;
    notify(error.message, true);
  }
}

async function refreshAnalysis() {
  const [year, month] = (kpiMonthInput.value || currentMonthKey()).split("-");
  analysis = await request(`/api/analysis?year=${encodeURIComponent(year)}&month=${encodeURIComponent(month)}`);
  renderAnalysis();
}

async function refreshAll() {
  const token = sessionStorage.getItem("reicon-session-token");
  if (!token) {
    authProfile = null;
    activeMainTab = "opening";
    applyProfileAccess();
    await refreshPublicOrders();
    return;
  }
  try {
    const verifiedProfile = await request("/api/auth/me");
    if (token !== sessionStorage.getItem("reicon-session-token")) return;
    authProfile = verifiedProfile;
    serverUnavailable = false;
    if (authProfile.nivel === "manutentor" && !workerSessionStartedHere) {
      await endWorkerSessionAndWait();
      await refreshAll();
      return;
    }
    applyProfileAccess();
    await refreshPublicOrders();
    const permissions = new Set(authProfile.permissoes || []);
    const isWorker = authProfile.nivel === "manutentor";
    const canReadFullConfig = permissions.has("view_management") || (permissions.has("view_indicators") && !isWorker);
    const canReadOrders = permissions.has("view_history") || permissions.has("view_queue");
    const canSeeProfiles = permissions.has("view_management") || permissions.has("register_people");
    const [nextConfig, nextOrders, nextPreventives, nextBackups, nextAuthState, nextAnalysis] = await Promise.all([
      canReadFullConfig ? request("/api/config") : request("/api/options/os"),
      canReadOrders ? request("/api/orders") : Promise.resolve([]),
      (!isWorker && permissions.has("view_indicators")) || permissions.has("schedule_preventives") ? request("/api/preventives") : Promise.resolve([]),
      permissions.has("view_backups") ? request("/api/backups") : Promise.resolve([]),
      canSeeProfiles ? request("/api/auth/status") : Promise.resolve(null),
      isWorker || permissions.has("view_indicators") ? request(`/api/analysis?year=${encodeURIComponent((kpiMonthInput.value || currentMonthKey()).slice(0, 4))}&month=${encodeURIComponent((kpiMonthInput.value || currentMonthKey()).slice(5, 7))}`) : Promise.resolve(null),
    ]);
    if (token !== sessionStorage.getItem("reicon-session-token")) return;
    config = nextConfig;
    orders = nextOrders;
    preventives = nextPreventives;
    backups = nextBackups;
    authState = nextAuthState;
    analysis = nextAnalysis;
    renderOrders();
    if (permissions.has("view_queue")) renderMaintainerQueue();
    if (authState) renderAccessStatus();
    if (analysis) renderAnalysis();
  } catch (error) {
    if (error.status === 401) {
      sessionStorage.removeItem("reicon-session-token");
      authProfile = null;
      authState = null;
      authOptions = null;
      location.reload();
      return;
    }
    notify(error.message, true);
  }
}

async function retryConnection() {
  const token = sessionStorage.getItem("reicon-session-token");
  if (token) {
    try {
      const verifiedProfile = await request("/api/auth/me");
      if (token !== sessionStorage.getItem("reicon-session-token")) return;
      authProfile = verifiedProfile;
    } catch (error) {
      if (error.status !== 401) throw error;
      sessionStorage.removeItem("reicon-session-token");
      authProfile = null;
    }
  } else {
    await request("/health");
  }
  serverUnavailable = false;
  applyProfileAccess();
  const retry = dialogForm.querySelector("[data-retry-connection]");
  if (retry && dialog.open) {
    retry.hidden = true;
    dialogForm.querySelector('[type="submit"]').disabled = false;
  }
  if (authProfile) await refreshAll();
}

function showForm({ eyebrow, title, submitText, fields, onSubmit, canCancel = true }) {
  document.querySelector("#dialogEyebrow").textContent = eyebrow;
  document.querySelector("#dialogTitle").textContent = title;
  dialogForm.innerHTML = `<div class="form-grid">${fields}</div><p class="form-error" role="alert" hidden></p><div class="form-actions"><button class="button button-secondary" type="button" data-retry-connection hidden>Verificar conexão</button>${canCancel ? '<button class="button button-secondary" type="button" data-dismiss>Cancelar</button>' : ""}<button class="button button-primary" type="submit">${submitText}</button></div>`;
  dialogForm.querySelector("[data-retry-connection]").addEventListener("click", () => retryConnection().catch((error) => notify(error.message, true)));
  const cameraFiles = new Map();
  dialogForm.querySelectorAll("[data-camera-for]").forEach((input) => {
    const name = input.dataset.cameraFor;
    const files = [];
    cameraFiles.set(name, files);
    const list = dialogForm.querySelector(`[data-camera-list="${name}"]`);
    const renderCaptured = () => {
      list.innerHTML = files.map((file, index) => `<div><span>${escapeHtml(file.name)}</span><button type="button" class="row-action" data-remove-capture="${index}">Remover</button></div>`).join("");
    };
    input.addEventListener("change", () => {
      const file = input.files?.[0];
      input.value = "";
      if (!file) return;
      const chosenFiles = dialogForm.querySelector(`[name="${name}"]`).files.length;
      if (files.length + chosenFiles >= maxOrderImages) {
        notify(`Anexe no máximo ${maxOrderImages} imagens por etapa.`, true);
        return;
      }
      files.push(file);
      renderCaptured();
    });
    list.addEventListener("click", (event) => {
      const button = event.target.closest("[data-remove-capture]");
      if (!button) return;
      files.splice(Number(button.dataset.removeCapture), 1);
      renderCaptured();
    });
  });
  dialogForm.onsubmit = async (event) => {
    event.preventDefault();
    const submitButton = dialogForm.querySelector('[type="submit"]');
    const errorMessage = dialogForm.querySelector(".form-error");
    errorMessage.hidden = true;
    submitButton.disabled = true;
    try {
      const formData = new FormData(dialogForm);
      const values = Object.fromEntries(formData.entries());
      values.executores = formData.getAll("executores").filter(Boolean);
      const selectedPermissions = formData.getAll("permissoes").filter(Boolean);
      if (dialogForm.querySelector('[name="permissoes"]')) values.permissoes = selectedPermissions;
      for (const input of dialogForm.querySelectorAll('input[type="file"][name]')) {
        const files = [...Array.from(input.files || []), ...(cameraFiles.get(input.name) || [])];
        if (files.length > maxOrderImages) {
          throw new Error(`Anexe no máximo ${maxOrderImages} imagens por etapa.`);
        }
        values[input.name] = await Promise.all(files.map(fileAsDataUrl));
      }
      await onSubmit(values);
      dialog.close();
      await refreshAll();
    } catch (error) {
      errorMessage.textContent = error.message;
      errorMessage.hidden = false;
      submitButton.disabled = serverUnavailable;
    }
  };
  document.querySelector("#closeDialogButton").hidden = !canCancel;
  dialog.showModal();
  dialog.querySelector("input, textarea, select")?.focus();
}

function showOpenForm() {
  const machineOptions = [...new Set([...(config.maquinas_no_indicador || []), ...(config.maquinas_fora_indicador || [])])]
    .sort((left, right) => left.localeCompare(right, "pt-BR"))
    .map((machine) => `<option value="${escapeHtml(machine)}"></option>`).join("");
  showForm({
    eyebrow: "NOVA SOLICITAÇÃO",
    title: "Abrir ordem de serviço",
    submitText: "Registrar abertura",
    fields: `
      <div class="field"><label for="machine">Máquina / equipamento *</label><input id="machine" name="maquina" list="machineOptions" maxlength="160" required placeholder="Selecione ou digite"><datalist id="machineOptions">${machineOptions}</datalist></div>
      <div class="field"><label for="requester">Solicitante *</label><input id="requester" name="solicitante" maxlength="120" required placeholder="Nome de quem solicitou"></div>
      <div class="field"><label for="maintenanceNature">Área da manutenção *</label><select id="maintenanceNature" name="natureza_manutencao" required><option value="">Selecione</option><option value="Elétrica">Elétrica</option><option value="Mecânica">Mecânica</option></select></div>
      <div class="field"><label for="openingDate">Data de abertura *</label><input id="openingDate" name="data_abertura" type="date" value="${localDateInput()}" required></div>
      <div class="field"><label for="openingTime">Hora de abertura *</label><input id="openingTime" name="hora_abertura" type="time" value="${localTimeInput()}" required></div>
      <div class="field"><label for="stopped">Máquina parada?</label><select id="stopped" name="parada"><option>Não</option><option>Sim</option></select></div>
      <div class="field"><label for="priority">Prioridade</label><select id="priority" name="prioridade"><option value="MÉDIA">Média</option><option value="ALTA">Alta</option><option value="BAIXA">Baixa</option></select></div>
      <div class="field"><label for="maintenanceType">Tipo de manutenção</label><select id="maintenanceType" name="tipo_manutencao"><option>Corretiva</option><option>Preventiva</option><option>Inspeção</option><option>Melhoria</option></select></div>
      <div class="field"><label for="component">Parte da máquina</label><input id="component" name="componente" maxlength="160" placeholder="Componente ou conjunto"></div>
      <div class="field field-full"><label for="symptoms">Problema / sintomas *</label><textarea id="symptoms" name="sintomas" maxlength="2000" required placeholder="Descreva a falha observada"></textarea></div>
      <div class="field field-full"><label for="openingNotes">Observações</label><textarea id="openingNotes" name="observacao" maxlength="2000" placeholder="Informações adicionais para a equipe"></textarea></div>
      ${orderImageFields("openingImages", "imagens_abertura", "Imagens do problema")}`,
    onSubmit: async (data) => {
      const created = await request("/api/orders", data);
      notify(`${created.id} registrada. A numeração segue independentemente das baixas.`);
    },
  });
}

function showStartForm(order) {
  const isTechnician = authProfile.nivel === "manutentor";
  const identityFields = isTechnician
    ? `<div class="field field-full"><label for="sessionPin">Código de liberação *</label><input id="sessionPin" name="pin" type="password" inputmode="numeric" autocomplete="off" minlength="3" maxlength="12" required></div>`
    : `<div class="field field-full"><span class="form-hint">Início autorizado como ${escapeHtml(authProfile.nivel)} · ${escapeHtml(authProfile.nome)}. Será registrado como ação de gestão.</span></div>`;
  showForm({
    eyebrow: `INICIAR ${order.id}`,
    title: order.status === "aguardando_retomada" ? "Retomar atendimento" : "Assumir ordem de serviço",
    submitText: isTechnician ? "Assumir com meu código" : "Registrar início autorizado",
    fields: `
      <div class="field field-full"><span class="field-label">${escapeHtml(order.maquina)}</span><span class="form-hint">${escapeHtml(order.sintomas)}</span></div>
      <input type="hidden" name="manutentor" value="${escapeHtml(authProfile.nome)}"><div class="field"><label>Perfil autenticado</label><input value="${escapeHtml(authProfile.nome)} · ${escapeHtml(authProfile.nivel)}" disabled></div>
      ${identityFields}
      <div class="field field-full"><label for="sessionNotes">Observação inicial / recebimento</label><textarea id="sessionNotes" name="observacao" maxlength="2000" placeholder="Registre o que recebeu e o próximo passo"></textarea></div>
      <div class="field field-full"><span class="form-hint">O horário e seu turno ficarão gravados na sua sessão individual.</span></div>`,
    onSubmit: async (data) => {
      await performWorkerOrderAction(order, "start", data);
      notify(`${order.id}: atendimento assumido no seu cadastro.`);
    },
  });
}

async function performWorkerOrderAction(order, action, data) {
  const isTechnician = authProfile?.nivel === "manutentor";
  const result = await request(`/api/orders/${encodeURIComponent(order.id)}/${action}`, data);
  if (isTechnician) await endWorkerSessionAndWait();
  return result;
}

function showHandoffForm(order) {
  const isTechnician = authProfile.nivel === "manutentor";
  const shiftOptions = (config.turnos || []).map((shift) => `<option value="${escapeHtml(shift.id)}">${escapeHtml(shift.nome)}</option>`).join("");
  const identityFields = isTechnician
    ? `<div class="field field-full"><label for="handoffPin">Código de liberação *</label><input id="handoffPin" name="pin" type="password" inputmode="numeric" autocomplete="off" minlength="3" maxlength="12" required></div>`
    : `<div class="field field-full"><span class="form-hint">Passagem autorizada como ${escapeHtml(authProfile.nivel)} · ${escapeHtml(authProfile.nome)}.</span></div>`;
  showForm({
    eyebrow: `PASSAGEM ${order.id}`,
    title: "Passar para outro turno",
    submitText: "Registrar passagem",
    fields: `
      <div class="field field-full"><span class="field-label">${escapeHtml(order.maquina)}</span><span class="form-hint">A passagem encerra sua sessão e devolve a OS à fila de continuidade.</span></div>
      <input type="hidden" name="manutentor" value="${escapeHtml(authProfile.nome)}"><div class="field"><label>Perfil autenticado</label><input value="${escapeHtml(authProfile.nome)} · ${escapeHtml(authProfile.nivel)}" disabled></div>
      ${identityFields}
      <div class="field field-full"><label for="nextShift">Próximo turno *</label><select id="nextShift" name="proximo_turno" required><option value="">Selecione o turno</option>${shiftOptions}</select></div>
      <div class="field field-full"><label for="handoffNotes">O que foi feito e o que falta? *</label><textarea id="handoffNotes" name="observacao" maxlength="3000" required placeholder="Deixe as informações para quem dará continuidade"></textarea></div>`,
    onSubmit: async (data) => {
      await performWorkerOrderAction(order, "handoff", data);
      notify(`${order.id}: passagem registrada para o próximo turno.`);
    },
  });
}

function showCloseForm(order) {
  const isTechnician = authProfile.nivel === "manutentor";
  const identityFields = isTechnician
    ? `<div class="field field-full"><label for="closingPin">Código de liberação *</label><input id="closingPin" name="pin" type="password" inputmode="numeric" autocomplete="off" minlength="3" maxlength="12" required></div>`
    : `<div class="field field-full"><span class="form-hint">Baixa autorizada como ${escapeHtml(authProfile.nivel)} · ${escapeHtml(authProfile.nome)}. As sessões técnicas serão mantidas separadas.</span></div>`;
  showForm({
    eyebrow: `BAIXA ${order.id}`,
    title: "Encerrar ordem de serviço",
    submitText: isTechnician ? "Dar baixa com meu código" : "Dar baixa como responsável",
    fields: `
      <div class="field field-full"><span class="field-label">${escapeHtml(order.maquina)}</span><span class="form-hint">Manutentores: ${escapeHtml((order.manutentores || [order.manutentor]).filter(Boolean).join(", ") || "Não informado")}</span></div>
      <input type="hidden" name="manutentor" value="${escapeHtml(authProfile.nome)}"><div class="field"><label>Perfil autenticado</label><input value="${escapeHtml(authProfile.nome)} · ${escapeHtml(authProfile.nivel)}" disabled></div>
      ${identityFields}
      <div class="field field-full"><label for="actionTaken">Atuação realizada *</label><textarea id="actionTaken" name="atuacao" maxlength="4000" required placeholder="Descreva o serviço executado e o resultado"></textarea></div>
      ${orderImageFields("closingImages", "imagens_fechamento", "Imagens do serviço executado")}
      <div class="field"><label for="preventiveAction">Ação preventiva necessária?</label><select id="preventiveAction" name="acao_preventiva"><option>Não</option><option>Sim</option></select></div>
      <div class="field"><label for="closingNotes">Observações</label><input id="closingNotes" name="observacao" maxlength="2000" placeholder="Observações da baixa"></div>
      <div class="field field-full"><span class="form-hint">A data e hora de fechamento serão registradas automaticamente.</span></div>`,
    onSubmit: async (data) => {
      const result = await performWorkerOrderAction(order, "close", data);
      notify(result.aviso_arquivamento || (isTechnician
        ? `${order.id} encerrada após validação do seu código de acesso.`
        : `${order.id} encerrada com autorização de ${authProfile.nivel}.`), Boolean(result.aviso_arquivamento));
    },
  });
}

function showManagementPinSetup() {
  showForm({
    eyebrow: "PRIMEIRO ACESSO DA GESTÃO",
    title: "Cadastrar Gestor inicial",
    submitText: "Configurar PIN",
    fields: `
      <div class="field field-full"><span class="form-hint">Use o código único exibido no terminal do servidor. O PIN será guardado somente como hash.</span></div>
      <div class="field field-full"><label for="setupToken">Código inicial *</label><input id="setupToken" name="setup_token" type="password" autocomplete="one-time-code" required></div>
      <div class="field field-full"><label for="bootstrapName">Nome do Gestor *</label><input id="bootstrapName" name="nome" maxlength="120" required autocomplete="name"></div>
      <div class="field"><label for="managerPin">PIN da gestão *</label><input id="managerPin" name="pin" type="password" inputmode="numeric" autocomplete="new-password" minlength="6" maxlength="12" required></div>
      <div class="field"><label for="managerPinConfirm">Confirmar PIN *</label><input id="managerPinConfirm" name="confirmacao_pin" type="password" inputmode="numeric" autocomplete="new-password" minlength="6" maxlength="12" required></div>`,
    onSubmit: async (data) => {
      await request("/api/auth/management/bootstrap", data);
      const session = await request("/api/auth/login", { nome: data.nome, pin: data.pin });
      sessionStorage.setItem("reicon-session-token", session.token);
      authProfile = session.perfil;
      notify("Perfil Gestor criado e autenticado.");
    },
  });
}

function showProfileForm(existingProfile = null, initialRole = "manutentor") {
  const isManager = authProfile?.nivel === "gestor" && authProfile.permissoes.includes("manage_profiles");
  const isPendingProfile = Boolean(existingProfile && !existingProfile.pin_cadastrado);
  const isCreate = !existingProfile || isPendingProfile;
  const defaultPermissions = {
    gestor: Object.keys(authState.permissoes),
    supervisor: ["view_queue", "view_history", "view_indicators", "view_management", "view_backups", "open_os", "close_os", "register_people"],
    manutentor: ["view_queue", "open_os", "assume_os", "handoff_os", "close_os"],
  };
  const selectedRole = existingProfile?.nivel || initialRole;
  const specialties = ["Mecânico", "Eletricista", "Predial"];
  const currentFunction = existingProfile?.funcao || "";
  const functionOptions = [...specialties, ...(currentFunction && !specialties.includes(currentFunction) ? [currentFunction] : [])].map((specialty) => `<option value="${escapeHtml(specialty)}" ${specialty === currentFunction ? "selected" : ""}>${escapeHtml(specialty)}</option>`).join("");
  const roleOptions = authState.niveis.map((role) => `<option value="${escapeHtml(role)}" ${role === selectedRole ? "selected" : ""}>${escapeHtml(role[0].toUpperCase() + role.slice(1))}</option>`).join("");
  const permissionNames = isManager ? Object.entries(authState.permissoes) : [];
  const selectedPermissions = existingProfile?.permissoes || defaultPermissions[selectedRole] || [];
  const permissionFields = permissionNames.map(([key, label]) => `<label class="permission-option"><input type="checkbox" name="permissoes" value="${escapeHtml(key)}" ${selectedPermissions.includes(key) ? "checked" : ""}><span>${escapeHtml(label)}</span></label>`).join("");
  const personOptions = (authState.perfis || []).map((profile) => `<option value="${escapeHtml(profile.nome)}" ${profile.nome === existingProfile?.nome ? "selected" : ""}>${escapeHtml(profile.nome)} · ${escapeHtml(profile.nivel)}</option>`).join("");
  let initialShift = "";
  showForm({
    eyebrow: isCreate ? "NOVO PERFIL" : "GESTÃO DE ACESSO",
    title: isPendingProfile ? `Ativar ${existingProfile.nome}` : existingProfile ? `Editar ${existingProfile.nome}` : selectedRole === "gestor" ? "Cadastrar gestor" : "Cadastrar pessoa",
    submitText: isPendingProfile ? "Cadastrar PIN" : existingProfile ? "Salvar alterações" : "Cadastrar perfil",
    fields: `
      <div class="field field-full"><label for="profileName" id="profileNameLabel">Nome *</label>${existingProfile ? `<input type="hidden" name="${isPendingProfile ? "nome" : "profile_name"}" value="${escapeHtml(existingProfile.nome)}"><input id="profileName" value="${escapeHtml(existingProfile.nome)}" disabled>` : `<input id="profileName" name="nome" list="availableProfileNames" maxlength="120" required autocomplete="name"><datalist id="availableProfileNames">${personOptions}</datalist>`}</div>
      <div class="field"><label for="profileRole">Nível *</label>${isManager ? `<select id="profileRole" name="nivel">${roleOptions}</select>` : `<input type="hidden" name="nivel" value="manutentor"><input id="profileRole" value="Manutentor" disabled>`}</div>
      ${authProfile?.principal ? `<div class="field field-full" id="principalField"><label class="permission-option"><input id="profilePrincipal" name="principal" type="checkbox" value="true" ${existingProfile?.principal ? "checked disabled" : ""}><span>Gestor principal</span></label><span class="form-hint">Gestores principais têm todos os acessos e podem cadastrar outros gestores principais.</span></div>` : ""}
      <div class="field" id="profileFunctionField"><label for="profileFunction">Especialidade *</label><select id="profileFunction" name="funcao"><option value="">Selecione</option>${functionOptions}</select></div>
      <div class="field"><label for="profileShift">Turno padrão</label><select id="profileShift" name="turno">${(config.turnos || []).map((shift) => `<option value="${escapeHtml(shift.id)}" ${[String(shift.id), shift.nome].includes(String(existingProfile?.turno || "administrativo")) ? "selected" : ""}>${escapeHtml(shift.nome)}</option>`).join("")}</select></div>
      <div class="field"><label for="profilePin" id="profilePinLabel"></label><input id="profilePin" name="pin" type="password" inputmode="numeric" autocomplete="new-password" maxlength="12" ${isCreate ? "required" : ""}></div>
      <div class="field"><label for="profilePinConfirm" id="profilePinConfirmLabel"></label><input id="profilePinConfirm" name="confirmacao_pin" type="password" inputmode="numeric" autocomplete="new-password" maxlength="12" ${isCreate ? "required" : ""}></div>
      <div class="field"><label for="profileActive">Status</label><select id="profileActive" name="ativo"><option value="true" ${existingProfile?.ativo !== false ? "selected" : ""}>Ativo</option><option value="false" ${existingProfile?.ativo === false ? "selected" : ""}>Inativo</option></select></div>
      ${isManager ? `<div class="field field-full"><span class="field-label">Permissões específicas</span><div class="permission-grid">${permissionFields}</div><span class="form-hint">A seleção personalizada substitui as permissões padrão do nível.</span></div>` : ""}`,
    onSubmit: async (data) => {
      if (!isCreate && data.turno === initialShift) delete data.turno;
      if (document.querySelector("#profilePrincipal")?.checked) {
        data.principal = true;
        data.permissoes = Object.keys(authState.permissoes);
      }
      if (!isCreate) {
        await request("/api/auth/profiles/update", data);
        notify(`Acessos de ${existingProfile.nome} atualizados.`);
      } else {
        await request("/api/auth/profiles", data);
        notify(`Perfil ${data.nome} cadastrado.`);
      }
    },
  });
  initialShift = document.querySelector("#profileShift").value;
  const updateCredentialFields = (role) => {
    const isWorker = role === "manutentor";
    const credential = isWorker ? "código de liberação" : "senha numérica (PIN)";
    document.querySelector("#profileNameLabel").textContent = role === "gestor" ? "Nome do gestor *" : "Nome *";
    document.querySelector("#profileFunctionField").hidden = !isWorker;
    document.querySelector("#profileFunction").required = isWorker;
    document.querySelector("#profileFunction").disabled = !isWorker;
    document.querySelector("#profilePin").minLength = isWorker ? 3 : 6;
    document.querySelector("#profilePinConfirm").minLength = isWorker ? 3 : 6;
    document.querySelector("#profilePinLabel").textContent = isCreate ? `${credential} *` : `Novo ${credential} (opcional)`;
    document.querySelector("#profilePinConfirmLabel").textContent = `Confirmar ${credential} ${isCreate ? "*" : "(se alterar)"}`;
    const principalField = document.querySelector("#principalField");
    if (principalField) {
      principalField.hidden = role !== "gestor";
      document.querySelector("#profilePrincipal").disabled = role !== "gestor" || Boolean(existingProfile?.principal);
      if (role !== "gestor") document.querySelector("#profilePrincipal").checked = false;
    }
  };
  updateCredentialFields(selectedRole);
  if (isManager) {
    const updatePermissionControls = (role, useDefaults) => {
      const defaults = new Set(defaultPermissions[role] || []);
      const isPrincipal = role === "gestor" && Boolean(document.querySelector("#profilePrincipal")?.checked);
      document.querySelectorAll('[name="permissoes"]').forEach((input) => {
        const roleManagementPermission = ["manage_profiles", "delete_profiles"].includes(input.value);
        input.disabled = isPrincipal || (role !== "gestor" && roleManagementPermission);
        if (isPrincipal) input.checked = true;
        else if (input.disabled) input.checked = false;
        else if (useDefaults) input.checked = defaults.has(input.value);
      });
    };
    updatePermissionControls(selectedRole, false);
    if (existingProfile?.principal) {
      document.querySelector("#profileRole").disabled = true;
      document.querySelector("#profileActive").disabled = true;
    }
    document.querySelector("#profileRole").addEventListener("change", (event) => {
      updateCredentialFields(event.target.value);
      updatePermissionControls(event.target.value, true);
    });
    document.querySelector("#profilePrincipal")?.addEventListener("change", () => updatePermissionControls(document.querySelector("#profileRole").value, true));
  }
}

function showPreventiveForm() {
  const options = (config.manutentores || []).map((worker) => `<option value="${escapeHtml(worker.nome)}">${escapeHtml(worker.nome)} · ${escapeHtml(worker.funcao)}</option>`).join("");
  showForm({
    eyebrow: "PLANEJAMENTO DE MANUTENÇÃO",
    title: "Programar preventiva",
    submitText: "Salvar programação",
    fields: `
      <div class="field"><label for="preventiveActivity">Atividade preventiva *</label><input id="preventiveActivity" name="atividade" maxlength="180" required placeholder="Ex.: Inspeção de rolamentos"></div>
      <div class="field"><label for="preventiveMachine">Máquina / área</label><input id="preventiveMachine" name="maquina_area" maxlength="180" placeholder="Equipamento ou área"></div>
      <div class="field"><label for="preventiveStartDate">Data de início *</label><input id="preventiveStartDate" name="data_inicio" type="date" value="${localDateInput()}" required></div>
      <div class="field"><label for="preventiveStartTime">Hora de início *</label><input id="preventiveStartTime" name="hora_inicio" type="time" value="${localTimeInput()}" required></div>
      <div class="field"><label for="preventiveEndDate">Data de término *</label><input id="preventiveEndDate" name="data_fim" type="date" value="${localDateInput()}" required></div>
      <div class="field"><label for="preventiveEndTime">Hora de término *</label><input id="preventiveEndTime" name="hora_fim" type="time" value="${localTimeInput(60)}" required></div>
      <div class="field"><label for="breakHours">Desconto de intervalo (h)</label><input id="breakHours" name="desconto_intervalo_horas" type="number" min="0" step="0.25" value="0"></div>
      <div class="field"><label for="preventiveExecutors">Executores *</label><select id="preventiveExecutors" name="executores" multiple size="5" required>${options}</select><span class="form-hint">Use Ctrl para selecionar mais de um executor.</span></div>
      <div class="field field-full"><label for="preventiveNotes">Observações</label><textarea id="preventiveNotes" name="observacao" maxlength="2000"></textarea></div>
      <div class="field field-full"><span class="form-hint">Atividades que cruzam o mês devem ser lançadas em uma linha para cada mês, conforme a planilha-base.</span></div>`,
    onSubmit: async (data) => {
      await request("/api/preventives", data);
      notify("Preventiva salva no banco mensal e incluída nos indicadores de ocupação.");
    },
  });
}

function renderOrderLookup(results) {
  lookupResults = results;
  if (!results.length) {
    orderLookupBody.innerHTML = '<tr><td colspan="5" class="empty-state">Nenhuma OS foi encontrada com esse termo.</td></tr>';
    orderLookupStatus.textContent = "0 resultados.";
    return;
  }
  orderLookupStatus.textContent = `${results.length} resultado${results.length === 1 ? "" : "s"} encontrado${results.length === 1 ? "" : "s"}${results.length === 50 ? " · limite de 50" : ""}.`;
  orderLookupBody.innerHTML = results.map((order) => {
    const reportButton = `<button class="row-action" type="button" data-lookup-action="report" data-id="${escapeHtml(order.id)}">Abrir PDF</button>`;
    return `<tr>
      <td><strong>${escapeHtml(order.id)}</strong></td>
      <td><strong>${escapeHtml(order.maquina || "—")}</strong><span class="lookup-problem">${escapeHtml(order.sintomas || "")}</span></td>
      <td>${formatDate(order.data_abertura)}</td>
      <td>${escapeHtml(statusLabels[order.status] || order.status || "—")}</td>
      <td><div class="row-actions"><button class="row-action" type="button" data-lookup-action="details" data-id="${escapeHtml(order.id)}">Detalhes</button>${reportButton}</div></td>
    </tr>`;
  }).join("");
}

async function searchOrders() {
  const search = document.querySelector("#orderLookupInput").value.trim();
  if (!search) {
    orderLookupStatus.textContent = "Informe um número de OS, máquina ou termo para pesquisar.";
    return;
  }
  if (!authProfile) {
    orderLookupStatus.textContent = "Entre com seu perfil para pesquisar OS abertas e encerradas.";
    requestedMainTab = "opening";
    await showAuthenticationForm();
    return;
  }
  orderLookupStatus.textContent = "Pesquisando...";
  try {
    const results = await request(`/api/orders/lookup?query=${encodeURIComponent(search)}`);
    renderOrderLookup(results);
  } catch (error) {
    orderLookupStatus.textContent = error.message;
    orderLookupBody.innerHTML = '<tr><td colspan="5" class="empty-state">Não foi possível concluir a pesquisa.</td></tr>';
    notify(error.message, true);
  }
}

async function openOrderReport(order) {
  revokeOrderImageUrls();
  revokeReportUrl();
  document.querySelector("#dialogEyebrow").textContent = `RELATÓRIO ${order.id}`;
  document.querySelector("#dialogTitle").textContent = order.maquina || order.id;
  dialogForm.innerHTML = '<p class="form-hint">Carregando o relatório PDF…</p>';
  dialogForm.onsubmit = (event) => event.preventDefault();
  dialog.showModal();
  try {
    const token = sessionStorage.getItem("reicon-session-token");
    const response = await fetch(apiUrl(`/api/orders/${encodeURIComponent(order.id)}/report.pdf`), {
      headers: { Authorization: `Bearer ${token}` },
      redirect: "error",
    });
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.erro || "Não foi possível abrir o relatório.");
    }
    const url = URL.createObjectURL(await response.blob());
    if (!dialog.open) {
      URL.revokeObjectURL(url);
      return;
    }
    activeReportUrl = url;
    dialog.classList.add("dialog-report");
    dialogForm.innerHTML = `<div class="report-viewer"><iframe title="Relatório PDF ${escapeHtml(order.id)}" src="${url}"></iframe></div><div class="form-actions"><button class="button button-secondary" type="button" data-dismiss>Fechar relatório</button></div>`;
  } catch (error) {
    dialog.close();
    notify(error.message, true);
  }
}

function revokeReportUrl() {
  if (activeReportUrl) URL.revokeObjectURL(activeReportUrl);
  activeReportUrl = null;
}

function revokeOrderImageUrls() {
  activeOrderImageUrls.forEach((url) => URL.revokeObjectURL(url));
  activeOrderImageUrls = [];
}

async function loadOrderImages(order) {
  const images = [
    ...(order.imagens_abertura || []).map((image, index) => ({ ...image, stage: "abertura", index: index + 1, label: "Problema informado" })),
    ...(order.imagens_fechamento || []).map((image, index) => ({ ...image, stage: "baixa", index: index + 1, label: "Serviço executado" })),
  ];
  for (const image of images) {
    const response = await fetch(apiUrl(`/api/orders/${encodeURIComponent(order.id)}/images/${image.stage}/${image.index}`), {
      headers: { Authorization: `Bearer ${sessionStorage.getItem("reicon-session-token")}` },
      redirect: "error",
    });
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.erro || "Não foi possível carregar uma imagem da OS.");
    }
    const url = URL.createObjectURL(await response.blob());
    activeOrderImageUrls.push(url);
    const target = document.querySelector(`[data-order-image="${image.stage}-${image.index}"]`);
    if (target) target.src = url;
  }
}

function showDetails(order) {
  revokeOrderImageUrls();
  const entries = [
    ["Situação", statusLabels[order.status]], ["Máquina", order.maquina], ["Solicitante", order.solicitante],
    ["Abertura", `${formatDate(order.data_abertura)} às ${order.hora_abertura || "—"}`], ["Parada", order.parada],
    ["Prioridade", order.prioridade], ["Área", order.natureza_manutencao], ["Tipo", order.tipo_manutencao], ["Parte da máquina", order.componente],
    ["Problema / sintomas", order.sintomas], ["Manutentores", (order.manutentores || [order.manutentor]).filter(Boolean).join(", ")], ["Turno de abertura", order.turno_abertura ? `${order.turno_abertura}º turno` : "—"],
    ["Próximo turno", order.proximo_turno],
    ["Início", order.data_inicio ? `${formatDate(order.data_inicio)} às ${order.hora_inicio}` : "—"],
    ["Espera até o 1º atendimento", formatMinutes(order.tempos?.espera_inicial_min)], ["Espera entre turnos", formatMinutes(order.tempos?.espera_entre_turnos_min)],
    ["Atuação efetiva", formatMinutes(order.tempos?.atuacao_min)], ["Tempo total (abertura até baixa)", formatMinutes(order.tempos?.total_min)],
    ["Atuação", order.atuacao], ["Fechamento", order.data_fechamento ? `${formatDate(order.data_fechamento)} às ${order.hora_fechamento}` : "—"],
    ["Ação preventiva", order.acao_preventiva], ["Observações", order.observacao_fechamento || order.observacao_abertura],
  ];
  document.querySelector("#dialogEyebrow").textContent = `REGISTRO ${order.id}`;
  document.querySelector("#dialogTitle").textContent = order.maquina;
  const sessions = (order.atendimentos || []).map((session) => `<p><strong>${escapeHtml(session.manutentor)} · ${escapeHtml(session.status)}</strong><span>${formatDate(session.data_inicio)} ${escapeHtml(session.hora_inicio || "")} até ${session.data_fim ? `${formatDate(session.data_fim)} ${escapeHtml(session.hora_fim || "")}` : "em andamento"}${session.proximo_turno ? ` · próximo: ${escapeHtml(session.proximo_turno)}` : ""}${session.observacao_passagem ? `<br>Passagem: ${escapeHtml(session.observacao_passagem)}` : ""}${session.atuacao ? `<br>Atuação: ${escapeHtml(session.atuacao)}` : ""}</span></p>`).join("");
  const sessionTimeline = sessions ? `<div class="detail-timeline"><h3>Sessões por manutentor</h3>${sessions}</div>` : "";
  const timeline = order.eventos?.length ? `<div class="detail-timeline"><h3>Histórico de ações</h3>${order.eventos.map((item) => `<p><strong>${escapeHtml(item.manutentor || item.tipo)}</strong><span>${escapeHtml(new Date(item.em).toLocaleString("pt-BR"))}${item.observacao ? `<br>${escapeHtml(item.observacao)}` : ""}</span></p>`).join("")}</div>` : "";
  const attachments = [
    ...(order.imagens_abertura || []).map((image, index) => ({ ...image, stage: "abertura", index: index + 1, label: "Problema informado" })),
    ...(order.imagens_fechamento || []).map((image, index) => ({ ...image, stage: "baixa", index: index + 1, label: "Serviço executado" })),
  ];
  const attachmentGallery = attachments.length
    ? `<div class="order-image-gallery"><h3>Imagens anexadas</h3>${attachments.map((image) => `<figure><img data-order-image="${image.stage}-${image.index}" alt="${escapeHtml(image.label)} — ${escapeHtml(image.nome || `imagem ${image.index}`)}" loading="lazy"><figcaption>${escapeHtml(image.label)} · ${escapeHtml(image.nome || `Imagem ${image.index}`)}</figcaption></figure>`).join("")}</div>`
    : "";
  dialogForm.innerHTML = `<dl class="detail-list">${entries.filter(([, value]) => value).map(([label, value]) => `<div class="detail-item"><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>${attachmentGallery}${sessionTimeline}${timeline}<div class="form-actions"><button class="button button-secondary" type="button" data-dismiss>Fechar</button></div>`;
  dialogForm.onsubmit = (event) => event.preventDefault();
  dialog.showModal();
  loadOrderImages(order).catch((error) => notify(error.message, true));
}

document.querySelector("#openOrderButton").addEventListener("click", showOpenForm);
document.querySelector("#exportOrdersButton").addEventListener("click", async () => {
  try {
    const token = sessionStorage.getItem("reicon-session-token");
    if (!token) throw new Error("Entre com seu perfil para exportar o histórico.");
    const response = await fetch(apiUrl("/api/export/orders.csv"), {
      headers: { Authorization: `Bearer ${token}` },
      redirect: "error",
    });
    if (!response.ok) throw new Error(`Não foi possível exportar o histórico (${response.status}).`);
    const objectUrl = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = "historico-os.csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  } catch (error) {
    notify(error.message, true);
  }
});
document.querySelector("#loginButton").addEventListener("click", () => {
  requestedMainTab = null;
  showAuthenticationForm().catch((error) => notify(error.message, true));
});
document.querySelector("#retryConnectionButton").addEventListener("click", () => retryConnection().catch((error) => notify(error.message, true)));
document.querySelector("#schedulePreventiveButton").addEventListener("click", showPreventiveForm);
document.querySelector("#setupManagerPinButton").addEventListener("click", showManagementPinSetup);
document.querySelector("#createProfileButton").addEventListener("click", () => showProfileForm());
document.querySelector("#createManagerButton").addEventListener("click", () => showProfileForm(null, "gestor"));
document.querySelector("#closeDialogButton").addEventListener("click", () => dialog.close());
document.querySelector("#logoutButton").addEventListener("click", async () => {
  try {
    await request("/api/auth/logout", {});
  } catch (error) {
    notify(error.message, true);
  }
  sessionStorage.removeItem("reicon-session-token");
  authProfile = null;
  authState = null;
  authOptions = null;
  location.reload();
});
kpiMonthInput.value = currentMonthKey();
kpiMonthInput.addEventListener("change", () => refreshAnalysis().catch((error) => notify(error.message, true)));
dialogForm.addEventListener("click", (event) => {
  if (event.target.closest("[data-dismiss]")) dialog.close();
});
dialog.addEventListener("close", () => {
  revokeOrderImageUrls();
  revokeReportUrl();
  dialog.classList.remove("dialog-report");
});
orderLookupForm.addEventListener("submit", (event) => {
  event.preventDefault();
  searchOrders().catch((error) => {
    orderLookupStatus.textContent = error.message;
    notify(error.message, true);
  });
});
orderLookupBody.addEventListener("click", (event) => {
  const button = event.target.closest("[data-lookup-action]");
  if (!button) return;
  const order = orders.find((item) => item.id === button.dataset.id);
  const lookupOrder = order || lookupResults.find((item) => item.id === button.dataset.id);
  if (button.dataset.lookupAction === "report") {
    if (lookupOrder) openOrderReport(lookupOrder);
  } else if (lookupOrder) showDetails(lookupOrder);
});
searchInput.addEventListener("input", renderOrders);
document.querySelector("#profileSearchInput").addEventListener("input", () => renderProfiles());
document.querySelector("#profileSpecialtyFilter").addEventListener("change", () => renderProfiles());
document.querySelector("#profileTableBody").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-profile-action]");
  if (!button) return;
  const profile = authState?.perfis.find((item) => item.nome === button.dataset.name);
  if (!profile) return;
  if (button.dataset.profileAction === "edit") {
    showProfileForm(profile);
    return;
  }
  if (button.dataset.profileAction === "delete") {
    if (!window.confirm(`Excluir o perfil ${profile.nome}?`)) return;
    try {
      await request("/api/auth/profiles/delete", { profile_name: profile.nome });
      await refreshAll();
      notify(`Perfil ${profile.nome} excluído.`);
    } catch (error) {
      notify(error.message, true);
    }
  }
});
document.querySelectorAll(".filter-tab").forEach((button) => {
  button.addEventListener("click", () => {
    activeFilter = button.dataset.filter;
    document.querySelectorAll(".filter-tab").forEach((tab) => tab.classList.toggle("is-active", tab === button));
    renderOrders();
  });
});
document.querySelectorAll(".analysis-tab").forEach((button) => {
  button.addEventListener("click", () => {
    activeAnalysisTab = button.dataset.analysisTab;
    document.querySelectorAll(".analysis-tab").forEach((tab) => {
      const selected = tab === button;
      tab.classList.toggle("is-active", selected);
      tab.setAttribute("aria-selected", String(selected));
    });
    document.querySelectorAll("[data-analysis-panel]").forEach((panel) => {
      panel.hidden = panel.dataset.analysisPanel !== activeAnalysisTab;
    });
  });
});
document.querySelectorAll(".main-tab").forEach((button) => {
  button.addEventListener("click", async () => {
    if (authProfile?.nivel === "manutentor") {
      try {
        await endWorkerSessionAndWait();
      } catch (error) {
        notify(error.message, true);
        return;
      }
    }
    if (!authProfile) {
      requestedMainTab = button.dataset.mainTab;
      showAuthenticationForm().catch((error) => notify(error.message, true));
      return;
    }
    activeMainTab = button.dataset.mainTab;
    document.querySelectorAll(".main-tab").forEach((tab) => {
      const selected = tab === button;
      tab.classList.toggle("is-active", selected);
      tab.setAttribute("aria-selected", String(selected));
    });
    document.querySelectorAll("[data-main-panel]").forEach((panel) => {
      panel.hidden = panel.dataset.mainPanel !== activeMainTab;
    });
    if (activeMainTab === "maintainer") renderMaintainerQueue();
    if (activeMainTab === "management") renderOrders();
  });
});
document.querySelector("#maintainerDetailSelect").addEventListener("change", renderMaintainerTopFive);

async function handleOrderAction(event) {
  const button = event.target.closest("[data-action]");
  if (!button) return;
  const order = orders.find((item) => item.id === button.dataset.id);
  if (!order) return;
  if (button.dataset.action === "delete") {
    if (!window.confirm(`Excluir ${order.id}? Ela deixará de aparecer nas filas, histórico e indicadores.`)) return;
    try {
      await request(`/api/orders/${encodeURIComponent(order.id)}/delete`, {});
      await refreshAll();
      notify(`${order.id} excluída.`);
    } catch (error) {
      notify(error.message, true);
    }
  }
  else if (button.dataset.action === "start") showStartForm(order);
  else if (button.dataset.action === "handoff") showHandoffForm(order);
  else if (button.dataset.action === "close") showCloseForm(order);
  else if (button.dataset.action === "report") openOrderReport(order);
  else showDetails(order);
}

ordersBody.addEventListener("click", handleOrderAction);
maintainerQueueBody.addEventListener("click", handleOrderAction);

window.addEventListener("pagehide", () => {
  if (authProfile?.nivel === "manutentor") endWorkerSession();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) refreshAll();
});
document.querySelector("#currentDate").textContent = new Date().toLocaleDateString("pt-BR", { day: "2-digit", month: "long", year: "numeric" });
refreshAll();
setInterval(refreshPublicOrders, 30000);

// Atualização automática: indicadores, gráficos e filas acompanham os chamados sem recarregar a página.
async function refreshLive() {
  const status = document.querySelector("#liveStatus");
  if (document.hidden || serverUnavailable || !authProfile || !sessionStorage.getItem("reicon-session-token")) return;
  const permissions = new Set(authProfile.permissoes || []);
  const jobs = [];
  if (analysis && (authProfile.nivel === "manutentor" || permissions.has("view_indicators"))) jobs.push(refreshAnalysis());
  if (permissions.has("view_history") || permissions.has("view_queue")) {
    jobs.push(request("/api/orders").then((next) => {
      orders = next;
      renderOrders();
      if (permissions.has("view_queue")) renderMaintainerQueue();
    }));
  }
  if (!jobs.length) return;
  try {
    await Promise.all(jobs);
    status.classList.remove("is-stale");
    status.textContent = `Atualizado às ${new Date().toLocaleTimeString("pt-BR")} · automático a cada 30 s`;
  } catch (error) {
    status.classList.add("is-stale");
    status.textContent = "Falha ao atualizar; nova tentativa em 30 s";
  }
}
setInterval(refreshLive, 30000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshLive(); });
setInterval(async () => {
  if (!sessionStorage.getItem("reicon-session-token") || serverUnavailable) return;
  try {
    await request("/api/auth/me");
  } catch (error) {
    notify(error.message, true);
  }
}, 30000);
window.addEventListener("offline", () => {
  markServerUnavailable();
});
