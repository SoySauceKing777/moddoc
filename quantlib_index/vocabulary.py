# quantlib_index/vocabulary.py
#
# The one hand-maintained file in this package. Everything else is
# generated from the installed QuantLib, so it cannot drift; this file
# is judgement, so it can, and it is kept small and separate for that
# reason.
#
# Two jobs:
#
# 1. SYNONYMS bridge the gap between the language a model agent thinks
#    in and the language QuantLib names things in. An agent asked to
#    price a Bermudan swaption reasons about "finite difference" and
#    "short rate model"; the symbols it needs are FdHullWhiteSwaptionEngine
#    and HullWhite. Without this mapping a lexical search finds neither.
#
# 2. NOTES carry the failure modes that produce a plausible wrong number
#    rather than an exception - the ones that survive an agent's own
#    review and land in a signed-off model document. They are attached
#    to whatever the search returns so the agent sees them at the moment
#    it is choosing, not after the price is wrong.

# Query term -> extra tokens folded into the search. Written in the
# direction the agent queries: domain vocabulary on the left, QuantLib
# vocabulary on the right.
SYNONYMS = {
    # numerical method
    "montecarlo": ["mc", "simulation"],
    "monte": ["mc", "simulation"],
    "simulation": ["mc"],
    "finitedifference": ["fd", "fdm"],
    "finite": ["fd", "fdm"],
    "difference": ["fd", "fdm"],
    "pde": ["fd", "fdm"],
    "lattice": ["tree", "binomial", "trinomial"],
    "tree": ["binomial", "trinomial", "lattice"],
    "closedform": ["analytic"],
    "closed": ["analytic"],
    "exact": ["analytic"],
    "formula": ["analytic", "black"],
    "quadrature": ["integral", "analytic"],
    "fourier": ["fft", "heston", "analytic"],

    # rates vocabulary
    "normal": ["bachelier"],
    "lognormal": ["black"],
    "negative": ["bachelier", "normal", "shifted"],
    "shortrate": ["hullwhite", "g2", "vasicek", "blackkarasinski", "gsr"],
    "shortratemodel": ["hullwhite", "g2", "vasicek", "blackkarasinski"],
    "onefactor": ["hullwhite", "vasicek", "onefactoraffine"],
    "twofactor": ["g2"],
    "meanreversion": ["hullwhite", "vasicek", "ornsteinuhlenbeck"],
    "ois": ["overnight", "discounting", "sofr", "estr", "sonia"],
    "discounting": ["discountingswapengine", "discountingbondengine", "yieldtermstructure"],
    "curve": ["yieldtermstructure", "termstructure", "bootstrap", "ratehelper"],
    "bootstrap": ["ratehelper", "piecewise"],
    "irs": ["vanillaswap", "swap"],
    "interestrateswap": ["vanillaswap", "swap"],
    "swaption": ["swaption", "swaptionvolatility"],
    "bermudan": ["swaption", "exercise", "tree", "fd", "lattice"],
    "cap": ["capfloor"],
    "floor": ["capfloor"],
    "collar": ["capfloor"],
    "cds": ["creditdefaultswap", "hazardrate", "defaultprobability"],
    "creditdefaultswap": ["hazardrate", "defaultprobability"],

    "rateswap": ["vanillaswap", "swap"],
    "interestrate": ["ibor", "yieldtermstructure"],

    # equity / fx vocabulary
    "european": ["vanillaoption", "analyticeuropean"],
    "american": ["vanillaoption", "binomial", "fd", "baroneadesi", "bjerksund"],
    "asian": ["averaging", "asianoption"],
    "average": ["averaging", "asian"],
    "barrier": ["barrieroption", "doublebarrier"],
    "knockout": ["barrier"],
    "knockin": ["barrier"],
    "digital": ["binary", "cashornothing", "assetornothing"],
    "binary": ["digital", "cashornothing"],
    "autocallable": ["barrier", "mc", "basket"],
    "stochasticvolatility": ["heston", "bates", "sabr", "andreasenhuge"],
    "localvolatility": ["localvol", "andreasenhuge", "fd"],
    "smile": ["sabr", "smilesection", "volatility"],
    "volsurface": ["blackvariancesurface", "blackvoltermstructure"],
    "dividend": ["dividendyield", "escrowed", "cashdividend"],

    # workflow verbs
    "calibrate": ["calibration", "calibrationhelper", "optimization", "endcriteria"],
    "calibration": ["calibrationhelper", "swaptionhelper", "heston", "optimization"],
    "sensitivity": ["delta", "gamma", "vega", "rho", "theta", "bucket"],
    "greeks": ["delta", "gamma", "vega", "rho", "theta"],
    "dv01": ["bps", "rho", "sensitivity"],
    "pv01": ["bps", "rho", "sensitivity"],
    "riskneutral": ["riskneutraldensity", "process"],
    "validate": ["impliedvolatility", "npv", "errorestimate"],
    "backtest": ["historical", "scenario"],
}

