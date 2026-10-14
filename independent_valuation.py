"""Independent arithmetic for validation. QuantLib is used only for date conventions.

No QuantLib pricing engine, curve, coupon or instrument is used for valuation here.
Irregular index periods are reported as a coverage limitation, never approximated.
"""
from __future__ import annotations
import bisect
import math
from datetime import date


def year_fraction(start, end, convention):
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if convention == 'Actual365Fixed': return (b-a).days/365
    if convention == 'Actual360': return (b-a).days/360
    if convention == 'Thirty360BondBasis':
        d1 = min(a.day,30); d2 = min(b.day,30) if d1 == 30 else b.day
        return (360*(b.year-a.year)+30*(b.month-a.month)+d2-d1)/360
    raise ValueError('Unsupported independent day count')


def discount(curve, asof, target):
    t = year_fraction(asof,target,curve['day_count'])
    if t < 0: raise ValueError('Curve requested before reference date')
    if curve.get('type') == 'flat_continuous': return math.exp(-curve['rate']*t)
    dates, factors = curve['dates'],curve['discount_factors']
    if target < dates[0] or target > dates[-1]: raise ValueError('Curve does not cover requested date '+target)
    i = bisect.bisect_left(dates,target)
    if dates[i] == target: return factors[i]
    a,b = [year_fraction(asof,d,curve['day_count']) for d in dates[i-1:i+1]]
    w = (t-a)/(b-a)
    return math.exp(math.log(factors[i-1])*(1-w)+math.log(factors[i])*w)


def date_tools(leg):
    import QuantLib as ql
    calendars = {'NullCalendar':ql.NullCalendar,'SouthAfrica':ql.SouthAfrica,'TARGET':ql.TARGET,
                 'UnitedKingdom':ql.UnitedKingdom,'UnitedStatesSettlement':lambda:ql.UnitedStates(ql.UnitedStates.Settlement)}
    def qdate(d):
        x=date.fromisoformat(d); return ql.Date(x.day,x.month,x.year)
    return ql, calendars[leg['calendar']](), qdate


def swap_value(inputs):
    asof, settle = inputs['valuation_date'],inputs['settlement_date']
    legs, total, annuities = [],0.0,[]
    for leg in inputs['legs']:
        ql,cal,qdate = date_tools(leg)
        conv = getattr(ql,leg['payment_convention'])
        flows,annuity = [],0.0
        dates=leg['schedule']
        notionals = leg['notional'] if isinstance(leg['notional'],list) else [leg['notional']]*(len(dates)-1)
        if len(notionals)==1: notionals*=len(dates)-1
        for i,(start,end) in enumerate(zip(dates,dates[1:])):
            payment=cal.adjust(qdate(end),conv).ISO()
            included=payment>settle or payment==settle and inputs['include_settlement_date_flows']
            if not included:
                flows.append({'payment_date':payment,'included':False,'signed_pv':0.0}); continue
            alpha=year_fraction(start,end,leg['day_count'])
            fixing_date=None
            if leg['type']=='fixed': rate=leg['rate']
            else:
                fixing=cal.advance(qdate(start),-leg['fixing_days'],ql.Days,ql.Preceding)
                fixing_date=fixing.ISO()
                # Past fixings must be supplied. One dated on the valuation
                # date is used if supplied and projected if not.
                if fixing_date<asof and fixing_date not in leg['fixings']:
                    raise ValueError(f'Missing historical fixing {leg["index"]} on {fixing_date}')
                if fixing_date<=asof and fixing_date in leg['fixings']:
                    index_rate=leg['fixings'][fixing_date]; index_source='historical fixing'
                else:
                    index_source='projected forward' if fixing_date>asof else 'projected forward (valuation-date fixing not supplied)' 
                    value_date=cal.advance(fixing,leg['fixing_days'],ql.Days).ISO()
                    maturity=cal.advance(qdate(value_date),ql.Period(leg['tenor']),getattr(ql,leg.get('index_convention',leg['payment_convention'])),leg.get('end_of_month',False)).ISO()
                    if value_date!=start or maturity!=end:
                        raise ValueError('Independent forward check requires regular index periods matching accrual dates')
                    projection=leg['forward_curve']
                    index_rate=(discount(projection,asof,value_date)/discount(projection,asof,maturity)-1)/alpha
                rate=leg['gearing']*index_rate+leg['spread']
            factor=discount(inputs['discount_curve'],asof,payment)
            amount=notionals[i]*rate*alpha
            pv=(-1 if leg['payer'] else 1)*amount*factor
            annuity+=notionals[i]*alpha*factor
            flows.append({'accrual_start':start,'accrual_end':end,'payment_date':payment,
                          'fixing_date':fixing_date,'index_source':index_source if leg['type']!='fixed' else None,
                          'included':True,'year_fraction':alpha,
                          'rate':rate,'amount':amount,'discount_factor':factor,'signed_pv':pv})
        pv=sum(f['signed_pv'] for f in flows)
        legs.append({'type':leg['type'],'payer':leg['payer'],'cashflows':flows,'signed_pv':pv})
        total+=pv; annuities.append(annuity)
    return {'value':total,'legs':legs,'annuities':annuities,'method':'Independent DCF arithmetic; shared QuantLib date calendars only'}


