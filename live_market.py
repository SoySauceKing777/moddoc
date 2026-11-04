"""The most recent market for a validation run.

A reviewer names once, for a submission, which live series stand for the
trade's market inputs: the spot's symbol or currency pair, and whether the
ZAR 3-month JIBAR stands for the rate. Every validation run of it then takes
a fresh `market_feed` snapshot and moves the trade's inputs to the market
date, so that the workbook - once it has reproduced the framework on its own
inputs - is recalculated on that market beside QuantLib.

The most recent data there is gets used and a result returned; the lag is then
reported. No provider is queried by date - each returns its latest reading,
dated by itself - so on a public holiday, before an open, on a thinly traded
name, or when SARB has not yet published, the newest reading is an earlier one.
Nothing is refused for being old: the market date is the NEWEST date among the
readings actually used, the trade is valued there, and every input carries its
own date and how many business days behind that date it is.

Making the newest reading the market date is also what keeps every input on or
before the date the trade is valued on, without discarding anything: a fixing
newer than the spot does not get refused as future information, it becomes the
market date and the spot becomes the lagged input. The one date rule left is
that nothing may be dated after today, which has not happened yet.

A lag is a fact about the free sources, not a fault in the run, and better
sources are what shrinks it - withholding a result never does. Staleness does
not weaken the test either: the workbook is held against the framework at
IDENTICAL inputs, so this is a reproduction test whatever market it runs on,
and the dates are reported so a reader knows which market that was. The only
thing that blocks is having no usable reading at all.

Under market_feed's rules: nothing is defaulted, sources that disagree fill
nothing, and every derived input says how. A feed that cannot assemble a market
blocks only this test, with the reason; it is never an environment fault, so
the report is not withheld for it.

Only the standard library and market_feed are used.
"""
from __future__ import annotations

import calendar
import copy
import dataclasses
import math
import os
import re
from datetime import date, timedelta
from pathlib import Path

import market_feed as mf

VERSION = "live-market.v1"
# The adapters whose market inputs a free source covers: a spot and a rate.
# Swaps need a curve, Black-forward a forward, the CRR adapter a futures
# price; no free source quotes any of them.
SUPPORTED = ("black_scholes_merton", "garman_kohlhagen")
RATES = {"as_booked": "rate as booked", "zar_jibar_3m": "rate from ZAR 3-month JIBAR (SARB)"}
VOLATILITIES = {"as_booked": "volatility as booked"}
PREFIX = "Live market: "
SPOT_RATIO_GUARD = 3.0      # live against booked beyond this either way: the units may differ
# Minor units a provider quotes in, as (major currency, minor units per major).
SUBUNITS = {"ZAc": ("ZAR", 100), "GBp": ("GBP", 100), "GBX": ("GBP", 100), "ILA": ("ILS", 100)}
EQUITY = re.compile(r"^[A-Z0-9][A-Z0-9.\-^=]{0,14}$")
PAIR = re.compile(r"^[A-Z]{3}/[A-Z]{3}$")


def providers(http):
    """The feed's providers. Twelve Data only where this server holds its key;
    without it the other sources stand, and the snapshot says so."""
    chosen = {"yahoo": mf.Yahoo(http), "frankfurter": mf.Frankfurter(http), "sarb": mf.Sarb(http)}
    if os.environ.get("TWELVEDATA_API_KEY"): chosen["twelvedata"] = mf.TwelveData(http)
    return chosen


def market_date(today=None):
    """The last weekday on or before today: the date the snapshot is taken FOR.

    Not necessarily the date it ends up valuing on - the spot decides that, and
    on a holiday or before an open the newest quote is an earlier close. Public
    holidays are not known here; on one, no source has a value for this date
    and the spot's own date is used instead."""
    d = _date(today) if today else date.today()
    while d.weekday() >= 5: d -= timedelta(days=1)
    return d