# QuantLib-SWIG compresses the template arguments of an instantiated
# engine into an acronym in the Python name - MCPRDiscreteArithmeticAPEngine
# is MCDiscreteArithmeticAPEngine<PseudoRandom> pricing an arithmetic
# average-price Asian. A CamelCase split leaves those as opaque runs
# ('mcpr', 'ap'), so they are expanded on both sides of the search.
ACRONYMS = {
    "mcpr": ["mc", "montecarlo", "pseudorandom"],
    "mcld": ["mc", "montecarlo", "lowdiscrepancy", "quasi"],
    "mc": ["montecarlo"],
    "ap": ["arithmetic", "average", "price"],
    "as": ["arithmetic", "average", "strike"],
    "fd": ["finitedifference", "fdm", "pde"],
    "fdm": ["finitedifference", "fd", "pde"],
    "fft": ["fourier", "characteristic"],
    "crr": ["coxrossrubinstein", "binomial", "tree"],
    "eqp": ["binomial", "tree"],
    "jr": ["jarrowrudd", "binomial", "tree"],
    "lr": ["leisenreimer", "binomial", "tree"],
    "j4": ["joshi", "binomial", "tree"],
    "bsm": ["blackscholesmerton", "blackscholes"],
    "cds": ["creditdefaultswap"],
    "cms": ["constantmaturityswap"],
    "ois": ["overnight"],
    "yoy": ["yearonyear", "inflation"],
    "cpi": ["inflation"],
    "atm": ["atthemoney"],
    "npv": ["presentvalue"],
    "bps": ["basispoint", "dv01", "pv01"],
    "lgm": ["linearGaussMarkov", "hullwhite"],
    "g2": ["twofactor", "shortrate"],
    "zabr": ["sabr", "smile"],
}


# Numerical method families, recognised from the engine's name. Used to
# rank engines the way a quant would: if the query names a method, that
# family wins; if it says nothing, the closed-form engine is the default
# answer, because an exact price beats a discretised one whenever one
# exists. This is the same preference order the validation layer relies
# on when it cross-checks a lattice or MC price against an analytic one.
METHOD_FAMILIES = {
    "analytic": ("Analytic", "Black", "Bachelier", "Discounting", "Jamshidian",
                 "Approximation", "Integral", "Qd", "MidPoint", "Isda"),
    "fd": ("Fd",),
    "tree": ("Tree", "Binomial", "Lattice"),
    "mc": ("MC",),
    "fft": ("FFT",),
}

# Query token -> the family it asks for.
METHOD_REQUESTS = {
    "analytic": "analytic", "closed": "analytic", "closedform": "analytic",
    "exact": "analytic", "formula": "analytic",
    "fd": "fd", "finite": "fd", "finitedifference": "fd", "pde": "fd", "fdm": "fd",
    "tree": "tree", "lattice": "tree", "binomial": "tree", "trinomial": "tree",
    "mc": "mc", "montecarlo": "mc", "simulation": "mc", "monte": "mc",
    "fft": "fft", "fourier": "fft",
}


def method_family(name: str) -> str | None:
    """Which numerical family an engine name belongs to."""

    for family, markers in METHOD_FAMILIES.items():
        if any(marker in name for marker in markers):
            return family

    return None


def requested_method(tokens: list) -> str | None:
    """Which family, if any, the query asked for."""

    for token in tokens:
        if token in METHOD_REQUESTS:
            return METHOD_REQUESTS[token]

    return None


# Attached to any result that matches the key, as a category, a symbol
# name, or a substring of a symbol name.
NOTES = {
    "PricingEngine": [
        "setPricingEngine() accepts any engine object. An engine that does not "
        "match the instrument raises only when NPV() is first called, so a "
        "mis-paired engine can survive construction and every check that does "
        "not actually evaluate a price.",
    ],
    "Instrument": [
        "NPV() is cached and recomputed lazily on observer notification. After "
        "changing an input by hand rather than through a Quote, call "
        "recalculate() or the stale value is returned silently.",
    ],
    "Model": [
        "Calibration is in-place: model.calibrate(...) mutates the model. Read "
        "back model.params() and record the achieved RMSE against the "
        "calibration instruments - a converged optimiser is not the same as a "
        "well-calibrated model.",
    ],
    "YieldTermStructure": [
        "Curves are pinned to Settings.instance().evaluationDate at "
        "construction. Set the evaluation date before building any curve, and "
        "hold curves in RelinkableYieldTermStructureHandle if they will be "
        "rebuilt (for a scenario shock or a bump-and-revalue Greek).",
    ],
    "Bachelier": [
        "Bachelier (normal) engines are the correct choice when rates or "
        "strikes can be negative; the Black lognormal engines fail or return "
        "nonsense there. The market quotation convention must match the engine "
        "- a normal vol fed to a Black engine prices without error and is "
        "wrong by orders of magnitude.",
    ],
    "Black": [
        "Black engines assume lognormal dynamics and a positive forward. Check "
        "the volatility quotation convention (normal vs lognormal vs shifted "
        "lognormal) before using one on a rates product.",
    ],
    "MC": [
        "Monte Carlo results carry errorEstimate(); report it alongside NPV and "
        "check the analytic or FD price falls inside a few standard errors. "
        "Fix the seed for a reproducible model document.",
    ],
    "DiscountingSwapEngine": [
        "Post-2008 market practice is dual-curve: the discount curve passed to "
        "the engine is the OIS/collateral curve, while the forecast curve is "
        "carried by the Ibor index on the floating leg. Passing one curve for "
        "both is a single-curve valuation and must be documented as such.",
    ],
    "Swaption": [
        "Exercise style drives the engine: European swaptions admit analytic "
        "engines (Black/Bachelier, Jamshidian for a one-factor affine model), "
        "Bermudan swaptions require a lattice (TreeSwaptionEngine) or a "
        "finite-difference engine (FdHullWhiteSwaptionEngine, FdG2SwaptionEngine).",
    ],
    "DayCounter": [
        "Day count, calendar and business day convention mismatches change a "
        "price by a few basis points rather than raising - the classic silent "
        "error. Record the conventions used for every leg in the model "
        "documentation.",
    ],
}


def notes_for(name: str, category: str) -> list:
    """Every caution that applies to a symbol."""

    found = []

    for key, notes in NOTES.items():
        if key == category or key == name or (len(key) > 3 and key in name):
            found.extend(notes)

    return found
