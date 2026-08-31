**TO:** [Manager Name]
**FROM:** Tafara Kanyemba, [Your Title], [Your Team]
**Reporting Officer:** Marno Herbst
**DATE:** August 26, 2026
**RE:** Request for Approval — Murex MX.3 API Access (UAT, Read-Only)

**Ask**

I'm requesting your approval to sponsor read-only API access to Murex MX.3 in our UAT/Sandbox environment. This would support the AI-driven documentation and pricing framework I'm building, which drafts financial model documentation and produces pricing outputs, and includes the ability to autonomously test, calibrate, and validate the underlying models.

**Why we need it**

The framework currently has no independent, authoritative source for raw market data (spot prices, discount/forward curves, volatility surfaces, instrument terms) or for validating its own pricing outputs against a trusted benchmark. Murex already serves this role for the desk and is the natural source of truth — connecting to it lets the framework calibrate and self-validate against real market-consistent data instead of relying on assumed or hardcoded inputs.

**Scope requested**

- Environment: UAT/Sandbox only — no production data
- Access level: Read-only — no trade booking, settlement, or write access of any kind
- Specific endpoints:
  - **Quotes API** — spot/market price inputs
  - **Curves API** — discount and forward curves for valuation and interpolation checks
  - **Volatility API** — implied vol surfaces for option pricing calibration (e.g. Black-Scholes)
  - **Indicative Price API** — reference pricing/Greeks to validate the framework's own outputs
  - **Instruments API** — contract terms (strike, expiry, tenor) for parsing trade structures

Explicitly out of scope: Trades, Accounting, Confirmations, and Settlements APIs — nothing that touches booking, ledger, or client-facing data.

**Risk profile**

Sandbox-only and read-only by design, so there's no exposure to production trades, PII, or settlement instructions. This is a data-consumption use case, not an integration into any live workflow.

**Next step**

Could you confirm you're able to sponsor this, and point me to whoever owns Murex API provisioning (IT/Platform team or the Murex admin) so I can submit the formal access request?

Thanks,
Tafara Kanyemba
