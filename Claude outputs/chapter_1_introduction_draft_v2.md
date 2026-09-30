# 1 Introduction

## 1.1 Background to the project and the client

Elenjical Solutions is a financial technology (fintech) company with expertise in capital markets and risk technology. The company provides artificial intelligence (AI)-driven solutions to its clients, which are typically banks and other financial institutions that build, validate and maintain quantitative models, and it seeks to extend this offering to the documentation of those models.

In this project, we develop an AI-driven framework capable of generating financial model documentation. Model documentation is defined broadly as the structured, transparent reporting of a model's theoretical assumptions, mathematical formulation, underlying data and algorithmic implementation (Grimm et al., 2014; Ciffroy et al., 2016; Müller et al., 2014; Martinez-Moyano, 2012). An AI-driven framework would then generate documentation that justifies modelling assumptions on the basis of recognised sources and automatically extracts modelling metadata such as inputs, outputs, limitations and methodologies.

The resultant model documentation is intended to be auditable and transparent. Auditable documentation is rooted in recognised methodology, so that each claim it makes can be traced to a source and checked; transparency exposes the internal processes of the model for review. Neither property is a matter of preference in the financial industry. Every pricing model simplifies the market it describes, and each simplification is a source of model risk: the possibility of adverse consequences from decisions informed by incorrect or misused model output (Federal Reserve Board, 2011). Because model risk cannot be removed, it must be managed, and supervisory guidance on model risk management requires documentation detailed enough for a person unfamiliar with a model to understand its methodology, assumptions, limitations, intended use and implementation (Federal Reserve Board, 2011). Validation teams are deliberately separated from model development, so the documentation is the primary medium through which independent challenge is exercised (Alaghmandan & Streltchenko, 2024). Where it is incomplete, the reviewer must return to the developer for clarification, the independence of the review is weakened, and the outcome can no longer be treated as a clean sign-off. Auditable, transparent documentation is therefore what allows a model to be approved, monitored and, when necessary, retired on evidence rather than on trust. Achieving it, however, requires substantial time and effort.

## 1.2 Problem statement

Despite its importance, documentation remains one of the most neglected activities in model development (Avon, 2021). The reason is not that developers undervalue it, but that drafting it competes directly with building the model. Under delivery pressure the drafting is deferred to the end of the project, when the least time remains, and the resulting document is incomplete or inconsistent with the model as finally built.

Much of this effort is mechanical rather than analytical. Three tasks recur in every model and consume most of the drafting time:

- retrieving market data and translating it into model inputs each time the model is re-run;
- producing the validation procedures, in which the model's outputs are compared to reference values and the results tabulated, once for every instrument the model covers; and
- documenting and verifying the key calculations in a form that an independent reviewer can follow, typically an Excel pricing sheet that exposes every formula.

An existing Black-Scholes validation report made available by the client illustrates the scale of the task: 44 pages, 58 tables and 12 major sections, all drafted by hand and re-synchronised whenever the model changes. Seventeen of these tables are near-identical validation tables that restate the same nine instrument-level fields and check agreement with the production system to a tolerance of 0.0002% per row. Work of this kind does not require the modelling judgement for which the developer was engaged, and it is a natural candidate for automation.

AI, and large language models (LLMs) in particular, offer a way to automate it, but they introduce governance risks of their own: reduced explainability, and the possibility of fluent but unsupported content (Bhattacharyya et al., 2025). Documentation that contains plausible but unverifiable statements is worse than incomplete documentation, because it conceals its own gaps from the reviewer.

The problem addressed in this project is therefore twofold. Model documentation is labour-intensive, largely mechanical and routinely deferred, which makes it incomplete or inconsistent; and the AI tools that could reduce this burden cannot, on their own, be trusted to produce documentation that is auditable. **The aim of this project is to automate the drafting of model documentation while retaining auditability and transparency.**

## 1.3 Project objectives

The project proposal set out three objectives, against which the project is measured:

