"""
Gestor de cuotas y cadencias (state.json):
- Impone topes duros en código para NO superar nunca los planes gratuitos
  (ej. JamBase 1.000/mes para evitar cobro de 0,05 $/llamada extra).
- Controla cuándo toca revisar cada banda/fuente según su prioridad (8h / 24h / 48h).
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# Topes duros conservadores por debajo del límite oficial gratuito
DAILY_LIMITS = {
    # Groq Free organization limit is 100 requests/day; reserve 20 for manual tests
    # and other projects sharing the same organization.
    "groq": 80,
    # Conservative local caps for explicitly enabled free-tier AI providers.
    "gemini": 80,
    "cloudflare": 80,
    "ticketmaster": 4500,   # Límite oficial: 5.000/día
    "youtube_units": 9500,  # Límite oficial: 10.000 unidades/día
    "youtube_search": 90,   # Límite oficial: 100 search.list/día
    "tinyfetch": 900,       # Límite oficial: 1.000 URLs/día
    "resend": 95,           # Límite oficial: 100 correos/día
    "tinyfetch": 50,         # Conservative project cap; provider free allowance varies.
    "setlistfm": 50,         # Conservative project cap for weekly historical enrichment.
}

MONTHLY_LIMITS = {
    "jambase": 950,         # Límite oficial: 1.000/mes (¡cobra 0,05 $/extra!)
    "tavily": 950,          # Límite oficial: 1.000 créditos/mes
    "serpapi": 240,         # Límite oficial: 250 búsquedas/mes
}

# Google resets these quotas at midnight Pacific; Cloudflare and Ticketmaster use UTC.
DAILY_RESET_TIMEZONES = {
    "gemini": "America/Los_Angeles",
    "youtube_units": "America/Los_Angeles",
    "youtube_search": "America/Los_Angeles",
}


class QuotaManager:
    """Administra contadores diarios/mensuales y marcas de tiempo en state.json."""

    def __init__(self, state: dict):
        self.state = state
        self._ensure_structure()
        self._reset_if_needed()

    def _ensure_structure(self) -> None:
        self.state.setdefault("page_hashes", {})
        self.state.setdefault("last_checked", {})
        quotas = self.state.setdefault("quotas", {})
        quotas.setdefault("daily_reset_date", None)  # Legacy UTC marker retained for compatibility.
        quotas.setdefault("daily_reset_dates", {})
        quotas.setdefault("monthly_reset_month", None)
        daily = quotas.setdefault("daily_counts", {})
        for k in DAILY_LIMITS:
            daily.setdefault(k, 0)
        monthly = quotas.setdefault("monthly_counts", {})
        for k in MONTHLY_LIMITS:
            monthly.setdefault(k, 0)

    def _reset_if_needed(self, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)
        today_str = now.strftime("%Y-%m-%d")
        month_str = now.strftime("%Y-%m")
        quotas = self.state["quotas"]
        reset_dates = quotas.setdefault("daily_reset_dates", {})

        # Migrate legacy counters without clearing them: a code update must never
        # grant a second quota window or erase already-recorded usage.
        for service in DAILY_LIMITS:
            timezone_name = DAILY_RESET_TIMEZONES.get(service, "UTC")
            local_date = now.astimezone(ZoneInfo(timezone_name)).strftime("%Y-%m-%d")
            previous_date = reset_dates.get(service)
            if previous_date is None:
                reset_dates[service] = local_date
            elif previous_date != local_date:
                quotas["daily_counts"][service] = 0
                reset_dates[service] = local_date

        # Keep the old marker for compatibility with existing status consumers.
        quotas["daily_reset_date"] = today_str

        if quotas.get("monthly_reset_month") != month_str:
            quotas["monthly_reset_month"] = month_str
            for k in MONTHLY_LIMITS:
                quotas["monthly_counts"][k] = 0

    def can_use(self, service: str, amount: int = 1) -> bool:
        """Devuelve True si queda cuota disponible sin riesgo de cobro o bloqueo."""
        quotas = self.state["quotas"]
        if service in DAILY_LIMITS:
            used = quotas["daily_counts"].get(service, 0)
            return (used + amount) <= DAILY_LIMITS[service]
        if service in MONTHLY_LIMITS:
            used = quotas["monthly_counts"].get(service, 0)
            return (used + amount) <= MONTHLY_LIMITS[service]
        # Fail closed: an unregistered/metered provider must never be treated as unlimited.
        return False

    def record_usage(self, service: str, amount: int = 1) -> None:
        """Suma el consumo al contador correspondiente."""
        quotas = self.state["quotas"]
        if service in DAILY_LIMITS:
            quotas["daily_counts"][service] = quotas["daily_counts"].get(service, 0) + amount
        elif service in MONTHLY_LIMITS:
            quotas["monthly_counts"][service] = quotas["monthly_counts"].get(service, 0) + amount

    def get_summary(self) -> dict:
        """Devuelve un resumen legible del consumo actual frente a los límites."""
        quotas = self.state["quotas"]
        return {
            "daily": {
                k: f"{quotas['daily_counts'].get(k, 0)}/{limit}"
                for k, limit in DAILY_LIMITS.items()
            },
            "monthly": {
                k: f"{quotas['monthly_counts'].get(k, 0)}/{limit}"
                for k, limit in MONTHLY_LIMITS.items()
            },
        }

    def is_due_for_check(self, entity_id: str, source_name: str, interval_hours: int) -> bool:
        """Comprueba si ya han pasado interval_hours desde la última revisión."""
        entity_checks = self.state["last_checked"].get(entity_id, {})
        last_iso = entity_checks.get(source_name)
        if not last_iso:
            return True
        try:
            last_dt = datetime.fromisoformat(last_iso.replace("Z", "+00:00"))
            elapsed_hours = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600.0
            # Pequeño margen de 15 min (0.25h) para que el cron de 8h no se salte una pasada
            return elapsed_hours >= max(0.0, interval_hours - 0.25)
        except Exception:
            return True

    def mark_checked(self, entity_id: str, source_name: str) -> None:
        """Guarda la fecha/hora actual de revisión para entity_id y source_name."""
        entity_checks = self.state["last_checked"].setdefault(entity_id, {})
        # Sub-second precision lets _run_source distinguish a fresh acknowledgement
        # from a previous check that happened in the same wall-clock second.
        entity_checks[source_name] = datetime.now(timezone.utc).isoformat()
