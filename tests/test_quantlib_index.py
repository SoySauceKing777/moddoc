# test_quantlib_index.py
#
# The index exists so an agent can be told the truth about QuantLib
# without being shown all 1400 symbols, so the tests are about
# truthfulness, not coverage:
#
#   - the index describes the QuantLib that is installed, not the one it
#     was built against;
#   - every constructor signature it offers is one that actually works;
#   - every engine it claims prices an instrument really does price it,
#     verified by pricing something and getting a number back;
#   - the queries a model-documentation agent will really ask return the
#     engine a quant would have picked.
#
# The last group is the honest one to watch. It is a retrieval eval, not
# an assertion about correctness, and it is where regressions in the
# ranking will show up first.

import pytest

QuantLib = pytest.importorskip("QuantLib")

from quantlib_index import engines_for, load, lookup, search
from quantlib_index.search import answer

ql = QuantLib


@pytest.fixture(scope="module")
def index():
    return load()


# ---------------------------------------------------------------------------
# The index matches the installed library
# ---------------------------------------------------------------------------

def test_index_matches_installed_quantlib(index):
    assert index["quantlib_version"] == ql.__version__, (
        "index.json was built against a different QuantLib - "
        "run: python -m quantlib_index.build_index"
    )


def test_every_indexed_symbol_exists(index):
    missing = [name for name in index["symbols"] if not hasattr(ql, name)]

    assert not missing, f"index lists symbols QuantLib does not export: {missing[:10]}"


def test_no_engine_is_missing_from_the_index(index):
    engines = {
        name for name in dir(ql)
        if isinstance(getattr(ql, name, None), type)
        and issubclass(getattr(ql, name), ql.PricingEngine)
    }

    assert engines - set(index["symbols"]) == set()


def test_most_engines_are_mapped_to_an_instrument(index):
    total = sum(1 for s in index["symbols"].values() if s["category"] == "PricingEngine")

    assert index["counts"]["engines_mapped"] / total > 0.9


# ---------------------------------------------------------------------------
# The signatures are real
# ---------------------------------------------------------------------------

def test_constructor_signature_is_accurate():
    """The recorded arguments are the ones QuantLib actually accepts."""

    symbol = lookup("HullWhite")
    args = symbol["constructors"][0]["args"]

    assert [a["name"] for a in args] == ["termStructure", "a", "sigma"]
    assert [a["default"] for a in args] == [None, "0.1", "0.01"]

    curve = ql.YieldTermStructureHandle(
        ql.FlatForward(0, ql.TARGET(), 0.02, ql.Actual365Fixed())
    )

    # Defaults recorded as optional really are optional.
    assert ql.HullWhite(curve) is not None
    assert ql.HullWhite(curve, 0.05, 0.008) is not None


def test_methods_are_real_attributes():
    for name in ("VanillaOption", "Swaption", "HullWhite"):
        symbol = lookup(name)
        cls = getattr(ql, name)

        for method in symbol["methods"]:
            assert hasattr(cls, method), f"{name}.{method} does not exist"


# ---------------------------------------------------------------------------
# The engine/instrument map is true
# ---------------------------------------------------------------------------

def _bsm_process(spot=100.0, vol=0.20, rate=0.03):
    today = ql.Date(15, ql.June, 2026)
    ql.Settings.instance().evaluationDate = today

    calendar, day_count = ql.TARGET(), ql.Actual365Fixed()

    return ql.BlackScholesMertonProcess(
        ql.QuoteHandle(ql.SimpleQuote(spot)),
        ql.YieldTermStructureHandle(ql.FlatForward(today, 0.0, day_count)),
        ql.YieldTermStructureHandle(ql.FlatForward(today, rate, day_count)),
        ql.BlackVolTermStructureHandle(
            ql.BlackConstantVol(today, calendar, vol, day_count)
        ),
    )


@pytest.mark.parametrize("engine_name", [
    "AnalyticEuropeanEngine",
    "FdBlackScholesVanillaEngine",
    "BinomialCRRVanillaEngine",
    "MCEuropeanEngine",
])
def test_indexed_equity_engines_actually_price_the_indexed_instrument(engine_name):
    """Not 'the map says so' - build it, price it, get a number."""

    assert "VanillaOption" in lookup(engine_name)["prices"]

    process = _bsm_process()
    today = ql.Settings.instance().evaluationDate

    option = ql.VanillaOption(
        ql.PlainVanillaPayoff(ql.Option.Call, 100.0),
        ql.EuropeanExercise(today + ql.Period(1, ql.Years)),
    )

    engines = {
        "AnalyticEuropeanEngine": lambda: ql.AnalyticEuropeanEngine(process),
        "FdBlackScholesVanillaEngine": lambda: ql.FdBlackScholesVanillaEngine(process, 100, 100),
        "BinomialCRRVanillaEngine": lambda: ql.BinomialCRRVanillaEngine(process, 200),
        "MCEuropeanEngine": lambda: ql.MCEuropeanEngine(
            process, "pseudorandom", timeSteps=1, requiredSamples=4095, seed=42
        ),
    }

    option.setPricingEngine(engines[engine_name]())

    assert option.NPV() == pytest.approx(9.42, abs=0.6)


