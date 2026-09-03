# pricing/engine.py
#
# Self-describing catalog of the deterministic pricing engines this
# framework actually supports, discovered automatically from the pricing/
# package rather than hand-maintained in a registry. A pricing module opts
# in by exporting a module-level ENGINE; pricing/curves.py, closed_form.py
# and irs_closed_form.py don't (they're bootstrap/benchmark helpers, not
# selectable engines) and are skipped without any exclusion list.
#
# ModelAgent shows this catalog to the LLM so it can pick a model by name
# grounded in the retrieved reference material; PricingAgent and
# InputAgent both dispatch off the same catalog. Adding a third engine
# means adding a new pricing/<name>.py that exports ENGINE - nothing here,
# or in any of those three agents, needs to change.

import importlib
import pkgutil
from dataclasses import dataclass
from typing import Callable, Dict

import pricing


@dataclass(frozen=True)
class PricingEngine:
    name: str
    description: str
    price_fn: Callable
    kwargs_fn: Callable


class CurvePoints:
    """Type-annotation marker for a pricing function parameter that takes a
    list of {tenor, rate} dicts (a market curve) rather than a scalar value.
    Literal[...]/bool already let agents/input_agent.py's
    _field_type_and_options derive the right web-form control straight from
    a pricing function's own signature ("the signature is the schema");
    this extends that to the one non-scalar shape a pricing function needs
    a dedicated control for - a repeatable tenor/rate row UI ("curve"),
    not a single number field. Never instantiated - used only as
    `param: CurvePoints` so the signature stays the single source of truth
    for the field's type instead of a name/shape guessed at elsewhere.
    """


def discover_engines() -> Dict[str, PricingEngine]:
    """Every PricingEngine exported by a module in the pricing/ package, keyed by name."""

    engines = {}

    for _, module_name, _ in pkgutil.iter_modules(pricing.__path__):
        module = importlib.import_module(f"pricing.{module_name}")
        engine = getattr(module, "ENGINE", None)

        if isinstance(engine, PricingEngine):
            engines[engine.name] = engine

    return engines
