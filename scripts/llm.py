"""Shared Claude client for the Tier 1 scripts: one model choice, one price table, one way to get JSON."""

import json
import os
from functools import lru_cache
from pathlib import Path

from anthropic import Anthropic

MODEL = "claude-haiku-5-5"
PRICE_PER_MTOK = {"input": 0.10, "output": 0.50}  # Haiku 5.5, prompts under 100K tokens

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env():
    """Read .env into os.environ without overriding variables already set"""
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() and not key.strip().startswith("#") and value.strip():
                os.environ.setdefault(key.strip(), value.strip().strip('"'))


@lru_cache(maxsize=1)
def client():
    load_env()
    workspace = os.environ.get("ANTHROPIC_WORKSPACE_ID")
    return Anthropic(default_headers={"anthropic-workspace-id": workspace} if workspace else None)


def cost_usd(usage):
    return (usage.input_tokens * PRICE_PER_MTOK["input"]
            + usage.output_tokens * PRICE_PER_MTOK["output"]) / 1_000_000


def forced_tool_call(tool, user_content, system=None, max_tokens=4000, timeout=300):
    """Call the model with one tool it must use; return (tool input dict, usage).
    Raises if the answer was cut off, so a truncated JSON is never treated as complete."""
    kwargs = dict(model=MODEL, max_tokens=max_tokens, tools=[tool],
                  tool_choice={"type": "tool", "name": tool["name"]},
                  messages=[{"role": "user", "content": user_content}])
    if system:
        kwargs["system"] = system
    # Streamed with a hard timeout so a long answer can't hang the batch. The tool input is
    # parsed from the raw streamed JSON with the standard library rather than taken from the
    # SDK's incremental parser, whose result varied with library versions (on Modal a nested
    # object arrived as a string).
    raw = {}
    with client().with_options(timeout=timeout, max_retries=1).messages.stream(**kwargs) as stream:
        for ev in stream:
            if ev.type == "content_block_delta" and getattr(ev.delta, "type", "") == "input_json_delta":
                raw.setdefault(ev.index, []).append(ev.delta.partial_json)
        resp = stream.get_final_message()
    if resp.stop_reason == "max_tokens":
        raise RuntimeError(f"{tool['name']}: output hit max_tokens ({max_tokens}); result incomplete")
    idx = next((i for i, b in enumerate(resp.content) if b.type == "tool_use"), None)
    if idx is None:
        raise RuntimeError(f"{tool['name']}: no tool call in response (stop_reason={resp.stop_reason})")
    text = "".join(raw.get(idx, []))
    return (json.loads(text) if text else resp.content[idx].input), resp.usage
