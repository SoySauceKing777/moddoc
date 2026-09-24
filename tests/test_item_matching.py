"""Item consensus that survives paraphrase, and the spend that feeds it.

Exact-name quorum lost roughly forty corroborated items on one record: three
rounds each returned the complete Fama-French factor-construction pipeline
and the record kept one step, because the rounds spelled the steps
differently. The rules pinned here were chosen on those cached rounds against
hand-labelled pairs. Every fixture below is a real spelling an agent used.
"""

from __future__ import annotations

import asyncio

import pytest

import model_graph as mg
import model_research as rs
import model_schema as ms
from conftest import make_card


def run(coro):
    return asyncio.run(coro)


def _step(name, definition, order=None, **extra):
    item = {"local_name": name, "label": name, "definition": definition}
    if order is not None:
        item["order"] = order
    item.update(extra)
    return item


SMB = [
    _step("SmallMinusBigFactorCalculation",
          "Compute SMB as the simple average of the returns on the three Small "
          "portfolios minus the simple average of the returns on the three Big portfolios.", 7),
    _step("SmallMinusBigComputation",
          "Compute the SMB size factor return as the average return of the three "
          "Small-group portfolios minus the average return of the three Big-group portfolios.", 8),
    _step("ComputeSmbFactor",
          "SMB is the average return on the three small portfolios minus the average "
          "return on the three big portfolios.", 10),
]


# ---------------------------------------------------------------------------
# What folds.
# ---------------------------------------------------------------------------

def test_paraphrased_steps_fold_onto_one_step():
    result = rs.build_consensus("methodology", [[SMB[0]], [SMB[1]], [SMB[2]]], quorum=2)
    assert result["reason"] == "item_quorum" and result["agreement"] == 3
    (step,) = result["value"]
    assert step["local_name"] == "SmallMinusBigFactorCalculation"
    assert step["order"] == 1


def test_a_shared_rare_word_anchors_a_described_item():
    """MomentumAnomalyUnexplained and MissingMomentumFactor share one word and
    nothing else, in name or definition. The one word settles it."""
    rounds = [
        [_step("MomentumAnomalyUnexplained",
               "The three-factor model produces strongly negative intercepts for short-term "
               "losers and strongly positive intercepts for short-term winners.")],
        [_step("MissingMomentumFactor",
               "The model omits a factor for the continuation of recent returns, later added "
               "by Carhart as a fourth factor.")],
        [_step("MomentumAnomaly",
               "Portfolios sorted on prior-year return leave large unexplained alphas.")],
    ]
    result = rs.build_consensus("limitations", rounds, quorum=2)
    assert result["agreement"] == 3
    assert [one["local_name"] for one in result["value"]] == ["MomentumAnomalyUnexplained"]


def test_generic_domain_words_do_not_anchor():
    """"market" appears once per round too, and joined the market risk premium
    to the size/value test portfolios."""
    rounds = [
        [_step("SizeAndBookToMarketSortedTestPortfolios",
               "The 25 value-weighted portfolios formed on size and book-to-market.")],
        [_step("MarketRiskPremium",
               "The value-weighted market return in excess of the one-month bill rate.")],
    ]
    result = rs.build_consensus("validation_specification", rounds, quorum=2)
    assert result["value"] is None and len(result["tally"]) == 2


def test_named_quantities_never_fold_on_definition_alone():
    """Mean-reversion speed and level have near-identical definitions and are
    different parameters; losing one is the failure the old rule avoided."""
    rounds = [
        [{"local_name": "MeanReversionSpeed", "label": "mean reversion speed",
          "definition": "The speed at which the variance reverts toward its long-run mean level."}],
        [{"local_name": "MeanReversionLevel", "label": "mean reversion level",
          "definition": "The long-run mean level toward which the variance reverts."}],
    ]
    result = rs.build_consensus("calibration_parameters", rounds, quorum=2)
    assert result["value"] is None and len(result["tally"]) == 2
    # The same two definitions on a described field DO fold: a step described
    # the same way twice is the same step.
    result = rs.build_consensus("methodology", rounds, quorum=2)
    assert result["value"] is not None


def test_procedure_words_and_plurals_do_not_hide_a_match():
    rounds = [
        [_step("ExpectedReturnCalculation",
               "Add the risk-free rate to the sum of each loading times its factor premium.", 12)],
        [_step("ExpectedReturnComputation",
               "The model-implied required return: the risk-free rate plus the loadings times the premia.", 13)],
    ]
    result = rs.build_consensus("methodology", rounds, quorum=2)
    assert [one["local_name"] for one in result["value"]] == ["ExpectedReturnCalculation"]
    assert rs.name_words({"local_name": "FormSixPortfolios", "label": ""}) == {"six", "portfolio"}


