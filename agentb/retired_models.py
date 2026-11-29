"""Model ids their provider has retired, and what a config should name instead.

A shipped default that names one of these hands a new user a model that no
longer answers: tests/test_retired_models.py keeps every default off this
list. A config written by an older install can still name one: on a re-run
robot-install.sh prints one plain line per retired id it finds (it never
rewrites a model the user chose). Add an id the day its retirement is
announced, not the day it breaks.
"""
from __future__ import annotations

# id -> (who retires it and when, the reasoning replacement to name)
RETIRED_MODELS: dict[str, tuple[str, str]] = {
    "google/gemini-2.5-flash": ("OpenRouter retires it on 2026-12-01", "google/gemini-3.8-flash"),
    "gemini-2.5-flash": ("Google's Gemini API retires it on 2026-12-01 and answers its calls with "
                         "gemini-3.5-flash-lite, a smaller model", "gemini-3.8-flash"),
}


def retired_lines(cfg, config_path: str) -> list[str]:
    """One plain line per retired model id a loaded config names."""
    from agentb.config import ClassificationConfig, ExpansionConfig

    lines = []

    def check(section: str, model: str, replacement: str | None = None) -> None:
        if model not in RETIRED_MODELS:
            return
        why, reasoning_pick = RETIRED_MODELS[model]
        lines.append(
            f"your config names {model} under {section}, and {why}. In {config_path}, "
            f"change that model: line to {replacement or reasoning_pick}, then run this "
            f"installer again. Nothing was changed for you."
        )

    check("reasoning", cfg.reasoning.primary.model)
    for fb in cfg.reasoning.fallbacks:
        check("reasoning fallbacks", fb.model)
    check("expansion", cfg.expansion.model, ExpansionConfig().model)
    check("classification", cfg.classification.model, ClassificationConfig().model)
    return lines
