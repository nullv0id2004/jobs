"""Environment + YAML config loading. Single import point for all settings."""

from __future__ import annotations

import os
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[2]  # backend/
REPO_ROOT = BACKEND_ROOT.parent
CONFIG_DIR = BACKEND_ROOT / "config"
MIGRATIONS_DIR = BACKEND_ROOT / "migrations"

load_dotenv(REPO_ROOT / ".env")
load_dotenv(BACKEND_ROOT / ".env")


class ConfigError(RuntimeError):
    pass


def env(name: str, default: str | None = None, required: bool = False) -> str | None:
    value = os.environ.get(name, default)
    if required and not value:
        raise ConfigError(f"Missing required environment variable: {name}")
    return value


def database_url() -> str:
    url = env("DATABASE_URL", required=True)
    assert url is not None
    return url


def llm_model() -> str:
    # Blueprint §4 names Claude Sonnet; deployment runs on an OpenAI key at the
    # owner's request, so the equivalent mid tier is the default here.
    return env("LLM_MODEL", "gpt-5-mini") or "gpt-5-mini"


def embedding_model() -> str:
    return env("EMBEDDING_MODEL", "voyage-3") or "voyage-3"


EMBEDDING_DIM = 1024


@cache
def load_yaml(name: str) -> dict[str, Any]:
    path = CONFIG_DIR / name
    if not path.exists():
        raise ConfigError(f"Missing config file: {path}")
    with open(path) as f:
        return yaml.safe_load(f)


def seniority_config() -> dict[str, Any]:
    return load_yaml("seniority.yaml")


def function_families_config() -> dict[str, Any]:
    return load_yaml("function_families.yaml")


def matching_config() -> dict[str, Any]:
    return load_yaml("matching.yaml")


def companies_seed() -> list[dict[str, Any]]:
    return load_yaml("companies_seed.yaml")["companies"]
