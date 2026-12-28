#!/usr/bin/env python3
"""DeepSeek 客户端（requests 直连，带磁盘缓存）——Step 3 造问答 / 质检 / 换问法 共用。

- 读仓库根目录 .env；DEEPSEEK_API_KEY 为空时回退系统环境变量 ANTHROPIC_AUTH_TOKEN
  （与 market_brief/scripts/make_report.py 的 call_deepseek 一致）。
- base=https://api.deepseek.com，model=deepseek-flash，请求体带 thinking:{"type":"disabled"}。
- 每次调用按 (model, system, user, temperature, max_tokens) 的哈希缓存到
  data/cache/llm/{hash}.json：重跑不重复花钱，失败重试后可续跑。
- 线程安全：可在 ThreadPoolExecutor 里并发调用。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import requests

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "data" / "cache" / "llm"
if load_dotenv is not None:
    load_dotenv(ROOT / ".env")

_lock = threading.Lock()
STATS: dict[str, Any] = {"calls": 0, "cached": 0, "prompt_tokens": 0, "completion_tokens": 0, "errors": 0}


def _config():
    key = os.getenv("DEEPSEEK_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
    base = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    base = base.replace("/anthropic", "").rstrip("/")
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
    return key, base, model


def chat(system: str, user: str, temperature: float = 0.2, max_tokens: int = 1200,
         tag: str = "", use_cache: bool = True, timeout: int = 180) -> str:
    """单轮 chat；返回 assistant 文本。命中缓存时返回缓存文本。"""
    key, base, model = _config()
    if not key:
        raise RuntimeError("没有找到 DEEPSEEK_API_KEY 或 ANTHROPIC_AUTH_TOKEN（检查 .env / 系统环境变量）")

    cache_key = hashlib.sha1(
        json.dumps([model, system, user, temperature, max_tokens], ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    cache_file = CACHE_DIR / f"{cache_key}.json"
    if use_cache and cache_file.exists():
        try:
            rec = json.loads(cache_file.read_text(encoding="utf-8"))
            if rec.get("text"):
                with _lock:
                    STATS["cached"] += 1
                return rec["text"]
        except Exception:
            pass

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "thinking": {"type": "disabled"},
    }
    url = base + "/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    last_err = None
    for attempt in range(5):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code in (429, 500, 502, 503, 504):
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            if not text or not text.strip():
                raise RuntimeError("模型返回空内容")
            usage = data.get("usage") or {}
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            rec = {
                "tag": tag,
                "text": text.strip(),
                "usage": usage,
                "model": model,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            cache_file.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            with _lock:
                STATS["calls"] += 1
                STATS["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
                STATS["completion_tokens"] += int(usage.get("completion_tokens") or 0)
            return rec["text"]
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(2 * (attempt + 1))
    with _lock:
        STATS["errors"] += 1
    raise RuntimeError(f"DeepSeek 调用失败（{tag}）：{last_err}")


def extract_json(text: str):
    """从模型输出里抠出第一个 JSON 数组/对象（去掉 ```json 围栏）。失败返回 None。"""
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t.lower().startswith("json"):
            t = t[4:]
    for opener, closer in (("[", "]"), ("{", "}")):
        i, j = t.find(opener), t.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except Exception:
                continue
    try:
        return json.loads(t)
    except Exception:
        return None


def stats_line() -> str:
    return (
        f"LLM 调用: 新请求 {STATS['calls']}，缓存命中 {STATS['cached']}，失败 {STATS['errors']}；"
        f"tokens: 进 {STATS['prompt_tokens']} / 出 {STATS['completion_tokens']}"
    )


if __name__ == "__main__":
    # 连通性自测：python scripts/llm_client.py
    out = chat("你是简洁的助手。", "请只回复两个字：可用", max_tokens=20, tag="selftest")
    print("response:", out)
    print(stats_line())
