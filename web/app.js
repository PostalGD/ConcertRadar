const EUROPE_CODES = new Set([
  "AD", "AT", "BE", "BG", "CH", "CY", "CZ", "DE", "DK", "EE",
  "ES", "FI", "FR", "GB", "GR", "HR", "HU", "IE", "IS", "IT",
  "LI", "LT", "LU", "LV", "MC", "MT", "NL", "NO", "PL", "PT",
  "RO", "SE", "SI", "SK", "SM", "VA", "UK"
]);

const MONTHS_ES = [
  "ENE", "FEB", "MAR", "ABR", "MAY", "JUN",
  "JUL", "AGO", "SEP", "OCT", "NOV", "DIC"
];

let allEvents = [];
let bandsConfig = { defaults: {}, bands: [], promoters_and_festivals: [] };
let statusInfo = { last_run_at: null, quotas: { daily: {}, monthly: {} }, tour_history: {}, ai_diagnostics: {} };

// Estado de filtros de bandas
let selectedGenre = "ALL";
let selectedCountry = "ALL";
let quickEventFilter = "all";

// Favorites are device-local: no backend writes and no risk to crawler snapshots.
const FAVORITES_KEY = "radar-conciertos-favorites-v1";
let favorites = loadFavorites();
function loadFavorites() {
  try {
    const value = JSON.parse(localStorage.getItem(FAVORITES_KEY) || '{"bands":[],"events":[]}');
    const validKeys = (items) => Array.isArray(items)
      ? items.filter((item) => typeof item === "string" && item.trim()).slice(0, 5000)
      : [];
    return { bands: new Set(validKeys(value && value.bands)), events: new Set(validKeys(value && value.events)) };
  } catch (_) {
    return { bands: new Set(), events: new Set() };
  }
}
function saveFavorites() {
  try {
    localStorage.setItem(FAVORITES_KEY, JSON.stringify({ bands: [...favorites.bands], events: [...favorites.events] }));
    return true;
  } catch (_) {
    // Storage restrictions must not break browsing, but callers must not claim persistence.
    return false;
  }
}
function toggleFavorite(type, key) {
  const set = favorites[type];
  if (set.has(key)) set.delete(key); else set.add(key);
  saveFavorites();
  syncPushFavoritePreferences();
  renderStats(); renderEvents(); renderBands();
  const favTab = document.getElementById("tab-favorites");
  if (favTab && !favTab.classList.contains("hidden")) renderFavorites();
}
let commandCopyTimer = null;

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("./sw.js").catch((error) => {
    console.warn("No se pudo registrar el modo offline:", error);
    updateConnectionStatus();
  });
}

let deferredInstallPrompt = null;
function updateConnectionStatus() {
  const element = document.getElementById("connection-status");
  if (!element) return;
  const online = navigator.onLine;
  element.textContent = online ? "● En línea" : "● Sin conexión";
  element.classList.toggle("is-offline", !online);
  element.setAttribute("aria-label", online ? "Con conexión a Internet" : "Sin conexión a Internet; se mostrarán los últimos datos guardados");
}
window.addEventListener("online", updateConnectionStatus);
window.addEventListener("offline", updateConnectionStatus);
updateConnectionStatus();

const installButton = document.getElementById("install-app");
window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  deferredInstallPrompt = event;
  if (installButton) installButton.classList.remove("hidden");
});
window.addEventListener("appinstalled", () => {
  deferredInstallPrompt = null;
  if (installButton) installButton.classList.add("hidden");
});
installButton?.addEventListener("click", async () => {
  if (!deferredInstallPrompt) return;
  const prompt = deferredInstallPrompt;
  deferredInstallPrompt = null;
  installButton.classList.add("hidden");
  await prompt.prompt();
  const choice = await prompt.userChoice;
  if (choice && choice.outcome === "dismissed") {
    // The browser may offer installation again in a later visit.
    deferredInstallPrompt = null;
  }
});

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function todayIso() {
  // Event dates are local calendar dates; compare against the device's local day,
  // not UTC (which can shift the visible agenda around local midnight).
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function getBandPreferredCountries(band) {
  if (Array.isArray(band.preferred_countries) && band.preferred_countries.length) {
    return band.preferred_countries;
  }
  if (Array.isArray(band.watch_regions) && band.watch_regions.length) {
    return band.watch_regions;
  }
  return (bandsConfig.defaults && bandsConfig.defaults.watch_regions) || ["ES", "EUROPE"];
}

function getUnifiedPastHistory(bandId = null) {
  const today = todayIso();
  const bandNameMap = new Map((bandsConfig.bands || []).map((b) => [b.id, b.name]));
  const items = [];
  const seen = new Set();

  // 1) Historial desde Setlist.fm guardado en status.json
  const rawHistory = statusInfo.tour_history || {};
  const targetBandIds = bandId ? [bandId] : Object.keys(rawHistory);
  for (const bId of targetBandIds) {
    const entries = rawHistory[bId] || [];
    for (const entry of entries) {
      if (typeof entry === "string") {
        const key = `${bId}|str|${entry}`;
        if (seen.has(key)) continue;
        seen.add(key);
        items.push({
          band_id: bId,
          band_name: bandNameMap.get(bId) || bId,
          date: "",
          venue: null,
          city: entry,
          country_code: null,
          tour_name: null,
          url: null,
          source: "setlist.fm",
        });
      } else if (entry && typeof entry === "object") {
        const key = `${bId}|${entry.date || ""}|${(entry.city || "").toLowerCase()}|${(entry.venue || "").toLowerCase()}`;
        if (seen.has(key)) continue;
        seen.add(key);
        items.push({
          band_id: bId,
          band_name: bandNameMap.get(bId) || bId,
          date: entry.date || "",
          venue: entry.venue || null,
          city: entry.city || "Desconocida",
          country_code: entry.country_code || null,
          tour_name: entry.tour_name || null,
          url: entry.url || null,
          source: entry.source || "setlist.fm",
        });
      }
    }
  }

  // 2) Eventos ya pasados de events.json
  for (const ev of allEvents) {
    if (bandId && ev.band_id !== bandId) continue;
    if (!ev.date_local || ev.date_local >= today) continue;
    const key = `${ev.band_id}|${ev.date_local}|${(ev.city || "").toLowerCase()}|${(ev.venue || "").toLowerCase()}`;
    if (seen.has(key)) continue;
    seen.add(key);
    items.push({
      band_id: ev.band_id,
      band_name: ev.band_name,
      date: ev.date_local,
      venue: ev.venue || null,
      city: ev.city || "Desconocida",
      country_code: ev.country_code || null,
      tour_name: null,
      url: ev.ticket_url || ev.source_url || null,
      source: ev.source_type || "radar",
    });
  }

  return items.sort((a, b) => (b.date || "").localeCompare(a.date || ""));
}

function getUpcomingEvents(bandId = null) {
  const today = todayIso();
  return allEvents
    .filter((ev) => {
      if (bandId && ev.band_id !== bandId) return false;
      return !ev.date_local || ev.date_local >= today;
    })
    .sort((a, b) => (a.date_local || "").localeCompare(b.date_local || ""));
}

function formatDateBadge(dateStr) {
  if (!dateStr || dateStr.length < 10) {
    return { day: "?", month: "TBD", year: "" };
  }
  const [y, m, d] = dateStr.split("-");
  const mIdx = Math.max(0, Math.min(11, parseInt(m, 10) - 1));
  return { day: d, month: MONTHS_ES[mIdx] || m, year: y };
}


function getCountdownLabel(dateStr) {
  if (!dateStr || dateStr.length < 10) return "";
  const today = new Date(todayIso() + "T00:00:00");
  const target = new Date(dateStr + "T00:00:00");
  const diffDays = Math.round((target - today) / 86400000);
  if (diffDays === 0) return "🔥 HOY";
  if (diffDays === 1) return "⚡ MAÑANA";
  if (diffDays > 1 && diffDays <= 30) return `⏳ En ${diffDays} días`;
  return "";
}

function buildGoogleMapsUrl(ev) {
  if (ev.map_url) return ev.map_url;
  if (ev.venue_lat != null && ev.venue_lon != null) {
    return `https://www.google.com/maps/search/?api=1&query=${ev.venue_lat},${ev.venue_lon}`;
  }
  const parts = [ev.venue, ev.venue_address, ev.city, ev.country_code].filter(Boolean);
  if (!parts.length) return null;
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(parts.join(", "))}`;
}

function buildGoogleCalendarUrl(ev) {
  if (!ev.date_local || ev.date_local.length < 10) return null;
  const title = `🎸 ${ev.band_name || "Concierto"} @ ${ev.venue || ev.city || ""}`;
  const location = [ev.venue, ev.venue_address, ev.city, ev.country_code].filter(Boolean).join(", ");
  const desc = [
    ev.price_text ? `Precio: ${ev.price_text}` : "",
    ev.ticket_url ? `Entradas: ${ev.ticket_url}` : "",
    ev.map_url ? `Mapa: ${ev.map_url}` : "",
  ].filter(Boolean).join("\n");

  const dClean = ev.date_local.replace(/-/g, "");
  let datesParam = "";
  if (ev.time_local && /^\d{2}:\d{2}$/.test(ev.time_local)) {
    const tClean = ev.time_local.replace(":", "") + "00";
    const hEnd = String(Math.min(23, parseInt(ev.time_local.slice(0, 2), 10) + 3)).padStart(2, "0");
    const tEnd = hEnd + ev.time_local.slice(3, 5) + "00";
    datesParam = `${dClean}T${tClean}/${dClean}T${tEnd}`;
  } else {
    const nextDay = new Date(ev.date_local + "T00:00:00Z");
    nextDay.setUTCDate(nextDay.getUTCDate() + 1);
    datesParam = `${dClean}/${nextDay.toISOString().slice(0, 10).replace(/-/g, "")}`;
  }

  return `https://calendar.google.com/calendar/render?action=TEMPLATE&text=${encodeURIComponent(title)}&dates=${datesParam}&location=${encodeURIComponent(location)}&details=${encodeURIComponent(desc)}`;
}

