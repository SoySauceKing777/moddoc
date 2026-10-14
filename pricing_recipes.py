"""Declarative QuantLib pricing recipes: data an agent may propose, code it may not.

A recipe names QuantLib objects by *shape* from the closed allow-list below,
wires them to typed inputs, and says which engine prices the instrument and
which engine of a different numerical class cross-checks it. The interpreter
here is the only code that calls a QuantLib constructor - a recipe never names
a Python attribute, so nothing an agent writes is ever executed. A recipe
becomes a registered adapter only after a named reviewer approves it, and the
approved recipes load into `pricing_engine.ADAPTERS` from
`quant_model_sources/pricing_recipes/` when the pricing layer is imported.

This module imports no QuantLib and no `pricing_engine`: the pricing layer
imports it, and the catalogue and the pricer-search agent import it, so it has
to sit beneath all three.
"""
from __future__ import annotations
import json
import math
import os
import re
from collections import namedtuple
from datetime import date
from pathlib import Path

from workbench_store import digest, now
from workbook_specification import (DAY_COUNTS, RATE_BOUND, STEP_RANGE, VOLATILITY_BOUND, missing, numeric,
                                    percent_issue)

ROOT = Path(__file__).parent
# Overridable so a test's worker subprocesses read the same scratch directory
# the test wrote; the repository directory is the one the workbench serves.
RECIPES_DIR = Path(os.environ.get("QM_RECIPES_DIR") or ROOT / "quant_model_sources" / "pricing_recipes")
# The one QuantLib release every number in this repository was checked against.
QUANTLIB_VERSION = "1.43"
RECIPE_VERSION = "pricing-recipe.v1"
RECIPE_INTERPRETER_VERSION = "recipe-interpreter.v4"
# Interpreters whose approved recipes this one builds and prices identically.
# v3 only added kinds and shapes, and refuses zero volatility up front for
# engines that already refused it (or priced it wrongly); every v2 recipe
# builds the same objects from the same inputs. v4 only adds: a price may sum
# weighted legs (a composite of QuantLib instruments), and kinds and shapes
# for discount factors, cash dividends and a volatility the value must not
# depend on. A single-instrument recipe prices exactly as before. An
# interpreter that changes how an existing shape builds must not be listed
# here: its recipes are then re-dry-run and re-approved.
COMPATIBLE_INTERPRETERS = ("recipe-interpreter.v3", "recipe-interpreter.v2")
RECIPE_FAMILY = "recipe"
COMMON = ("valuation_date", "currency")
RESERVED_IDS = ("asof",)
LIMITS = {"objects": 40, "inputs": 25}
QUOTATION_BASES = ("per_unit", "per_unit_futures_style", "npv")
SIGN_CONVENTIONS = ("long", "receive_minus_pay")
TREE_NAMES = ("crr", "jr", "eqp", "trigeorgis", "tian", "lr", "joshi4")
PURE_PYTHON_METHODS = ("option_value",)
RECIPE_KEYS = {"recipe_version", "adapter", "label", "card_label", "model_family_label", "inputs", "objects",
               "price", "cross_check", "pure_python", "quotation", "limitations", "rationale"}
_NAME = re.compile(r"[a-z][a-z0-9_]{2,40}")


class RecipeError(ValueError):
    """A recipe the interpreter will not build. The message is the feedback."""


def catalogue_key():
    """What a recipe was approved against: the library and the interpreter."""
    return f"{QUANTLIB_VERSION}+{RECIPE_INTERPRETER_VERSION}"


def approval_keys():
    """The catalogue keys under which an approval still stands."""
    return {f"{QUANTLIB_VERSION}+{version}" for version in (RECIPE_INTERPRETER_VERSION, *COMPATIBLE_INTERPRETERS)}


def recipe_digest(recipe):
    return digest(recipe)


# ---------------------------------------------------------------------------
# Kinds: what an input is. Each carries a typed check on the supplied value,
# a converter to the QuantLib argument (given the pricing worker's helpers,
# so a refused day count reads exactly as it does for a hand-written adapter),
# and whether a recipe may write one as a literal.
# ---------------------------------------------------------------------------

Kind = namedtuple("Kind", "check convert literal gloss")


def _iso(value):
    try:
        date.fromisoformat(value)
        return True
    except (TypeError, ValueError):
        return False


def _number(value, *, positive=False, nonnegative=False):
    if not numeric(value): return "finite number required"
    if positive and value <= 0: return "positive number required"
    if nonnegative and value < 0: return "nonnegative number required"
    return None


def _count(value):
    # A workbook stores every number as a float, so 3.0 is a count of three.
    if not numeric(value) or not float(value).is_integer() or not 0 <= value <= 100000:
        return "whole number between 0 and 100000 required"
    return None


def _spellings(options):
    """Each canonical choice under the spellings a workbook uses for it:
    case, spaces, hyphens and a joining 'and' ignored ('Down-and-Out',
    'DownOut' and 'down_out' are one choice). An abbreviation such as 'DO'
    is not a spelling, and stays a mapping the reviewer resolves."""
    forms = {}
    for canonical in options:
        forms[canonical.replace("_", "")] = canonical
        forms[canonical.replace("_", "and")] = canonical
    return forms


def _canonical(value, options):
    if not isinstance(value, str): return None
    return _spellings(options).get(re.sub(r"[^a-z]", "", value.lower()))


def _choice(options, gloss):
    """A kind whose value is one of `options`, converted to the QuantLib enum
    member named beside it. A literal is allowed: a contract fixes it."""
    names = ", ".join(options)
    return Kind(lambda v: None if _canonical(v, options) else f"expected {names}",
                lambda v, h: options[_canonical(v, options)](h["ql"]), True, f"one of {names}; {gloss}")


