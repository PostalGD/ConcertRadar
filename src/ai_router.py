"""
Cost-controlled concert extraction router.

Text extraction order:
1. Local Ollama.
2. Opt-in Gemini API Free Tier.
3. Opt-in Cloudflare Workers AI Free allocation.
4. Groq Free as a last resort.

Paid-risk providers remain disabled. Cloud providers are guarded by explicit opt-ins
and conservative persisted daily caps; local inference remains the first choice.
"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Any

import requests

ZERO_COST_MODE = True  # Hard stop for paid-risk providers; free tiers require explicit opt-in.
GROQ_FREE_TIER_ENABLED = os.getenv("GROQ_FREE_TIER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_MIN_REQUEST_INTERVAL_SECONDS = 10.0  # 6 RPM; keeps worst-case prompt + completion within the 8K TPM ceiling.
GROQ_MAX_INPUT_CHARS = 2500
GROQ_MAX_COMPLETION_TOKENS = 400

# Cloud providers are opt-in and must use accounts explicitly kept on free tiers.
# The local counters are deliberately conservative; provider quotas may be lower.
# The user has explicitly approved Gemini Free as a fallback. It is enabled by
# default only when a key is present; an explicit false in .env still disables it.
GEMINI_FREE_TIER_ENABLED = os.getenv(
    "GEMINI_FREE_TIER_ENABLED", "false"
).strip().lower() in {"1", "true", "yes", "on"}
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_MIN_REQUEST_INTERVAL_SECONDS = 4.0
GEMINI_MAX_INPUT_CHARS = 6000
GEMINI_MAX_COMPLETION_TOKENS = 700

# Cloudflare is opt-in: credentials alone never activate network usage.
CLOUDFLARE_FREE_TIER_ENABLED = os.getenv(
    "CLOUDFLARE_FREE_TIER_ENABLED", "false"
).strip().lower() in {"1", "true", "yes", "on"}
CLOUDFLARE_MODEL = "@cf/zai-org/glm-4.7-flash"
CLOUDFLARE_MIN_REQUEST_INTERVAL_SECONDS = 0.5
CLOUDFLARE_MAX_INPUT_CHARS = 6000
CLOUDFLARE_MAX_COMPLETION_TOKENS = 1200

OLLAMA_ENABLED = os.getenv("OLLAMA_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}


def _env_flag(name: str, import_time_default: bool) -> bool:
    """Read flags at call time because .env is loaded inside run_radar()."""
    raw = os.getenv(name)
    if raw is None:
        return import_time_default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _ollama_enabled() -> bool:
    return _env_flag("OLLAMA_ENABLED", OLLAMA_ENABLED)


def _gemini_free_tier_enabled() -> bool:
    return _env_flag("GEMINI_FREE_TIER_ENABLED", GEMINI_FREE_TIER_ENABLED)


def _cloudflare_free_tier_enabled() -> bool:
    return _env_flag("CLOUDFLARE_FREE_TIER_ENABLED", CLOUDFLARE_FREE_TIER_ENABLED)


def _groq_free_tier_enabled() -> bool:
    return _env_flag("GROQ_FREE_TIER_ENABLED", GROQ_FREE_TIER_ENABLED)


def _ollama_base_url() -> str:
    return os.getenv("OLLAMA_BASE_URL", OLLAMA_BASE_URL).rstrip("/")


def _ollama_model() -> str:
    return os.getenv("OLLAMA_MODEL", OLLAMA_MODEL)


def _ollama_int_setting(name: str, default: int) -> int:
    """Read .env-backed numeric settings at call time; reject unsafe values."""
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(1, min(value, 32768))


def _ollama_float_setting(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(1.0, min(value, 900.0))


def _gemini_model() -> str:
    return os.getenv("GEMINI_MODEL", GEMINI_MODEL)


def _gemini_response_schema() -> dict[str, Any]:
    """Translate the shared JSON Schema into Gemini's supported nullable schema subset."""
    schema = json.loads(json.dumps(OLLAMA_EVENT_SCHEMA))
    for prop in schema.get("items", {}).get("properties", {}).values():
        prop_type = prop.get("type")
        if isinstance(prop_type, list) and "null" in prop_type:
            non_null = [item for item in prop_type if item != "null"]
            if len(non_null) == 1:
                prop["type"] = non_null[0]
                prop["nullable"] = True
        prop.pop("additionalProperties", None)
    schema.get("items", {}).pop("additionalProperties", None)
    return schema
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
OLLAMA_MAX_INPUT_CHARS = int(os.getenv("OLLAMA_MAX_INPUT_CHARS", "6000"))
OLLAMA_MAX_COMPLETION_TOKENS = int(os.getenv("OLLAMA_MAX_COMPLETION_TOKENS", "4096"))
OLLAMA_RETRY_COMPLETION_TOKENS = int(os.getenv("OLLAMA_RETRY_COMPLETION_TOKENS", "8192"))
OLLAMA_CONTEXT_TOKENS = int(os.getenv("OLLAMA_CONTEXT_TOKENS", "8192"))
OLLAMA_PROBE_TIMEOUT_SECONDS = 1.5
OLLAMA_FALLBACK_MODELS = ("qwen3:4b-instruct",)
OLLAMA_REQUEST_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_REQUEST_TIMEOUT_SECONDS", "45"))
OLLAMA_FAILURE_COOLDOWN_SECONDS = 60