async function shareEvent(eventKey) {
  const ev = allEvents.find((e) => e.event_key === eventKey);
  if (!ev) return;
  const mapUrl = buildGoogleMapsUrl(ev);
  const text = [
    `🎸 ${ev.band_name} en directo`,
    `📅 ${ev.date_local || "Fecha por confirmar"}${ev.time_local ? " · " + ev.time_local : ""}`,
    `📍 ${ev.venue || "Sala por confirmar"}${ev.venue_address ? " (" + ev.venue_address + ")" : ""} — ${ev.city || "?"}`,
    ev.price_text ? `💶 ${ev.price_text}` : "",
    ev.ticket_url ? `🎟️ Entradas: ${ev.ticket_url}` : "",
    mapUrl ? `🗺️ Mapa: ${mapUrl}` : "",
  ].filter(Boolean).join("\n");

  if (navigator.share) {
    try {
      await navigator.share({ title: `${ev.band_name} — Concierto`, text, url: ev.ticket_url || mapUrl || window.location.href });
      return;
    } catch (_) {}
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    alert("Detalles del concierto copiados al portapapeles.");
  }
}

// Listeners barra rápida de conciertos
document.querySelectorAll("[data-ev-quick]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-ev-quick]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    quickEventFilter = btn.dataset.evQuick;
    renderEvents();
  });
});

// Navegación accesible: ratón/táctil y teclado (flechas, Home, End).
const tabButtons = Array.from(document.querySelectorAll(".tab-btn"));
function activateTab(target, moveFocus = false) {
  tabButtons.forEach((btn) => {
    const active = btn.dataset.tab === target;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
    btn.tabIndex = active ? 0 : -1;
  });
  ["events", "bands", "favorites", "history", "quotas"].forEach((name) => {
    document.getElementById(`tab-${name}`).classList.toggle("hidden", name !== target);
  });
  if (moveFocus) tabButtons.find((btn) => btn.dataset.tab === target)?.focus();
}
tabButtons.forEach((btn, index) => {
  btn.addEventListener("click", () => activateTab(btn.dataset.tab));
  btn.addEventListener("keydown", (event) => {
    let next = null;
    if (event.key === "ArrowRight") next = (index + 1) % tabButtons.length;
    if (event.key === "ArrowLeft") next = (index - 1 + tabButtons.length) % tabButtons.length;
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = tabButtons.length - 1;
    if (next !== null) {
      event.preventDefault();
      activateTab(tabButtons[next].dataset.tab, true);
    }
  });
});

// Search fields emit input; native/custom select controls emit change.
// Listening to input on selects is inconsistent on mobile browsers.
document.getElementById("search-input").addEventListener("input", renderEvents);
["region-filter", "status-filter", "sort-filter"].forEach((id) => {
  document.getElementById(id).addEventListener("change", renderEvents);
});