KINDS = {
    "date": Kind(lambda v: None if _iso(v) else "expected ISO date",
                 lambda v, h: h["qdate"](v), False, "an ISO date on or after the valuation date, such as an expiry"),
    "dates": Kind(lambda v: None if isinstance(v, list) and v and all(_iso(d) for d in v) else "expected a non-empty list of ISO dates",
                  lambda v, h: [h["qdate"](d) for d in v], False,
                  "a list of ISO dates on or after the valuation date: Bermudan exercise dates, or an Asian option's remaining fixing dates"),
    "day_count": Kind(lambda v: None if v in DAY_COUNTS else "expected " + ", ".join(DAY_COUNTS),
                      lambda v, h: h["dc"](v), False, "one of " + ", ".join(DAY_COUNTS)),
    "price": Kind(lambda v: _number(v, positive=True), lambda v, h: h["number"](v, "price", True), False,
                  "a positive spot, forward, futures, strike, barrier level or cash amount"),
    "rate": Kind(lambda v: _number(v) or percent_issue(v, RATE_BOUND), lambda v, h: h["number"](v, "rate"), False,
                 "a decimal continuously compounded rate or yield; negative values allowed"),
    "volatility": Kind(lambda v: _number(v, nonnegative=True) or percent_issue(v, VOLATILITY_BOUND),
                       lambda v, h: h["number"](v, "volatility"), False, "a decimal annual volatility"),
    "number": Kind(lambda v: _number(v), lambda v, h: h["number"](v, "number"), True, "a finite number"),
    "steps": Kind(lambda v: None if type(v) is int and STEP_RANGE[0] <= v <= STEP_RANGE[1]
                  else f"integer between {STEP_RANGE[0]} and {STEP_RANGE[1]} required",
                  lambda v, h: int(v), True, f"an integer lattice or grid step count between {STEP_RANGE[0]} and {STEP_RANGE[1]}"),
    # A literal is allowed here because a model can fix it: a call-only digital
    # has no option-type cell to map, and the literal is visible in the recipe.
    "option_type": Kind(lambda v: None if v in ("call", "put") else "expected call, put",
                        lambda v, h: h["ql"].Option.Call if v == "call" else h["ql"].Option.Put, True,
                        "call or put; a literal only where the model itself fixes it, such as a call-only digital"),
    "tree_name": Kind(lambda v: None if v in TREE_NAMES else "expected " + ", ".join(TREE_NAMES),
                      lambda v, h: str(v), True, "one of " + ", ".join(TREE_NAMES)),
    "currency": Kind(lambda v: None if isinstance(v, str) and re.fullmatch(r"[A-Z]{3}", v) else "expected an ISO-4217 code",
                     lambda v, h: str(v), False, "an ISO-4217 currency code"),
    "barrier_type": _choice({"down_in": lambda ql: ql.Barrier.DownIn, "down_out": lambda ql: ql.Barrier.DownOut,
                             "up_in": lambda ql: ql.Barrier.UpIn, "up_out": lambda ql: ql.Barrier.UpOut},
                            "which side the single barrier sits on and whether touching it knocks the option in or out"),
    "double_barrier_type": _choice({"knock_in": lambda ql: ql.DoubleBarrier.KnockIn,
                                    "knock_out": lambda ql: ql.DoubleBarrier.KnockOut},
                                   "whether touching either barrier knocks the option in or out"),
    "average_type": _choice({"arithmetic": lambda ql: ql.Average.Arithmetic, "geometric": lambda ql: ql.Average.Geometric},
                            "how an Asian option averages its fixings"),
    "count": Kind(_count, lambda v, h: int(v), True,
                  "a whole number, such as how many of an Asian option's fixings are already past (0 for a fresh option)"),
    "variance": Kind(lambda v: _number(v, positive=True) or percent_issue(v, VOLATILITY_BOUND ** 2),
                     lambda v, h: h["number"](v, "variance", True), False,
                     "a positive decimal variance (volatility squared), such as a Heston initial or long-run variance"),
    "model_parameter": Kind(lambda v: _number(v, positive=True), lambda v, h: h["number"](v, "model parameter", True), False,
                            "a positive model parameter: a mean-reversion speed, a volatility of volatility, a jump intensity or a jump volatility"),
    "correlation": Kind(lambda v: _number(v) or (None if -1 <= v <= 1 else "correlation between -1 and 1 required"),
                        lambda v, h: h["number"](v, "correlation"), False, "a correlation between -1 and 1"),
    "discount_factor": Kind(lambda v: _number(v, positive=True) or (None if v <= 1.5 else "a discount factor above 1.5 is not plausible"),
                            lambda v, h: h["number"](v, "discount factor", True), False,
                            "a risk-free discount factor from the valuation date to a date, such as 0.8677"),
    "amounts": Kind(lambda v: None if isinstance(v, list) and v and all(_number(a, nonnegative=True) is None for a in v)
                    else "expected a non-empty list of non-negative amounts",
                    lambda v, h: [h["number"](a, "amount") for a in v], False,
                    "a list of non-negative cash amounts, such as dividends per share, in the order of their dates"),
    # Literal only. A parity composite (call minus put at one strike) needs a
    # process to build, but its value does not depend on the volatility; the
    # interpreter proves that on every pricing by pricing again at another
    # volatility and refusing if the value moves.
    "nuisance_volatility": Kind(lambda v: _number(v, positive=True) or (None if v <= VOLATILITY_BOUND else
                                                                         f"volatility above {VOLATILITY_BOUND} is not plausible"),
                                lambda v, h: h["number"](v, "volatility", True) * h.get("nuisance_scale", 1.0), True,
                                "a literal volatility the recipe's value provably does not depend on (a parity composite only)"),
}


# ---------------------------------------------------------------------------
# Shapes: what the interpreter can build. `args` are kinds, or the `builds`
# of an earlier object. The factory is the only place a constructor is named,
# and it is named here, never by the recipe.
# ---------------------------------------------------------------------------

# `rejects_zero_vol` marks an engine the interpreter refuses to run on a zero
# volatility input: QuantLib either refuses the degenerate case itself, fails
# on it with an error that names something else, or - for the analytic double
# barrier and the Deng-Li-Zhou-style approximations - returns a wrong number.
Shape = namedtuple("Shape", "args builds numerical_class rejects_zero_vol factory note")
# An argument of kind `number` takes any numeric input: a cash amount a
# workbook labels as a price is still a number.
COMPATIBLE = {"number": ("number", "price", "rate", "volatility")}


def _quote(ql, h, price):
    return ql.QuoteHandle(ql.SimpleQuote(price))


# Curves, volatilities and American exercise windows are anchored at the
# valuation date by the framework, never by the recipe: there is nothing to
# get wrong, so the argument does not exist.
def _flat_forward(ql, h, rate, day_count):
    return ql.YieldTermStructureHandle(ql.FlatForward(h["asof"], rate, day_count))


def _constant_vol(ql, h, volatility, day_count):
    return ql.BlackVolTermStructureHandle(ql.BlackConstantVol(h["asof"], ql.NullCalendar(), volatility, day_count))


def _american(ql, h, latest):
    return ql.AmericanExercise(h["asof"], latest)


