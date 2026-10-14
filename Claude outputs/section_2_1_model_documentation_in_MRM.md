# 2 Project background

## 2.1 The role of model documentation in model risk management

### 2.1.1 Model risk

Financial institutions rely on quantitative models for pricing, valuation, forecasting and risk management. Every such model is a simplification: it reduces a market too complex to represent directly to a small set of assumptions and inputs, and produces its output within that reduced description. As Box and Draper (1987) observe, "all models are wrong, but some are useful". The usefulness of a model therefore depends on whether its simplifications are appropriate for the purpose to which it is put.

Where they are not, the institution is exposed to model risk, defined as the potential for adverse consequences from decisions based on incorrect or misused model outputs (Federal Reserve Board, 2011). Model risk arises from two broad sources. The first is a model that is fundamentally flawed, whether through unsuitable assumptions, errors in its mathematical formulation or implementation, or input data that do not represent the market being modelled. The second is a model that is correct but used inappropriately, for example outside the products, market conditions or purposes for which it was designed (Federal Reserve Board, 2011). Because financial institutions depend so extensively on models for decision support, the consequences of either failure can be significant from a financial, legal and reputational perspective (Alaghmandan & Streltchenko, 2024).

### 2.1.2 Model risk management

Because models are simplifications, model risk cannot be eliminated; it can only be managed. Institutions do so through model risk management (MRM) frameworks, which the Federal Reserve Board (2011) founds on three pillars: robust model development, implementation and use; effective validation; and sound governance, policies and controls.

A central principle of MRM is that risk is managed throughout the model lifecycle rather than only once a model has been deployed. Alaghmandan and Streltchenko (2024) describe a lifecycle that begins with the identification of a business need and proceeds through development, validation, implementation, use, and ongoing monitoring and change, with governance mechanisms applied at every stage. Table 2.1 summarises these stages.

**Table 2.1: The model lifecycle and its governance focus**

| Lifecycle stage | Primary objective | Governance focus |
|---|---|---|
| Business need | Identify requirements | Alignment with business objectives |
| Model development | Design and build the model | Methodology and data quality |
| Model validation | Verify performance | Independent challenge |
| Implementation | Deploy the model | Controls and policies |
| Model use | Support business decisions | Appropriate application |
| Monitoring and change | Ongoing assessment | Risk mitigation and audit |

*Source: compiled by the author from Alaghmandan and Streltchenko (2024).*

Of these stages, validation is the principal control on model risk. The Federal Reserve Board (2011) describes validation as the set of activities intended to verify that a model performs as expected and remains appropriate for its business purpose. It comprises three core elements: an evaluation of conceptual soundness, which assesses the theory, design, assumptions and data underlying the model; ongoing monitoring, which confirms that the model continues to perform as intended as markets and products change; and outcomes analysis, which compares model outputs with observed results or with benchmark models, supplemented where appropriate by sensitivity analysis and stress testing.

Validation is effective only if it constitutes a genuine independent challenge, that is, a critical analysis by objective, informed parties who can identify a model's limitations and assumptions and bring about appropriate change (Federal Reserve Board, 2011; Thompson, Pawson & Evans, 2021). The Federal Reserve Board (2011) identifies three conditions for such a challenge. The first is incentives: reviewers must be organisationally separated from model development so that they have no stake in the model's approval. The second is competence: reviewers must have the technical knowledge to recognise weaknesses that a less qualified party would overlook. The third is influence: reviewers must have sufficient authority for their findings to be acted upon.

### 2.1.3 The role of documentation

Documentation is the mechanism through which each of the three pillars of MRM is made operational. The Federal Reserve Board (2011) requires model documentation to be sufficiently detailed that parties unfamiliar with a model can understand how it operates, its limitations and its key assumptions, and treats documentation as a critical requirement for validation because reviewers must be able to trace how the model's outputs are produced. In practice, documentation serves four related functions.