def _date(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def business_days_between(start, end):
    """Business days from `start` to `end`, for saying how old a quote is."""
    if end <= start: return 0
    days, out = 0, start
    while out < end:
        out += timedelta(days=1)
        if out.weekday() < 5: days += 1
    return days


def newest_observation(observations, on_or_before, tolerance):
    """The newest usable reading, reconciled only against others of its own date:
    (observation, [other dates quoted], None), or (None, [], why) if there is none.

    The date is chosen BEFORE the sources are reconciled, and only the sources
    quoting that date take part. Two providers on different days are not two
    readings of one market: comparing them would call a Friday close and a
    Monday quote a disagreement, and whichever won would carry the other's date.

    Nothing dated after `on_or_before` is used - a quote cannot be for a day
    that has not happened - but nothing is refused for being old. The age is
    reported instead: a result from the most recent data there is beats no
    result, and the lag is a fact about the sources, not a fault in the run.
    """
    by_date = {}
    for o in observations:
        if o.value is None or not o.as_of_date: continue
        if _date(o.as_of_date) <= on_or_before: by_date.setdefault(o.as_of_date, []).append(o)
    if not by_date:
        valued = [o for o in observations if o.value is not None]
        if not valued:
            return None, [], ("no source returned a value: "
                              + "; ".join(f"{o.provider}: {o.error}" for o in observations))
        return None, [], (f"no source quotes a date on or before {on_or_before.isoformat()}: "
                          + "; ".join(f"{o.provider} {o.as_of_date or 'undated'}" for o in valued))
    on = max(by_date)
    elsewhere = [f"{o.provider} quotes {o.as_of_date}" for day, group in sorted(by_date.items())
                 if day != on for o in group]
    obs, why = mf.reconcile(by_date[on], on, tolerance)
    return obs, elsewhere, why


def _add_months(d, months):
    m = d.month - 1 + months
    year, month = d.year + m // 12, m % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def _year_fraction(day_count, start, end):
    days = (end - start).days
    if day_count == "Actual365Fixed": return days / 365.0
    if day_count == "Actual360": return days / 360.0
    if day_count == "Thirty360BondBasis":
        d1, d2 = min(start.day, 30), end.day
        if d2 == 31 and d1 == 30: d2 = 30
        return (360 * (end.year - start.year) + 30 * (end.month - start.month) + d2 - d1) / 360.0
    raise ValueError(f"no year fraction for the day count {day_count}")


def _spec(submission):
    return (submission or {}).get("specification") or {}


def offer(submission, today=None):
    """(True, None) when this submission's trade can be tested on the live market, else (False, why)."""
    submission = submission or {}
    if submission.get("submission_type") == "evidence":
        return False, "an evidence run has no model to re-price"
    spec = _spec(submission)
    adapter, p = spec.get("adapter"), spec.get("inputs") or {}
    if adapter not in SUPPORTED:
        return False, ("no free live source covers this model's market inputs" if adapter else "no model is identified")
    if (submission.get("case_table") or {}).get("rows"):
        return False, "the workbook is a book of cases; the live market is tested on a single trade"
    d = market_date(today)
    try:
        expiry, booked = _date(p["expiry_date"]), _date(p["valuation_date"])
    except (KeyError, TypeError, ValueError):
        return False, "the trade's valuation and expiry dates are not both read"
    if expiry <= d:
        return False, (f"the option expires on {expiry.isoformat()}, on or before the market date {d.isoformat()}: "
                       "there is no value to reproduce")
    if booked > d:
        return False, f"the workbook values the trade on {booked.isoformat()}, after the market date {d.isoformat()}"
    return True, None


def choices(submission):
    """What the reviewer can choose for this trade, for the page's form."""
    spec = _spec(submission)
    currency = (spec.get("inputs") or {}).get("currency")
    fx = spec.get("adapter") == "garman_kohlhagen"
    if fx: example = f"USD/{currency}" if currency and currency != "USD" else "EUR/USD"
    else: example = "NPN.JO" if currency == "ZAR" else "AAPL"
    return {"spot": {"kind": "fx" if fx else "equity_or_fx", "placeholder": example, "currency": currency},
            "rate": [{"key": k, "label": label} for k, label in RATES.items() if k == "as_booked" or currency == "ZAR"],
            "volatility": [{"key": k, "label": label} for k, label in VOLATILITIES.items()]}


def validate_series(submission, series, today=None):
    """The reviewer's choice, cleaned; ValueError in plain words otherwise."""
    ok, why = offer(submission, today)
    if not ok: raise ValueError("This trade cannot be tested on the live market: " + why)
    if not isinstance(series, dict): raise ValueError("Name the live series: the spot, the rate and the volatility")
    spec = _spec(submission)
    adapter, currency = spec["adapter"], (spec.get("inputs") or {}).get("currency")
    spot = "".join(str(series.get("spot") or "").split()).upper()
    if not spot: raise ValueError("Name the spot's live series, such as NPN.JO or USD/ZAR")
    if "/" in spot:
        if not PAIR.match(spot) or spot[:3] == spot[4:]: raise ValueError(f"{spot} is not a currency pair like USD/ZAR")
        if spot[4:] != currency: raise ValueError(f"{spot} is quoted in {spot[4:]}; this trade's spot is in {currency}")
    elif adapter == "garman_kohlhagen":
        raise ValueError("An FX option's spot is a currency pair, such as USD/ZAR")
    elif not EQUITY.match(spot):
        raise ValueError(f"{spot} is not a symbol the feed reads (such as NPN.JO or AAPL)")
    rate = series.get("rate")
    if rate not in RATES: raise ValueError("Say whether the rate is taken from ZAR 3-month JIBAR or kept as booked")
    if rate == "zar_jibar_3m" and currency != "ZAR": raise ValueError(f"JIBAR is a ZAR rate; this trade is in {currency}")
    volatility = series.get("volatility")
    if volatility not in VOLATILITIES:
        raise ValueError("The volatility can only be kept as booked: no free source quotes it")
    return {"spot": spot, "rate": rate, "volatility": volatility}


def describe(series):
    """One plain line for the thread and the run's events."""
    s = series or {}
    return f"spot {s.get('spot')}; {RATES.get(s.get('rate'), 'rate as booked')}; {VOLATILITIES.get(s.get('volatility'), 'volatility as booked')}"


def _in_currency(obs, currency, pair=None):
    """The observation in the trade's currency, a minor unit converted and
    said; or, as text, why it cannot be used. An exchange rate is in its
    pair's quote currency whether or not the provider says so."""
    held = obs.currency or (pair[4:] if pair else None)
    if held == currency: return obs
    if held in SUBUNITS and SUBUNITS[held][0] == currency:
        per = SUBUNITS[held][1]
        how = f"quoted in {held} (minor units): {obs.value:.10g} / {per}"
        return dataclasses.replace(obs, value=obs.value / per, currency=currency,
                                   derived="; ".join(filter(None, [obs.derived, how])))
    if held is None: return "the provider does not say what currency the price is in"
    return f"quoted in {held}; the trade's spot is in {currency}"


def _write(path, text):
    """Written whole or not at all; bytes, so the file hashes as the snapshot does."""
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".writing")
    staging.write_bytes(text.encode("utf-8"))
    os.replace(staging, path)
    return path


