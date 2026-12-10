"""Optional LLM client (Gemini / OpenAI) with strict Zero Hallucination system prompt."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("services.llm")

ZERO_HALLUCINATION_SYSTEM_PROMPT = (
    "You are a factual career engineering assistant. "
    "STRICT ZERO HALLUCINATION MANDATE: Never invent, extrapolate, or fabricate skills, "
    "job titles, employers, employment dates, projects, metrics, qualifications, or certifications. "
    "Only restructure, prioritize, and rephrase verified facts explicitly provided in the input JSON. "
    "Return valid JSON only."
)


async def call_llm_json(
    prompt: str,
    system_prompt: str = ZERO_HALLUCINATION_SYSTEM_PROMPT,
    timeout_seconds: float = 20.0,
) -> dict[str, Any] | None:
    """Call configured Gemini or OpenAI API and return parsed JSON, or None if unavailable."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()

    if gemini_key:
        return await _call_gemini(gemini_key, prompt, system_prompt, timeout_seconds)
    if openai_key:
        return await _call_openai(openai_key, prompt, system_prompt, timeout_seconds)
    return None


async def _call_gemini(
    api_key: str,
    prompt: str,
    system_prompt: str,
    timeout_seconds: float,
) -> dict[str, Any] | None:
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
    except Exception as exc:
        logger.warning("Gemini LLM call failed (%s); falling back to deterministic engine.", exc)
        return None


async def _call_openai(
    api_key: str,
    prompt: str,
    system_prompt: str,
    timeout_seconds: float,
) -> dict[str, Any] | None:
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            return json.loads(text)
    except Exception as exc:
        logger.warning("OpenAI LLM call failed (%s); falling back to deterministic engine.", exc)
        return None
