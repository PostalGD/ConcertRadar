from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_every_pwa_tab_has_matching_accessible_panel():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    tabs = []
    for attributes in re.findall(r"<button\b([^>]*)>", html):
        if 'role="tab"' not in attributes:
            continue
        button_id = re.search(r'\bid="(tab-button-[^"]+)"', attributes)
        panel_id = re.search(r'\baria-controls="([^"]+)"', attributes)
        if button_id and panel_id:
            tabs.append((button_id.group(1), panel_id.group(1)))
    assert len(tabs) == 5
    for button_id, panel_id in tabs:
        assert f'id="{panel_id}"' in html
        assert f'aria-labelledby="{button_id}"' in html


def test_pwa_uses_local_calendar_day_for_event_date_comparisons():
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "now.getFullYear()" in app
    assert "now.getMonth() + 1" in app
    assert "now.getDate()" in app
    assert 'new Date().toISOString().slice(0, 10)' not in app


def test_pwa_data_resources_load_independently():
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "Promise.allSettled" in app
    assert 'id="data-load-status"' in (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert "Se conserva lo que sí ha cargado." in app


def test_service_worker_cache_was_bumped_for_current_pwa():
    worker = (ROOT / "web" / "sw.js").read_text(encoding="utf-8")
    match = re.search(r'const CACHE_NAME = "([^"]+)"', worker)
    assert match
    assert match.group(1) == "radar-conciertos-v16"

def test_pwa_exposes_install_and_connectivity_controls():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert 'id="install-app"' in html
    assert 'id="connection-status"' in html
    assert 'beforeinstallprompt' in app
    assert 'appinstalled' in app
    assert 'addEventListener("offline"' in app
    assert 'addEventListener("online"' in app



def test_favorites_backup_is_additive_and_size_limited():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert 'id="export-favorites"' in html
    assert 'id="import-favorites-trigger"' in html
    assert 'id="import-favorites-file"' in html
    assert 'file.size > 1024 * 1024' in app
    assert 'favorites.bands.add(key)' in app
    assert 'favorites.events.add(key)' in app
    assert "schema_version !== 1" in app


def test_service_worker_preserves_network_response_when_cache_write_fails():
    worker = (ROOT / "web" / "sw.js").read_text(encoding="utf-8")
    assert "return response;" in worker
    assert "catch (cacheError)" in worker
    assert 'request.mode === "navigate"' in worker
    assert 'caches.match("./index.html")' in worker
    assert 'status: 503' in worker


def test_events_tab_has_dedicated_artist_filter():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert 'id="event-band-filter"' in html
    assert "function populateEventBandFilter()" in app
    assert 'ev.band_id !== artist' in app
    assert 'addEventListener("change", renderEvents)' in app


def test_favorites_import_rolls_back_if_local_storage_write_fails():
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "return false;" in app
    assert "const previousBands = new Set(favorites.bands);" in app
    assert "const previousEvents = new Set(favorites.events);" in app
    assert 'El navegador no permite guardar cambios.' in app


def test_remote_radar_workflow_has_safe_scheduled_cadence():
    workflow = (ROOT / ".github" / "workflows" / "radar.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "schedule:" in workflow
    assert "17 */8 * * *" in workflow
    assert "timeout-minutes: 90" in workflow
    assert 'GROQ_FREE_TIER_ENABLED: "true"' in workflow
    assert "contents: read" in workflow


def test_runtime_snapshot_tool_never_reads_environment_secrets():
    source = (ROOT / "scripts" / "runtime_snapshot.py").read_text(encoding="utf-8")
    assert '".env"' not in source
    assert "GITHUB_TOKEN" not in source
    assert "hashlib.sha256" in source
    assert "commit_file_batch" in source
    assert "apply: bool = False" in source


def test_remote_workflow_uses_locked_private_runtime_runner():
    workflow = (ROOT / ".github" / "workflows" / "radar.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "schedule:" in workflow
    assert "17 */8 * * *" in workflow
    assert 'GROQ_FREE_TIER_ENABLED: "true"' in workflow
    assert "RADAR_RUNTIME_REPOSITORY: ${{ secrets.RADAR_RUNTIME_REPOSITORY }}" in workflow
    assert "RADAR_RUNTIME_TOKEN: ${{ secrets.RADAR_RUNTIME_TOKEN }}" in workflow
    assert "run: python scripts/runtime_remote_run.py" in workflow
    assert 'OLLAMA_ENABLED: "false"' in workflow
    assert "GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}" in workflow
    assert "CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}" in workflow



def test_pwa_publish_runs_after_ui_changes_and_successful_crawler_only():
    workflow = (ROOT / ".github" / "workflows" / "publish-pwa.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "workflow_run:" in workflow
    assert 'workflows: ["Radar de Conciertos (Cada 8h + PWA Android)"]' in workflow
    assert "branches: [main]" in workflow
    assert "github.event.workflow_run.conclusion == 'success'" in workflow
    assert "github.event_name == 'push'" in workflow
    assert '      - "web/**"' in workflow
    assert "actions/configure-pages@v6" in workflow
    assert "actions/deploy-pages@v5" in workflow
    assert "actions/upload-pages-artifact@v5" in workflow



def test_pwa_v8_uses_consistent_rounded_dark_selects_and_motion():
    css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
    assert "appearance: none;" in css
    assert "background-image: url(\"data:image/svg+xml" in css
    assert "select option" in css
    assert "background: #17251c;" in css
    assert "@keyframes card-enter" in css
    assert "@keyframes radar-pulse" in css
    assert "@keyframes sheet-in" in css
    assert "prefers-reduced-motion: reduce" in css


def test_pwa_brand_icon_stays_in_deep_forest_green():
    icon = (ROOT / "web" / "icon.svg").read_text(encoding="utf-8")
    manifest = (ROOT / "web" / "manifest.webmanifest").read_text(encoding="utf-8")
    assert "#0c1511" in icon
    assert "#b7e4a0" in icon
    assert "./icon.svg" in manifest


def test_custom_select_controls_keep_native_filter_state_and_accessible_listbox():
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
    assert "function enhanceSelectControls()" in app
    assert 'native.dispatchEvent(new Event("change", { bubbles: true }))' in app
    assert 'setAttribute("role", "listbox")' in app
    assert 'setAttribute("aria-expanded", "false")' in app
    assert 'event.key === "Escape"' in app
    assert ".select-options" in css
    assert ".select-option[aria-selected=\"true\"]" in css
    assert ".native-select-source" in css


def test_pwa_v14_cache_invalidates_custom_select_assets():
    worker = (ROOT / "web" / "sw.js").read_text(encoding="utf-8")
    assert 'const CACHE_NAME = "radar-conciertos-v16"' in worker


def test_web_push_service_worker_displays_and_opens_push_notifications():
    worker = (ROOT / "web" / "sw.js").read_text(encoding="utf-8")
    assert 'self.addEventListener("push"' in worker
    assert "showNotification(title, options)" in worker
    assert 'self.addEventListener("notificationclick"' in worker
    assert "clients.openWindow(target.href)" in worker


def test_push_frontend_uses_public_config_and_per_device_preferences():
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert "window.RADAR_PUSH_PUBLIC_KEY" in app
    assert 'id="push-enable"' in html
    assert 'id="push-disable"' in html
    assert 'id="push-mode"' in html
    assert 'body: JSON.stringify({ subscription: subscription.toJSON()' in app
    assert 'src="./push-config.js"' in html


def test_push_preferences_follow_favorite_changes():
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "function syncPushFavoritePreferences()" in app
    assert "syncPushFavoritePreferences();" in app
    assert 'band_ids: [...favorites.bands]' in app


def test_push_worker_requires_auth_for_subscription_listing_and_restricts_origins():
    worker = (ROOT / "cloudflare" / "push-worker" / "src" / "index.js").read_text(encoding="utf-8")
    assert 'if (!authorized(request, env))' in worker
    assert 'ALLOWED_ORIGINS' in worker
    assert 'ON CONFLICT(endpoint_hash) DO UPDATE' in worker
    assert 'DELETE FROM subscriptions WHERE endpoint_hash = ?' in worker


def test_select_filters_use_change_events_for_mobile_compatibility():
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert 'document.getElementById("search-input").addEventListener("input", renderEvents)' in app
    for control in ("region-filter", "status-filter", "sort-filter"):
        assert f'document.getElementById("{control}").addEventListener("change", renderEvents)' in app
    assert 'document.getElementById("history-search-input").addEventListener("input", renderHistory)' in app
    for control in ("history-band-filter", "history-country-filter"):
        assert f'document.getElementById("{control}").addEventListener("change", renderHistory)' in app