def prepare(submission, choice, *, artifacts, sources=None, today=None, http=None):
    """The trade's inputs moved to the most recent market, or why not. Never raises.

    Returns {'state': 'ready'|'blocked'|'not_applicable', 'reason', 'inputs',
    'record'}: `inputs` are the trade's inputs on that market (ready only);
    `market_date` is the date the spot belongs to and the trade is valued on,
    `asked_for_date` the date the snapshot was taken for, and
    `spot_age_business_days` how far apart they are;
    `record` is what the validation keeps - the snapshot (embedded, so the
    report rebuilds from it), each moved input as booked and today with its
    source and how it was derived, and what was kept as booked and why."""
    choice = choice or {}
    d = market_date(today)
    record = {"version": VERSION, "series": choice.get("series"), "chosen_by": choice.get("by"),
              "chosen_at": choice.get("at"), "market_date": d.isoformat(), "asked_for_date": d.isoformat(),
              "market_date_lag_business_days": None, "spot_age_business_days": None, "snapshot": None,
              "inputs": [], "kept_as_booked": [], "refused": []}

    def done(state, reason=None, inputs=None):
        record.update(state=state, reason=reason)
        return {"state": state, "reason": reason, "inputs": inputs, "record": record}

    try:
        try:
            series = validate_series(submission, choice.get("series"), today=d)
        except ValueError as exc:
            return done("not_applicable", PREFIX + str(exc))
        record["series"] = series
        http = http or mf.Http()
        chosen = sources if sources is not None else providers(http)
        pair = series["spot"] if "/" in series["spot"] else None
        snap = mf.take_snapshot(d.isoformat(), fx=[pair] if pair else [], equities=[] if pair else [series["spot"]],
                                rates=["ZAR"] if series["rate"] == "zar_jibar_3m" else [], http=http, providers=chosen)
        if "twelvedata" not in chosen:
            snap.notes.append("twelvedata: not configured on this server; the other sources stand")
        text, sha = snap.to_json(), snap.sha256()
        path = _write(Path(artifacts) / "market" / f"{d.isoformat()}-{sha[:16]}.json", text)
        record["snapshot"] = {"sha256": sha, "version": snap.version, "taken_at": snap.taken_at,
                              "valuation_date": snap.valuation_date, "file": str(path), "notes": list(snap.notes),
                              "observations": [dataclasses.asdict(o) for o in snap.observations]}

        spec = _spec(submission)
        adapter, booked = spec["adapter"], spec["inputs"]
        currency, day_count = booked.get("currency"), booked.get("day_count")
        live = copy.deepcopy(booked)
        booked_date, expiry = _date(booked["valuation_date"]), _date(booked["expiry_date"])
        delivery = _date(booked.get("delivery_date") or booked["expiry_date"])
        # The market date, replaced by the spot's own date once it is known.
        # Everything dated below reads this, so a term is never measured from a
        # date the spot does not belong to.
        eff = d

        def moved(name, value, source, derived=None, obs=None, **extra):
            live[name] = value
            as_of = obs.as_of_date if obs else eff.isoformat()
            # The lag is the point of the record: a reading older than the
            # market date is used, and how old it is is reported rather than
            # standing in the way of a result.
            record["inputs"].append({"input": name, "booked": booked.get(name), "live": value, "source": source,
                                     "derived": derived, "as_of_date": as_of,
                                     "lag_business_days": business_days_between(_date(as_of), eff),
                                     "delayed": bool(obs and obs.delayed), **extra})

        def kept(name, why):
            if name in booked: record["kept_as_booked"].append({"input": name, "value": booked[name], "why": why})

        def roll(name, why):
            # A discount factor embeds its term: held as it is while the date
            # moves, it would price a term the trade no longer has.
            factor, before, after = booked.get(name), (delivery - booked_date).days, (delivery - eff).days
            if after == before: return kept(name, "unchanged: the market date is the booked valuation date")
            if not isinstance(factor, (int, float)) or factor <= 0 or before <= 0:
                return kept(name, "not a positive discount factor over a positive term, so it is not rolled")
            rate, rolled = -math.log(factor) / (before / 365.0), factor ** (after / before)
            moved(name, rolled, f"booked {name.replace('_', ' ')}",
                  f"{why}: the booked {factor:.10g} to {delivery.isoformat()} over {before} days is its own continuous "
                  f"rate {rate:.6%} (Act/365), re-applied over the {after} days left: {rolled:.10f}")

        usable = []
        for o in snap.for_subject("spot", series["spot"]):
            if o.value is None: usable.append(o); continue
            got = _in_currency(o, currency, pair)
            if isinstance(got, str): record["refused"].append({"input": "spot", "provider": o.provider, "reason": got}); continue
            usable.append(got)
        tolerance = mf.FX_TOLERANCE if pair else mf.EQUITY_TOLERANCE
        # Nothing may be dated after today - a quote cannot be for a day that
        # has not happened - but nothing is refused for being old. A weekend
        # date is not refused either, though market_date never returns one:
        # epoch timestamps are read in UTC, so a Friday-evening close in the
        # Americas is dated Saturday. Refusing it would block every US name
        # rather than catch anything.
        ceiling = _date(today) if today else date.today()
        obs, elsewhere, why = newest_observation(usable, ceiling, tolerance)
        if obs is None:
            aside = "; ".join(f"{r['provider']} set aside, {r['reason']}" for r in record["refused"])
            return done("blocked", PREFIX + f"no spot for {series['spot']}: "
                        + "; ".join(filter(None, [why, aside, "; ".join(elsewhere)])))

        # The rate is chosen now too, because the market date is the newest of
        # the readings and every term below is measured from it. Choosing it
        # later would mean either dating the trade before a reading it uses, or
        # refusing a reading for being newer than the spot - and refusing the
        # most recent data there is, is the one thing this must not do.
        robs, rate_elsewhere = None, []
        if series["rate"] == "zar_jibar_3m":
            robs, rate_elsewhere, rate_why = newest_observation(snap.for_subject("rate_3m", "ZAR"), ceiling, 1e-9)
            if robs is None:
                return done("blocked", PREFIX + "no 3-month JIBAR: "
                            + "; ".join(filter(None, [rate_why, "; ".join(rate_elsewhere)])))

        eff = max([_date(obs.as_of_date)] + ([_date(robs.as_of_date)] if robs else []))
        behind = business_days_between(eff, d)
        record.update(market_date=eff.isoformat(), market_date_lag_business_days=behind,
                      spot_age_business_days=business_days_between(_date(obs.as_of_date), d))
        if eff < booked_date:
            return done("blocked", PREFIX + f"the newest reading is {eff.isoformat()}, before the "
                        f"{booked_date.isoformat()} the workbook values the trade on: there is no market after the "
                        'trade was booked to reproduce')
        if expiry <= eff:
            return done("blocked", PREFIX + f"the option expires on {expiry.isoformat()}, on or before the market date "
                        f"{eff.isoformat()}: there is no value to reproduce")
        moved("valuation_date", eff.isoformat(), f"market date of snapshot {sha[:12]}",
              "the newest date any reading used is quoted for"
              + (f", {behind} business day{'s' if behind != 1 else ''} before the {d.isoformat()} the snapshot was "
                 "taken for" if behind else ", the day the snapshot was taken for"))
        held = booked.get("spot")
        if (isinstance(held, (int, float)) and held > 0 and obs.value > 0
                and max(obs.value / held, held / obs.value) > SPOT_RATIO_GUARD):
            return done("blocked", PREFIX + f"today's spot for {series['spot']}, {obs.value:.10g} {currency}, is more than "
                        f"{SPOT_RATIO_GUARD:g} times the booked {held:.10g} or less than a third of it: the two may be held "
                        "in different units, such as cents against rand. Confirm how the workbook holds the spot")
        agreeing = [o.provider for o in usable
                    if o is not obs and o.value is not None and o.as_of_date == obs.as_of_date]
        # The provider and time as the source; a conversion is said once, as how
        # it was derived. A source quoting another date is named, not hidden:
        # it took no part in the reconciliation.
        moved("spot", obs.value, dataclasses.replace(obs, derived=None).source(), obs.derived, obs,
              agreeing=agreeing, **({"on_other_dates": "; ".join(elsewhere)} if elsewhere else {}))

        rates_held = adapter == "garman_kohlhagen" and "domestic_rate" in booked
        if robs is not None:
            fixing = _date(robs.as_of_date)
            fixing_lag = business_days_between(fixing, eff)
            term = (_add_months(fixing, 3) - fixing).days
            continuous = math.log1p(robs.value * term / 365.0) / (term / 365.0)
            late = (f", {fixing_lag} business day{'s' if fixing_lag != 1 else ''} before the market date - the "
                    "newest SARB publishes" if fixing_lag else "")
            said = (f"SARB 3-month JIBAR {robs.value:.4%} simple Act/365 (fixing {fixing.isoformat()}{late}) as a "
                    f"continuous rate over its own {term}-day term: {continuous:.6%}")
            end = expiry if adapter == "black_scholes_merton" else delivery
            flat = f"held flat for the {(end - eff).days} days to {'expiry' if end == expiry else 'delivery'}: no ZAR curve beyond three months is observed"
            if adapter == "black_scholes_merton" or rates_held:
                # The pricer reads a continuous rate on the trade's own day count.
                span = _year_fraction(day_count, eff, end)
                rate = continuous * _year_fraction("Actual365Fixed", eff, end) / span if span > 0 else continuous
                restated = f"; restated on {day_count}: {rate:.6%}" if day_count != "Actual365Fixed" else ""
                moved("risk_free_rate" if adapter == "black_scholes_merton" else "domestic_rate", rate, robs.source(),
                      f"{said}{restated}; {flat}", robs,
                      **({"on_other_dates": "; ".join(rate_elsewhere)} if rate_elsewhere else {}))
            else:
                factor = math.exp(-continuous * (delivery - eff).days / 365.0)
                moved("domestic_discount_factor", factor, robs.source(),
                      f"{said}; discounted over the {(delivery - eff).days} days to delivery {delivery.isoformat()}: "
                      f"{factor:.10f}; {flat}", robs)
        elif adapter == "black_scholes_merton": kept("risk_free_rate", "kept as booked, as chosen")
        elif rates_held: kept("domestic_rate", "kept as booked, as chosen")
        else: roll("domestic_discount_factor", "kept at its booked rate, as chosen")
        if adapter == "garman_kohlhagen":
            if rates_held: kept("foreign_rate", "no free live source for the foreign rate")
            else: roll("foreign_discount_factor", "no free live source for the foreign rate")
        kept("dividend_yield", "no free live source for the dividend yield")
        kept("volatility", "kept as booked: no free source quotes it")
        return done("ready", None, live)
    except Exception as exc:  # noqa: BLE001 - a feed that cannot assemble a market blocks this test only
        return done("blocked", PREFIX + f"the snapshot could not be taken or read ({type(exc).__name__}: {str(exc)[:300]})")
