"""Partner smoke check: one real call per service. Run: `uv run python -m app.cli smoke`."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
from google import genai
from tavily import AsyncTavilyClient

from app.adapters.playbook.yaml_provider import YamlPlaybookProvider
from app.config import Settings, get_settings

SAMPLES = [
    ("en", "There is no hot water", "no_heating_hot_water"),
    ("en", "What's the wifi password?", "house_info"),
    ("en", "I feel dizzy and my chest hurts", "emergency"),
    ("de", "Kein warmes Wasser in der Wohnung", "no_heating_hot_water"),
    ("de", "Der Schlüsselkasten klemmt", "lockout_access"),
]

Result = tuple[str, str]  # (status, detail)


async def _timed(name: str, fn: Callable[[], Awaitable[str]]) -> tuple[str, str, int, str]:
    start = time.perf_counter()
    try:
        detail = await fn()
        status = "OK"
    except Exception as e:  # a smoke check reports every failure, whatever its type
        status, detail = "FAIL", f"{type(e).__name__}: {str(e)[:200]}"
    return name, status, round((time.perf_counter() - start) * 1000), detail


async def check_gemini(s: Settings) -> str:
    client = genai.Client(api_key=s.gemini_api_key)
    lines = []
    for tier, model in (
        ("lite", s.gemini_lite_model),
        ("fast", s.gemini_fast_model),
        ("strong", s.gemini_strong_model),
    ):
        try:
            r = await client.aio.models.generate_content(model=model, contents="Say OK")
            lines.append(f"{tier}={model}:{(r.text or '').strip()[:12]!r}")
        except Exception as e:
            lines.append(f"{tier}={model}:REJECTED({type(e).__name__}: {str(e)[:80]})")
    if any("REJECTED" in line for line in lines):
        raise RuntimeError("; ".join(lines))
    return "; ".join(lines)


async def check_decision(s: Settings, playbook_path: Path) -> str:
    pb = YamlPlaybookProvider(playbook_path).get()
    criteria = {c.id: c.description for c in pb.case_types}
    criteria["other"] = "Anything not covered by the other options."
    criteria["emergency"] = "A medical or life-threatening emergency."
    client = genai.Client(api_key=s.gemini_api_key, http_options={"api_version": "v1beta"})
    out = []
    for lang, text, expected in SAMPLES:
        r = await client.aio.decisions.create(
            input=text,
            model=f"models/{s.decision_model}",
            questions={
                "case": {
                    "type": "choice",
                    "criteria": criteria,
                    "instructions": "Which case type does this guest message describe?",
                }
            },
        )
        ans = (r.answers or {})["case"]
        choice = getattr(ans, "choice", None)
        if choice is None:
            raise RuntimeError(f"unexpected answer type {type(ans).__name__}")
        mark = "=" if choice == expected else "!="
        out.append(f"[{lang}] {choice} {getattr(ans, 'confidence', 0):.2f} {mark} {expected}")
    return " | ".join(out)


async def check_tavily(s: Settings) -> str:
    r = await AsyncTavilyClient(api_key=s.tavily_api_key).search(
        "pharmacy near Alexanderplatz Berlin", max_results=3
    )
    results = r.get("results", [])
    if not results:
        raise RuntimeError("no results")
    return f"{len(results)} results, first: {results[0]['url']}"


async def check_gradium(s: Settings) -> str:
    async with httpx.AsyncClient(timeout=10) as http:
        r = await http.get(
            "https://api.gradium.ai/api/api-keys/token", headers={"x-api-key": s.gradium_api_key}
        )
    r.raise_for_status()
    return f"token issued ({len(r.text)} bytes)"  # never print the token


async def run_smoke(playbook_path: Path) -> int:
    s = get_settings()
    checks = [
        ("gemini", lambda: check_gemini(s)),
        ("decision-1", lambda: check_decision(s, playbook_path)),
        ("tavily", lambda: check_tavily(s)),
        ("gradium", lambda: check_gradium(s)),
    ]
    results = await asyncio.gather(*(_timed(n, f) for n, f in checks))
    for name, status, ms, detail in results:
        print(f"{name:11} {status:5} {ms:6} ms  {detail}")
    return 0 if all(r[1] == "OK" for r in results) else 1
