"""Load a local Hugging Face causal LM and extract Brain Dump task drafts."""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings

from workflows.services.brain_dump import (
    SYSTEM_INSTRUCTION,
    BrainDumpError,
    build_user_prompt,
    concern_units,
    parse_tasks_payload,
)

logger = logging.getLogger(__name__)

_MODEL = None
_TOKENIZER = None
_MODEL_KEY: tuple[str, str] | None = None


def _config() -> dict[str, Any]:
    return {
        "model_id": getattr(
            settings,
            "HF_BRAIN_DUMP_MODEL",
            "Qwen/Qwen2.5-1.5B-Instruct",
        ),
        "device": getattr(settings, "HF_BRAIN_DUMP_DEVICE", "cpu"),
        "max_new_tokens": int(getattr(settings, "HF_BRAIN_DUMP_MAX_NEW_TOKENS", 220)),
        "token": getattr(settings, "HF_TOKEN", "") or None,
        "shot_mode": getattr(settings, "HF_BRAIN_DUMP_SHOT_MODE", "few"),
    }


def reset_pipeline() -> None:
    """Clear the cached model (tests / model id changes)."""
    global _MODEL, _TOKENIZER, _MODEL_KEY
    _MODEL = None
    _TOKENIZER = None
    _MODEL_KEY = None


def _torch_device(device: str):
    import torch

    if device == "cuda" and torch.cuda.is_available():
        return "cuda"
    if device == "mps" and getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def get_model():
    """Lazily load and cache tokenizer + causal LM."""
    global _MODEL, _TOKENIZER, _MODEL_KEY
    cfg = _config()
    key = (cfg["model_id"], cfg["device"])
    if _MODEL is not None and _MODEL_KEY == key:
        return _TOKENIZER, _MODEL

    tokenizer, model = load_causal_model(cfg["model_id"], cfg["device"], token=cfg["token"])
    _TOKENIZER, _MODEL, _MODEL_KEY = tokenizer, model, key
    return tokenizer, model


def load_causal_model(model_id: str, device: str, *, token=None, dtype=None):
    """Load a causal model without changing settings or the Brain Dump cache."""
    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
    except ImportError as exc:
        raise BrainDumpError(
            "torch/transformers are not installed. Run: python -m pip install -r requirements.txt"
        ) from exc

    device = _torch_device(device)
    if dtype is None:
        dtype = torch.float16 if device in {"cuda", "mps"} else torch.float32
    logger.info("Loading model %s on %s", model_id, device)
    try:
        tokenizer = AutoTokenizer.from_pretrained(model_id, token=token)
        model = AutoModelForCausalLM.from_pretrained(
            model_id,
            dtype=dtype,
            token=token,
        )
        model.to(device)
        model.eval()
    except Exception as exc:  # noqa: BLE001
        raise BrainDumpError(f"Failed to load model {model_id}: {exc}") from exc
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token_id = tokenizer.eos_token_id
    return tokenizer, model


def _format_for_model(tokenizer, user_prompt: str) -> str:
    messages = [
        {"role": "system", "content": SYSTEM_INSTRUCTION},
        {"role": "user", "content": user_prompt},
    ]
    if getattr(tokenizer, "chat_template", None):
        return tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
    return (
        f"Instruction:\n{SYSTEM_INSTRUCTION}\n\n"
        f"User:\n{user_prompt}\n\nAssistant:\n"
    )


def _use_groq() -> bool:
    mode = getattr(settings, "HESTIA_BRAIN_DUMP_BACKEND", "local")
    return mode == "groq"


def _reported_model_id() -> str:
    if _use_groq():
        return getattr(settings, "GROQ_MODEL", "groq")
    return _config()["model_id"]