1. **Input selection.** Develop an AI-driven framework that ingests product specifications and market data for the Black-Scholes and vanilla interest rate swap (IRS) models and selects relevant, reliable inputs for the product being priced.
2. **Grounded documentation.** Employ AI to generate model documentation (methodology, calibration, data requirements and validation procedures) that is grounded in retrievable source evidence.
3. **Auditable pricing and evaluation.** Automate the creation of auditable pricing sheets and a user interface prototype, and assess the framework's efficiency, accuracy, transparency and usability relative to traditional, manually produced documentation.

During development, the framework evolved from the prompt-driven pipeline described in the proposal to a workbook-first design, in which the developer's own pricing workbook is the starting point. The objectives were retained, but the way in which each is met changed accordingly; the reasons are set out in Section 2.4. Table 1.1 shows where each objective is addressed in this report.

**Table 1.1: Project objectives and where they are addressed**

| Objective | How it is met in the framework as built | Addressed in |
|---|---|---|
| 1. Input selection | Submitted workbooks are inspected, identified against an approved model card and bound to its inputs, units and conventions | Chapters 3 and 5 |
| 2. Grounded documentation | Model knowledge is researched into model cards admitted only on sourced consensus and approved by a reviewer; reports are rendered from those cards and from run evidence | Chapters 4 and 6 |
| 3. Auditable pricing and evaluation | Each workbook is independently repriced and compared with the developer's figures; the output is evaluated against the client's existing validation reports | Chapters 5 and 7 |

## 1.4 Scope and delimitations

The scope of the project is confined to vanilla financial pricing models with well-established documentation conventions, namely the Black-Scholes family of option pricing models and the vanilla fixed-for-floating IRS. Exotic and path-dependent products are outside the scope of the project.

The framework is a demonstration of feasibility, not a validated production model. It drafts documentation and supporting evidence; it does not approve models, and it does not replace independent validation. A qualified reviewer retains responsibility for every verdict and for final sign-off. Governance facts that only the client can supply, such as model ownership, approval dates and usage limits, are left as marked placeholders rather than inferred. More generally, the framework is designed so that every statement it makes is traceable to a cited source, a workbook cell or a calculation it performed, and anything it cannot establish is declared as such rather than filled in.

The evaluation is conducted on the documentation and data made available by the client, through a small number of worked comparisons against existing, manually produced validation reports. Its results indicate whether the approach is viable; they do not constitute a statistical assessment of the framework's accuracy across all models.

## 1.5 Structure of the report

The remainder of this report is structured as follows. Chapter 2 sets out the background to the project: the role of documentation in model risk management, the documentation requirements of the two vanilla products in scope, the relevant developments in AI-assisted documentation, and the reasons the design evolved from the prompt-driven pipeline described in the project proposal to the workbook-first framework that was built. Chapter 3 describes the architecture of that framework, its design principles and the model card that serves as its single contract. Chapters 4 to 6 follow one submission through the framework: Chapter 4 describes how the knowledge a report is written from is researched, reviewed and approved; Chapter 5 describes how a submitted pricing workbook is identified, bound to a model, independently priced and compared against the developer's own figures; and Chapter 6 describes how the resulting evidence is written up in the structure of the client's existing validation reports. Chapter 7 evaluates the framework against manually produced documentation on efficiency, accuracy, transparency and usability through three worked comparisons. Chapter 8 explains how the framework is extended to new model families and pricers, how its agents are improved over time, and what its current limitations are. Chapter 9 concludes. Technical detail that a reader may not require, including the literature review, the model card specification, a component reference, the extension guide and samples of the generated documentation, is provided in the appendices, and the project governance record in the annexures.

---

*Notes for revision (delete before submission):*
- *The 44 pages / 58 tables / 12 sections / 17 validation tables / 0.0002% figures come from the proposal (§2.1). Re-count them against the client's report.*
- *Objective wording is shortened from proposal §4. The original mentions "natural-language product specifications", "a RAG pipeline", "Excel pricing sheets" and a "natural-language UI prototype". Table 1.1 reframes these for the workbook-first build. Check that your supervisor is comfortable with this, or quote the objectives verbatim and let §2.4 do the explaining.*
- *Chapter and section references follow report_outline.md. Update them if the numbering changes.*