def option_terms(adapter,p):
    """(time to expiry, forward to delivery, discount factor to delivery) of a
    closed-form option, by the adapter's own inputs. Parity and the expiry
    boundary are stated in these, whichever adapter priced the option."""
    t=year_fraction(p['valuation_date'],p['expiry_date'],p['day_count'])
    td=year_fraction(p['valuation_date'],p.get('delivery_date',p['expiry_date']),p['day_count'])
    if adapter=='black_scholes_merton':
        d=math.exp(-p['risk_free_rate']*t); forward=p['spot']*math.exp((p['risk_free_rate']-p['dividend_yield'])*t)
    elif adapter=='garman_kohlhagen':
        d=p.get('domestic_discount_factor') if 'domestic_discount_factor' in p else math.exp(-p['domestic_rate']*td)
        foreign=p.get('foreign_discount_factor') if 'foreign_discount_factor' in p else math.exp(-p['foreign_rate']*td)
        forward=p['spot']*foreign/d
    else: d=p['discount_factor']; forward=p['forward']
    return t,forward,d


def option_value(adapter,p):
    t,forward,d=option_terms(adapter,p)
    sign=1 if p['option_type']=='call' else -1
    v=p['volatility']*math.sqrt(t)
    if v==0: result=d*max(sign*(forward-p['strike']),0)
    else:
        d1=(math.log(forward/p['strike'])+v*v/2)/v; d2=d1-v
        cdf=lambda x: (1+math.erf(x/math.sqrt(2)))/2
        result=d*sign*(forward*cdf(sign*d1)-p['strike']*cdf(sign*d2))
    return {'value':result,'method':'Independent closed-form arithmetic using math.erf'}


def black76(phi, forward, strike, stdev, discount):
    """Closed-form Black-76 on a forward; phi is +1 for a call, -1 for a put."""
    if stdev == 0: return discount*max(phi*(forward-strike),0.0)
    d1=(math.log(forward/strike)+stdev*stdev/2)/stdev; d2=d1-stdev
    cdf=lambda x: (1+math.erf(x/math.sqrt(2)))/2
    return discount*phi*(forward*cdf(phi*d1)-strike*cdf(phi*d2))


def tree_value(adapter, p):
    """The CRR lattice on a futures price, written out again here on purpose.

    The pricing worker has its own copy of the same rules. Sharing one function
    would turn "two implementations agree" into "one implementation agrees with
    itself", which is the check this module exists to keep honest.
    """
    t=year_fraction(p['valuation_date'],p['expiry_date'],p['day_count'])
    phi=1 if p['option_type']=='call' else -1
    forward,strike,sigma,steps=p['forward'],p['strike'],p['volatility'],p['steps']
    disc_rate=0.0 if p['premium_style']=='futures_style' else p['risk_free_rate']
    intrinsic=lambda f: max(phi*(f-strike),0.0)
    if t==0: return {'value':intrinsic(forward),'method':'Intrinsic value at expiry; no lattice'}
    if sigma==0: raise ValueError('Zero volatility leaves the binomial up-probability (1-d)/(u-d) undefined')
    dt=t/steps; x=sigma*math.sqrt(dt); u,d=math.exp(x),math.exp(-x)
    prob=(1-d)/(u-d); df=math.exp(-disc_rate*dt)
    american=p['exercise_style']=='american'; smoothing=p['terminal_smoothing']=='black76_step_n_minus_1'
    node=lambda i,j: forward*math.exp((i-2*j)*x)
    last=steps-1 if smoothing else steps
    values=[black76(phi,node(last,j),strike,x,df) if smoothing else intrinsic(node(last,j)) for j in range(last+1)]
    if american: values=[max(v,intrinsic(node(last,j))) for j,v in enumerate(values)]
    for i in range(last-1,-1,-1):
        values=[df*(prob*values[j]+(1-prob)*values[j+1]) for j in range(i+1)]
        if american: values=[max(v,intrinsic(node(i,j))) for j,v in enumerate(values)]
    return {'value':values[0],'method':'Independent CRR lattice arithmetic with p=(1-d)/(u-d)'
            + ('; math.erf Black-76 in place of the last step' if smoothing else '')}


# Independent arithmetic by family, never by the shape the inputs happen to
# have: a credit or exotic product with legs must not be silently valued as a
# vanilla swap. A family absent here is a blocked check, not an approximation.
METHODS = {'interest_rate_swap': lambda adapter, inputs: swap_value(inputs),
           'black_scholes': option_value, 'binomial_tree': tree_value}


RECIPE_WITHOUT_INDEPENDENT = ("Recipe adapters are cross-checked in the pricing worker by a QuantLib engine of a "
                              "different numerical class; no pure-Python method is registered for this recipe")


def independent_value(adapter, inputs):
    from pricing_engine import ADAPTERS, family_of, requirements
    recipe = ADAPTERS.get(adapter, {}).get('recipe')
    if recipe:
        # A recipe may borrow an existing pure-Python method only under that
        # method's own input names; anything else is the honest gap above.
        pure = recipe.get('pure_python')
        if not pure: raise ValueError(RECIPE_WITHOUT_INDEPENDENT)
        gaps = requirements(pure['as_adapter'], inputs)
        if gaps: raise ValueError(f"pure_python {pure['method']} as {pure['as_adapter']} needs: " + '; '.join(gaps))
        return {'option_value': option_value}[pure['method']](pure['as_adapter'], inputs)
    method = METHODS.get(family_of(adapter))
    if method is None:
        raise ValueError(f"No independent valuation method is registered for model family '{family_of(adapter)}'")
    return method(adapter, inputs)
