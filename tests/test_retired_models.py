"""No shipped default may name a model its provider has retired (#7256).

google/gemini-2.5-flash was the default in seven places when OpenRouter dated
its retirement; a fresh install after that day would have been handed a model
that no longer answers. The list lives in agentb/retired_models.py: add the
next retired id there and this test finds every default still naming it.
"""
import re
import subprocess
from pathlib import Path

import pytest

from agentb.config import AgentBConfig, ClassificationConfig, ExpansionConfig, ProviderConfig
from agentb.retired_models import RETIRED_MODELS, retired_lines

ROOT = Path(__file__).resolve().parent.parent

# Where a retired id may still appear: the list itself, the changelog's
# history, and tests (fixtures that stand for an old install's config).
ALLOWED = ("agentb/retired_models.py", "CHANGELOG.md", "tests/")


def _id_pattern(model_id: str) -> re.Pattern:
    # The id as a whole token: "gemini-2.5-flash" must not match the live
    # "gemini-2.5-flash-lite", and the bare Google id must not match inside
    # the OpenRouter one (that id is listed on its own).
    # A "/" before is allowed (openrouter/google/..., models/gemini-...), and so
    # is a sentence's full stop after.
    return re.compile(r"(?<![\w.-])" + re.escape(model_id) + r"(?![\w-]|\.\w)")


def _shipped_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                             text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout: no file list to scan")
    return [ROOT / f for f in out.splitlines() if not f.startswith(ALLOWED)]


def test_the_list_names_the_retirement_that_started_it():
    assert "google/gemini-2.5-flash" in RETIRED_MODELS


def test_no_shipped_file_names_a_retired_model():
    hits = []
    patterns = {m: _id_pattern(m) for m in RETIRED_MODELS}
    for path in _shipped_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for model, pat in patterns.items():
                if pat.search(line):
                    hits.append(f"{path.relative_to(ROOT)}:{n}: {model}")
    assert not hits, "retired model ids still shipped:\n" + "\n".join(hits)


def test_no_code_default_is_retired():
    assert ExpansionConfig().model not in RETIRED_MODELS
    assert ClassificationConfig().model not in RETIRED_MODELS


@pytest.mark.parametrize("line,hit", [
    ("model: google/gemini-2.5-flash", True),
    ("default google/gemini-2.5-flash.", True),
    ("openrouter/google/gemini-2.5-flash True", True),
    ('url = "models/gemini-2.5-flash:generateContent"', True),
    ("model: google/gemini-2.5-flash-lite", False),
    ("gemini-2.5-flash-image", False),
    ("gemini-2.5-flash.1", False),
])
def test_id_pattern_forms(line, hit):
    assert any(_id_pattern(m).search(line) for m in RETIRED_MODELS) is hit


def test_replacements_are_not_retired_themselves():
    for model, (_why, pick) in RETIRED_MODELS.items():
        assert pick not in RETIRED_MODELS, f"{model} -> {pick}, also retired"
    assert ExpansionConfig().model not in RETIRED_MODELS


def _cfg(primary: str, fallbacks=(), expansion: str | None = None) -> AgentBConfig:
    cfg = AgentBConfig()
    cfg.reasoning.primary = ProviderConfig(provider="openrouter", model=primary)
    cfg.reasoning.fallbacks = [ProviderConfig(provider="openrouter", model=m) for m in fallbacks]
    if expansion is not None:
        cfg.expansion.model = expansion
    return cfg


def test_kept_config_on_a_retired_model_gets_one_plain_line():
    lines = retired_lines(_cfg("google/gemini-2.5-flash"), "/home/u/.config/mnemo-cortex/mnemo-cortex.yaml")
    assert len(lines) == 1
    line = lines[0]
    assert "google/gemini-2.5-flash under reasoning" in line
    assert "OpenRouter retires it on 2026-12-01" in line
    assert "change that model: line to google/gemini-3.8-flash" in line
    assert "/home/u/.config/mnemo-cortex/mnemo-cortex.yaml" in line


def test_expansion_line_names_the_expansion_default_not_the_reasoning_pick():
    lines = retired_lines(_cfg("google/gemini-3.8-flash", expansion="google/gemini-2.5-flash"), "c.yaml")
    assert len(lines) == 1
    assert "under expansion" in lines[0]
    assert f"to {ExpansionConfig().model}," in lines[0]


def test_fallback_and_google_direct_ids_are_named():
    lines = retired_lines(_cfg("gemini-2.5-flash", fallbacks=["google/gemini-2.5-flash"]), "c.yaml")
    assert len(lines) == 2
    assert "Google's Gemini API" in lines[0] and "to gemini-3.8-flash," in lines[0]
    assert "under reasoning fallbacks" in lines[1]


def test_live_models_get_no_line():
    assert retired_lines(_cfg("google/gemini-3.8-flash", fallbacks=["gemini-2.5-flash-lite"]), "c.yaml") == []
