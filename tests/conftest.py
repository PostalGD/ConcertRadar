import os
import sys
from pathlib import Path

# Clear local .env overrides before test modules import src.ai_router and
# evaluate module-level provider defaults. The autouse fixture below then
# keeps the same isolation for each individual test.
for _name in (
    "OLLAMA_REQUEST_TIMEOUT_SECONDS",
    "OLLAMA_ENABLED",
    "GEMINI_FREE_TIER_ENABLED",
    "CLOUDFLARE_FREE_TIER_ENABLED",
    "GROQ_FREE_TIER_ENABLED",
):
    os.environ.pop(_name, None)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest


@pytest.fixture(autouse=True)
def isolate_provider_flags_from_local_dotenv(monkeypatch):
    """Keep developer .env provider opt-ins from leaking into unit tests.

    Tests control provider availability through module constants or explicit
    monkeypatch.setenv calls; real local credentials/config must not change
    the expected cascade or trigger localhost probes during the suite.
    """
    for name in (
        "OLLAMA_ENABLED",
        "GEMINI_FREE_TIER_ENABLED",
        "CLOUDFLARE_FREE_TIER_ENABLED",
        "GROQ_FREE_TIER_ENABLED",
        "GEMINI_API_KEY",
        "CLOUDFLARE_ACCOUNT_ID",
        "CLOUDFLARE_API_TOKEN",
        "GROQ_API_KEY",
        "OLLAMA_REQUEST_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