**Enabling independent challenge.** The first condition of independent challenge, organisational separation, is also its principal practical difficulty. Because validators are deliberately removed from model development, they have limited access to the informal knowledge held by the developers, and documentation becomes the primary medium through which challenge can be exercised (Alaghmandan & Streltchenko, 2024). It provides the information validators need to assess conceptual soundness, data quality, methodology selection and testing procedures. Where documentation is incomplete, review tends to revert to consultation with the developer. This weakens the separation of responsibilities that validation is intended to preserve, and exposes the outcome of the review to the developer's own view of the model.

**Providing transparency.** Trust in a quantitative model depends on the ability of stakeholders to trace how its inputs become outputs; transparency gives independent parties the clarity they need to judge the quality of the methodology (Eddy et al., 2012). Managers, auditors and regulators rarely share the developer's original context, yet each is required to judge whether the model remains suitable for its intended use. Documentation that states the model's assumptions, calculations and limitations explicitly, rather than leaving them implied, is what allows them to do so.

**Preserving knowledge.** Financial models frequently remain in use long after their original developers have changed roles or left the institution. Documentation preserves the reasoning behind design decisions, assumptions and calculation logic, and so supports onboarding, training and model handovers (Avon, 2021). Argote and Ren (2012) distinguish between knowledge codified in organisational routines, which is comparatively resilient to staff turnover, and knowledge held in the distributed understanding of who knows what within a team, which is not. Applied to financial modelling, a model understood primarily through the knowledge of its development team is a more fragile asset than one whose reasoning has been externalised into documentation.

**Maintaining an audit trail.** Documentation is not a single deliverable produced at the end of development, but a record maintained at every stage of the lifecycle shown in Table 2.1 (Avon, 2021). Assumption registers, technical specifications, testing records, issue logs and version histories together record how and why the model has changed over time. This audit trail supports the ongoing monitoring and governance that MRM requires, and allows any past decision about the model to be reconstructed and reviewed (Avon, 2021).

### 2.1.4 Adequate documentation, not merely existing documentation

The presence of documentation does not by itself guarantee that it can serve these functions. In an interview study of machine learning practitioners, Heger et al. (2022) found documentation practices to be largely ad hoc, with practitioners reporting difficulty anticipating what a reader unfamiliar with their work would need to know. Within banking, De Jongh et al. (2017) observe that model validation practices remain uneven and at times inconsistent in the absence of agreed standards, and propose a best-practice validation framework organised around governance, policy and process. These findings suggest that the adequacy of documentation for its intended audience matters as much as its existence.

For the purposes of this project, adequate model documentation is therefore taken to have three properties. It must be *complete*, covering the model's methodology, assumptions, inputs, limitations, intended use and implementation, together with the evidence from its validation. It must be *auditable*, in that each claim it makes can be traced to a recognised source, to the model's implementation, or to a test that was performed. And it must be *current*, reflecting the model as it was finally built and as it is presently used. These three properties form the requirements against which the framework developed in this project is designed and, in Section 4, evaluated. Section 2.2 considers why documentation meeting these requirements is so often difficult to produce in practice.

---

*Notes for revision (delete before submission):*
- *All references except Thompson, Pawson & Evans (2021) are in the proposal's literature review reference list (Appendix E.7), so full entries can be copied from there. Thompson et al. is your own addition; add its full reference.*
- *The paraphrase of the SR 11-7 definition of model risk and its two sources ("fundamental errors" and "incorrect or inappropriate use") follows SR 11-7, pp. 3–4. Add page numbers if your marker expects them for close paraphrase.*
- *NWU Harvard: check whether in-text citations with multiple authors use "&" or "and". Chapter 1 currently uses "and" (Thompson, Pawson and Evans); this section uses "&", as in your literature review. Use one form throughout.*
- *The closing paragraph points to Section 4 (results) and Section 2.2. Adjust if the Chapter 2 subsections change.*