function favoriteBackupPayload() {
  return {
    schema_version: 1,
    exported_at: new Date().toISOString(),
    app: "Radar de Conciertos",
    favorites: { bands: [...favorites.bands], events: [...favorites.events] }
  };
}
function setFavoriteBackupStatus(message, isError = false) {
  const status = document.getElementById("favorites-backup-status");
  if (!status) return;
  status.textContent = message;
  status.classList.toggle("backup-error", isError);
}
document.getElementById("export-favorites")?.addEventListener("click", () => {
  const payload = JSON.stringify(favoriteBackupPayload(), null, 2);
  const blob = new Blob([payload], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `radar-favoritos-${todayIso()}.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  setFavoriteBackupStatus("Copia exportada. Guárdala en un lugar seguro.");
});
document.getElementById("import-favorites-trigger")?.addEventListener("click", () => {
  document.getElementById("import-favorites-file")?.click();
});
document.getElementById("import-favorites-file")?.addEventListener("change", async (event) => {
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file) return;
  if (file.size > 1024 * 1024) {
    setFavoriteBackupStatus("Archivo demasiado grande: el límite es 1 MB.", true);
    return;
  }
  try {
    const payload = JSON.parse(await file.text());
    const source = payload && payload.favorites;
    if (!payload || payload.schema_version !== 1 || !source || typeof source !== "object") {
      throw new Error("Formato de copia no reconocido.");
    }
    const parseKeys = (value) => {
      if (!Array.isArray(value) || value.length > 5000) throw new Error("Lista de favoritos inválida.");
      if (value.some((item) => typeof item !== "string" || !item.trim() || item.length > 256)) {
        throw new Error("La copia contiene identificadores no válidos.");
      }
      return value;
    };
    const bands = parseKeys(source.bands);
    const events = parseKeys(source.events);
    const previousBands = new Set(favorites.bands);
    const previousEvents = new Set(favorites.events);
    const before = previousBands.size + previousEvents.size;
    bands.forEach((key) => favorites.bands.add(key));
    events.forEach((key) => favorites.events.add(key));
    if (!saveFavorites()) {
      favorites.bands = previousBands;
      favorites.events = previousEvents;
      throw new Error("El navegador no permite guardar cambios. No se ha modificado tu lista.");
    }
    renderStats(); renderEvents(); renderBands(); renderFavorites();
    const added = favorites.bands.size + favorites.events.size - before;
    setFavoriteBackupStatus(`Copia importada: ${added} favoritos nuevos añadidos. Los existentes se han conservado.`);
  } catch (error) {
    setFavoriteBackupStatus(error.message || "No se pudo leer la copia.", true);
  }
});

document.getElementById("band-search-input").addEventListener("input", renderBands);
document.getElementById("favorites-only")?.addEventListener("change", renderEvents);
document.getElementById("event-band-filter")?.addEventListener("change", renderEvents);
document.getElementById("clear-band-filters").addEventListener("click", () => {
  selectedGenre = "ALL";
  selectedCountry = "ALL";
  document.getElementById("band-search-input").value = "";
  renderBandTagBars();
  renderBands();
});

document.getElementById("history-search-input").addEventListener("input", renderHistory);
["history-band-filter", "history-country-filter"].forEach((id) => {
  document.getElementById(id).addEventListener("change", renderHistory);
});

// Generador de comandos de gestión. La PWA es estática: los cambios persistentes
// se aplican mediante el bot autenticado, nunca escribiendo desde el navegador.
function updateBandCommandPreview() {
  const action = document.getElementById("band-command-action").value;
  const name = document.getElementById("band-command-name").value.trim();
  const priority = document.getElementById("band-command-priority").value;
  const priorityWrap = document.getElementById("band-priority-wrap");
  priorityWrap.classList.toggle("hidden", action !== "priority");
  const commandName = name || "Nombre de la banda";
  const suffix = action === "priority" ? ` ${priority}` : "";
  const command = `/${action} ${commandName}${suffix}`;
  document.getElementById("band-command-preview").textContent = command;
  return { command, ready: Boolean(name) };
}

["band-command-action", "band-command-name", "band-command-priority"].forEach((id) => {
  document.getElementById(id).addEventListener("input", updateBandCommandPreview);
  document.getElementById(id).addEventListener("change", updateBandCommandPreview);
});
document.getElementById("copy-band-command").addEventListener("click", async () => {
  const { command, ready } = updateBandCommandPreview();
  const feedback = document.getElementById("band-command-feedback");
  if (!ready) {
    feedback.textContent = "Escribe primero el nombre de la banda.";
    return;
  }
  try {
    await navigator.clipboard.writeText(command);
    feedback.textContent = "Comando copiado. Envíalo al bot de Telegram de Radar.";
  } catch (_) {
    feedback.textContent = "No se pudo acceder al portapapeles. Selecciona y copia el comando manualmente.";
  }
});
updateBandCommandPreview();

// Modal de banda
document.getElementById("modal-backdrop").addEventListener("click", closeBandModal);
document.getElementById("modal-close").addEventListener("click", closeBandModal);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeBandModal();
});

function closeBandModal() {
  document.getElementById("band-modal").classList.add("hidden");
}

function openBandModal(bandId) {
  const band = (bandsConfig.bands || []).find((b) => b.id === bandId);
  if (!band) return;

  document.getElementById("modal-band-name").textContent = band.name;
  document.getElementById("modal-band-origin").textContent = band.origin
    ? `Origen: ${band.origin} · Prioridad: ${band.priority || "normal"}`
    : `Prioridad: ${band.priority || "normal"}`;

  const genres = (band.genres || [])
    .map((g) => `<span class="tag-chip genre">🎵 ${escapeHtml(g)}</span>`)
    .join("");
  const countries = getBandPreferredCountries(band)
    .map((c) => `<span class="tag-chip country">📍 ${escapeHtml(c)}</span>`)
    .join("");

  const sources = band.sources || {};
  const links = [];
  if (sources.official_url) {
    links.push(`<a class="btn-link btn-secondary" href="${escapeHtml(sources.official_url)}" target="_blank" rel="noopener">🌐 Web oficial</a>`);
  }
  if (sources.youtube_handle) {
    const yt = sources.youtube_handle.startsWith("@") ? sources.youtube_handle : `@${sources.youtube_handle}`;
    links.push(`<a class="btn-link btn-secondary" href="https://www.youtube.com/${escapeHtml(yt)}" target="_blank" rel="noopener">▶️ YouTube</a>`);
  }
  if (sources.bluesky_handle) {
    links.push(`<a class="btn-link btn-secondary" href="https://bsky.app/profile/${escapeHtml(sources.bluesky_handle)}" target="_blank" rel="noopener">🦋 Bluesky</a>`);
  }

  const upcoming = getUpcomingEvents(band.id);
  const upcomingHtml = upcoming.length
    ? upcoming.map((ev) => `
        <div class="history-item">
          <div>
            <strong>${escapeHtml(ev.date_local)}</strong> · ${escapeHtml(ev.venue || "Sala por confirmar")}<br>
            <small class="muted">${escapeHtml(ev.city || "?")} ${ev.country_code ? `(${escapeHtml(ev.country_code)})` : ""}</small>
          </div>
          ${ev.ticket_url ? `<a class="btn-link" href="${escapeHtml(ev.ticket_url)}" target="_blank" rel="noopener">Entradas</a>` : `<span class="badge badge-announced">${escapeHtml(ev.status || "announced")}</span>`}
        </div>
      `).join("")
    : `<p class="meta">Sin conciertos próximos detectados por ahora.</p>`;

  const past = getUnifiedPastHistory(band.id);
  // Calcular ciudades/países más visitados
  const placeCounts = {};
  for (const h of past) {
    const label = h.country_code ? `${h.city} (${h.country_code})` : h.city;
    if (label) placeCounts[label] = (placeCounts[label] || 0) + 1;
  }
  const topPlaces = Object.entries(placeCounts)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 5)
    .map(([place, count]) => `<span class="tag-chip">${escapeHtml(place)} ×${count}</span>`)
    .join("");

  const pastHtml = past.length
    ? past.map((h) => `
        <div class="history-item">
          <div>
            <strong>${escapeHtml(h.date || "Fecha s/d")}</strong> · ${escapeHtml(h.venue || "Sala s/d")}<br>
            <small class="muted">${escapeHtml(h.city)} ${h.country_code ? `(${escapeHtml(h.country_code)})` : ""}${h.tour_name ? ` · <em>${escapeHtml(h.tour_name)}</em>` : ""}</small>
          </div>
          ${h.url ? `<a class="btn-link btn-secondary" href="${escapeHtml(h.url)}" target="_blank" rel="noopener">Ver</a>` : `<span class="badge badge-muted">${escapeHtml(h.source)}</span>`}
        </div>
      `).join("")
    : `<p class="meta">Aún no hay historial de giras pasadas para esta banda. Se rellenará automáticamente en la próxima pasada con Setlist.fm.</p>`;

  document.getElementById("modal-body").innerHTML = `
    <div class="band-tags-row">${genres}${countries}</div>
    ${band.notes ? `<div class="evidence">${escapeHtml(band.notes)}</div>` : ""}
    ${links.length ? `<div class="card-actions">${links.join("")}</div>` : ""}

    <div class="modal-section">
      <h3>📅 Próximos conciertos (${upcoming.length})</h3>
      ${upcomingHtml}
    </div>

    ${topPlaces ? `
      <div class="modal-section">
        <h3>🧭 Lugares donde suele tocar</h3>
        <div class="tags-scroll">${topPlaces}</div>
      </div>
    ` : ""}

    <div class="modal-section">
      <h3>🕰️ Historial de conciertos pasados (${past.length})</h3>
      ${pastHtml}
    </div>
  `;

  document.getElementById("band-modal").classList.remove("hidden");
}


async function loadPushConfig() {
  return window.RADAR_PUSH_PUBLIC_KEY || "";
}
function pushStatus(message, isError = false) {
  const node = document.getElementById("push-status");
  if (!node) return;
  node.textContent = message;
  node.classList.toggle("error", isError);
}
function base64UrlToBytes(value) {
  const padding = "=".repeat((4 - value.length % 4) % 4);
  const base64 = (value + padding).replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
}
async function pushApi(path, options = {}) {
  const base = (window.RADAR_PUSH_API || "").replace(/\/$/, "");
  if (!base) throw new Error("El servicio de notificaciones todavía no está configurado.");
  const response = await fetch(base + path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) }
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.error || `Servicio push: HTTP ${response.status}`);
  }
  return response.status === 204 ? null : response.json();
}
async function enablePushNotifications() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
    pushStatus("Este navegador no admite notificaciones push.", true); return;
  }
  try {
    const permission = await Notification.requestPermission();
    if (permission !== "granted") throw new Error("Permiso de notificaciones no concedido.");
    const registration = await navigator.serviceWorker.ready;
    const publicKey = await loadPushConfig();
    if (!publicKey) throw new Error("Falta configurar la clave pública VAPID.");
    let subscription = await registration.pushManager.getSubscription();
    if (!subscription) {
      subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: base64UrlToBytes(publicKey)
      });
    }
    await pushApi("/api/subscribe", {
      method: "POST",
      body: JSON.stringify({
        subscription: subscription.toJSON(),
        mode: document.getElementById("push-mode").value,
        band_ids: [...favorites.bands]
      })
    });
    pushStatus("Notificaciones activadas en este dispositivo. Puedes cerrar Radar.");
    updatePushControls();
  } catch (error) {
    pushStatus(error.message || "No se pudieron activar las notificaciones.", true);
  }
}
async function disablePushNotifications() {
  try {
    const registration = await navigator.serviceWorker.ready;
    const subscription = await registration.pushManager.getSubscription();
    if (subscription) {
      await pushApi("/api/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint: subscription.endpoint }) });
      await subscription.unsubscribe();
    }
    pushStatus("Notificaciones desactivadas en este dispositivo.");
    updatePushControls();
  } catch (error) {
    pushStatus(error.message || "No se pudieron desactivar las notificaciones.", true);
  }
}
async function updatePushControls() {
  const enable = document.getElementById("push-enable");
  const disable = document.getElementById("push-disable");
  const mode = document.getElementById("push-mode");
  if (!enable || !disable) return;
  try {
    const registration = await navigator.serviceWorker.ready;
    const subscription = await registration.pushManager.getSubscription();
    enable.classList.toggle("hidden", Boolean(subscription));
    disable.classList.toggle("hidden", !subscription);
    if (subscription) pushStatus("Este dispositivo está suscrito a notificaciones.");
  } catch (_) {
    enable.classList.remove("hidden");
    disable.classList.add("hidden");
  }
  if (mode) mode.disabled = !("PushManager" in window);
}
document.getElementById("push-enable")?.addEventListener("click", enablePushNotifications);
document.getElementById("push-disable")?.addEventListener("click", disablePushNotifications);
document.getElementById("push-mode")?.addEventListener("change", async () => {
  const registration = await navigator.serviceWorker.ready;
  const subscription = await registration.pushManager.getSubscription();
  if (!subscription) return;
  try {
    await pushApi("/api/subscribe", {
      method: "POST",
      body: JSON.stringify({ subscription: subscription.toJSON(), mode: document.getElementById("push-mode").value, band_ids: [...favorites.bands] })
    });
    pushStatus("Preferencias de notificación actualizadas.");
  } catch (error) { pushStatus(error.message, true); }
});


async function syncPushFavoritePreferences() {
  try {
    const registration = await navigator.serviceWorker.ready;
    const subscription = await registration.pushManager.getSubscription();
    if (!subscription) return;
    await pushApi("/api/subscribe", {
      method: "POST",
      body: JSON.stringify({
        subscription: subscription.toJSON(),
        mode: document.getElementById("push-mode")?.value || "favorites",
        band_ids: [...favorites.bands]
      })
    });
  } catch (error) {
    console.warn("No se pudieron sincronizar los artistas favoritos para push:", error);
  }
}

async function loadAll() {
  const resources = [
    ["eventos", "./data/events.json"],
    ["bandas", "./data/bands.json"],
    ["estado", "./data/status.json"]
  ];
  const results = await Promise.allSettled(resources.map(async ([name, url]) => {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`${name}: HTTP ${response.status}`);
    return response.json();
  }));
  const failures = [];
  results.forEach((result, index) => {
    if (result.status === "rejected") {
      failures.push(resources[index][0]);
      console.error("Error cargando " + resources[index][0] + ":", result.reason);
      return;
    }
    const data = result.value;
    if (index === 0 && data && Array.isArray(data.events)) allEvents = data.events;
    if (index === 1 && data && Array.isArray(data.bands)) bandsConfig = data;
    if (index === 2 && data && typeof data === "object") statusInfo = data;
  });

  const loadStatus = document.getElementById("data-load-status");
  if (loadStatus) {
    loadStatus.textContent = failures.length
      ? `Datos parcialmente disponibles: no se pudo cargar ${failures.join(", ")}. Se conserva lo que sí ha cargado.`
      : "";
    loadStatus.classList.toggle("hidden", failures.length === 0);
  }
  const updated = statusInfo.last_run_at
    ? `Última pasada: ${new Date(statusInfo.last_run_at).toLocaleString("es-ES")}`
    : "Pendiente de primera ejecución";
  document.getElementById("last-updated").textContent = updated;

  renderStats();
  renderBandTagBars();
  populateHistoryFilters();
  populateEventBandFilter();
  renderEvents();
  renderBands();
  renderFavorites();
  renderHistory();
  renderQuotas();
  updatePushControls();
}

function renderStats() {
  const upcoming = getUpcomingEvents();
  const esCount = upcoming.filter((e) => (e.country_code || "").toUpperCase() === "ES").length;
  const activeBands = (bandsConfig.bands || []).filter((b) => b.active !== false).length;
  const europeCount = upcoming.filter((e) => { const cc = (e.country_code || "").toUpperCase(); return cc !== "ES" && EUROPE_CODES.has(cc); }).length;

  document.getElementById("stat-upcoming").textContent = upcoming.length;
  document.getElementById("stat-es").textContent = esCount;
  document.getElementById("stat-bands").textContent = activeBands;
  document.getElementById("stat-europe").textContent = europeCount;
}

function populateEventBandFilter() {
  const select = document.getElementById("event-band-filter");
  if (!select) return;
  const previous = select.value;
  const bands = [...(bandsConfig.bands || [])].sort((a, b) => String(a.name || "").localeCompare(String(b.name || ""), "es"));
  select.innerHTML = '<option value="ALL">🎸 Todos los artistas</option>' +
    bands.map((band) => `<option value="${escapeHtml(band.id)}">${escapeHtml(band.name)}</option>`).join("");
  if (bands.some((band) => band.id === previous)) select.value = previous;
}

function renderEvents() {
  const q = document.getElementById("search-input").value.trim().toLowerCase();
  const region = document.getElementById("region-filter").value;
  const artist = document.getElementById("event-band-filter")?.value || "ALL";
  const status = document.getElementById("status-filter").value;
  const sortMode = (document.getElementById("sort-filter") && document.getElementById("sort-filter").value) || "date";
  const today = new Date(todayIso() + "T00:00:00");
  const favoriteOnly = document.getElementById("favorites-only")?.checked || false;

  const filtered = getUpcomingEvents().filter((ev) => {
    if (favoriteOnly && !favorites.events.has(ev.event_key)) return false;
    if (artist !== "ALL" && ev.band_id !== artist) return false;
    if (status !== "ALL" && ev.status !== status) return false;
    const cc = (ev.country_code || "").toUpperCase();
    if (region === "ES" && cc !== "ES") return false;
    if (region === "EUROPE" && !EUROPE_CODES.has(cc)) return false;

    if (quickEventFilter === "es" && cc !== "ES") return false;
    if (quickEventFilter === "priced" && !ev.price_text) return false;
    if (quickEventFilter === "30d") {
      if (!ev.date_local || ev.date_local.length < 10) return false;
      const diff = (new Date(ev.date_local + "T00:00:00") - today) / 86400000;
      if (diff < 0 || diff > 30) return false;
    }

    if (q) {
      const blob = `${ev.band_name} ${ev.city} ${ev.venue || ""} ${ev.venue_address || ""} ${ev.country_code || ""}`.toLowerCase();
      if (!blob.includes(q)) return false;
    }
    return true;
  }).sort((a, b) => {
    if (sortMode === "price") {
      const pa = a.price_min != null ? Number(a.price_min) : 999999;
      const pb = b.price_min != null ? Number(b.price_min) : 999999;
      if (pa !== pb) return pa - pb;
      return (a.date_local || "9999-99-99").localeCompare(b.date_local || "9999-99-99");
    }
    return (a.date_local || "9999-99-99").localeCompare(b.date_local || "9999-99-99");
  });

  const container = document.getElementById("events-list");
  if (!filtered.length) {
    container.innerHTML = `<div class="empty">No hay conciertos próximos con los filtros actuales.<br><small>Añade bandas desde Telegram con <code>/add Nombre</code> o espera a la próxima pasada.</small></div>`;
    return;
  }

  container.innerHTML = filtered.map((ev) => {
    const st = ev.status || "announced";
    const d = formatDateBadge(ev.date_local);
    const countdown = getCountdownLabel(ev.date_local);
    const mapUrl = buildGoogleMapsUrl(ev);
    const calUrl = buildGoogleCalendarUrl(ev);

    const ticketBtn = ev.ticket_url
      ? `<a class="btn-link" href="${escapeHtml(ev.ticket_url)}" target="_blank" rel="noopener">🎟️ Entradas</a>`
      : "";
    const mapBtn = mapUrl
      ? `<a class="btn-link btn-secondary" href="${escapeHtml(mapUrl)}" target="_blank" rel="noopener">📍 Mapa</a>`
      : "";
    const calBtn = calUrl
      ? `<a class="btn-link btn-secondary" href="${escapeHtml(calUrl)}" target="_blank" rel="noopener">📅 Calendario</a>`
      : "";
    const shareBtn = `<button type="button" class="btn-link btn-secondary btn-share" data-share-key="${escapeHtml(ev.event_key)}">📤 Compartir</button>`;
    const favoriteBtn = `<button type="button" class="btn-link btn-secondary favorite-toggle ${favorites.events.has(ev.event_key) ? "is-favorite" : ""}" data-favorite-event="${escapeHtml(ev.event_key)}" aria-pressed="${favorites.events.has(ev.event_key)}">${favorites.events.has(ev.event_key) ? "★ Guardado" : "☆ Favorito"}</button>`;
    const srcBtn = ev.source_url
      ? `<a class="btn-link btn-secondary" href="${escapeHtml(ev.source_url)}" target="_blank" rel="noopener">Fuente (${escapeHtml(ev.source_type || "web")})</a>`
      : "";

    const addressPart = ev.venue_address ? ` · ${escapeHtml(ev.venue_address)}` : "";

    return `
      <article class="card event-card">
        <div class="date-box">
          <span class="date-day">${escapeHtml(d.day)}</span>
          <span class="date-month">${escapeHtml(d.month)}</span>
          <span class="date-year">${escapeHtml(d.year)}</span>
        </div>
        <div>
          <div class="card-head">
            <h2 class="band-name">${escapeHtml(ev.band_name)}</h2>
            <div style="display:flex;gap:0.3rem;align-items:center;flex-wrap:wrap;">
              ${countdown ? `<span class="countdown-pill">${escapeHtml(countdown)}</span>` : ""}
              <span class="badge badge-${escapeHtml(st)}">${escapeHtml(st)}</span>
            </div>
          </div>
          <p class="meta">📍 ${escapeHtml(ev.venue || "Sala por confirmar")}${addressPart} — <strong>${escapeHtml(ev.city || "?")}</strong> ${ev.country_code ? `(${escapeHtml(ev.country_code)})` : ""}</p>
          ${ev.time_local ? `<p class="meta">🕒 Hora local: <strong>${escapeHtml(ev.time_local)}</strong></p>` : ""}
          ${ev.price_text ? `<span class="price-pill">💶 ${escapeHtml(ev.price_text)}</span>` : ""}
          ${ev.raw_evidence ? `<div class="evidence">${escapeHtml(ev.raw_evidence)}</div>` : ""}
          <div class="card-actions">${ticketBtn}${mapBtn}${calBtn}${shareBtn}${favoriteBtn}${srcBtn}</div>
        </div>
      </article>
    `;
  }).join("");

  container.querySelectorAll("[data-favorite-event]").forEach((btn) => btn.addEventListener("click", () => toggleFavorite("events", btn.dataset.favoriteEvent)));
  container.querySelectorAll("[data-share-key]").forEach((btn) => {
    btn.addEventListener("click", () => shareEvent(btn.dataset.shareKey));
  });
}

function renderBandTagBars() {
  const bands = bandsConfig.bands || [];
  const genresSet = new Set();
  const countriesSet = new Set();

  for (const b of bands) {
    (b.genres || []).forEach((g) => genresSet.add(g));
    getBandPreferredCountries(b).forEach((c) => countriesSet.add(c));
  }

  const genresBar = document.getElementById("genre-tags-bar");
  const genres = ["ALL", ...Array.from(genresSet).sort()];
  genresBar.innerHTML = genres.map((g) => `
    <button type="button" class="tag-chip genre ${selectedGenre === g ? "active" : ""}" data-genre="${escapeHtml(g)}">
      ${g === "ALL" ? "Todos" : escapeHtml(g)}
    </button>
  `).join("");

  genresBar.querySelectorAll("[data-genre]").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedGenre = btn.dataset.genre;
      renderBandTagBars();
      renderBands();
    });
  });

  const countriesBar = document.getElementById("country-tags-bar");
  const countries = ["ALL", ...Array.from(countriesSet).sort()];
  countriesBar.innerHTML = countries.map((c) => `
    <button type="button" class="tag-chip country ${selectedCountry === c ? "active" : ""}" data-country="${escapeHtml(c)}">
      ${c === "ALL" ? "Todos" : escapeHtml(c)}
    </button>
  `).join("");

  countriesBar.querySelectorAll("[data-country]").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedCountry = btn.dataset.country;
      renderBandTagBars();
      renderBands();
    });
  });

  const hasFilters = selectedGenre !== "ALL" || selectedCountry !== "ALL";
  document.getElementById("clear-band-filters").classList.toggle("hidden", !hasFilters);
}

function renderBands() {
  const container = document.getElementById("bands-list");
  const info = document.getElementById("bands-count-info");
  const q = document.getElementById("band-search-input").value.trim().toLowerCase();
  const bands = bandsConfig.bands || [];
  const promoters = bandsConfig.promoters_and_festivals || [];

  const filtered = bands.filter((b) => {
    const genres = b.genres || [];
    const countries = getBandPreferredCountries(b);
    if (selectedGenre !== "ALL" && !genres.includes(selectedGenre)) return false;
    if (selectedCountry !== "ALL" && !countries.includes(selectedCountry)) return false;
    if (q) {
      const blob = [
        b.name,
        b.origin || "",
        b.notes || "",
        ...(b.aliases || []),
        ...genres,
        ...countries,
      ].join(" ").toLowerCase();
      if (!blob.includes(q)) return false;
    }
    return true;
  });

  const activeCount = bands.filter((b) => b.active !== false).length;
  const pausedCount = bands.length - activeCount;
  info.textContent = `Mostrando ${filtered.length} de ${bands.length} bandas · ${activeCount} activas · ${pausedCount} pausadas`;

  const bandCards = filtered.map((b) => {
    const active = b.active !== false;
    const isFavorite = favorites.bands.has(b.id);
    const countries = getBandPreferredCountries(b);
    const genres = b.genres || [];
    const upcomingCount = getUpcomingEvents(b.id).length;
    const pastHistory = getUnifiedPastHistory(b.id);

    const genreTagsHtml = genres
      .map((g) => `<button type="button" class="tag-chip genre" data-quick-genre="${escapeHtml(g)}">🎵 ${escapeHtml(g)}</button>`)
      .join("");
    const countryTagsHtml = countries
      .map((c) => `<button type="button" class="tag-chip country" data-quick-country="${escapeHtml(c)}">📍 ${escapeHtml(c)}</button>`)
      .join("");

    const previewCities = pastHistory
      .slice(0, 4)
      .map((h) => (h.country_code ? `${h.city} (${h.country_code})` : h.city))
      .join(" · ");

    return `
      <article class="card">
        <div class="card-head">
          <div>
            <h2 class="band-name">${escapeHtml(b.name)}</h2>
            <small class="muted">${b.origin ? `${escapeHtml(b.origin)} · ` : ""}Prioridad: <strong>${escapeHtml(b.priority || "normal")}</strong></small>
          </div>
          <div class="band-card-badges"><span class="badge ${active ? "badge-announced" : "badge-postponed"}">${active ? "Activa" : "Pausada"}</span><button type="button" class="favorite-toggle ${isFavorite ? "is-favorite" : ""}" data-favorite-band="${escapeHtml(b.id)}" aria-pressed="${isFavorite}">${isFavorite ? "★" : "☆"}</button></div>
        </div>

        <div class="band-tags-row">${genreTagsHtml}${countryTagsHtml}</div>

        ${previewCities ? `<div class="evidence">🕰️ Tocaron recientemente en: ${escapeHtml(previewCities)}</div>` : ""}

        <div class="card-actions">
          <button type="button" class="btn-link" data-open-band="${escapeHtml(b.id)}">
            Ver ficha e historial (${pastHistory.length})
          </button>
          <span class="badge badge-info" style="align-self:center;">${upcomingCount} próximo(s)</span>
        </div>
      </article>
    `;
  }).join("");

  const promCard = `
    <article class="card">
      <div class="card-head">
        <h2 class="band-name">Promotoras y Festivales vigilados</h2>
        <span class="badge badge-info">${promoters.length}</span>
      </div>
      <p class="meta">${promoters.map((p) => escapeHtml(p.name)).join(" · ")}</p>
    </article>
  `;

  container.innerHTML = (bandCards || `<div class="empty">Ninguna banda coincide con tu búsqueda o tags seleccionados.</div>`) + promCard;

  container.querySelectorAll("[data-favorite-band]").forEach((btn) => btn.addEventListener("click", () => toggleFavorite("bands", btn.dataset.favoriteBand)));
  container.querySelectorAll("[data-open-band]").forEach((btn) => {
    btn.addEventListener("click", () => openBandModal(btn.dataset.openBand));
  });
  container.querySelectorAll("[data-quick-genre]").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedGenre = btn.dataset.quickGenre;
      renderBandTagBars();
      renderBands();
    });
  });
  container.querySelectorAll("[data-quick-country]").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedCountry = btn.dataset.quickCountry;
      renderBandTagBars();
      renderBands();
    });
  });
}

function populateHistoryFilters() {
  const bandSel = document.getElementById("history-band-filter");
  const countrySel = document.getElementById("history-country-filter");
  const items = getUnifiedPastHistory();

  const bands = Array.from(new Map((bandsConfig.bands || []).map((b) => [b.id, b.name])).entries());
  bandSel.innerHTML = `<option value="ALL">Todas las bandas</option>` +
    bands.map(([id, name]) => `<option value="${escapeHtml(id)}">${escapeHtml(name)}</option>`).join("");

  const countries = Array.from(new Set(items.map((i) => i.country_code).filter(Boolean))).sort();
  countrySel.innerHTML = `<option value="ALL">Todos los países</option>` +
    countries.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
}

function renderFavorites() {
  const container = document.getElementById("favorites-list");
  if (!container) return;
  const bands = (bandsConfig.bands || []).filter((b) => favorites.bands.has(b.id));
  const events = allEvents.filter((e) => favorites.events.has(e.event_key)).sort((a, b) => (a.date_local || "").localeCompare(b.date_local || ""));
  container.innerHTML = `<section class="favorites-section"><h2>Artistas favoritos (${bands.length})</h2>${bands.length ? bands.map((b) => `<button class="favorite-row" data-favorite-open="${escapeHtml(b.id)}"><strong>${escapeHtml(b.name)}</strong><span>Ver ficha →</span></button>`).join("") : `<p class="muted">Marca artistas con ☆ en la sección Bandas.</p>`}</section><section class="favorites-section"><h2>Conciertos guardados (${events.length})</h2>${events.length ? events.map((e) => `<article class="card"><strong>${escapeHtml(e.band_name)}</strong><p class="meta">${escapeHtml(e.date_local)} · ${escapeHtml(e.venue || e.city)} · ${escapeHtml(e.city)} · ${e.date_local < todayIso() ? "Pasado" : "Próximo"}</p><button class="favorite-toggle is-favorite" data-favorite-event="${escapeHtml(e.event_key)}">★ Quitar</button></article>`).join("") : `<p class="muted">Guarda conciertos con ☆ en la agenda.</p>`}</section>`;
  container.querySelectorAll("[data-favorite-open]").forEach((b) => b.addEventListener("click", () => openBandModal(b.dataset.favoriteOpen)));
  container.querySelectorAll("[data-favorite-event]").forEach((b) => b.addEventListener("click", () => toggleFavorite("events", b.dataset.favoriteEvent)));
}

function renderHistory() {
  const q = document.getElementById("history-search-input").value.trim().toLowerCase();
  const bandFilter = document.getElementById("history-band-filter").value;
  const countryFilter = document.getElementById("history-country-filter").value;

  const items = getUnifiedPastHistory().filter((h) => {
    if (bandFilter !== "ALL" && h.band_id !== bandFilter) return false;
    if (countryFilter !== "ALL" && (h.country_code || "").toUpperCase() !== countryFilter) return false;
    if (q) {
      const blob = `${h.band_name} ${h.city} ${h.venue || ""} ${h.country_code || ""} ${h.tour_name || ""}`.toLowerCase();
      if (!blob.includes(q)) return false;
    }
    return true;
  });

  const container = document.getElementById("history-list");
  if (!items.length) {
    container.innerHTML = `<div class="empty">Aún no hay registros en el historial pasado.<br><small>Se irán recopilando automáticamente desde Setlist.fm y tus eventos pasados.</small></div>`;
    return;
  }

  container.innerHTML = items.map((h) => {
    const d = formatDateBadge(h.date);
    return `
      <article class="card event-card">
        <div class="date-box">
          <span class="date-day">${escapeHtml(d.day)}</span>
          <span class="date-month">${escapeHtml(d.month)}</span>
          <span class="date-year">${escapeHtml(d.year)}</span>
        </div>
        <div>
          <div class="card-head">
            <h2 class="band-name">${escapeHtml(h.band_name)}</h2>
            <span class="badge badge-muted">${escapeHtml(h.source)}</span>
          </div>
          <p class="meta">📍 ${escapeHtml(h.venue || "Sala por confirmar")} — <strong>${escapeHtml(h.city)}</strong> ${h.country_code ? `(${escapeHtml(h.country_code)})` : ""}</p>
          ${h.tour_name ? `<p class="meta">🎤 Gira: <strong>${escapeHtml(h.tour_name)}</strong></p>` : ""}
          ${h.url ? `<div class="card-actions"><a class="btn-link btn-secondary" href="${escapeHtml(h.url)}" target="_blank" rel="noopener">Ver en ${escapeHtml(h.source)}</a></div>` : ""}
        </div>
      </article>
    `;
  }).join("");
}

function renderQuotaBars(entries) {
  if (!entries.length) return "<p class='meta'>Sin datos aún.</p>";
  return entries.map(([k, val]) => {
    const [usedStr, maxStr] = String(val).split("/");
    const used = parseInt(usedStr, 10) || 0;
    const max = parseInt(maxStr, 10) || 1;
    const pct = Math.min(100, Math.round((used / max) * 100));
    const cls = pct >= 90 ? "danger" : pct >= 70 ? "warn" : "";
    return `
      <div class="quota-row">
        <div class="quota-head">
          <strong>${escapeHtml(k)}</strong>
          <span class="muted">${escapeHtml(val)} (${pct}%)</span>
        </div>
        <div class="progress-track">
          <div class="progress-fill ${cls}" style="width:${pct}%"></div>
        </div>
      </div>
    `;
  }).join("");
}

function renderSourceHealth() {
  const health = statusInfo.source_health || {};
  const rows = [];
  for (const [entityId, sources] of Object.entries(health)) {
    for (const [sourceId, record] of Object.entries(sources || {})) {
      rows.push({ entityId, sourceId, ...(record || {}) });
    }
  }
  rows.sort((a, b) => String(b.last_attempt_at || "").localeCompare(String(a.last_attempt_at || "")));
  if (!rows.length) {
    return '<p class="muted">Aún no hay diagnósticos de fuentes. Se rellenarán tras la próxima ejecución.</p>';
  }
  return `<div class="source-health-list">${rows.slice(0, 20).map((row) => {
    const failed = row.status === "error";
    const partial = row.status === "partial";
    const label = failed ? "Error" : partial ? "Parcial" : "Consulta completada";
    const detail = (failed || partial)
      ? (row.last_error || "Consulta pendiente de reintento")
      : `${Number(row.events_found || 0)} eventos coincidentes`;
    const when = row.last_attempt_at ? new Date(row.last_attempt_at).toLocaleString("es-ES") : "Sin fecha";
    return `
      <div class="quota-row">
        <div class="quota-head">
          <strong>${escapeHtml(row.entityId)} · ${escapeHtml(row.sourceId)}</strong>
          <span class="badge ${failed ? "badge-cancelled" : "badge-info"}">${label}</span>
        </div>
        <div class="muted">${escapeHtml(detail)} · ${escapeHtml(when)} · ${Number(row.duration_seconds || 0).toFixed(1)} s</div>
      </div>
    `;
  }).join("")}</div>`;
}

function renderAIDiagnostics() {
  const ai = statusInfo.ai_diagnostics || {};
  const providers = Object.entries(ai.providers || {});
  const readiness = ai.provider_readiness || {};
  const readinessLabels = Object.entries(readiness).map(([name, item]) => {
    const enabled = item && item.enabled;
    const ready = name === "ollama"
      ? Boolean(enabled && item.available)
      : Boolean(enabled && (item.key_present || item.credentials_present) && item.quota_available && !item.cooldown_active);
    const reason = !enabled ? "desactivado"
      : item.cooldown_active ? "en espera"
      : !(item.key_present || item.credentials_present || name === "ollama") ? "credenciales ausentes"
      : !item.quota_available ? "cuota agotada"
      : ready ? "listo" : "no disponible";
    return `${name}: ${reason}`;
  });
  if (!Number(ai.attempts || 0) && !Number(ai.provider_failures || 0)) {
    return '<p class="muted">Sin actividad de extracción IA registrada en la última ejecución.</p>';
  }
  return `
    <div class="quota-row">
      <div class="quota-head"><strong>Extracciones intentadas</strong><span>${Number(ai.attempts || 0)}</span></div>
      <div class="quota-head"><strong>Respuestas con eventos</strong><span>${Number(ai.valid_responses || 0)}</span></div>
      <div class="quota-head"><strong>Respuestas vacías válidas</strong><span>${Number(ai.empty_responses || 0)}</span></div>
      <div class="quota-head"><strong>Fallos / proveedor no disponible</strong><span>${Number(ai.provider_failures || 0)}</span></div>
      <div class="muted">Proveedores: ${providers.length ? providers.map(([name, count]) => `${escapeHtml(name)} (${Number(count)})`).join(", ") : "ninguno"} · Último: ${escapeHtml(ai.last_provider || "ninguno")}</div>
      <div class="muted">Último error: ${escapeHtml(ai.last_error || "ninguno")}</div>
      <div class="muted">Errores por proveedor: ${Object.entries(ai.provider_errors || {}).map(([name, count]) => `${escapeHtml(name)} (${Number(count)})`).join(", ") || "ninguno"}</div>
      <div class="muted">Disponibilidad: ${readinessLabels.length ? readinessLabels.map(escapeHtml).join(" · ") : "sin instantánea"}</div>
      <div class="muted">Modelo Ollama: ${escapeHtml(ai.ollama_model_used || "no registrado")} · Tokens evaluados: ${Number(ai.ollama_eval_tokens || 0)} · Segundas pasadas: ${Number(ai.followup_passes || 0)}</div>
    </div>
  `;
}

function renderRunOverview() {
  const health = statusInfo.source_health || {};
  const records = [];
  for (const [entityId, sources] of Object.entries(health)) {
    for (const [sourceId, record] of Object.entries(sources || {})) {
      if (record && typeof record === "object") records.push({ entityId, sourceId, ...record });
    }
  }
  const lastRun = statusInfo.last_run_at
    ? new Date(statusInfo.last_run_at).toLocaleString("es-ES")
    : "Sin ejecuciones registradas";
  const counts = records.reduce((acc, row) => {
    const key = ["completed", "partial", "error"].includes(row.status) ? row.status : "unknown";
    acc[key] += 1;
    return acc;
  }, { completed: 0, partial: 0, error: 0, unknown: 0 });
  const latest = records.reduce((value, row) => {
    const stamp = Date.parse(row.last_attempt_at || "") || 0;
    return stamp > value ? stamp : value;
  }, 0);
  const age = latest ? Math.max(0, Math.floor((Date.now() - latest) / 3600000)) : null;
  return `
    <article class="card radar-overview">
      <div class="card-head"><h2 class="band-name">Estado del radar</h2><span class="badge ${counts.error ? "badge-cancelled" : counts.partial ? "badge-info" : "badge-announced"}">${counts.error ? "Revisar errores" : counts.partial ? "Parciales" : "Sin errores registrados"}</span></div>
      <div class="radar-metrics">
        <div><strong>${records.length}</strong><span>Registros de fuentes</span></div>
        <div><strong>${counts.completed}</strong><span>Completadas</span></div>
        <div><strong>${counts.partial}</strong><span>Parciales</span></div>
        <div><strong>${counts.error}</strong><span>Errores</span></div>
      </div>
      <p class="meta">Última ejecución publicada: <strong>${escapeHtml(lastRun)}</strong></p>
      <p class="meta">${age === null ? "Todavía no hay intentos de fuente registrados." : `Último intento de fuente hace ${age} h.`}</p>
      <p class="muted">Los contadores de fuentes representan los últimos estados guardados por entidad/fuente; no equivalen necesariamente a las llamadas de una sola ejecución.</p>
    </article>
  `;
}

function renderQuotas() {
  const container = document.getElementById("quotas-list");
  const daily = Object.entries((statusInfo.quotas && statusInfo.quotas.daily) || {});
  const monthly = Object.entries((statusInfo.quotas && statusInfo.quotas.monthly) || {});

  container.innerHTML = `
    ${renderRunOverview()}
    <article class="card">
      <div class="card-head">
        <h2 class="band-name">Diagnóstico de fuentes</h2>
        <span class="badge badge-info">Últimas 20 consultas</span>
      </div>
      ${renderSourceHealth()}
    </article>
    <article class="card">
      <div class="card-head"><h2 class="band-name">Diagnóstico de IA</h2><span class="badge badge-info">Última ejecución</span></div>
      ${renderAIDiagnostics()}
    </article>
    <article class="card">
      <div class="card-head">
        <h2 class="band-name">Cuotas Diarias (topes gratis)</h2>
        <span class="badge badge-info">Reset 00:00 UTC</span>
      </div>
      ${renderQuotaBars(daily)}
    </article>
    <article class="card">
      <div class="card-head">
        <h2 class="band-name">Cuotas Mensuales (topes gratis)</h2>
        <span class="badge badge-info">0 € sin tarjeta</span>
      </div>
      ${renderQuotaBars(monthly)}
    </article>
  `;
}


/* Accessible custom select controls. Native selects remain the source of truth
   so existing filters, change listeners and form semantics stay unchanged. */
function enhanceSelectControls() {
  document.querySelectorAll("select:not([data-custom-select])").forEach((native) => {
    if (native.dataset.customSelectReady === "true") return;
    native.dataset.customSelectReady = "true";
    native.dataset.customSelect = "source";
    const wrap = document.createElement("div");
    wrap.className = "select-control";
    wrap.dataset.selectId = native.id || "";
    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "select-trigger";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-label", native.getAttribute("aria-label") || native.id || "Seleccionar opción");
    const value = document.createElement("span");
    value.className = "select-value";
    const chevron = document.createElement("span");
    chevron.className = "select-chevron";
    chevron.setAttribute("aria-hidden", "true");
    chevron.textContent = "⌄";
    trigger.append(value, chevron);
    const panel = document.createElement("div");
    panel.className = "select-options hidden";
    panel.id = (native.id || "radar-select") + "-options";
    panel.setAttribute("role", "listbox");
    trigger.setAttribute("aria-controls", panel.id);
    native.classList.add("native-select-source");
    native.insertAdjacentElement("afterend", wrap);
    wrap.append(trigger, panel);
    const options = () => Array.from(native.options).filter((option) => !option.disabled);
    function sync() {
      const selected = native.options[native.selectedIndex];
      value.textContent = selected ? selected.textContent.trim() : "Seleccionar";
      panel.replaceChildren();
      options().forEach((option, index) => {
        const item = document.createElement("button");
        item.type = "button";
        item.className = "select-option";
        item.setAttribute("role", "option");
        item.setAttribute("aria-selected", String(option.value === native.value));
        item.textContent = option.textContent.trim();
        item.addEventListener("click", () => {
          native.value = option.value;
          native.dispatchEvent(new Event("change", { bubbles: true }));
          sync();
          close();
          trigger.focus();
        });
        panel.append(item);
      });
    }
    function close() {
      panel.classList.add("hidden");
      trigger.setAttribute("aria-expanded", "false");
      wrap.classList.remove("is-open");
    }
    function open() {
      document.querySelectorAll(".select-control.is-open").forEach((other) => {
        other.querySelector(".select-trigger")?.click();
      });
      sync();
      panel.classList.remove("hidden");
      trigger.setAttribute("aria-expanded", "true");
      wrap.classList.add("is-open");
      const active = panel.querySelector('[aria-selected="true"]');
      active?.scrollIntoView({ block: "nearest" });
    }
    trigger.addEventListener("click", () => {
      if (trigger.getAttribute("aria-expanded") === "true") close();
      else open();
    });
    trigger.addEventListener("keydown", (event) => {
      if (["ArrowDown", "Enter", " "].includes(event.key)) {
        event.preventDefault();
        open();
        panel.querySelector('[aria-selected="true"]')?.focus();
      }
    });
    panel.addEventListener("keydown", (event) => {
      const items = Array.from(panel.querySelectorAll(".select-option"));
      const current = items.indexOf(document.activeElement);
      if (event.key === "Escape") { close(); trigger.focus(); }
      else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const direction = event.key === "ArrowDown" ? 1 : -1;
        items[(current + direction + items.length) % items.length]?.focus();
      } else if (event.key === "Home") { event.preventDefault(); items[0]?.focus(); }
      else if (event.key === "End") { event.preventDefault(); items[items.length - 1]?.focus(); }
    });
    native.addEventListener("change", sync);
    document.addEventListener("click", (event) => {
      if (!wrap.contains(event.target)) close();
    });
    sync();
  });
}

loadAll().then(() => enhanceSelectControls());
