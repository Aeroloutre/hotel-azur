"""Free LLM access through OpenAI-compatible endpoints, with automatic fallback.

Every provider below exposes `/chat/completions` in the OpenAI format and has a
free tier (limits vary, check each console). Providers are tried in the order
given by `AZUR_LLM_PROVIDERS`; one that has no key, hits its quota (429) or
fails is skipped and the next one answers.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import env


class LLMUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    key_env: str
    model_env: str
    default_model: str


PROVIDERS = {
    "gemini": Provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", "GEMINI_MODEL", "gemini-3.8-flash"),
    "gemini-lite": Provider("gemini-lite", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", "GEMINI_LITE_MODEL", "gemini-3.5-flash-lite"),
    "groq": Provider("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "GROQ_MODEL", "openai/gpt-oss-120b"),
    "ollama": Provider("ollama", "", "", "OLLAMA_MODEL", "qwen3.5:4b"),
}
# Writing quality matters most → best model first. The short analysis step goes to the fast one,
# which also spares Gemini's small free daily quota.
DEFAULT_ORDER = {"writer": "gemini,groq,gemini-lite", "analyzer": "groq,gemini-lite,gemini"}


def _chain(purpose: str) -> list[Provider]:
    """`AZUR_LLM_WRITER` / `AZUR_LLM_ANALYZER` override the general `AZUR_LLM_PROVIDERS` order."""
    order = env(f"AZUR_LLM_{purpose.upper()}") or env("AZUR_LLM_PROVIDERS") or DEFAULT_ORDER.get(purpose, DEFAULT_ORDER["writer"])
    return [PROVIDERS[name.strip()] for name in order.split(",") if name.strip() in PROVIDERS]


def _configured(provider: Provider) -> bool:
    if provider.name == "ollama":
        return bool(env("OLLAMA_URL"))
    return bool(env(provider.key_env))


def model_name(provider: Provider) -> str:
    return env(provider.model_env) or provider.default_model


def status() -> dict:
    ready = [p for p in _chain("writer") if _configured(p)]
    return {
        "ready": bool(ready),
        "providers": [{"name": p.name, "model": model_name(p)} for p in ready],
        "detail": " → ".join(f"{p.name} ({model_name(p)})" for p in ready) or "aucune clé API configurée",
    }


def _post(provider: Provider, payload: dict, timeout: int) -> dict:
    base = (env("OLLAMA_URL").rstrip("/") + "/v1") if provider.name == "ollama" else provider.base_url
    headers = {"Content-Type": "application/json", "User-Agent": "hotel-azur/1.0"}
    if provider.key_env:
        headers["Authorization"] = f"Bearer {env(provider.key_env)}"
    request = Request(base + "/chat/completions", data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def chat(messages: list[dict], *, purpose: str = "writer", json_mode: bool = False, temperature: float = 0.4,
         timeout: int = 90) -> tuple[str, str]:
    """Return (text, "provider/model"). Raises LLMUnavailable if every provider failed."""
    errors = []
    for provider in _chain(purpose):
        if not _configured(provider):
            continue
        payload = {"model": model_name(provider), "messages": messages, "temperature": temperature}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        for attempt in range(3):
            try:
                data = _post(provider, payload, timeout)
                text = (data["choices"][0]["message"].get("content") or "").strip()
                text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
                if text:
                    return text, f"{provider.name}/{payload['model']}"
                errors.append(f"{provider.name}: réponse vide")
                break
            except HTTPError as exc:
                detail = exc.read()[:400].decode(errors="replace")
                errors.append(f"{provider.name}: HTTP {exc.code} {detail[:200]}")
                wait = _retry_delay(exc, detail)
                if exc.code == 429 and wait is not None and wait <= 25 and attempt < 2:
                    time.sleep(wait + 0.5)  # per-minute limit: wait it out rather than give up
                    continue
                if exc.code in (500, 502, 503) and attempt == 0:
                    time.sleep(2)
                    continue
                break  # daily quota, bad key, unknown model… → next provider
            except (URLError, TimeoutError, KeyError, IndexError, ValueError) as exc:
                errors.append(f"{provider.name}: {exc}")
                break
    if not errors:
        raise LLMUnavailable("Aucun fournisseur IA configuré : ajoute GEMINI_API_KEY ou GROQ_API_KEY (gratuits).")
    raise LLMUnavailable("Tous les fournisseurs IA ont échoué : " + " | ".join(errors))


def _retry_delay(exc: HTTPError, detail: str) -> float | None:
    header = exc.headers.get("retry-after") if exc.headers else None
    if header and header.replace(".", "", 1).isdigit():
        return float(header)
    match = re.search(r"(?:try again in|retry in|retryDelay\W+)\s*(\d+(?:\.\d+)?)\s*(ms|s)", detail, re.I)
    if match:
        return float(match.group(1)) / (1000 if match.group(2).lower() == "ms" else 1)
    return None


def chat_json(messages: list[dict], *, purpose: str = "analyzer", timeout: int = 90) -> tuple[dict, str]:
    text, used = chat(messages, purpose=purpose, json_mode=True, temperature=0.1, timeout=timeout)
    return parse_json(text), used


def parse_json(text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        value = json.loads(cleaned)
    except ValueError:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if not match:
            raise LLMUnavailable("Le modèle n’a pas renvoyé de JSON exploitable.")
        value = json.loads(match.group(0))
    if not isinstance(value, dict):
        raise LLMUnavailable("Le modèle n’a pas renvoyé un objet JSON.")
    return value