SYSTEM_PROMPT = (
    "Eres un extractor de conciertos. Analiza el contenido y devuelve "
    "ÚNICAMENTE un array JSON (sin markdown ni texto extra). "
    "Extrae conciertos reales de la banda objetivo, tanto pasados como futuros: "
    "incluye actuaciones históricas documentadas y conciertos futuros anunciados. "
    "No confundas la fecha de publicación con la fecha del concierto. "
    "Excluye noticias sobre merchandising, venta o envío de productos, anuncios de "
    "merchandising de un concierto pasado, crónicas sin datos verificables de una actuación "
    "y menciones incidentales que no demuestren que la banda actuó o actuará en ese evento. "
    "No inventes fechas, ciudades ni salas; si el texto no aporta evidencia suficiente, devuelve []. "
    "IDENTIDAD DEL ARTISTA: extrae únicamente actuaciones del artista objetivo indicado en el mensaje del usuario. "
    "No confundas artistas distintos por compartir palabras, fragmentos del nombre, género, cartel o resultados de búsqueda. "
    "Por ejemplo, Westside Boogie y A Boogie wit da Hoodie son artistas diferentes: una mención de uno nunca debe atribuirse al otro. "
    "Si el contenido identifica explícitamente a otro artista y no demuestra que el objetivo también actúa, excluye ese evento. "
    "No conviertas el nombre del artista objetivo en evidencia; raw_evidence debe reflejar la frase real que vincula al objetivo con la actuación. "
    "Cada objeto debe tener exactamente estas claves:\n"
    "- date_local: 'YYYY-MM-DD' (obligatorio)\n"
    "- time_local: 'HH:MM' o null\n"
    "- timezone: ej. 'Europe/Madrid' o null\n"
    "- venue: nombre de la sala/festival o null\n"
    "- venue_address: dirección postal de la sala si aparece o null\n"
    "- city: ciudad (obligatorio)\n"
    "- country_code: código ISO de 2 letras (ej. 'ES', 'DE', 'US') o null\n"
    "- status: 'announced' | 'cancelled' | 'postponed'\n"
    "- price_min: número (precio mínimo de entrada) o null\n"
    "- price_max: número (precio máximo de entrada) o null\n"
    "- currency: código ISO de moneda (ej. 'EUR', 'USD', 'GBP') o null\n"
    "- ticket_url: URL de entradas o null\n"
    "- confidence: número entre 0.0 y 1.0\n"
    "- raw_evidence: fragmento breve (máx. 160 caracteres) que demuestra la actuación\n"
)


# Ollama's JSON mode (format="json") guarantees a JSON object, not a JSON array.
# Structured outputs accept a JSON Schema and constrain the root to the array
# consumed by _parse_json_array, preventing {} from being treated as a provider result.
OLLAMA_EVENT_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "date_local": {"type": "string"},
            "time_local": {"type": ["string", "null"]},
            "timezone": {"type": ["string", "null"]},
            "venue": {"type": ["string", "null"]},
            "venue_address": {"type": ["string", "null"]},
            "city": {"type": "string"},
            "country_code": {"type": ["string", "null"]},
            "status": {"type": "string", "enum": ["announced", "cancelled", "postponed"]},
            "price_min": {"type": ["number", "null"]},
            "price_max": {"type": ["number", "null"]},
            "currency": {"type": ["string", "null"]},
            "ticket_url": {"type": ["string", "null"]},
            "confidence": {"type": "number"},
            "raw_evidence": {"type": "string"},
        },
        "required": [
            "date_local", "time_local", "timezone", "venue", "venue_address",
            "city", "country_code", "status", "price_min", "price_max",
            "currency", "ticket_url", "confidence", "raw_evidence",
        ],
        "additionalProperties": False,
    },
}


def _parse_json_array(raw_text: str) -> tuple[list[dict[str, Any]], bool]:
    """Parse a model response and distinguish valid empty results from malformed JSON."""
    if not raw_text:
        return [], False
    cleaned = raw_text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    candidates = [cleaned]
    match = re.search(r"\[.*\]", cleaned, flags=re.DOTALL)
    if match and match.group(0) != cleaned:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, list) and all(isinstance(item, dict) for item in data):
            return data, True
    return [], False


def _extract_json_array(raw_text: str) -> list[dict[str, Any]]:
    """Extrae una lista JSON aunque el modelo la haya envuelto en markdown."""
    events, valid = _parse_json_array(raw_text)
    return events if valid else []