def _discount_curve(ql, h, maturity, factor):
    # Two nodes, exact at the one given. Between them QuantLib interpolates
    # log-linearly, i.e. at the flat continuously compounded rate the factor
    # implies; a recipe using it says so in its limitations.
    return ql.YieldTermStructureHandle(ql.DiscountCurve([h["asof"], maturity], [1.0, factor], ql.Actual365Fixed()))


def _zero_curve(ql, h):
    return ql.YieldTermStructureHandle(ql.FlatForward(h["asof"], 0.0, ql.Actual365Fixed()))


def _nuisance_vol(ql, h, volatility):
    return ql.BlackVolTermStructureHandle(ql.BlackConstantVol(h["asof"], ql.NullCalendar(), volatility, ql.Actual365Fixed()))


def _dividends(ql, h, dates, amounts):
    if len(dates) != len(amounts):
        raise ValueError(f"{len(dates)} dividend date(s) but {len(amounts)} amount(s)")
    return ql.DividendVector(dates, amounts)


def _constructor(name):
    return lambda ql, h, *args: getattr(ql, name)(*args)


def _process(name, note):
    return Shape(("quote", "yield_ts", "yield_ts", "vol_ts"), "process", None, False, _constructor(name), note)


def _tree(name):
    return Shape(("process", "steps"), "engine", "tree", True, _constructor(name),
                 f"{name[8:-13]} binomial lattice on a Black-Scholes-type process; European, American or Bermudan exercise; "
                 "PlainVanillaPayoff only (refuses digital payoffs); refuses zero volatility.")


def _two_asset_matrix(name):
    # QuantLib's basket engines take a vector of processes and a correlation
    # matrix; a spread has exactly two legs, so the recipe gives two processes
    # and one correlation and the framework builds the rest.
    return lambda ql, h, first, second, rho: getattr(ql, name)([first, second], ql.Matrix([[1.0, rho], [rho, 1.0]]))


_EUROPEAN_BARRIER = ("European exercise only (QuantLib refuses American or Bermudan here; the binomial barrier engine takes them, "
                     "and then has no cross-check of another class).")
_ASIAN_ARITHMETIC = "arithmetic average only (QuantLib refuses a geometric average here)"
_HESTON_ARGS = ("(risk-free curve, dividend curve, spot quote, v0 initial variance, kappa mean-reversion speed, theta long-run variance, "
                "sigma volatility of variance, rho spot-variance correlation) - QuantLib's order: the curves come BEFORE the spot, "
                "unlike BlackScholesMertonProcess")


