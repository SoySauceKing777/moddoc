# quantlib_index/introspect.py
#
# Walks the installed QuantLib Python module and turns every exported
# symbol into a structured record. Nothing here is hand-maintained: the
# output always describes the QuantLib actually installed in this
# environment, which is the point - a hand-written cheat sheet drifts
# from the library and the agent never finds out.
#
# The SWIG bindings are unusually generous here. inspect.signature() is
# useless on them (every constructor reports "(*args)"), but the
# generated __doc__ carries the full C++ declaration for every overload,
# including default argument values:
#
#   __init__(HullWhite self, YieldTermStructureHandle termStructure,
#            Real a=0.1, Real sigma=0.01) -> HullWhite
#
# and __mro__ carries the class hierarchy, which is what lets us sort
# 1300+ classes into the handful of categories an agent actually has to
# choose between (Instrument, PricingEngine, StochasticProcess, ...).

import inspect
import re
from dataclasses import dataclass, field, asdict
from typing import Any


# Classified by walking the MRO and taking the first base class that
# matches, most specific first - so StrikedTypePayoff is reported as a
# Payoff, and ShortRateModel as a Model rather than falling through to
# the generic CalibratedModel. Order matters.
CATEGORY_BASES = [
    ("PricingEngine", ["PricingEngine"]),
    ("Instrument", ["Instrument"]),
    ("Model", ["CalibratedModel", "ShortRateModel", "TermStructureConsistentModel"]),
    ("Process", ["StochasticProcess", "StochasticProcess1D"]),
    ("YieldTermStructure", ["YieldTermStructure"]),
    ("VolTermStructure", ["VolatilityTermStructure", "SwaptionVolatilityStructure",
                          "BlackVolTermStructure", "SmileSection"]),
    ("TermStructure", ["TermStructure"]),
    ("RateHelper", ["RateHelper", "BootstrapHelper"]),
    ("Index", ["Index"]),
    ("Payoff", ["Payoff"]),
    ("Exercise", ["Exercise"]),
    ("CashFlow", ["CashFlow", "Coupon"]),
    ("CouponPricer", ["FloatingRateCouponPricer"]),
    ("Quote", ["Quote"]),
    ("Calendar", ["Calendar"]),
    ("DayCounter", ["DayCounter"]),
    ("Currency", ["Currency"]),
    ("Optimizer", ["OptimizationMethod", "CostFunction", "EndCriteria"]),
    ("Calibration", ["CalibrationHelper", "BlackCalibrationHelper"]),
    ("Fdm", ["FdmLinearOp", "FdmLinearOpComposite", "Fdm1dMesher",
             "FdmMesher", "FdmStepCondition", "FdmInnerValueCalculator"]),
    ("Math", ["GaussianQuadrature", "Interpolation", "RiskNeutralDensityCalculator"]),
]

# Symbols that are pure plumbing for the SWIG layer and only ever add
# noise to a search result.
NOISE_PREFIXES = ("SWIG", "cvar_", "_")
NOISE_SUFFIXES = ("Vector", "Ptr")
NOISE_METHODS = {
    "thisown", "this", "append", "assign", "back", "begin", "capacity", "clear",
    "empty", "end", "erase", "front", "insert", "iterator", "pop", "pop_back",
    "push_back", "rbegin", "rend", "reserve", "resize", "size", "swap",
}


@dataclass
class Overload:
    """One constructor or method signature as declared in the C++ source."""

    args: list = field(default_factory=list)   # [{"type", "name", "default"}]
    returns: str = ""
    raw: str = ""


@dataclass
class Symbol:
    name: str
    kind: str                                  # "class" | "function"
    category: str                              # see CATEGORY_BASES, else "Other"
    bases: list = field(default_factory=list)  # MRO, closest first
    constructors: list = field(default_factory=list)   # [Overload]
    methods: dict = field(default_factory=dict)        # name -> [Overload]
    doc: str = ""

    # Filled in later by harvest.py, from the C++ headers and the
    # QuantLib-SWIG Python corpus rather than from introspection.
    prices: list = field(default_factory=list)      # engines -> instruments they attach to
    engines: list = field(default_factory=list)     # instruments -> engines that accept them
    examples: list = field(default_factory=list)    # verified usage snippets

    def to_dict(self):
        return asdict(self)


# ---------------------------------------------------------------------------
# Signature parsing
# ---------------------------------------------------------------------------

# ext::shared_ptr< Foo > const &   ->  Foo
_SHARED_PTR = re.compile(r"(?:ext|boost|std)::shared_ptr<\s*(.+?)\s*>")
_VECTOR = re.compile(r"std::vector<\s*(.+?)\s*(?:,\s*std::allocator<.+?>\s*)?>")
_QUALIFIERS = re.compile(r"\b(const|volatile)\b|[&*]")
_TEMPLATE_NS = re.compile(r"\b(?:QuantLib|std|ext|boost)::")

# name(ArgList) -> ReturnType
_DECL = re.compile(r"^\s*(\w+)\s*\((.*)\)\s*(?:->\s*(.+?))?\s*$")