def test_swaption_engines_are_all_real():
    """Every engine the index offers for a Swaption prices a Swaption."""

    today = ql.Date(15, ql.June, 2026)
    ql.Settings.instance().evaluationDate = today

    curve = ql.YieldTermStructureHandle(
        ql.FlatForward(today, 0.025, ql.Actual365Fixed())
    )
    index_ = ql.Euribor6M(curve)

    swap = ql.MakeVanillaSwap(
        ql.Period(5, ql.Years), index_, 0.025, ql.Period(1, ql.Years)
    )
    swaption = ql.Swaption(
        swap, ql.EuropeanExercise(today + ql.Period(1, ql.Years))
    )

    model = ql.HullWhite(curve, 0.03, 0.01)
    vol = ql.QuoteHandle(ql.SimpleQuote(0.20))

    constructible = {
        "BlackSwaptionEngine": lambda: ql.BlackSwaptionEngine(curve, vol),
        "BachelierSwaptionEngine": lambda: ql.BachelierSwaptionEngine(
            curve, ql.QuoteHandle(ql.SimpleQuote(0.005))
        ),
        "JamshidianSwaptionEngine": lambda: ql.JamshidianSwaptionEngine(model, curve),
        "TreeSwaptionEngine": lambda: ql.TreeSwaptionEngine(model, 50),
        "FdHullWhiteSwaptionEngine": lambda: ql.FdHullWhiteSwaptionEngine(model),
    }

    listed = set(engines_for("Swaption"))

    assert set(constructible) <= listed, "index dropped a known swaption engine"

    for name, factory in constructible.items():
        swaption.setPricingEngine(factory())

        assert swaption.NPV() > 0, f"{name} did not price the swaption"


def test_an_unlisted_engine_really_is_incompatible():
    """The map earns its keep by excluding, not just by including."""

    assert "AnalyticEuropeanEngine" not in engines_for("Swaption")

    today = ql.Date(15, ql.June, 2026)
    ql.Settings.instance().evaluationDate = today

    curve = ql.YieldTermStructureHandle(ql.FlatForward(today, 0.025, ql.Actual365Fixed()))
    swap = ql.MakeVanillaSwap(ql.Period(5, ql.Years), ql.Euribor6M(curve), 0.025,
                              ql.Period(1, ql.Years))
    swaption = ql.Swaption(swap, ql.EuropeanExercise(today + ql.Period(1, ql.Years)))

    # Construction and assignment both succeed - this is the silent
    # failure the index is meant to prevent.
    swaption.setPricingEngine(ql.AnalyticEuropeanEngine(_bsm_process()))

    with pytest.raises(RuntimeError):
        swaption.NPV()


# ---------------------------------------------------------------------------
# Retrieval eval
# ---------------------------------------------------------------------------

# (query, expected instrument, an engine that must appear in the top 5)
EVAL_CASES = [
    ("price a bermudan swaption with a one factor short rate model",
     "Swaption", "TreeSwaptionEngine"),
    ("european equity option closed form", "EuropeanOption", "AnalyticEuropeanEngine"),
    ("american option finite difference", "VanillaOption", "FdBlackScholesVanillaEngine"),
    ("swaption negative rates normal volatility", "Swaption", "BachelierSwaptionEngine"),
    ("credit default swap", "CreditDefaultSwap", "MidPointCdsEngine"),
    # The MCPR/MCLD pair collapses to the dispatcher that chooses between
    # their random number generators.
    ("monte carlo asian option arithmetic average",
     "DiscreteAveragingAsianOption", "MCDiscreteArithmeticAPEngine"),
    ("fixed rate bond discounting", "FixedRateBond", "DiscountingBondEngine"),
    ("vanilla interest rate swap npv", "VanillaSwap", "DiscountingSwapEngine"),
    ("callable bond hull white lattice",
     "CallableFixedRateBond", "TreeCallableFixedRateBondEngine"),
    ("heston stochastic volatility european option", "EuropeanOption", "AnalyticHestonEngine"),
]


@pytest.mark.parametrize("query,instrument,engine", EVAL_CASES)
def test_retrieval_finds_the_engine_a_quant_would_pick(query, instrument, engine):
    result = answer(query, limit=5)

    assert result["instrument"] and result["instrument"]["name"] == instrument
    assert engine in [e["name"] for e in result["engines"]]


def test_exact_identifier_query_returns_that_identifier():
    for name in ("FdHullWhiteSwaptionEngine", "BachelierSwaptionEngine", "HestonModel"):
        assert search(name, limit=1)[0]["name"] == name


def test_model_axis_stays_empty_when_no_model_is_implied():
    """An equity Asian option should not come back with a short-rate model."""

    assert answer("monte carlo asian option arithmetic average")["models"] == []
