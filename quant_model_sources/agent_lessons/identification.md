# Lessons for the identification agent

The identification agent reads a submitted workbook's cells and names the model it implements, the registered adapter that prices it, and the cells holding its inputs and outputs.

Every lesson below is added to that agent's instructions on each run. Each one was drawn
from the agent's recorded runs and approved by a named reviewer in the workbench
(Lessons tab), where lessons are also retired. A hand edit here is read too, and changes
the lessons version the next run records.

## L001 - Map the output's quotation cells whenever the workbook stores them
- approved_by: Claude (on instruction from Tafara Kanyemba)
- approved_at: 2026-09-25
- category: output_mapping
- evidence: report:1caa1ecb88ea471e9abc46731e1d8d47, report:af9414f318d140f6888ff176f77ca56c, report:82661492a626468fa60f663e6e57eaa1, report:724d9367d755498ba8d210ab08ef0b66, report:025679bb7a234500b4dc734f37dfff48, report:8021158952df4ae4a92e10d8df55b99c, report:db0c8c7bd0ec4da08705280e85934355, report:5c40ef82adf74f80809fe9e304b98c30

Whenever the workbook stores how its valuation output is quoted, map those cells in input_mappings whatever their labels: 'Quoted', 'Quote basis', 'Quotation', 'Cotation' -> quotation_basis; 'Position', 'Sign', 'Long/short', 'Sens de la position' -> sign_convention; 'Unit', 'Unite' -> unit; 'Ccy', 'Currency', 'Devise' -> currency. A stored cell is always the first choice. Where the workbook stores none, state unit, quotation_basis or sign_convention in inferred_conventions only if the output formula computes exactly that, citing the cell; otherwise leave it out and the framework compares on the model's own basis and records that it assumed it. Never supply a currency the workbook does not store.

## L002 - Leg and curve fields go in structured_mappings, never in input_mappings
- approved_by: Claude (on instruction from Tafara Kanyemba)
- approved_at: 2026-09-25
- category: mapping_rejected
- evidence: 8de4479e64334d9eaaf5f3186150e7cd, 363820d6c6b249279a40c86773e55883, 996576f1d2844490b1ebee75bc79d8d9, ff1b114ccbbc4b3fbdb78730214dbd14

input_mappings take only the named scalar parameters. Swap leg fields (type, payer, notional, rate, rate_percent, index, index_type, tenor, fixing_days, spread, spread_bp, gearing, day_count, calendar, payment_convention, index_convention, end_of_month, fixings, schedule, accrual_starts, accrual_ends, start_date) and curve fields (type, rate, day_count, interpolation, compounding, dates, times, discount_factors, zero_rates) belong in structured_mappings under paths such as legs[0].rate or legs[1].forward_curve.dates. A leg or curve convention the formulas establish and no cell holds goes in inferred_conventions under the same paths. For a family with no listed structured paths, such as credit default swaps, leave its curves unmapped and list them in missing_information.

## L003 - Treat case/scenario table rows as per-case inputs, not workbook constants
- approved_by: Claude (on instruction from Tafara Kanyemba)
- approved_at: 2026-09-25
- category: mapping_rejected
- evidence: 2f0fc53a0cd57b83a6e0bb920a6de3d8271b299d25ca1dd437212a82645b9f59

When a sheet contains a table of repeated cases or scenarios (each row holding its own spot/strike/vol/rate), do not map a single row's cells as if they were singleton workbook-level constant inputs. Identify the table structure first and either map at the case level or flag that per-case mapping is required, rather than proposing a row cell as a flat scalar input.

## L004 - A rate or volatility stored in percent is not a decimal input
- approved_by: Claude (on instruction from Tafara Kanyemba)
- approved_at: 2026-09-25
- category: input_gap
- evidence: c807b091c55c4a299c43152b45651dc2, report:025679bb7a234500b4dc734f37dfff48

When a rate, yield or volatility is stored as a percentage (5 for 5%, 20 for 20%, often labelled with %) and divided by 100 inside the formulas, map that cell with unit percent (basis_points for a value held in basis points; rate_percent or spread_bp for a swap leg's structured fields): the framework converts it to the decimal it prices from. Mapping it with unit as_stored is the error, because 5 would be priced as 500% and is refused.

## L005 - An adapter that fixes a variant only fits that exact variant
- approved_by: Claude (on instruction from Tafara Kanyemba)
- approved_at: 2026-09-25
- category: recalculation_mismatch
- evidence: 5b7123e3255c4063bd315cdce48d0625, report:634c2085d63546bea88ec801bd7c469d

Some registered adapters fix part of the contract in their definition: a recipe adapter may build its payoff with a literal such as option type call. Read the adapter's definition and select it only when the workbook computes exactly that variant. A cash-or-nothing put, N(-d2), is not the call-only digital recipe. When no registered adapter matches the variant the workbook computes, return unsupported and name the model.

## L006 - Map every field the selected adapter requires before answering
- approved_by: Claude (on instruction from Tafara Kanyemba)
- approved_at: 2026-09-25
- category: input_gap
- evidence: 5f86f3d3f93444f9b14856d46dcb7476, report:94e2ea1023f14ad19a0a2e88d277ad2a

Before returning, check each required input of the selected adapter against input_mappings, structured_mappings and inferred_conventions. A field you describe in the explanation must also be mapped: when both legs use a shared accrual-date column (for example on a cash-flow sheet), map that range to legs[0].schedule and to legs[1].schedule. A required field left out of the mappings blocks every numerical test even though the workbook stores it.