_DATE_SIGNAL_RE = re.compile(
    r"\b20\d{2}\b|\b\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?\b|"
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\s+\d{1,2}\b|\b\d{1,2}\s+(?:jan(?:uary)?|feb(?:ruary)?|"
    r"mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)|\d{1,2}月\d{1,2}日|\d{1,2}월\d{1,2}일",
    re.IGNORECASE,
)
_EVENT_SIGNAL_RE = re.compile(
    r"tour|concert|show|live|ticket|festival|公演|コンサート|ライブ|투어|공연|콘서트|"
    r"konzert|tournée|concierto|gira|entradas",
    re.IGNORECASE,
)


def _select_relevant_text(raw_text: str, max_chars: int) -> str:
    """Sample date-bearing passages across a long page instead of truncating at its beginning."""
    if len(raw_text) <= max_chars:
        return raw_text

    matches = list(_DATE_SIGNAL_RE.finditer(raw_text))
    if matches:
        # Dates carry stronger evidence than generic tour words. Sample across the
        # whole page so a long tour table does not lose its later dates.
        windows = [
            (max(0, match.start() - 180), min(len(raw_text), match.end() + 320))
            for match in matches[:160]
        ]
    else:
        windows = [
            (max(0, match.start() - 220), min(len(raw_text), match.end() + 420))
            for match in list(_EVENT_SIGNAL_RE.finditer(raw_text))[:40]
        ]

    if not windows:
        half = max_chars // 2
        return raw_text[:half] + "\n[...contenido intermedio omitido...]\n" + raw_text[-half:]

    intro = raw_text[:min(250, max_chars // 16)]
    budget = max_chars - len(intro) - 80
    slot_count = max(1, budget // 520)
    if len(windows) > slot_count:
        if slot_count == 1:
            selected_windows = [windows[0]]
        else:
            indices = {
                round(index * (len(windows) - 1) / (slot_count - 1))
                for index in range(slot_count)
            }
            selected_windows = [windows[index] for index in sorted(indices)]
    else:
        selected_windows = windows

    parts = [intro]
    used = len(intro)
    for window_start, window_end in selected_windows:
        snippet = raw_text[window_start:window_end]
        separator = "\n[...fragmento de evento...]\n"
        if used + len(separator) + len(snippet) > max_chars - 80:
            continue
        parts.extend((separator, snippet))
        used += len(separator) + len(snippet)

    result = "".join(parts)
    tail = raw_text[-min(300, max(0, max_chars - len(result) - 40)):]
    if tail:
        result += "\n[...final de página...]\n" + tail
    return result[:max_chars]

class FreeAIRouter:
    """Ejecuta extracción de conciertos probando proveedores gratuitos en cascada."""

    def __init__(self, timeout: int = 25, quota_manager=None, persist_quota=None):
        self.timeout = timeout
        self.quota_manager = quota_manager
        self.persist_quota = persist_quota
        self._last_groq_request_at: float | None = None
        self._last_gemini_request_at: float | None = None
        self._last_cloudflare_request_at: float | None = None
        self._gemini_cooldown_until = 0.0
        self._cloudflare_cooldown_until = 0.0
        self._ollama_probe_at: float | None = None
        self._ollama_is_available = False
        self._ollama_installed_models: set[str] = set()
        self._ollama_working_model: str | None = None
        self._ollama_cooldown_until = 0.0
        self._diagnostics = {
            "attempts": 0,
            "valid_responses": 0,
            "empty_responses": 0,
            "provider_failures": 0,
            "providers": {},
            "provider_calls": {},
            "provider_readiness": {},
            "last_provider": None,
            "last_error": None,
            "last_errors": {},
            "provider_errors": {},
            "last_ollama_error": None,
            "last_groq_error": None,
            "last_gemini_error": None,
            "last_cloudflare_error": None,
        }

    def _record_provider_error(self, provider: str, reason: str) -> None:
        """Keep a short, secret-free explanation of the latest provider failure."""
        safe_reason = str(reason).replace("\n", " ")[:200]
        # Keep the first failure in the cascade: later unavailable fallback
        # providers must not hide the actionable local Ollama error.
        if not self._diagnostics.get("last_error"):
            self._diagnostics["last_error"] = f"{provider}: {safe_reason}"
        self._diagnostics["last_errors"][provider] = safe_reason
        errors = self._diagnostics["provider_errors"]
        errors[provider] = errors.get(provider, 0) + 1

    def get_diagnostics(self) -> dict[str, Any]:
        """Return a JSON-safe snapshot of extraction activity for crawler health."""
        return {
            **self._diagnostics,
            "providers": dict(self._diagnostics["providers"]),
            "provider_calls": dict(self._diagnostics["provider_calls"]),
            "provider_readiness": dict(self._diagnostics["provider_readiness"]),
            "last_errors": dict(self._diagnostics["last_errors"]),
            "provider_errors": dict(self._diagnostics["provider_errors"]),
        }

    def _ollama_available(self) -> bool:
        """Probe local Ollama at most once per 30 seconds; fail closed on errors."""
        if not _ollama_enabled():
            return False

        import time

        now = time.monotonic()
        if now < self._ollama_cooldown_until:
            return False
        if self._ollama_probe_at is not None and now - self._ollama_probe_at < 30:
            return self._ollama_is_available

        self._ollama_probe_at = now
        try:
            response = requests.get(
                f"{_ollama_base_url()}/api/tags",
                timeout=OLLAMA_PROBE_TIMEOUT_SECONDS,
            )
            self._ollama_is_available = response.status_code == 200
            if self._ollama_is_available:
                try:
                    model_rows = response.json().get("models") or []
                    self._ollama_installed_models = {
                        str(row.get("name") or row.get("model") or "").strip()
                        for row in model_rows if isinstance(row, dict)
                    }
                except (ValueError, TypeError, AttributeError):
                    self._ollama_installed_models = set()
        except requests.RequestException as exc:
            self._ollama_is_available = False
            self._diagnostics["last_ollama_error"] = f"{type(exc).__name__}: {exc}"
        if not self._ollama_is_available and self._diagnostics.get("last_ollama_error") is None:
            self._diagnostics["last_ollama_error"] = f"availability probe returned HTTP {response.status_code}"
        return self._ollama_is_available

    @property
    def text_extraction_available(self) -> bool:
        """True when at least one explicitly enabled, quota-eligible provider is available."""
        groq_available = (
            _groq_free_tier_enabled()
            and bool(os.getenv("GROQ_API_KEY"))
            and self.quota_manager is not None
            and self.quota_manager.can_use("groq")
        )
        gemini_available = (
            _gemini_free_tier_enabled()
            and bool(os.getenv("GEMINI_API_KEY"))
            and self.quota_manager is not None
            and self.quota_manager.can_use("gemini")
        )
        cloudflare_available = (
            _cloudflare_free_tier_enabled()
            and bool(os.getenv("CLOUDFLARE_ACCOUNT_ID"))
            and bool(os.getenv("CLOUDFLARE_API_TOKEN"))
            and self.quota_manager is not None
            and self.quota_manager.can_use("cloudflare")
        )
        return groq_available or gemini_available or cloudflare_available or self._ollama_available()

    def extract_events_from_text(
        self,
        band_name: str,
        raw_text: str,
        exclude_keywords: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """
        Extrae conciertos desde texto sucio (HTML, RSS, resultados de búsqueda).
        Devuelve (lista_de_eventos, nombre_del_proveedor_usado).
        """
        if not raw_text or not raw_text.strip():
            return [], None
        self._diagnostics["attempts"] += 1
        # The top-level error should describe this attempt, not a stale earlier page.
        self._diagnostics["last_error"] = None
        if not self.text_extraction_available:
            self._diagnostics["provider_failures"] += 1
            self._record_provider_error("router", "no eligible text extraction provider is available")
            return [], None

        excludes = ", ".join(exclude_keywords or []) or "ninguna"
        selected_text = _select_relevant_text(raw_text, OLLAMA_MAX_INPUT_CHARS)
        self._diagnostics["input_chars_total"] = self._diagnostics.get("input_chars_total", 0) + len(raw_text)
        self._diagnostics["input_chars_sent"] = self._diagnostics.get("input_chars_sent", 0) + len(selected_text)
        if len(raw_text) > len(selected_text):
            self._diagnostics["inputs_compacted"] = self._diagnostics.get("inputs_compacted", 0) + 1
        user_prompt = (
            f"Banda objetivo: {band_name}\n"
            f"Ignorar si pertenece a bandas homónimas: {excludes}\n\n"
            f"Contenido a analizar:\n{selected_text}"
        )

        # Local inference first, then explicitly enabled and quota-eligible free tiers.
        # Never call a cloud provider merely to discover that its local quota is exhausted.
        providers = []
        if _ollama_enabled():
            providers.append(("ollama-qwen3-4b", self._call_ollama_text))
        import time
        if _gemini_free_tier_enabled() and os.getenv("GEMINI_API_KEY") and self.quota_manager is not None and self.quota_manager.can_use("gemini") and time.monotonic() >= self._gemini_cooldown_until:
            providers.append(("gemini-flash-lite", self._call_gemini_text))
        if _cloudflare_free_tier_enabled() and os.getenv("CLOUDFLARE_ACCOUNT_ID") and os.getenv("CLOUDFLARE_API_TOKEN") and self.quota_manager is not None and self.quota_manager.can_use("cloudflare") and time.monotonic() >= self._cloudflare_cooldown_until:
            providers.append(("cloudflare-glm-4.7-flash", self._call_cloudflare_text))
        if (
            _groq_free_tier_enabled()
            and os.getenv("GROQ_API_KEY")
            and self.quota_manager is not None
            and self.quota_manager.can_use("groq")
        ):
            providers.append(("groq-gpt-oss", self._call_groq_text))

        gemini_key_present = bool(os.getenv("GEMINI_API_KEY", "").strip())
        gemini_enabled = _gemini_free_tier_enabled()
        gemini_quota_available = (
            self.quota_manager is not None and self.quota_manager.can_use("gemini")
        )
        cloudflare_key_present = bool(
            os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
            and os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
        )
        cloudflare_enabled = _cloudflare_free_tier_enabled()
        cloudflare_quota_available = (
            self.quota_manager is not None and self.quota_manager.can_use("cloudflare")
        )
        groq_key_present = bool(os.getenv("GROQ_API_KEY", "").strip())
        groq_quota_available = (
            self.quota_manager is not None and self.quota_manager.can_use("groq")
        )
        self._diagnostics["provider_readiness"] = {
            "gemini": {
                "enabled": gemini_enabled,
                "key_present": gemini_key_present,
                "quota_available": gemini_quota_available,
                "cooldown_active": time.monotonic() < self._gemini_cooldown_until,
                "selected": any(name == "gemini-flash-lite" for name, _ in providers),
            },
            "cloudflare": {
                "enabled": cloudflare_enabled,
                "credentials_present": cloudflare_key_present,
                "quota_available": cloudflare_quota_available,
                "cooldown_active": time.monotonic() < self._cloudflare_cooldown_until,
                "selected": any(name == "cloudflare-glm-4.7-flash" for name, _ in providers),
                "model": CLOUDFLARE_MODEL,
            },
            "groq": {
                "enabled": _groq_free_tier_enabled(),
                "key_present": groq_key_present,
                "quota_available": groq_quota_available,
                "selected": any(name == "groq-gpt-oss" for name, _ in providers),
            },
            "ollama": {
                "enabled": _ollama_enabled(),
                # This is the last observed probe state; update it again after
                # each provider call because _call_ollama_text performs its own
                # cached availability check before inference.
                "available": self._ollama_is_available,
                "cooldown_active": time.monotonic() < self._ollama_cooldown_until,
                "selected": any(name == "ollama-qwen3-4b" for name, _ in providers),
            },
        }

        for name, fn in providers:
            try:
                self._diagnostics["provider_calls"][name] = (
                    self._diagnostics["provider_calls"].get(name, 0) + 1
                )
                response_text = fn(user_prompt)
                if name == "ollama-qwen3-4b":
                    # _call_ollama_text probes availability internally. Reflect
                    # that post-call state in the diagnostic snapshot rather
                    # than the pre-call value from router construction.
                    self._diagnostics["provider_readiness"]["ollama"]["available"] = (
                        self._ollama_is_available
                    )
                    self._diagnostics["provider_readiness"]["ollama"]["cooldown_active"] = (
                        time.monotonic() < self._ollama_cooldown_until
                    )
                if response_text is not None:
                    events, valid_response = _parse_json_array(response_text)
                    if valid_response:
                        self._diagnostics["providers"][name] = self._diagnostics["providers"].get(name, 0) + 1
                        self._diagnostics["last_provider"] = name
                        if events:
                            self._diagnostics["valid_responses"] += 1
                            return events, name
                        self._diagnostics["empty_responses"] += 1
                        # A valid empty result on a long page may mean the model
                        # missed a tour table in the compacted text. Re-scan two
                        # complementary raw-text windows locally before accepting
                        # "no events". This costs no network requests or cloud quota.
                        if name == "ollama-qwen3-4b" and len(raw_text) > OLLAMA_MAX_INPUT_CHARS:
                            followup_limit = _ollama_int_setting(
                                "OLLAMA_MAX_INPUT_CHARS", OLLAMA_MAX_INPUT_CHARS
                            )
                            # One complementary window is enough to recover
                            # a missed date block without multiplying slow local
                            # inference calls on every long page.
                            starts = [max(0, len(raw_text) - followup_limit)]
                            seen = {selected_text}
                            for start in starts:
                                passage = raw_text[start:start + followup_limit]
                                if not passage or passage in seen:
                                    continue
                                seen.add(passage)
                                self._diagnostics["followup_passes"] = (
                                    self._diagnostics.get("followup_passes", 0) + 1
                                )
                                followup_prompt = (
                                    f"Banda objetivo: {band_name}\\n"
                                    f"Ignorar si pertenece a bandas homónimas: {excludes}\\n\\n"
                                    "SEGUNDA PASADA: busca fechas concretas de conciertos o festivales "
                                    "anunciados. Revisa cada fecha y ciudad; no devuelvas [] si hay "
                                    "una actuación explícita en este fragmento. No inventes datos.\\n\\n"
                                    f"Fragmento alternativo del contenido (caracteres {start}-{start + len(passage)}):\\n"
                                    f"{passage}"
                                )
                                self._diagnostics["provider_calls"]["ollama-qwen3-4b"] = (
                                    self._diagnostics["provider_calls"].get("ollama-qwen3-4b", 0) + 1
                                )
                                followup_response = self._call_ollama_text(followup_prompt)
                                followup_events, followup_valid = _parse_json_array(
                                    followup_response or ""
                                )
                                if followup_valid and followup_events:
                                    self._diagnostics["valid_responses"] += 1
                                    self._diagnostics["providers"][name] = (
                                        self._diagnostics["providers"].get(name, 0) + 1
                                    )
                                    self._diagnostics["last_provider"] = name
                                    self._diagnostics["followup_events_found"] = (
                                        self._diagnostics.get("followup_events_found", 0)
                                        + len(followup_events)
                                    )
                                    return followup_events, name
                        # An empty extraction is not evidence that no concert exists:
                        # providers can miss dates even when they return valid JSON.
                        # Continue only to providers already selected by explicit opt-in,
                        # credentials, quota and cooldown checks. This keeps the fallback
                        # bounded and avoids probing disabled/exhausted services.
                        current_index = next(
                            (index for index, (provider_name, _provider_fn) in enumerate(providers)
                             if provider_name == name),
                            len(providers) - 1,
                        )
                        remaining_names = {
                            provider_name for provider_name, _provider_fn in providers[current_index + 1:]
                        }
                        # Keep the local-first cost guard: a valid empty Ollama
                        # result alone must not trigger Groq. Gemini/Cloudflare
                        # provide the required cloud second opinion; once the
                        # cloud chain has started, later selected fallbacks may run.
                        should_continue = current_index + 1 < len(providers)
                        if name == "ollama-qwen3-4b":
                            should_continue = bool(
                                remaining_names
                                & {"gemini-flash-lite", "cloudflare-glm-4.7-flash"}
                            )
                        if should_continue:
                            self._diagnostics.setdefault("empty_result_fallbacks", 0)
                            self._diagnostics["empty_result_fallbacks"] += 1
                            continue
                        return [], name
                    # A malformed response is a provider failure, not a valid
                    # "no concerts" result. Continue to the next free provider.
                    self._diagnostics["provider_failures"] += 1
                    self._record_provider_error(name, f"invalid JSON response: {response_text[:120]}")
                else:
                    self._diagnostics["provider_failures"] += 1
                    error_key = {
                        "ollama-qwen3-4b": "last_ollama_error",
                        "gemini-flash-lite": "last_gemini_error",
                        "cloudflare-glm-4.7-flash": "last_cloudflare_error",
                        "groq-gpt-oss": "last_groq_error",
                    }.get(name)
                    reason = self._diagnostics.get(error_key) if error_key else None
                    self._record_provider_error(name, reason or "no response returned")
            except Exception as exc:
                self._diagnostics["provider_failures"] += 1
                self._record_provider_error(name, f"{type(exc).__name__}: {exc}")
                continue

        # Each provider failure was counted in the loop. Exhausting the
        # fallback chain is not an additional provider failure.
        return [], None

    def extract_events_from_poster(
        self,
        band_name: str,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
    ) -> tuple[list[dict[str, Any]], str | None]:
        """
        Lee carteles de gira (OCR multimodal) usando gemini-3.5-flash-lite en plan gratis.
        """
        api_key = os.getenv("GEMINI_API_KEY")
        if (
            not _gemini_free_tier_enabled()
            or not api_key
            or not image_bytes
            or self.quota_manager is None
            or not self.quota_manager.can_use("gemini")
        ):
            return [], None

        import time
        if self._last_gemini_request_at is not None:
            remaining = GEMINI_MIN_REQUEST_INTERVAL_SECONDS - (time.monotonic() - self._last_gemini_request_at)
            if remaining > 0:
                time.sleep(remaining)
        if not self.quota_manager.can_use("gemini"):
            return [], None

        self.quota_manager.record_usage("gemini")
        if self.persist_quota is not None:
            self.persist_quota()
        self._last_gemini_request_at = time.monotonic()

        b64_img = base64.b64encode(image_bytes).decode("ascii")
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{_gemini_model()}:generateContent"
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                f"{SYSTEM_PROMPT}\n\n"
                                f"Extrae las fechas de gira de la banda '{band_name}' en este cartel."
                            )
                        },
                        {"inline_data": {"mime_type": mime_type, "data": b64_img}},
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
                "responseJsonSchema": _gemini_response_schema(),
                "maxOutputTokens": GEMINI_MAX_COMPLETION_TOKENS,
            },
        }
        try:
            resp = requests.post(
                url,
                headers={"x-goog-api-key": api_key},
                json=payload,
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                self._diagnostics["last_gemini_error"] = f"vision HTTP {resp.status_code}: {str(resp.text)[:120]}"
                if resp.status_code in {429, 500, 502, 503, 504}:
                    self._gemini_cooldown_until = time.monotonic() + 300
                return [], None
            data = resp.json()
            candidate = (data.get("candidates") or [{}])[0]
            if candidate.get("finishReason") == "MAX_TOKENS":
                self._diagnostics["last_gemini_error"] = "vision response truncated at max output tokens"
                return [], None
            parts = (candidate.get("content") or {}).get("parts") or []
            text = next((part.get("text") for part in parts if isinstance(part.get("text"), str)), None)
            if text:
                self._diagnostics["last_gemini_error"] = None
                return _extract_json_array(text), "gemini-flash-lite-vision"
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            self._diagnostics["last_gemini_error"] = f"vision {type(exc).__name__}: {str(exc)[:120]}"
            self._gemini_cooldown_until = time.monotonic() + 300
        return [], None

    def transcribe_audio_groq(self, audio_bytes: bytes, filename: str = "clip.mp3") -> str | None:
        """
        Transcribe anuncios en vídeo/short sin subtítulos usando Groq whisper-large-v3-turbo.
        Límites gratis: 10 RPM, 100 RPD, 1.800 s/h y 7.200 s/día.
        """
        api_key = os.getenv("GROQ_API_KEY")
        if ZERO_COST_MODE or not api_key or not audio_bytes:
            return None
        try:
            resp = requests.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": (filename, audio_bytes)},
                data={"model": "whisper-large-v3-turbo"},
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                return resp.json().get("text")
        except Exception:
            pass
        return None

    # --- Implementaciones individuales de proveedores gratis ---

    def _call_ollama_text(self, user_prompt: str) -> str | None:
        """Try the configured local model, then an already-installed compatible fallback."""
        if not _ollama_enabled():
            self._diagnostics["last_ollama_error"] = "Ollama is disabled by configuration"
            return None
        if not self._ollama_available():
            if not self._diagnostics.get("last_ollama_error"):
                self._diagnostics["last_ollama_error"] = "Ollama availability probe failed or is in cooldown"
            return None

        import time

        first_budget = _ollama_int_setting("OLLAMA_MAX_COMPLETION_TOKENS", OLLAMA_MAX_COMPLETION_TOKENS)
        retry_budget = _ollama_int_setting("OLLAMA_RETRY_COMPLETION_TOKENS", OLLAMA_RETRY_COMPLETION_TOKENS)
        context_tokens = _ollama_int_setting("OLLAMA_CONTEXT_TOKENS", OLLAMA_CONTEXT_TOKENS)
        input_limit = _ollama_int_setting("OLLAMA_MAX_INPUT_CHARS", OLLAMA_MAX_INPUT_CHARS)
        request_timeout = _ollama_float_setting("OLLAMA_REQUEST_TIMEOUT_SECONDS", OLLAMA_REQUEST_TIMEOUT_SECONDS)

        configured_model = _ollama_model()
        installed = self._ollama_installed_models
        candidate_models = []
        # Once an installed model has produced valid JSON, prefer it for the
        # remainder of this crawl instead of repeatedly paying the failed-model
        # latency on every page.
        if self._ollama_working_model:
            candidate_models.append(self._ollama_working_model)
        if configured_model not in candidate_models:
            candidate_models.append(configured_model)
        for fallback_model in OLLAMA_FALLBACK_MODELS:
            if fallback_model not in candidate_models and (not installed or fallback_model in installed):
                candidate_models.append(fallback_model)
        if installed:
            candidate_models = [model for model in candidate_models if model in installed]
        if not candidate_models:
            self._diagnostics["last_ollama_error"] = (
                f"none of the configured local models are installed: {configured_model}"
            )
            return None

        last_failure = "no response returned"
        for model_index, model_name in enumerate(candidate_models):
            budgets = [first_budget]
            if retry_budget > first_budget:
                budgets.append(retry_budget)
            for attempt, token_budget in enumerate(budgets, start=1):
                try:
                    response = requests.post(
                        f"{_ollama_base_url()}/api/chat",
                        json={
                            "model": model_name,
                            "messages": [
                                {"role": "system", "content": SYSTEM_PROMPT},
                                {"role": "user", "content": user_prompt[:input_limit]},
                            ],
                            "stream": False,
                            "think": False,
                            "format": OLLAMA_EVENT_SCHEMA,
                            "options": {
                                "temperature": 0.0,
                                "num_predict": token_budget,
                                "num_ctx": context_tokens,
                            },
                            "keep_alive": "30m",
                        },
                        timeout=request_timeout,
                    )
                    if response.status_code != 200:
                        last_failure = f"{model_name}: HTTP {response.status_code}: {response.text[:120]}"
                        break
                    data = response.json()
                    message = data.get("message") or {}
                    content = message.get("content")
                    done_reason = str(data.get("done_reason") or "").lower()
                    valid_json = False
                    if isinstance(content, str) and content.strip():
                        _events, valid_json = _parse_json_array(content)
                        if valid_json and done_reason != "length":
                            self._diagnostics["last_ollama_error"] = None
                            self._diagnostics["ollama_model_used"] = model_name
                            self._ollama_working_model = model_name
                            self._diagnostics["ollama_attempts"] = attempt
                            self._diagnostics["ollama_eval_tokens"] = data.get("eval_count")
                            self._diagnostics["ollama_done_reason"] = done_reason or None
                            return content
                        last_failure = (
                            f"{model_name}: invalid JSON response"
                            if not valid_json else f"{model_name}: generation reached token limit"
                        )
                    elif done_reason == "length":
                        last_failure = f"{model_name}: generation reached token limit before producing content"
                    else:
                        last_failure = f"{model_name}: empty chat content; response keys={list(data)[:8]}"
                    if done_reason == "length" and attempt < len(budgets):
                        self._diagnostics["ollama_retries"] = self._diagnostics.get("ollama_retries", 0) + 1
                        continue
                    break
                except (requests.RequestException, ValueError, TypeError) as exc:
                    last_failure = f"{model_name}: {type(exc).__name__}: {exc}"
                    break
            if model_index + 1 < len(candidate_models):
                self._diagnostics["ollama_model_fallbacks"] = (
                    self._diagnostics.get("ollama_model_fallbacks", 0) + 1
                )
        self._diagnostics["last_ollama_error"] = last_failure
        self._ollama_cooldown_until = time.monotonic() + OLLAMA_FAILURE_COOLDOWN_SECONDS
        self._ollama_probe_at = None
        return None

    def _call_gemini_text(self, user_prompt: str) -> str | None:
        """Use Gemini only when explicitly enabled for a free-tier project."""
        api_key = os.getenv("GEMINI_API_KEY")
        if not _gemini_free_tier_enabled():
            self._diagnostics["last_gemini_error"] = "Gemini free-tier provider is disabled"
            return None
        if not api_key or self.quota_manager is None:
            self._diagnostics["last_gemini_error"] = "GEMINI_API_KEY or quota manager is missing"
            return None
        if not self.quota_manager.can_use("gemini"):
            self._diagnostics["last_gemini_error"] = "local daily free-tier request cap reached"
            return None

        import time
        if self._last_gemini_request_at is not None:
            remaining = GEMINI_MIN_REQUEST_INTERVAL_SECONDS - (time.monotonic() - self._last_gemini_request_at)
            if remaining > 0:
                time.sleep(remaining)
        if not self.quota_manager.can_use("gemini"):
            self._diagnostics["last_gemini_error"] = "local daily free-tier request cap reached while pacing"
            return None

        self.quota_manager.record_usage("gemini")
        if self.persist_quota is not None:
            self.persist_quota()
        self._last_gemini_request_at = time.monotonic()

        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{_gemini_model()}:generateContent"
        )
        payload = {
            "contents": [{"parts": [{"text": f"{SYSTEM_PROMPT}\n\n{user_prompt[:GEMINI_MAX_INPUT_CHARS]}"}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
                "responseJsonSchema": _gemini_response_schema(),
                "maxOutputTokens": GEMINI_MAX_COMPLETION_TOKENS,
            },
        }
        try:
            resp = requests.post(
                url,
                headers={"x-goog-api-key": api_key},
                json=payload,
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                self._diagnostics["last_gemini_error"] = f"HTTP {resp.status_code}: {str(resp.text)[:140]}"
                if resp.status_code in {429, 500, 502, 503, 504}:
                    self._gemini_cooldown_until = time.monotonic() + 300
                return None
            data = resp.json()
            candidate = (data.get("candidates") or [{}])[0]
            if candidate.get("finishReason") == "MAX_TOKENS":
                self._diagnostics["last_gemini_error"] = "response truncated at max output tokens"
                return None
            parts = (candidate.get("content") or {}).get("parts") or []
            content = next((part.get("text") for part in parts if isinstance(part.get("text"), str)), None)
            if content and content.strip():
                self._diagnostics["last_gemini_error"] = None
                return content
            self._diagnostics["last_gemini_error"] = "API returned empty candidate content"
            return None
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            self._diagnostics["last_gemini_error"] = f"{type(exc).__name__}: {str(exc)[:140]}"
            self._gemini_cooldown_until = time.monotonic() + 300
            return None

    def _call_groq_text(self, user_prompt: str) -> str | None:
        api_key = os.getenv("GROQ_API_KEY")
        if not _groq_free_tier_enabled():
            self._diagnostics["last_groq_error"] = "Groq Free is disabled by configuration"
            return None
        if not api_key:
            self._diagnostics["last_groq_error"] = "GROQ_API_KEY is not configured"
            return None
        if self.quota_manager is None:
            self._diagnostics["last_groq_error"] = "quota manager is not configured"
            return None

        # Check quota BEFORE pacing: once the daily budget is exhausted,
        # extraction must fail fast rather than sleeping 15 seconds per item.
        if not self.quota_manager.can_use("groq"):
            self._diagnostics["last_groq_error"] = "daily quota exhausted"
            return None

        import time

        if self._last_groq_request_at is not None:
            elapsed = time.monotonic() - self._last_groq_request_at
            remaining = GROQ_MIN_REQUEST_INTERVAL_SECONDS - elapsed
            if remaining > 0:
                time.sleep(remaining)

        # Re-check after pacing in case another caller consumed the shared quota.
        if not self.quota_manager.can_use("groq"):
            self._diagnostics["last_groq_error"] = "daily quota exhausted while waiting for request pacing"
            return None
        self.quota_manager.record_usage("groq")
        if self.persist_quota is not None:
            self.persist_quota()
        self._last_groq_request_at = time.monotonic()

        try:
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": GROQ_MODEL,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt[:GROQ_MAX_INPUT_CHARS]},
                    ],
                    "temperature": 0.1,
                    "max_completion_tokens": GROQ_MAX_COMPLETION_TOKENS,
                },
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            self._diagnostics["last_groq_error"] = f"{type(exc).__name__}: {exc}"
            return None
        if resp.status_code == 200:
            try:
                content = resp.json()["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                self._diagnostics["last_groq_error"] = f"invalid API response: {type(exc).__name__}"
                return None
            if isinstance(content, str) and content.strip():
                self._diagnostics["last_groq_error"] = None
                return content
            self._diagnostics["last_groq_error"] = "API returned empty message content"
            return None

        # No model fallback on 429: it would spend another organization request.
        response_text = str(getattr(resp, "text", "") or "").replace("\n", " ")[:160]
        self._diagnostics["last_groq_error"] = (
            f"HTTP {resp.status_code}" + (f": {response_text}" if response_text else "")
        )
        return None

    def _call_cloudflare_text(self, user_prompt: str) -> str | None:
        """Use Workers AI with a conservative local cap sized for its free allocation."""
        account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID")
        token = os.getenv("CLOUDFLARE_API_TOKEN")
        if not _cloudflare_free_tier_enabled():
            self._diagnostics["last_cloudflare_error"] = "Cloudflare free-tier provider is disabled"
            return None
        if not account_id or not token or self.quota_manager is None:
            self._diagnostics["last_cloudflare_error"] = "Cloudflare credentials or quota manager are missing"
            return None
        if not self.quota_manager.can_use("cloudflare"):
            self._diagnostics["last_cloudflare_error"] = "local daily free-tier request cap reached"
            return None

        import time
        if self._last_cloudflare_request_at is not None:
            remaining = CLOUDFLARE_MIN_REQUEST_INTERVAL_SECONDS - (time.monotonic() - self._last_cloudflare_request_at)
            if remaining > 0:
                time.sleep(remaining)
        if not self.quota_manager.can_use("cloudflare"):
            self._diagnostics["last_cloudflare_error"] = "local daily free-tier request cap reached while pacing"
            return None

        self.quota_manager.record_usage("cloudflare")
        if self.persist_quota is not None:
            self.persist_quota()
        self._last_cloudflare_request_at = time.monotonic()

        url = (
            f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/"
            f"{CLOUDFLARE_MODEL}"
        )
        try:
            resp = requests.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt[:CLOUDFLARE_MAX_INPUT_CHARS]},
                    ],
                    "temperature": 0.1,
                    "max_completion_tokens": CLOUDFLARE_MAX_COMPLETION_TOKENS,
                    # GLM-4.7-Flash defaults to reasoning mode. Disable it for
                    # deterministic extraction so hidden reasoning cannot consume
                    # the entire bounded completion budget before JSON is emitted.
                    "chat_template_kwargs": {"enable_thinking": False},
                    "stream": False,
                },
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                self._diagnostics["last_cloudflare_error"] = f"HTTP {resp.status_code}: {str(resp.text)[:140]}"
                if resp.status_code in {429, 500, 502, 503, 504}:
                    self._cloudflare_cooldown_until = time.monotonic() + 120
                return None
            data = resp.json()
            result = data.get("result") or {}
            content = result.get("response")
            if not content:
                choices = result.get("choices") or data.get("choices") or []
                if choices:
                    content = (choices[0].get("message") or {}).get("content")
            if isinstance(content, str) and content.strip():
                self._diagnostics["last_cloudflare_error"] = None
                return content
            self._diagnostics["last_cloudflare_error"] = "API returned empty response content"
            return None
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            self._diagnostics["last_cloudflare_error"] = f"{type(exc).__name__}: {str(exc)[:140]}"
            self._cloudflare_cooldown_until = time.monotonic() + 120
            return None

    def _call_mistral_text(self, user_prompt: str) -> str | None:
        # Paid-risk providers remain inaccessible while the zero-cost guard is active.
        if ZERO_COST_MODE:
            return None
        api_key = os.getenv("MISTRAL_API_KEY")
        if not api_key:
            return None
        resp = requests.post(
            "https://api.mistral.ai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": "mistral-small-latest",
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.1,
            },
            timeout=self.timeout,
        )
        if resp.status_code == 200:
            return resp.json()["choices"][0]["message"]["content"]
        return None

    def _call_openrouter_text(self, user_prompt: str) -> str | None:
        # OpenRouter can route to paid models; keep it behind the hard zero-cost guard.
        if ZERO_COST_MODE:
            return None
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            return None
        resp = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": "openrouter/free",
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.1,
            },
            timeout=self.timeout,
        )
        if resp.status_code == 200:
            return resp.json()["choices"][0]["message"]["content"]
        return None