def clean_type(text: str) -> str:
    """Reduce a C++ declared type to the name a Python caller actually passes.

    The bindings hide smart pointers and references entirely - a parameter
    declared ext::shared_ptr<GeneralizedBlackScholesProcess> const & is just
    a GeneralizedBlackScholesProcess at the call site - so showing the raw
    C++ to an LLM invites it to reproduce noise it cannot type in Python.
    """

    previous = None

    # shared_ptr and vector nest, so unwrap until it stops changing.
    while previous != text:
        previous = text
        text = _SHARED_PTR.sub(r"\1", text)
        text = _VECTOR.sub(r"[\1]", text)

    text = _QUALIFIERS.sub("", text)
    text = _TEMPLATE_NS.sub("", text)

    return " ".join(text.split())


def split_args(text: str) -> list:
    """Split an argument list on commas that aren't inside <> or ()."""

    parts, depth, current = [], 0, ""

    for char in text:
        if char in "<(":
            depth += 1
        elif char in ">)":
            depth -= 1

        if char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char

    if current.strip():
        parts.append(current)

    return [p.strip() for p in parts if p.strip()]


def parse_arg(text: str) -> dict:
    """Turn one declared parameter into {type, name, default}."""

    default = None

    if "=" in text:
        text, _, default = text.partition("=")
        text, default = text.strip(), default.strip()

    text = clean_type(text)
    tokens = text.split(" ")

    # Everything but the last token is the type; a bare type with no
    # parameter name (legal in C++) keeps an empty name.
    if len(tokens) >= 2:
        type_name, arg_name = " ".join(tokens[:-1]), tokens[-1]
    else:
        type_name, arg_name = text, ""

    return {"type": type_name, "name": arg_name, "default": default}


def parse_overloads(doc: str, drop_self: bool = True) -> list:
    """Extract every declaration line from a SWIG docstring."""

    overloads = []

    for line in (doc or "").splitlines():
        line = line.strip()

        if not line or "(" not in line:
            continue

        match = _DECL.match(line)

        if not match:
            continue

        _, arg_text, returns = match.groups()
        args = [parse_arg(a) for a in split_args(arg_text)]

        # SWIG declares the bound instance as an explicit first parameter.
        if drop_self and args and args[0]["name"] == "self":
            args = args[1:]

        overloads.append(
            Overload(
                args=[a for a in args if a["type"] not in ("void", "")],
                returns=clean_type(returns or ""),
                raw=line,
            )
        )

    return overloads


# ---------------------------------------------------------------------------
# Walking the module
# ---------------------------------------------------------------------------

def signature_overload(obj: Any) -> list:
    """One overload read from a pure-Python callable via inspect."""

    try:
        signature = inspect.signature(obj)
    except (TypeError, ValueError):
        return []

    args = []

    for parameter in signature.parameters.values():
        if parameter.name == "self" or parameter.kind is parameter.VAR_KEYWORD:
            continue

        default = parameter.default

        args.append({
            "type": "" if parameter.annotation is parameter.empty
                    else str(parameter.annotation),
            "name": parameter.name,
            "default": None if default is parameter.empty else repr(default),
        })

    return [Overload(args=args, returns="", raw=f"{obj.__name__}{signature}")]


def categorise(obj: Any) -> tuple:
    """Return (category, base class names) for a class."""

    bases = [b.__name__ for b in obj.__mro__[1:] if b.__name__ != "object"]
    base_set = set(bases)

    for category, markers in CATEGORY_BASES:
        if base_set.intersection(markers):
            return category, bases

    return "Other", bases


def is_noise(name: str) -> bool:
    return name.startswith(NOISE_PREFIXES) or name.endswith(NOISE_SUFFIXES)


def collect_methods(obj: Any) -> dict:
    """Public methods of a class, with their parsed signatures."""

    methods = {}

    for name in dir(obj):
        if name.startswith("_") or name in NOISE_METHODS:
            continue

        try:
            member = getattr(obj, name)
        except Exception:
            continue

        if not callable(member):
            continue

        overloads = parse_overloads(getattr(member, "__doc__", "") or "")

        if overloads:
            methods[name] = [o.__dict__ for o in overloads]

    return methods


def build_symbols(module) -> dict:
    """Every documented QuantLib symbol, keyed by name."""

    symbols = {}

    for name in dir(module):
        if is_noise(name):
            continue

        try:
            obj = getattr(module, name)
        except Exception:
            continue

        if inspect.isclass(obj):
            category, bases = categorise(obj)

            constructors = parse_overloads(getattr(obj.__init__, "__doc__", "") or "")

            symbols[name] = Symbol(
                name=name,
                kind="class",
                category=category,
                bases=bases,
                constructors=[o.__dict__ for o in constructors],
                methods=collect_methods(obj),
                doc=(inspect.getdoc(obj) or "").strip(),
            )

        elif callable(obj):
            overloads = parse_overloads(getattr(obj, "__doc__", "") or "", drop_self=False)

            # QuantLib-SWIG adds hand-written Python dispatchers on top of
            # the generated classes - MCEuropeanEngine(process, "pseudorandom")
            # picks between MCPREuropeanEngine and MCLDEuropeanEngine. They
            # carry no SWIG docstring, but they are ordinary Python
            # functions, so inspect can read them - and they are the form
            # the examples actually use, so leaving them out would mean the
            # index disagreed with its own snippets.
            if not overloads:
                overloads = signature_overload(obj)

            if not overloads:
                continue

            symbols[name] = Symbol(
                name=name,
                kind="function",
                category="Function",
                constructors=[o.__dict__ for o in overloads],
                doc=(inspect.getdoc(obj) or "").strip(),
            )

    return symbols
