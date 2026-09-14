"""
context_budget.py - budget profiles and token charging for the retrieval layer.

This module holds LIMITS AND CHARGING ONLY. Everything observational (how many
candidates were considered, how long it took, what the agent's own token usage
was) lives in context_metrics.py. Keeping the two apart matters: a budget is an
input constraint you enforce, a metric is an output you record, and mixing them
produces a dataclass where half the fields are meaningless at construction time.

WHY THE CEILING IS COUNTED IN CHARACTERS, NOT TOKENS
  There is no Claude tokenizer available offline, so any token count computed
  here is an estimate - and a ceiling enforced with an estimate is not a
  ceiling. So enforcement is character-denominated: `max_chars_for(max_tokens)`
  converts the budget once, and TokenLedger refuses any string that would push
  `len(text)` past it. `len(str) <= limit` is a property of the emitted string,
  provable by assertion and independent of anyone's tokenizer.

  The conversion uses CHARS_PER_TOKEN = 3.0 against a measured 3.92 chars/token
  on real packet text (4.88 on plain prose, and 1.94 on LaTeX - the worst case,
  which is why it drives the constant). That is roughly a 30% safety margin,
  deliberately spent to make the guarantee real.

THREE LAYERS, IN DECREASING STRENGTH
  hard   len(text) <= max_chars_for(max_tokens)   enforced here, always true
  soft   estimate_tokens(text)                    advisory; used for reporting
  exact  ResultMessage.usage from the agent run   reconciled afterwards by
                                                  context_metrics, never used
                                                  for enforcement because it
                                                  only exists after the fact

  A live in-run figure (`get_context_usage()`) would require migrating
  retrieval_agent.run_retrieval() from the one-shot `query()` helper to a
  stateful ClaudeSDKClient. That is deliberately out of scope - it changes the
  agent's control flow, which is the thing Lesson 1 of fibo_course.html teaches.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).parent

# Measured 3.92 chars/token on formatted packet text, 4.88 on prose, 1.94 on
# LaTeX. 3.0 is below all three, so the char ceiling binds before the token
# budget does, for every content type this layer emits.
CHARS_PER_TOKEN: float = 3.0

# Absolute cap. No profile and no caller-supplied max_tokens may exceed it.
HARD_CEILING_TOKENS: int = 8000


# ---------------------------------------------------------------------
# Model directory resolution (shared with context_index's embedder, and used
# here only for the optional advisory WordPiece bound).
# ---------------------------------------------------------------------

def resolve_model_dir() -> Optional[Path]:
    """Search order for the ONNX MiniLM model directory:
      1. $MODDOC_EMBED_MODEL_DIR                      - explicit override
      2. <repo>/models/all-MiniLM-L6-v2/              - the supported location,
                                                        populated by
                                                        `python context_index.py fetch-model`
      3. ~/.cache/chroma/onnx_models/.../onnx         - fallback only; another
                                                        library's cache is not a
                                                        contract we control
    Returns None when no directory contains model.onnx + tokenizer.json, which
    is a supported state: the retrieval layer degrades to lexical-only.
    """
    candidates = []
    env = os.environ.get("MODDOC_EMBED_MODEL_DIR")
    if env:
        candidates.append(Path(env))
    candidates.append(ROOT / "models" / "all-MiniLM-L6-v2")
    candidates.append(Path.home() / ".cache" / "chroma" / "onnx_models" / "all-MiniLM-L6-v2" / "onnx")
    for d in candidates:
        if (d / "model.onnx").exists() and (d / "tokenizer.json").exists():
            return d
    return None


_wordpiece = None
_wordpiece_tried = False


def _wordpiece_count(text: str) -> Optional[int]:
    """Advisory second bound. BERT WordPiece over a 30k vocab over-fragments
    technical text relative to Claude's much larger BPE vocabulary, so it errs
    high - useful as a conservative cross-check, useless as ground truth.
    Returns None whenever the tokenizer isn't available, which must never be an
    error path."""
    global _wordpiece, _wordpiece_tried
    if not _wordpiece_tried:
        _wordpiece_tried = True
        try:
            from tokenizers import Tokenizer  # type: ignore
            model_dir = resolve_model_dir()
            if model_dir is not None:
                tok = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
                tok.no_truncation()
                tok.no_padding()
                _wordpiece = tok
        except Exception:
            _wordpiece = None
    if _wordpiece is None:
        return None
    try:
        return len(_wordpiece.encode(text).ids)
    except Exception:
        return None


# ---------------------------------------------------------------------
# Estimation (soft) and conversion (hard)
# ---------------------------------------------------------------------

def estimate_tokens(text: str) -> int:
    """Advisory token estimate. Takes the max of the character estimate and the
    WordPiece count when a tokenizer is present, so the estimate is conservative
    from both directions. Never used for enforcement - see max_chars_for."""
    char_estimate = math.ceil(len(text) / CHARS_PER_TOKEN) + 2
    wp = _wordpiece_count(text)
    return max(char_estimate, wp) if wp is not None else char_estimate


def max_chars_for(max_tokens: int) -> int:
    """The enforced ceiling, in characters.

    The `- 2` mirrors estimate_tokens' `+ 2` constant. Without it a packet that
    exactly fills the character ceiling estimates to max_tokens + 2, so the
    advisory number would report a breach the hard limit had actually
    prevented - confusing in the metrics, and it made the ceiling test fail on
    a full packet."""
    return max(int((max_tokens - 2) * CHARS_PER_TOKEN), 1)


# ---------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------

@dataclass(frozen=True)
class BudgetProfile:
    """Static limits for one kind of retrieval.

    max_candidates is how many URIs the hybrid search may return; max_seeds is
    how many of them are actually expanded. They are deliberately different
    numbers - a model has ~25 one-hop objects, so expanding 10 candidates would
    produce ~250 facts and blow any budget. Candidates are for choosing; seeds
    are for spending.
    """
    name: str
    max_tokens: int
    max_candidates: int
    max_seeds: int
    max_facts: int
    allow_second_hop: bool
    reserve_tokens: int          # held back so a truncation notice always fits


PROFILES: dict[str, BudgetProfile] = {
    # The prompt wire format carries only fact ids, canonical statements and
    # required tool handles; provenance and typing remain in the Python
    # ledger. That keeps even the widest approved model complete below 4k.
    "single_node": BudgetProfile("single_node", 4000, 8, 2, 70, True, 180),
    "comparison":  BudgetProfile("comparison",  4000, 10, 3, 60, True, 220),
    "research":    BudgetProfile("research",    3000, 6, 1, 20, False, 180),
    "expand":      BudgetProfile("expand",      2000, 1, 1, 30, False, 120),
    # One evidence call may batch up to six exact source URIs. The character
    # ceiling remains the hard limiter; the wider fact count prevents a
    # three-paper bibliography from being cut merely because each Evidence
    # node has the same six small metadata fields.
    "evidence":    BudgetProfile("evidence",    3000, 6, 6, 40, True, 120),
}

DEFAULT_PROFILE = "single_node"


def profile_for(query_class: str) -> BudgetProfile:
    """Maps a classified query to its budget profile."""
    return PROFILES.get({
        "relationship": "comparison",
        "evidence": "evidence",
        "none": "research",
    }.get(query_class, DEFAULT_PROFILE), PROFILES[DEFAULT_PROFILE])


# ---------------------------------------------------------------------
# Charging
# ---------------------------------------------------------------------

@dataclass
class ContextBudget:
    """A live budget: the limits, plus the running charge against them.

    Nothing observational belongs here (see context_metrics.ContextMetrics).
    The only state this carries is what has been spent and why packing stopped.
    """
    profile: BudgetProfile
    max_tokens: int
    _used_chars: int = field(default=0, init=False)
    _used_text: str = field(default="", init=False, repr=False)
    _items: int = field(default=0, init=False)
    truncation_reason: Optional[str] = field(default=None, init=False)

    @classmethod
    def build(cls, profile: BudgetProfile, max_tokens: Optional[int] = None) -> "ContextBudget":
        """max_tokens overrides the profile when a caller passes one, but is
        always clamped to HARD_CEILING_TOKENS - a tool argument can lower the
        budget, never raise it past the absolute cap."""
        effective = min(max_tokens or profile.max_tokens, HARD_CEILING_TOKENS)
        return cls(profile=profile, max_tokens=max(effective, 1))

    # -- limits ------------------------------------------------------
    @property
    def max_chars(self) -> int:
        return max_chars_for(self.max_tokens)

    @property
    def reserve_tokens(self) -> int:
        """The truncation-notice reserve, capped at a quarter of the budget.

        A flat 180-token reserve is sensible against a 4,000-token profile and
        absurd against a 200-token one, where it would leave 20 tokens spendable
        and make every packet instantly "truncated". Capping it keeps small
        explicit budgets usable."""
        return min(self.profile.reserve_tokens, max(self.max_tokens // 4, 1))

    @property
    def spendable_chars(self) -> int:
        """Everything except the reserve held back for a truncation notice."""
        return max(self.max_chars - max_chars_for(self.reserve_tokens), 0)

    # -- charge ------------------------------------------------------
    def try_add(self, text: str) -> bool:
        """Charges `text` if it fits within the spendable allowance. Returns
        False and charges nothing if it would not - the caller stops packing."""
        if self._items >= self.profile.max_facts:
            self.truncation_reason = "max_facts"
            return False
        if self._used_chars + len(text) > self.spendable_chars:
            self.truncation_reason = "token_budget"
            return False
        candidate = self._used_text + text
        if estimate_tokens(candidate) > self.max_tokens - self.reserve_tokens:
            self.truncation_reason = "token_budget"
            return False
        self._used_chars += len(text)
        self._used_text = candidate
        self._items += 1
        return True

    def force_note(self, text: str) -> bool:
        """Spends the reserve on a truncation notice. Still refuses to breach
        the absolute char ceiling."""
        candidate = self._used_text + text
        if (self._used_chars + len(text) > self.max_chars
                or estimate_tokens(candidate) > self.max_tokens):
            return False
        self._used_chars += len(text)
        self._used_text = candidate
        return True

    # -- read-out ----------------------------------------------------
    @property
    def used_chars(self) -> int:
        return self._used_chars

    @property
    def used_tokens(self) -> int:
        return estimate_tokens(self._used_text)

    @property
    def items(self) -> int:
        return self._items

    @property
    def remaining_fraction(self) -> float:
        if self.spendable_chars <= 0:
            return 0.0
        return max(0.0, 1.0 - self._used_chars / self.spendable_chars)

    @property
    def utilization(self) -> float:
        char_use = self._used_chars / self.max_chars if self.max_chars else 0.0
        token_use = self.used_tokens / self.max_tokens if self.max_tokens else 0.0
        return round(max(char_use, token_use), 4)

    def finish(self, more_available: bool) -> None:
        """Records why packing ended, if it hasn't already been recorded."""
        if self.truncation_reason is None and more_available:
            self.truncation_reason = "max_facts"