SHAPES = {
    "SimpleQuote": Shape(("price",), "quote", None, False, _quote, "A market level: spot, forward or futures price."),
    "FlatForward": Shape(("rate", "day_count"), "yield_ts", None, False, _flat_forward,
                         "A flat continuously compounded curve anchored at the valuation date; one for the risk-free rate, another for a dividend yield or foreign rate."),
    "BlackConstantVol": Shape(("volatility", "day_count"), "vol_ts", None, False, _constant_vol,
                              "A constant Black volatility anchored at the valuation date."),
    "PlainVanillaPayoff": Shape(("option_type", "price"), "payoff", None, False, _constructor("PlainVanillaPayoff"),
                                "max(S-K, 0) for a call, max(K-S, 0) for a put; the price is the strike."),
    "AssetOrNothingPayoff": Shape(("option_type", "price"), "payoff", None, False, _constructor("AssetOrNothingPayoff"),
                                  "Digital paying the asset when in the money at the strike."),
    "CashOrNothingPayoff": Shape(("option_type", "price", "number"), "payoff", None, False, _constructor("CashOrNothingPayoff"),
                                 "Digital paying a fixed cash amount (third argument) when in the money at the strike."),
    "EuropeanExercise": Shape(("date",), "exercise", None, False, _constructor("EuropeanExercise"), "Exercise on the expiry date only."),
    "AmericanExercise": Shape(("date",), "exercise", None, False, _american,
                              "Exercise at any time from the valuation date to the expiry date given."),
    "BermudanExercise": Shape(("dates",), "exercise", None, False, _constructor("BermudanExercise"), "Exercise on a list of dates."),
    "BlackScholesMertonProcess": _process("BlackScholesMertonProcess",
                                          "Lognormal spot: (spot quote, dividend-yield curve, risk-free curve, volatility)."),
    "GarmanKohlagenProcess": _process("GarmanKohlagenProcess",
                                      "FX spot: (spot quote, foreign curve, domestic curve, volatility). QuantLib's own spelling."),
    "GeneralizedBlackScholesProcess": _process("GeneralizedBlackScholesProcess",
                                               "Lognormal underlying with explicit carry: (quote, dividend curve, risk-free curve, volatility)."),
    "BlackProcess": Shape(("quote", "yield_ts", "vol_ts"), "process", None, False, _constructor("BlackProcess"),
                          "A forward or futures price with no drift: (forward quote, risk-free curve, volatility)."),
    "VanillaOption": Shape(("payoff", "exercise"), "instrument", None, False, _constructor("VanillaOption"),
                           "A single-asset option on a payoff with an exercise."),
    "AnalyticEuropeanEngine": Shape(("process",), "engine", "analytic", False, _constructor("AnalyticEuropeanEngine"),
                                    "Closed-form Black-Scholes; European exercise only, any payoff above."),
    "AnalyticDigitalAmericanEngine": Shape(("process",), "engine", "analytic", False, _constructor("AnalyticDigitalAmericanEngine"),
                                           "Closed form for American cash-or-nothing and asset-or-nothing digitals."),
    "BinomialVanillaEngine": Shape(("process", "tree_name", "steps"), "engine", "tree", True, _constructor("BinomialVanillaEngine"),
                                   "Binomial lattice with a named tree (crr, jr, eqp, trigeorgis, tian, lr, joshi4); European, American or Bermudan exercise; "
                                   "PlainVanillaPayoff only (refuses digital payoffs); refuses zero volatility."),
    **{name: _tree(name) for name in ("BinomialCRRVanillaEngine", "BinomialJRVanillaEngine", "BinomialEQPVanillaEngine",
                                      "BinomialTrigeorgisVanillaEngine", "BinomialTianVanillaEngine",
                                      "BinomialLRVanillaEngine", "BinomialJ4VanillaEngine")},
    "FdBlackScholesVanillaEngine": Shape(("process", "steps", "steps"), "engine", "finite_difference", False,
                                         _constructor("FdBlackScholesVanillaEngine"),
                                         "Finite differences: (process, time steps, space steps); European or American exercise; "
                                         "accepts plain and digital payoffs, so it is the cross-check for a digital."),
    "BaroneAdesiWhaleyApproximationEngine": Shape(("process",), "engine", "analytic_approximation", False,
                                                  _constructor("BaroneAdesiWhaleyApproximationEngine"),
                                                  "Barone-Adesi-Whaley closed-form approximation for American vanilla options."),
    "BjerksundStenslandApproximationEngine": Shape(("process",), "engine", "analytic_approximation", False,
                                                   _constructor("BjerksundStenslandApproximationEngine"),
                                                   "Bjerksund-Stensland closed-form approximation for American vanilla options."),
    # American vanilla, beyond the approximations above.
    "QdFpAmericanEngine": Shape(("process",), "engine", "integral_equation", False, _constructor("QdFpAmericanEngine"),
                                "Andersen-Lake-Offengenden fixed-point solution of the early-exercise boundary integral equation; "
                                "American vanilla only; accurate to far better than the approximations, so it cross-checks a lattice "
                                "or grid tightly; accepts negative rates."),
    "QdPlusAmericanEngine": Shape(("process",), "engine", "analytic_approximation", False, _constructor("QdPlusAmericanEngine"),
                                  "Li's QD+ approximation of the early-exercise boundary; American vanilla only."),
    "JuQuadraticApproximationEngine": Shape(("process",), "engine", "analytic_approximation", True,
                                            _constructor("JuQuadraticApproximationEngine"),
                                            "Ju-Zhong quadratic approximation; American vanilla only; refuses negative rates and zero volatility."),
    # Single and double barrier options.
    "BarrierOption": Shape(("barrier_type", "price", "number", "payoff", "exercise"), "instrument", None, False,
                           _constructor("BarrierOption"),
                           "A single-barrier option: (barrier type, barrier level, rebate paid on knock-out - or at expiry when a "
                           "knock-in never triggers - payoff, exercise). QuantLib refuses a spot already beyond the barrier "
                           "('barrier touched'); monitoring is continuous."),
    "AnalyticBarrierEngine": Shape(("process",), "engine", "analytic", True, _constructor("AnalyticBarrierEngine"),
                                   "Merton / Reiner-Rubinstein closed form for continuously monitored single barriers; "
                                   + _EUROPEAN_BARRIER),
    "FdBlackScholesBarrierEngine": Shape(("process", "steps", "steps"), "engine", "finite_difference", False,
                                         _constructor("FdBlackScholesBarrierEngine"),
                                         "Finite differences for single barriers: (process, time steps, space steps); "
                                         "use several hundred of each, since a coarse grid misprices near the barrier; "
                                         + _EUROPEAN_BARRIER),
    "BinomialBarrierEngine": Shape(("process", "tree_name", "steps"), "engine", "tree", True, _constructor("BinomialBarrierEngine"),
                                   "Binomial lattice with a named tree for single barriers; European, American or Bermudan "
                                   "exercise; converges slowly, so use hundreds of steps; refuses zero volatility."),
    "DoubleBarrierOption": Shape(("double_barrier_type", "price", "price", "number", "payoff", "exercise"), "instrument", None, False,
                                 _constructor("DoubleBarrierOption"),
                                 "A double-barrier option: (knock type, lower barrier, upper barrier, rebate, payoff, exercise)."),
    "AnalyticDoubleBarrierEngine": Shape(("process",), "engine", "analytic", True, _constructor("AnalyticDoubleBarrierEngine"),
                                         "Ikeda-Kunitomo series for continuously monitored double barriers; European exercise only; "
                                         "refuses zero volatility (QuantLib would return 0 there)."),
    "BinomialDoubleBarrierEngine": Shape(("process", "tree_name", "steps"), "engine", "tree", True,
                                         _constructor("BinomialDoubleBarrierEngine"),
                                         "Binomial lattice with a named tree for double barriers; European, American or Bermudan "
                                         "exercise; use hundreds of steps; refuses zero volatility."),
    # Discretely averaged Asian options.
    "DiscreteAveragingAsianOption": Shape(("average_type", "number", "count", "dates", "payoff", "exercise"), "instrument", None, False,
                                          _constructor("DiscreteAveragingAsianOption"),
                                          "An average-price Asian option: (average type, running accumulator, past fixings, "
                                          "remaining fixing dates, payoff, exercise). The accumulator is the SUM of the past "
                                          "fixings for an arithmetic average and their PRODUCT for a geometric one; for a fresh "
                                          "option write 0 (arithmetic) or 1 (geometric) and 0 past fixings as literals."),
    "TurnbullWakemanAsianEngine": Shape(("process",), "engine", "analytic_approximation", False,
                                        _constructor("TurnbullWakemanAsianEngine"),
                                        "Turnbull-Wakeman moment-matching approximation; " + _ASIAN_ARITHMETIC + "."),
    "ChoiAsianEngine": Shape(("process",), "engine", "numerical_integration", True, _constructor("ChoiAsianEngine"),
                             "Choi's quadrature method, close to exact; " + _ASIAN_ARITHMETIC + "; refuses zero volatility."),
    "FdBlackScholesAsianEngine": Shape(("process", "steps", "steps", "steps"), "engine", "finite_difference", True,
                                       _constructor("FdBlackScholesAsianEngine"),
                                       "Finite differences: (process, time steps, space steps, average steps); "
                                       + _ASIAN_ARITHMETIC + "; a coarse grid is off by tenths of a percent; refuses zero volatility."),
    "AnalyticDiscreteGeometricAveragePriceAsianEngine": Shape(("process",), "engine", "analytic", False,
                                                              _constructor("AnalyticDiscreteGeometricAveragePriceAsianEngine"),
                                                              "Closed form for a GEOMETRIC discrete average only. No other shape "
                                                              "prices a geometric average, so its cross-check will be blocked."),
    # Two-asset spread options.
    "SpreadBasketPayoff": Shape(("payoff",), "basket_payoff", None, False, _constructor("SpreadBasketPayoff"),
                                "A spread payoff: the plain vanilla payoff applied to (first asset - second asset)."),
    "BasketOption": Shape(("basket_payoff", "exercise"), "instrument", None, False, _constructor("BasketOption"),
                          "A two-asset option on a basket payoff with an exercise; European exercise for the spread engines."),
    "KirkEngine": Shape(("process", "process", "correlation"), "engine", "analytic_approximation", False,
                        _constructor("KirkEngine"),
                        "Kirk's approximation for a spread on two futures prices: (first BlackProcess, second BlackProcess, "
                        "correlation). It reads each quote as a futures price, so give it BlackProcess legs only."),
    "BjerksundStenslandSpreadEngine": Shape(("process", "process", "correlation"), "engine", "analytic_approximation", False,
                                            _constructor("BjerksundStenslandSpreadEngine"),
                                            "Bjerksund-Stensland spread approximation: (first process, second process, correlation); "
                                            "any Black-Scholes-type processes."),
    "ChoiBasketEngine": Shape(("process", "process", "correlation"), "engine", "numerical_integration", True,
                              _two_asset_matrix("ChoiBasketEngine"),
                              "Choi's quadrature method, close to exact, on a two-asset spread: (first process, second process, "
                              "correlation); refuses zero volatility."),
    # Stochastic volatility: Heston, and Bates (Heston with lognormal jumps).
    "HestonProcess": Shape(("yield_ts", "yield_ts", "quote", "variance", "model_parameter", "variance", "model_parameter",
                            "correlation"), "heston_process", None, False, _constructor("HestonProcess"), _HESTON_ARGS + "."),
    "HestonModel": Shape(("heston_process",), "heston_model", None, False, _constructor("HestonModel"),
                         "The Heston model on a HestonProcess; its engines take the model, not the process."),
    "AnalyticHestonEngine": Shape(("heston_model",), "engine", "analytic", False, _constructor("AnalyticHestonEngine"),
                                  "Heston's semi-closed form (Fourier integral of the characteristic function); European exercise only."),
    "FdHestonVanillaEngine": Shape(("heston_model", "steps", "steps", "steps"), "engine", "finite_difference", False,
                                   _constructor("FdHestonVanillaEngine"),
                                   "Finite differences on the Heston PDE: (model, time steps, spot steps, variance steps); "
                                   "European or American exercise (an American Heston option has no second engine to cross-check it)."),
    "BatesProcess": Shape(("yield_ts", "yield_ts", "quote", "variance", "model_parameter", "variance", "model_parameter",
                           "correlation", "model_parameter", "number", "model_parameter"), "bates_process", None, False,
                          _constructor("BatesProcess"),
                          _HESTON_ARGS + ", then lambda jump intensity, nu mean log jump size (may be negative), "
                          "delta jump-size volatility."),
    "BatesModel": Shape(("bates_process",), "bates_model", None, False, _constructor("BatesModel"),
                        "The Bates model on a BatesProcess; its engines take the model, not the process."),
    "BatesEngine": Shape(("bates_model",), "engine", "analytic", False, _constructor("BatesEngine"),
                         "Bates's semi-closed form; European exercise only."),
    "FdBatesVanillaEngine": Shape(("bates_model", "steps", "steps", "steps"), "engine", "finite_difference", False,
                                  _constructor("FdBatesVanillaEngine"),
                                  "Finite differences on the Bates partial integro-differential equation: (model, time steps, "
                                  "spot steps, variance steps); European or American exercise."),
    # Forwards as composites (interpreter v4): discounting to one date, cash
    # dividends, and the volatility a parity composite does not depend on.
    "DiscountCurve": Shape(("date", "discount_factor"), "yield_ts", None, False, _discount_curve,
                           "A risk-free curve from one discount factor to one date, exact at that date; between the "
                           "valuation date and it, the flat continuously compounded rate the factor implies."),
    "ZeroYieldCurve": Shape((), "yield_ts", None, False, _zero_curve,
                            "A zero-rate curve: the dividend curve when dividends are given as cash amounts instead."),
    "NuisanceConstantVol": Shape(("nuisance_volatility",), "vol_ts", None, False, _nuisance_vol,
                                 "A constant volatility for a parity composite (call minus put at one strike), whose value "
                                 "does not depend on it; the interpreter refuses the recipe on any pricing where it does."),
    "DividendSchedule": Shape(("dates", "amounts"), "dividends", None, False, _dividends,
                              "Cash dividends: (ex-dates, amounts per share, in the same order)."),
    "AnalyticDividendEuropeanEngine": Shape(("process", "dividends"), "engine", "analytic", False,
                                            _constructor("AnalyticDividendEuropeanEngine"),
                                            "Closed-form Black-Scholes with cash dividends (escrowed): (process, dividends); "
                                            "European exercise only."),
    "FdBlackScholesVanillaEngineWithDividends": Shape(("process", "dividends", "steps", "steps"), "engine", "finite_difference",
                                                      False, lambda ql, h, process, dividends, t, x:
                                                      ql.FdBlackScholesVanillaEngine(process, dividends, t, x),
                                                      "QuantLib's FdBlackScholesVanillaEngine given cash dividends: (process, "
                                                      "dividends, time steps, space steps); cross-checks the dividend engine."),
}
# The QuantLib class each shape constructs, where the shape's own name is not
# one: what the catalogue checks the installed library for.
SHAPE_CLASSES = {"ZeroYieldCurve": "FlatForward", "NuisanceConstantVol": "BlackConstantVol",
                 "DividendSchedule": "DividendVector",
                 "FdBlackScholesVanillaEngineWithDividends": "FdBlackScholesVanillaEngine"}