def test_digits_and_tenors_keep_items_apart():
    rounds = [
        [{"local_name": "Kappa1", "label": "kappa 1"}, {"local_name": "Tenor2Y", "label": "2Y tenor"}],
        [{"local_name": "Kappa2", "label": "kappa 2"}, {"local_name": "Tenor5Y", "label": "5Y tenor"}],
    ]
    result = rs.build_consensus("calibration_parameters", rounds, quorum=2)
    assert result["value"] is None and len(result["tally"]) == 4


def test_a_shared_symbol_folds_a_renamed_parameter():
    rounds = [
        [{"local_name": "SmbLoading", "label": "SMB loading", "symbol": "s",
          "definition": "The sensitivity of the excess return to the SMB size factor."}],
        [{"local_name": "SmbBeta", "label": "SMB beta", "symbol": "s_i",
          "definition": "The regression coefficient on the SMB size factor."}],
    ]
    result = rs.build_consensus("calibration_parameters", rounds, quorum=2)
    assert [one["local_name"] for one in result["value"]] == ["SmbLoading"]


def test_two_items_in_one_round_cannot_claim_one_earlier_item():
    """Two steps in one round that both resemble one earlier step are two
    steps. The old fold kept the first and silently dropped the second."""
    rounds = [
        [_step("SizeGroupClassification",
               "Assign every stock to the Small or Big group by comparing its market equity "
               "to the NYSE median.", 1)],
        [_step("AssignSizeGroup",
               "Assign every stock to Small or Big by comparing its June market equity "
               "to the NYSE median.", 1),
         _step("AssignBookToMarketGroup",
               "Assign every stock to Low, Medium or High by comparing its book-to-market "
               "ratio to the NYSE 30th and 70th percentiles.", 2)],
    ]
    merged = rs.merge_item_aliases([rs.round_keys("methodology", one) for one in rounds],
                                   "methodology")
    assert list(merged[0]) == ["sizegroupclassification"]
    assert set(merged[1]) == {"sizegroupclassification", "assignbooktomarketgroup"}


def test_the_first_spelling_keeps_its_definition_and_fills_its_gaps():
    """Taking the longest definition from any matched round handed a false
    match's wording to a true item. The first spelling keeps its own words."""
    merged = rs._fullest([
        {"local_name": "A", "label": "a", "definition": "short and right", "symbol": ""},
        {"local_name": "B", "label": "b", "definition": "a much longer definition from elsewhere",
         "symbol": "s", "unit": "USD"},
    ])
    assert merged["definition"] == "short and right"
    assert merged["symbol"] == "s" and merged["unit"] == "USD"
    assert merged["local_name"] == "A" and merged["label"] == "a"


def test_agreed_steps_are_numbered_by_where_the_rounds_placed_them():
    rounds = [
        [_step("ComputeRatio", "Divide book equity by market equity.", 1),
         _step("FormPortfolios", "Form six portfolios from the sorts.", 3)],
        [_step("FormPortfolios", "Form the six size and value portfolios.", 2),
         _step("ComputeRatio", "Compute the book-to-market ratio for each stock.", 1),
         _step("ComputeSmb", "Average the small portfolios minus the big.", 3)],
        [_step("ComputeSmb", "SMB is small minus big.", 4),
         _step("FormPortfolios", "Six portfolios at the size and value intersections.", 3)],
    ]
    result = rs.build_consensus("methodology", rounds, quorum=2)
    steps = [(one["local_name"], one["order"]) for one in result["value"]]
    assert steps == [("ComputeRatio", 1), ("FormPortfolios", 2), ("ComputeSmb", 3)]


def test_equations_written_three_ways_are_one_equation():
    rounds = [
        [{"local_name": "ExcessReturnRegression", "label": "excess return regression",
          "definition": "The excess return of an asset as a linear function of the market excess "
                        "return, the size factor SMB and the value factor HML plus an alpha "
                        "intercept and an error term.",
          "latex": r"R_{it} - R_{ft} = \alpha_i + \beta_i (R_{Mt} - R_{ft}) + s_i SMB_t + h_i HML_t + \varepsilon_{it}"}],
        [{"local_name": "FamaFrenchThreeFactorEquation", "label": "three-factor equation",
          "definition": "Models the excess return of a portfolio as a linear function of the "
                        "market excess return, the size factor SMB and the value factor HML, "
                        "plus an alpha intercept and an idiosyncratic error term.",
          "latex": r"R_{it} - R_{ft} = \alpha_i + \beta_i(R_{Mt} - R_{ft}) + b_i\,SMB_t + h_i\,HML_t + \epsilon_{it}"}],
    ]
    result = rs.build_consensus("equations", rounds, quorum=2)
    assert len(result["value"]) == 1 and result["agreement"] == 2


