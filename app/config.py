"""Central app configuration loaded from environment variables."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data" / "twiggy_genie_v1"

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'twiggy.db'}").strip().strip('"').strip("'")
# Handle accidentally pasted "psql 'postgresql://...'" from Neon dashboard
if DATABASE_URL.lower().startswith("psql "):
    DATABASE_URL = DATABASE_URL[5:].strip().strip('"').strip("'")
# Render/Heroku sometimes emit postgres:// which SQLAlchemy 2.x expects as postgresql+psycopg://
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://") and "+psycopg" not in DATABASE_URL:
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

APP_SECRET = os.getenv("APP_SECRET", "dev-only-secret-change-in-prod")
TOKEN_TTL_DAYS = int(os.getenv("TOKEN_TTL_DAYS", "30"))
CONFIRMATION_TTL_SECONDS = int(os.getenv("CONFIRMATION_TTL_SECONDS", "600"))
HIGH_VALUE_THRESHOLD = int(os.getenv("HIGH_VALUE_THRESHOLD", "2000"))
SIM_STEP_SECONDS = int(os.getenv("SIM_STEP_SECONDS", "15"))

# City centers used as default delivery coordinates when a user signs up or uses /api/eval/token
CITY_CENTERS: dict[str, tuple[float, float, str]] = {
    "Bengaluru": (12.9716, 77.5946, "MG Road, Bengaluru"),
    "Mumbai": (19.0760, 72.8777, "Bandra West, Mumbai"),
    "Delhi": (28.6139, 77.2090, "Connaught Place, Delhi"),
    "Hyderabad": (17.3850, 78.4867, "Banjara Hills, Hyderabad"),
    "Chennai": (13.0827, 80.2707, "T. Nagar, Chennai"),
    "Pune": (18.5204, 73.8567, "Koregaon Park, Pune"),
}

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").strip().lower()

# OpenAI-compatible endpoints keep agent code identical across Gemini, Groq, and OpenAI
PROVIDER_DEFAULTS = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "api_key_env": "GEMINI_API_KEY",
        "model_env": "GEMINI_MODEL",
        "default_model": "gemini-3.5-flash-lite",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY",
        "model_env": "GROQ_MODEL",
        "default_model": "llama-3.3-70b-versatile",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "model_env": "OPENAI_MODEL",
        "default_model": "gpt-4o-mini",
    },
}


def get_llm_settings() -> dict[str, str]:
    """Return active LLM base_url, api_key, model, and provider name."""
    provider = LLM_PROVIDER if LLM_PROVIDER in PROVIDER_DEFAULTS else "gemini"
    cfg = PROVIDER_DEFAULTS[provider]
    return {
        "provider": provider,
        "base_url": cfg["base_url"],
        "api_key": os.getenv(cfg["api_key_env"], "").strip(),
        "model": os.getenv(cfg["model_env"], cfg["default_model"]).strip(),
    }