NUMERICAL_CLASSES = tuple(sorted({s.numerical_class for s in SHAPES.values() if s.numerical_class}))


# ---------------------------------------------------------------------------
# Validation. Every refusal is a RecipeError whose text is what the agent is
# told when it is asked again.
# ---------------------------------------------------------------------------

def _text(value, key, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise RecipeError(f"Recipe needs a {key} of at most {limit} characters")
    return value


def _check_arg(arg, kind, position, owner, inputs, built):
    where = f"argument {position} ({kind}) of {owner!r}"
    if isinstance(arg, dict) and set(arg) == {"input"}:
        spec = inputs.get(arg["input"])
        if spec is None: raise RecipeError(f"{where} names an undeclared input {arg['input']!r}")
        if spec["kind"] not in COMPATIBLE.get(kind, (kind,)):
            raise RecipeError(f"{where} needs kind {kind}; input {arg['input']!r} is declared {spec['kind']}")
    elif isinstance(arg, dict) and set(arg) == {"ref"}:
        builds = built.get(arg["ref"])
        if builds is None: raise RecipeError(f"{where} refers to {arg['ref']!r}, which is not built before it")
        if builds != kind: raise RecipeError(f"{where} needs a {kind}; {arg['ref']!r} builds a {builds}")
    elif isinstance(arg, dict):
        raise RecipeError(f"{where} must be {{\"input\": name}}, {{\"ref\": id}} or a literal")
    else:
        if kind not in KINDS or not KINDS[kind].literal:
            raise RecipeError(f"{where} cannot be a literal; declare an input of kind {kind}")
        problem = KINDS[kind].check(arg)
        if problem: raise RecipeError(f"{where} literal {arg!r}: {problem}")


def _check_object(obj, inputs, built, *, role):
    if not isinstance(obj, dict) or set(obj) != {"id", "shape", "args"}:
        raise RecipeError(f"Each {role} object needs exactly id, shape and args")
    oid = obj["id"]
    if not isinstance(oid, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", oid) or oid in built:
        raise RecipeError(f"Object id {oid!r} is missing, malformed, reserved or repeated")
    shape = SHAPES.get(obj["shape"])
    if shape is None:
        raise RecipeError(f"Unknown QuantLib shape {obj['shape']!r}; the catalogue lists what the interpreter can build")
    args = obj["args"]
    if not isinstance(args, list) or len(args) != len(shape.args):
        raise RecipeError(f"{obj['shape']} takes {len(shape.args)} argument(s): {', '.join(shape.args)}; "
                          f"{oid!r} gives {len(args) if isinstance(args, list) else 'no list'}")
    for position, (arg, kind) in enumerate(zip(args, shape.args), 1):
        _check_arg(arg, kind, position, oid, inputs, built)
    return shape


def _reachable(objects, *roots):
    """Inputs read by the objects the priced instrument and engine depend on."""
    by_id = {o["id"]: o for o in objects}
    seen, stack, inputs = set(), list(roots), set()
    while stack:
        oid = stack.pop()
        if oid in seen or oid not in by_id: continue
        seen.add(oid)
        for a in by_id[oid].get("args") or []:
            if isinstance(a, dict) and "ref" in a: stack.append(a["ref"])
            elif isinstance(a, dict) and "input" in a: inputs.add(a["input"])
    return inputs


MAX_LEGS = 8


def price_legs(price, inputs, built):
    """The instruments a price sums, each with its weight.

    One instrument (`{instrument, engine, result}`) is a single leg of weight
    1. A composite (`{legs, engine, result}`) sums weighted QuantLib NPVs, all
    priced by the same engine: a forward is a call minus a put at the trade
    price. A weight is a literal number, or a declared `number` input,
    optionally negated (`{"input": "quantity", "scale": -1}`).
    """
    if isinstance(price, dict) and "legs" in price:
        if set(price) != {"legs", "engine", "result"}:
            raise RecipeError("a composite price gives legs, engine and result")
        legs = price["legs"]
        if not isinstance(legs, list) or not 2 <= len(legs) <= MAX_LEGS:
            raise RecipeError(f"a composite price sums between 2 and {MAX_LEGS} legs")
        for position, leg in enumerate(legs, 1):
            if not isinstance(leg, dict) or set(leg) != {"instrument", "weight"}:
                raise RecipeError(f"leg {position} gives exactly instrument and weight")
            if built.get(leg["instrument"]) != "instrument":
                raise RecipeError(f"leg {position}: instrument must name an object that builds an instrument")
            weight = leg["weight"]
            if isinstance(weight, dict):
                if set(weight) - {"input", "scale"} or "input" not in weight or weight.get("scale", 1) not in (1, -1):
                    raise RecipeError(f"leg {position}: weight is a number or {{\"input\": name, \"scale\": 1 or -1}}")
                spec = inputs.get(weight["input"])
                if spec is None or spec["kind"] != "number":
                    raise RecipeError(f"leg {position}: weight input {weight['input']!r} must be a declared input of kind number")
            elif isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight == 0:
                raise RecipeError(f"leg {position}: a literal weight must be a finite non-zero number")
        if len({leg["instrument"] for leg in legs}) != len(legs):
            raise RecipeError("each leg prices a different instrument")
        return legs
    if not isinstance(price, dict) or set(price) != {"instrument", "engine", "result"}:
        raise RecipeError("price must give instrument, engine and result (or legs, engine and result)")
    if built.get(price["instrument"]) != "instrument": raise RecipeError("price.instrument must name an object that builds an instrument")
    return [{"instrument": price["instrument"], "weight": 1}]


def validate_recipe(recipe, *, reserved=()):
    """Refuse anything the interpreter would not build exactly as written."""
    if not isinstance(recipe, dict): raise RecipeError("Recipe must be an object")
    unknown = set(recipe) - RECIPE_KEYS
    if unknown: raise RecipeError(f"Unknown recipe keys: {', '.join(sorted(unknown))}")
    if recipe.get("recipe_version") != RECIPE_VERSION: raise RecipeError(f"recipe_version must be {RECIPE_VERSION}")
    adapter = recipe.get("adapter")
    if not isinstance(adapter, str) or not _NAME.fullmatch(adapter):
        raise RecipeError("adapter must be 3 to 41 lowercase letters, digits or underscores, starting with a letter")
    if adapter in reserved: raise RecipeError(f"adapter {adapter!r} is already a hand-written adapter")
    _text(recipe.get("label"), "label", 120)
    _text(recipe.get("rationale"), "rationale")
    for key in ("card_label", "model_family_label"):
        if recipe.get(key) is not None: _text(recipe[key], key, 200)
    inputs = recipe.get("inputs")
    if not isinstance(inputs, dict) or not inputs or len(inputs) > LIMITS["inputs"]:
        raise RecipeError(f"inputs must declare between 1 and {LIMITS['inputs']} named inputs")
    for name, spec in inputs.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", name) or name in COMMON:
            raise RecipeError(f"Input name {name!r} is not allowed ({', '.join(COMMON)} are always present)")
        if not isinstance(spec, dict) or set(spec) - {"kind", "description"} or spec.get("kind") not in KINDS:
            raise RecipeError(f"Input {name!r} needs a kind from {', '.join(sorted(KINDS))}")
        if spec["kind"] == "nuisance_volatility":
            raise RecipeError(f"Input {name!r}: a nuisance volatility is written into the recipe as a literal, never read from a workbook")
    objects = recipe.get("objects")
    if not isinstance(objects, list) or not objects or len(objects) > LIMITS["objects"]:
        raise RecipeError(f"objects must list between 1 and {LIMITS['objects']} QuantLib objects in build order")
    built, shapes = {"asof": "date"}, {}
    for obj in objects:
        shapes[obj["id"] if isinstance(obj, dict) else None] = _check_object(obj, inputs, built, role="pricing")
        built[obj["id"]] = SHAPES[obj["shape"]].builds
    price = recipe.get("price")
    legs = price_legs(price, inputs, built)
    if built.get(price["engine"]) != "engine": raise RecipeError("price.engine must name an object that builds an engine")
    if price["result"] != "NPV": raise RecipeError("Only NPV is a supported result")
    weighted = {leg["weight"]["input"] for leg in legs if isinstance(leg["weight"], dict)}
    nuisance = [o["id"] for o in objects if o["shape"] == "NuisanceConstantVol"]
    if nuisance and len(legs) < 2:
        raise RecipeError(f"{', '.join(nuisance)}: a nuisance volatility is only for a composite of legs whose sum does not depend on it")
    primary = shapes[price["engine"]]
    cross = recipe.get("cross_check")
    if not isinstance(cross, dict) or set(cross) != {"object", "numerical_class"}:
        raise RecipeError("cross_check must give an engine object and its numerical_class")
    xobj = cross["object"]
    twin = next((o for o in objects if isinstance(xobj, dict) and o.get("id") == xobj.get("id")), None)
    if twin is not None:
        # The cross-check may repeat an engine already listed, exactly; a
        # different object under a used id is the ambiguity refused here.
        if twin != xobj:
            raise RecipeError(f"cross_check object id {xobj.get('id')!r} is already used in objects with different content; give the cross-check its own id")
        xshape = shapes[twin["id"]]
    else:
        xshape = _check_object(xobj, inputs, built, role="cross-check")
    if xshape.builds != "engine": raise RecipeError("cross_check.object must build an engine")
    # The workbook stores the model's inputs, not the cross-check's: a step
    # count only the cross-check reads would block every dry run on an input
    # nobody has, so it must be written into the recipe as a literal.
    def named_inputs(items):
        return {a["input"] for o in items for a in (o.get("args") or []) if isinstance(a, dict) and "input" in a}
    pricing_objects = [o for o in objects if o["id"] != xobj.get("id")]
    priced = named_inputs(pricing_objects) | weighted
    reachable = _reachable(objects, *[leg["instrument"] for leg in legs], price["engine"]) | weighted
    only_cross = {a for a in named_inputs([xobj]) if a not in priced} | {a for a in priced if a not in reachable}
    if only_cross:
        raise RecipeError(f"input(s) {', '.join(sorted(only_cross))} are read only by the cross_check (or by objects the "
                          "priced instrument never uses); the workbook does not store them, so write them as literals")
    unused = set(inputs) - priced - named_inputs([xobj])
    if unused:
        raise RecipeError(f"input(s) {', '.join(sorted(unused))} are declared but no object reads them; remove them")
    if xshape.numerical_class == primary.numerical_class:
        raise RecipeError(f"cross_check must use a different numerical class from the pricing engine ({primary.numerical_class})")
    if cross["numerical_class"] != xshape.numerical_class:
        raise RecipeError(f"cross_check.numerical_class must be {xshape.numerical_class} for {cross['object']['shape']}")
    quotation = recipe.get("quotation")
    if (not isinstance(quotation, dict) or set(quotation) != {"unit", "quotation_basis", "sign_convention"}
            or quotation["unit"] != "currency" or quotation["quotation_basis"] not in QUOTATION_BASES
            or quotation["sign_convention"] not in SIGN_CONVENTIONS):
        raise RecipeError(f"quotation must give unit currency, quotation_basis in {', '.join(QUOTATION_BASES)} "
                          f"and sign_convention in {', '.join(SIGN_CONVENTIONS)}")
    pure = recipe.get("pure_python")
    if pure is not None:
        if (not isinstance(pure, dict) or set(pure) != {"method", "as_adapter"} or pure["method"] not in PURE_PYTHON_METHODS
                or not isinstance(pure["as_adapter"], str)):
            raise RecipeError(f"pure_python must be null or name a method in {', '.join(PURE_PYTHON_METHODS)} and the adapter whose input names it takes")
    limitations = recipe.get("limitations")
    if not isinstance(limitations, list) or any(not isinstance(x, str) or len(x) > 2000 for x in limitations) or len(limitations) > 20:
        raise RecipeError("limitations must be a list of up to 20 sentences")
    return recipe


def validate_recipe_inputs(recipe, inputs):
    """Presence and kind checks on supplied inputs; the list is the reviewer's to-do."""
    issues = []
    if not isinstance(inputs, dict): return ["Inputs must be an object"]
    for name in COMMON + tuple(recipe["inputs"]):
        if missing(inputs.get(name)): issues.append(f"Missing input: {name}")
    asof = inputs.get("valuation_date")
    if asof is not None and not _iso(asof): issues.append("valuation_date: expected ISO date")
    if inputs.get("currency") is not None:
        problem = KINDS["currency"].check(inputs["currency"])
        if problem: issues.append(f"currency: {problem}")
    for name, spec in recipe["inputs"].items():
        value = inputs.get(name)
        if missing(value): continue
        problem = KINDS[spec["kind"]].check(value)
        if problem:
            issues.append(f"{name}: {problem}")
            continue
        if asof and _iso(asof):
            dates = [value] if spec["kind"] == "date" else value if spec["kind"] == "dates" else []
            if any(date.fromisoformat(d) < date.fromisoformat(asof) for d in dates):
                issues.append(f"{name}: precedes valuation_date")
    return list(dict.fromkeys(issues))


# ---------------------------------------------------------------------------
# Execution, inside the pricing worker only.
# ---------------------------------------------------------------------------

def execute_recipe(ql, recipe, inputs, helpers):
    """Build the objects in order, price, cross-check. Returns the pricer tuple."""
    h = {**helpers, "ql": ql}
    built = {"asof": helpers["asof"]}
    engine_shape = next(o["shape"] for o in recipe["objects"] if o["id"] == recipe["price"]["engine"])
    cross_shape = recipe["cross_check"]["object"]["shape"]
    # Refused here, by name, before QuantLib is asked: across these engines a
    # zero volatility otherwise surfaces as 'negative probability', a NaN, an
    # unrelated grid or matrix error - or, for two of them, a wrong number.
    zero = [name for name, spec in recipe["inputs"].items() if spec["kind"] == "volatility" and inputs.get(name) == 0]

    def zero_refusal(shape):
        if zero and SHAPES[shape].rejects_zero_vol:
            return f"Zero volatility ({', '.join(zero)}): {shape} cannot price the degenerate diffusion"
        return None

    if zero_refusal(engine_shape): raise ValueError(zero_refusal(engine_shape))

    def resolve(arg, kind, objects):
        if isinstance(arg, dict) and "input" in arg: return KINDS[kind].convert(inputs[arg["input"]], h)
        if isinstance(arg, dict) and "ref" in arg: return objects[arg["ref"]]
        return KINDS[kind].convert(arg, h)

    def construct(obj, objects=None):
        shape = SHAPES[obj["shape"]]
        objects = built if objects is None else objects
        return shape.factory(ql, h, *[resolve(arg, kind, objects) for arg, kind in zip(obj["args"], shape.args)])

    legs = price_legs(recipe["price"], recipe["inputs"], {o["id"]: SHAPES[o["shape"]].builds for o in recipe["objects"]})

    def weight(leg):
        w = leg["weight"]
        return float(w) if not isinstance(w, dict) else float(inputs[w["input"]]) * w.get("scale", 1)

    def value_with(engine, objects):
        # One leg of weight 1 is exactly instrument.NPV(), as before v4.
        total = 0.0
        for leg in legs:
            instrument = objects[leg["instrument"]]
            instrument.setPricingEngine(engine)
            npv = instrument.NPV()
            total = npv if len(legs) == 1 and leg["weight"] == 1 else total + weight(leg) * npv
        return total

    for obj in recipe["objects"]: built[obj["id"]] = construct(obj)
    value = value_with(built[recipe["price"]["engine"]], built)
    if not math.isfinite(value): raise ValueError("Nonfinite pricing result")
    details = {}
    if any(o["shape"] == "NuisanceConstantVol" for o in recipe["objects"]):
        # The composite's value must not depend on the volatility it was built
        # with. Proven here, on every pricing, not assumed.
        h["nuisance_scale"] = 1.75
        again = {"asof": helpers["asof"]}
        for obj in recipe["objects"]: again[obj["id"]] = construct(obj, again)
        moved = value_with(again[recipe["price"]["engine"]], again)
        h["nuisance_scale"] = 1.0
        if abs(moved - value) > 1e-10 * max(1.0, abs(value)):
            raise ValueError(f"The composite's value moves with its nuisance volatility ({value!r} vs {moved!r}); "
                             "it is not volatility-independent")
        details["volatility_independence"] = {"scale": 1.75, "value_at_scale": moved}
    cross = {"engine": f"quantlib:{cross_shape}", "numerical_class": recipe["cross_check"]["numerical_class"]}
    try:
        if zero_refusal(cross_shape): raise RuntimeError(zero_refusal(cross_shape))
        cross["value"] = value_with(construct(recipe["cross_check"]["object"]), built)
        if not math.isfinite(cross["value"]): raise RuntimeError("nonfinite cross-check value")
    except RuntimeError as exc:
        # The cross-check is evidence about the recipe, never a prerequisite.
        cross.pop("value", None)
        cross["error"] = str(exc)
    quotation = recipe["quotation"]
    if len(legs) > 1:
        details["legs"] = [{"instrument": leg["instrument"], "weight": weight(leg)} for leg in legs]
    return value, quotation["quotation_basis"], quotation["sign_convention"], None, {
        "engine": f"quantlib:{engine_shape}", "recipe_sha256": recipe_digest(recipe), "cross_check": cross, **details}


# ---------------------------------------------------------------------------
# Registry entries and the approved-recipe store.
# ---------------------------------------------------------------------------

def adapter_entry(record):
    """An `ADAPTERS` entry for a recipe record (candidate or approved)."""
    recipe = record["recipe"]
    review = record.get("review") or {}
    entry = {"label": recipe["label"], "required": COMMON + tuple(recipe["inputs"]), "family": RECIPE_FAMILY,
             "recipe": recipe, "recipe_sha256": record.get("recipe_sha256") or recipe_digest(recipe),
             "state": record.get("state", "candidate"), "approved_by": review.get("approved_by"),
             "approved_at": review.get("approved_at"), "catalogue_key": record.get("catalogue_key"),
             "quotation": recipe["quotation"], "model_family_label": recipe.get("model_family_label")}
    if recipe.get("card_label"): entry["card_label"] = recipe["card_label"]
    return entry


RECIPE_LOAD_ISSUES: list[str] = []


def approved_recipe_path(adapter):
    return RECIPES_DIR / f"{adapter}.json"


def write_approved_recipe(record):
    """Persist an approved candidate as the file the registry loads from."""
    RECIPES_DIR.mkdir(parents=True, exist_ok=True)
    path = approved_recipe_path(record["recipe"]["adapter"])
    # Key order is kept: the recipe's input order is the adapter's `required`
    # order, and the sha is computed over a canonical form regardless.
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def load_approved_recipes(reserved=()):
    """Every approved recipe on disk that still checks out, as registry entries.

    A file that fails - tampered content, a stale catalogue key, a name that
    collides with a hand-written adapter - is skipped and named in
    `RECIPE_LOAD_ISSUES`, never loaded in a degraded form.
    """
    RECIPE_LOAD_ISSUES.clear()
    entries = {}
    if not RECIPES_DIR.exists(): return entries
    for path in sorted(RECIPES_DIR.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or record.get("state") != "approved" or not (record.get("review") or {}).get("approved_by"):
                raise RecipeError("not an approved recipe record")
            recipe = validate_recipe(record.get("recipe"), reserved=reserved)
            if record.get("recipe_sha256") != recipe_digest(recipe):
                raise RecipeError("recipe content does not match its recorded sha256")
            if record.get("catalogue_key") not in approval_keys():
                raise RecipeError(f"approved against catalogue {record.get('catalogue_key')!r}, not {catalogue_key()!r}; dry-run and re-approve")
            if path.stem != recipe["adapter"]:
                raise RecipeError(f"file name {path.stem!r} does not match adapter {recipe['adapter']!r}")
            if recipe["adapter"] in entries: raise RecipeError("duplicate adapter")
            entries[recipe["adapter"]] = adapter_entry(record)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            RECIPE_LOAD_ISSUES.append(f"{path.name}: {exc}")
    return entries


def candidate_record(recipe, *, submission_id, model_name, proposed_by, requested_by, dry_run, rejections=()):
    """The store record for a proposed recipe, keyed by its content."""
    sha = recipe_digest(recipe)
    if dry_run.get("error"):
        state = "dry_run_failed"
    else:
        state = "candidate"
    return {"id": sha, "state": state, "recipe": recipe, "recipe_sha256": sha, "adapter": recipe["adapter"],
            "submission_id": submission_id, "model_name": model_name, "catalogue_key": catalogue_key(),
            "proposed_by": proposed_by, "dry_run": dry_run, "rejections": list(rejections),
            "review": {"approved_by": None, "approved_at": None, "rejected_by": None, "reason": None},
            "requested_by": requested_by, "created_at": now()}