def test_instrument_qualifiers_fold_but_prime_does_not():
    assert mg.alias_of("commonstock", ["stock"]) == "stock"
    assert mg.alias_of("diversifiedportfolio", ["portfolio"]) == "portfolio"
    assert mg.alias_of("factorvolatility", ["volatility"]) == "volatility"
    assert mg.alias_of("rhoprime", ["rho"]) is None
    assert mg.alias_of("europeanputoptionprice", ["optionprice"]) is None


# ---------------------------------------------------------------------------
# What the rounds cost, and in which order.
# ---------------------------------------------------------------------------

async def _coordinator(name, *, progress=None):
    return {"label": "Test model", "definition": "A model.", "sketch": "s",
            "field_hints": {}, "cost_usd": 0.01}


def test_priority_fields_run_first_and_keep_a_session_for_cross_examination():
    seen = []

    async def runner(label, field, *, rounds=None, **kwargs):
        seen.append((field, rounds))
        return {"requested_field": field, "claims": [], "sources": [], "cost_usd": 0.0,
                "field_status": "not_found", "error": "no_consensus:below_quorum"}

    run(rs.research_model("test model", coordinator_runner=_coordinator, field_runner=runner))
    order = [field for field, _ in seen]
    assert order[0] == "equations" and order[-1] == "sources"
    assert order.index("instruments") > order.index("methodology")
    # Equations own 1.5 of 14.1 weight units of a 56-session ceiling: five
    # sessions, one of them held back for the cross-examination.
    assert dict(seen)["equations"] == 4

    seen.clear()
    run(rs.research_model("test model", coordinator_runner=_coordinator, field_runner=runner,
                          cross_examine_value=False))
    assert dict(seen)["equations"] == 5


# ---------------------------------------------------------------------------
# References and evidence a reviewer can actually follow.
# ---------------------------------------------------------------------------

def test_step_references_are_resolved_onto_admitted_items_or_dropped():
    record = {
        "inputs": [{"local_name": "MarketEquity"}, {"local_name": "SizeFactorReturn"},
                   {"local_name": "Volatility"}],
        "equations": [{"local_name": "ExcessReturnRegression"}],
        "outputs": [{"local_name": "ExpectedExcessReturn"}],
        "methodology": [{
            "local_name": "Step", "label": "step", "order": 1,
            "input_refs": ["marketequity", "SmbFactorReturn", "FactorVolatility", "Nothing"],
            "equation_refs": ["ExcessReturnRegressionEquation", "SizeBreakpointEquation"],
            "output_refs": ["ExpectedReturn", "Unknown"],
        }],
        "sources": [{"id": "aio-1", "url": "https://x.test/primary",
                     "cited_urls": ["https://x.test/cited"]}],
    }
    record["inputs"][0]["evidence_refs"] = ["https://x.test/cited", "https://nowhere.test/"]
    record["inputs"][1]["evidence_refs"] = ["https://nowhere.test/"]
    rs.resolve_references(record)
    step = record["methodology"][0]
    assert step["input_refs"] == ["MarketEquity", "SizeFactorReturn", "Volatility"]
    assert step["equation_refs"] == ["ExcessReturnRegression"]
    assert step["output_refs"] == ["ExpectedExcessReturn"]
    assert record["inputs"][0]["evidence_refs"] == ["https://x.test/cited"]
    assert "evidence_refs" not in record["inputs"][1]


def test_the_card_validator_accepts_a_cited_page_and_graph_spelled_evidence():
    card = make_card("Cited model")
    assert ms.validate_card(card) == []
    card["sources"][0]["cited_urls"] = ["https://cited.test/page"]
    card["inputs"][0]["evidence_refs"] = ["https://cited.test/page"]
    assert ms.validate_card(card) == []
    # Field evidence read back from the graph is spelled `evidence`, by URI.
    for item in card["instruments"]:
        item.pop("evidence_ref", None)
        item.pop("evidence_refs", None)
    card["field_provenance"] = {"instruments": {"method": "agent",
                                                 "evidence": [card["sources"][0]["id"]]}}
    assert ms.validate_card(card) == []


def test_glosses_no_longer_steer_statistical_models_to_not_applicable():
    assert "regression" in ms.FIELD_GLOSS["calibration_methodology"]
    assert "frequency" in ms.FIELD_GLOSS["conventions"]
    assert "different model" in ms.FIELD_GLOSS["applicability"]
    assert "use case" in ms.FIELD_GLOSS["instruments"]
