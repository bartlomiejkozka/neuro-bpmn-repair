"""Subprocess naming by an LLM/SLM, with a deterministic fallback.

The LLM only names blocks the algorithm already found; the decomposition
itself never depends on it (course requirement). One structured call names
all requested blocks at once, and results are cached by the block's content
signature, so moving the simplification slider re-uses earlier names.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from pathlib import Path

from pydantic import BaseModel, Field

from app.experiments import ExperimentConfig
from app.llm import client as llm_client
from app.llm.registry import get_provider
from app.llm.router import TaskType, resolve_model, resolve_provider, resolve_sampling
from app.llm.schema import strict_json_schema

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).parent.parent / "llm" / "prompts" / "name_subprocesses.txt"
MAX_TITLE = 60
MAX_DESCRIPTION = 240
DEFAULT_TIMEOUT_SECONDS = 180


class BlockToName(BaseModel):
    id: str
    signature: str
    structure: str
    activity_names: list[str] = Field(default_factory=list)
    parent_title: str | None = None
    fallback_title: str


class BlockName(BaseModel):
    id: str = Field(description="the block id, copied unchanged")
    title: str = Field(description="2-5 word business name of the block")
    description: str = Field(description="one sentence on what happens inside")


class NamingAnswer(BaseModel):
    names: list[BlockName]


_SCHEMA = strict_json_schema(NamingAnswer)
_CACHE: OrderedDict[tuple[str, str, str], dict] = OrderedDict()
_CACHE_SIZE = 2000


def llm_status(config: ExperimentConfig | None) -> dict:
    """is the provider the user picked registered (key present / CLI installed)?"""
    provider = resolve_provider(TaskType.SUMMARY, config=config)
    model = resolve_model(TaskType.SUMMARY, config=config)
    try:
        get_provider(provider)
    except KeyError as exc:
        return {"available": False, "provider": provider, "model": model, "reason": str(exc).strip("'\"")}
    return {"available": True, "provider": provider, "model": model, "reason": None}


async def name_blocks(
    blocks: list[BlockToName],
    process_context: str,
    config: ExperimentConfig | None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    """{"names": {block_id: {title, description, source}}, "naming": {...}}"""
    status = llm_status(config)
    provider, model = status["provider"], status["model"]
    names: dict[str, dict] = {}
    todo: list[BlockToName] = []
    for block in blocks:
        cached = _CACHE.get((provider, model, block.signature))
        if cached is not None:
            names[block.id] = {**cached, "source": "llm", "cached": True}
        else:
            todo.append(block)

    naming = {"source": "llm", "provider": provider, "model": model, "warning": None}
    if todo and not status["available"]:
        naming.update(
            source="fallback",
            warning=(
                f"LLM '{provider}' is not connected ({status['reason']}). "
                "Subprocess names are generated from the structure and may be less readable."
            ),
        )
    elif todo:
        try:
            answer = await asyncio.wait_for(_ask(todo, process_context, config), timeout)
            valid_ids = {b.id: b for b in todo}
            for item in answer.names:
                block = valid_ids.get(item.id)
                title = _clean(item.title, MAX_TITLE)
                if block is None or not title:
                    continue
                entry = {"title": title, "description": _clean(item.description, MAX_DESCRIPTION)}
                names[block.id] = {**entry, "source": "llm"}
                _remember((provider, model, block.signature), entry)
            missing = [b.id for b in todo if b.id not in names]
            if missing:
                naming["warning"] = f"the LLM skipped {len(missing)} block(s); structural names used"
        except Exception as exc:  # timeout, provider error, invalid JSON
            logger.warning("subprocess naming failed: %s", exc)
            naming.update(
                source="fallback",
                warning=(
                    f"Naming with '{provider}' failed: {failure_reason(exc)}. "
                    "Subprocess names are generated from the structure."
                ),
            )

    for block in blocks:
        if block.id not in names:
            names[block.id] = {"title": block.fallback_title, "description": "", "source": "fallback"}
    if names and all(entry["source"] == "llm" for entry in names.values()):
        naming["source"] = "llm"
    elif naming["source"] == "llm" and any(e["source"] == "fallback" for e in names.values()):
        naming["source"] = "partial"
    return {"names": names, "naming": naming}


async def _ask(blocks: list[BlockToName], process_context: str, config: ExperimentConfig | None) -> NamingAnswer:
    system = PROMPT_PATH.read_text(encoding="utf-8")
    payload = [
        {
            "id": b.id,
            "structure": b.structure,
            "parent": b.parent_title,
        }
        for b in blocks
    ]
    prompt = (
        f"Process: {process_context}\n\n"
        f"Blocks to name ({len(blocks)}):\n```json\n{json.dumps(payload, ensure_ascii=False, indent=1)}\n```"
    )
    parsed = await llm_client.complete_structured(
        prompt=prompt,
        schema=_SCHEMA,
        system=system,
        model=resolve_model(TaskType.SUMMARY, config=config),
        provider=resolve_provider(TaskType.SUMMARY, config=config),
        reasoning_effort=str(config.reasoning_effort) if config and config.reasoning_effort else None,
        task="subprocess_naming",
        max_tokens=4096,
        **resolve_sampling(config),
    )
    return NamingAnswer.model_validate(parsed)


def failure_reason(exc: BaseException, limit: int = 240) -> str:
    """the human-readable part of a provider error.

    CLI providers put the whole JSON envelope into the message; its `result`
    (or `errors`) field holds the actual cause, e.g. an authentication problem.
    """
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "the model did not answer in time"
    text = str(exc)
    start = text.find("{")
    if start != -1:
        try:
            envelope = json.loads(text[start:])
        except ValueError:
            envelope = None
        if isinstance(envelope, dict):
            detail = envelope.get("result") or envelope.get("errors") or envelope.get("error")
            if isinstance(detail, list):
                detail = "; ".join(str(item) for item in detail)
            if detail:
                text = f"{text[:start].rstrip(' :')}: {detail}"
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _clean(text: str, limit: int) -> str:
    text = " ".join((text or "").split()).strip().strip('"').rstrip(".")
    return text[:limit]


def _remember(key: tuple[str, str, str], entry: dict) -> None:
    _CACHE[key] = entry
    _CACHE.move_to_end(key)
    if len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)


def clear_cache() -> None:
    _CACHE.clear()