def _generate_raw(user_prompt: str, *, max_new_tokens: int | None = None) -> str:
    cfg = _config()
    token_budget = max_new_tokens or cfg["max_new_tokens"]
    if _use_groq():
        from workflows.services.brain_dump import SYSTEM_INSTRUCTION
        from workflows.services.groq_llm import GroqLLMError, groq_complete

        try:
            return groq_complete(
                [
                    {"role": "system", "content": SYSTEM_INSTRUCTION},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=token_budget,
                json_object=True,
            )
        except GroqLLMError as exc:
            raise BrainDumpError(str(exc)) from exc

    import torch

    tokenizer, model = get_model()
    device = next(model.parameters()).device
    prompt = _format_for_model(tokenizer, user_prompt)
    encoded = tokenizer(prompt, return_tensors="pt").to(device)
    token_budget = max_new_tokens or cfg["max_new_tokens"]
    try:
        with torch.inference_mode():
            generated = model.generate(
                **encoded,
                max_new_tokens=token_budget,
                do_sample=False,
                pad_token_id=tokenizer.pad_token_id,
            )
    except Exception as exc:  # noqa: BLE001
        raise BrainDumpError(f"Model generation failed: {exc}") from exc
    new_tokens = generated[0, encoded["input_ids"].shape[1] :]
    return tokenizer.decode(new_tokens, skip_special_tokens=True).strip()


def extract_tasks(
    brain_dump: str,
    *,
    examples: str = "",
    model_id: str | None = None,
    shot_mode: str | None = None,
    corrective: bool = False,
    complete: bool = False,
    already: list[str] | None = None,
    members: list[str] | None = None,
) -> dict[str, Any]:
    """
    Run local HF extraction for any natural-language household dump.

    Returns tasks, warnings, model_id, and raw model text.
    When corrective=True, remind the model to stick to the user's words only.
    When complete=True, push the model to cover every concern in a compound dump.
    `already` lists titles from a prior pass so the model only adds missing work.
    """
    del examples  # shared EXAMPLES are selected via shot_mode
    previous_model = None
    if model_id:
        previous_model = getattr(settings, "HF_BRAIN_DUMP_MODEL", None)
        settings.HF_BRAIN_DUMP_MODEL = model_id
        reset_pipeline()
    try:
        cleaned = (brain_dump or "").strip()
        units = concern_units(cleaned)
        configured = shot_mode or _config()["shot_mode"]
        if configured == "few" and len(units) <= 2:
            mode = "one"
        else:
            mode = configured
        user_prompt = build_user_prompt(cleaned, shot_mode=mode, members=members)
        token_budget = min(
            _config()["max_new_tokens"],
            96 + 64 * max(len(units), 3),
        )
        if complete:
            prior = ", ".join(title for title in (already or []) if title) or "none"
            user_prompt = (
                f"{user_prompt}\n\n"
                "CRITICAL completeness: extract EVERY remaining responsibility as its own task. "
                f"Original message: {cleaned!r}. "
                f"Titles already extracted: {prior}. "
                f"Expected concerns: {', '.join(units) or 'every concrete responsibility'}. "
                "Add anything still missing: each shopping item as its own Buy … task "
                "(never 'X, Y, and Z' in one title), bills or rent as DEADLINE separate from "
                "Venmo/paying a person, guest extras such as towels, being home for a delivery "
                "as APPOINTMENT, and clogged sink/plunger as MAINTENANCE. "
                "Do not repeat or rephrase titles already extracted. "
                "If nothing is missing, return {\"tasks\":[]}. "
                "Do not invent unrelated topics. Return JSON only.\n"
                "JSON output:"
            )
        elif corrective:
            user_prompt = (
                f"{user_prompt}\n\n"
                "CRITICAL correction: extract ONLY responsibilities stated or clearly "
                f"implied by this exact message: {cleaned!r}. "
                "Do not invent pets, yard work, shopping, repairs, or other topics. "
                "Cleaning a room is CHORE not SHOPPING. Return JSON only.\n"
                "JSON output:"
            )
        raw = _generate_raw(user_prompt, max_new_tokens=token_budget)
        try:
            tasks, warnings = parse_tasks_payload(raw)
        except BrainDumpError:
            if complete and already is not None and ('"tasks":[]' in raw.replace(" ", "") or '"tasks": []' in raw):
                return {
                    "tasks": [],
                    "warnings": [],
                    "model_id": _reported_model_id(),
                    "raw": raw,
                    "shot_mode": mode,
                }
            # Small local models can repeat root keys. Regenerate once instead
            # of accepting duplicate keys or guessing how to repair the JSON.
            retry_prompt = (
                user_prompt
                + '\n\nFormatting reminder: Return ONE JSON object with a single "tasks" key. '
                'Put all requested tasks inside that one array. Do not repeat any JSON keys. '
                'Include title, task_type, priority and description for each task. '
                'Do not include markdown, explanations or additional tasks.\nJSON output:'
            )
            raw = _generate_raw(retry_prompt, max_new_tokens=token_budget)
            try:
                tasks, warnings = parse_tasks_payload(raw)
            except BrainDumpError:
                if complete:
                    return {
                        "tasks": [],
                        "warnings": [],
                        "model_id": _reported_model_id(),
                        "raw": raw,
                        "shot_mode": mode,
                    }
                raise
        return {
            "tasks": tasks,
            "warnings": warnings,
            "model_id": _reported_model_id(),
            "raw": raw,
            "shot_mode": mode,
        }
    finally:
        if model_id is not None and previous_model is not None:
            settings.HF_BRAIN_DUMP_MODEL = previous_model
            reset_pipeline()
