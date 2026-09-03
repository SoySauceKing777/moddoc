# ModDoc — documentation generation prompt

Paste everything below the line into Claude Code, with the terminal open at the
repo root. Do not paste it into a session that cannot read the files.

---

You are writing the definitive technical documentation for this repository, as a
single self-contained HTML file at `docs/index.html`. The reader is a competent
Python developer who has just inherited this codebase and has never seen it
before. They know Python well; they do not necessarily know derivatives pricing,
QuantLib, or why any of these design decisions were made. Your job is to make
them productive in one sitting.

## Phase 1 — Read before you write a single line

Do not begin the HTML until this phase is complete. Documentation written from
assumption instead of source is worse than no documentation, because it will be
believed.

Read, completely:

- `framework.py` — the orchestrator. Extract the exact stage order, the two-phase
  `run_until_inputs` / `resume_after_inputs` split, every `status` value the
  context can take, and both early-exit paths.
- `context.py` — the `WorkflowContext` dataclass. Every field, its type, which
  stage writes it, and which stages read it. This object is the spine of the
  whole system and the reader must understand it before anything else.
- Every file in `agents/`. For each agent record: what it receives, what it
  writes onto the context, whether it calls an LLM, whether it can fail softly,
  and — where it prompts a model — where that prompt text physically lives.
- `app.py` and `webapp/main.py` — the two entry points. Note precisely what
  differs between them and what is shared.
- `webapp/run_manager.py` and `webapp/static/app.js` together — trace the SSE
  event names emitted on the server against the ones the browser listens for.
  Any mismatch is a bug worth reporting, not documenting.
- `pricing/` — every module. Which engines exist, which products they cover,
  what closed-form vs QuantLib means here, and how `pricing/validation.py`'s
  checks are structured (it is the largest file in the package; do not skim it).
- `excel_export.py` — the exported workbook's sheet structure and, importantly,
  which cells are live formulas rather than baked values.
- `llm.py` — the model, provider, and any retry/parsing behaviour.
- `rag/`, `ontology/`, `market_data/`, `quantlib_index/`, `utils/` — what each
  subsystem is for, what calls into it, and what it reads from disk at runtime.
- `requirements.txt`, `.gitignore`, `README.md`, and the `.env` keys the code
  expects (find them by searching for `getenv` / `environ`, not by guessing).

Then trace one complete run end to end — a vanilla European equity option — and
write the trace down for yourself before writing prose. If you cannot narrate
what happens between the user pressing submit and the workbook downloading, you
are not ready to document it.

## Phase 2 — What the document must contain

In this order.

**1. What this project is.** Two or three paragraphs, no jargon in the first one.
What problem it solves, for whom, and what a finished run actually produces. A
reader who stops here should still be able to describe the system correctly.

**2. The agent pipeline.** The heart of the document. Cover:

- Why the work is split across agents at all, rather than one function.
- Each stage in order, with what it consumes and produces, and one sentence on
  why it exists as its own step.
- The deliberate pause at `awaiting_input` — why a human is in the loop there,
  and what state is held while the run waits.
- The `UNKNOWN` model path: the Planner Agent's single retry, and why the run
  terminates as `unsupported` instead of asking for inputs it can never use.
- An **inline SVG diagram** of this flow. Draw it yourself in the HTML — no
  external libraries, no image files. It must show both branch points (the
  unsupported exit and the input pause), not just a straight line of boxes. A
  diagram that hides the branches is worse than no diagram.

**3. Downstream mechanics.** What happens after inputs arrive: assumptions,
pricing, sensitivities, validation, documentation generation, audit logging,
Excel export. For each, the mechanism — what is computed, by what, against what.
Be specific about ordering constraints that are not obvious (for example, why
validation must run after the sensitivity stage, not before).

**4. Technical reference and extension points.** This is the section the reader
will return to. For each of the following, name the exact file, the exact
function or constant, and what changes as a result:

- adding support for a new product type
- wiring in a new pricing engine
- changing the LLM model or provider
- editing what an agent asks the model (where each prompt string lives)
- adding or changing a required input, including the non-scalar input types
- changing which market data is auto-fetched, and its source
- adjusting the validation checks and their tolerances
- changing the exported workbook's layout or formulas
- adding an API endpoint and surfacing it in the frontend
- reordering or inserting a pipeline stage

Write each as "to achieve X, change Y in `file.py`" — not as a description of
what the code currently does. The reader already has the code; what they lack is
knowing where to reach into it.

**5. Directory tour.** Every folder and every root-level file, in a table: path,
what it is, what depends on it, and whether it is source, generated, or config.
Say explicitly which directories are regenerable artefacts (caches, outputs,
vector stores, audit logs) so the reader knows what is safe to delete. Do not
list `.git`, `.venv`, or `__pycache__` beyond one line dismissing them.

**6. Running it.** Both entry points, the environment variables required, and
what a first-time setup actually involves. Include the failure modes a newcomer
will hit first (missing keys, missing index files, SSL bootstrapping on Windows).

**7. Known gaps.** Anything you could not determine from the source. Be honest
and specific — "the retry behaviour in `llm.py` is unclear to me" is useful; a
confident guess is not.

## Phase 3 — HTML requirements

- One file, `docs/index.html`. Self-contained: all CSS and JS inline, no CDN
  links, no external fonts, no network access required. It must open correctly
  from `file://` on a laptop with no internet.
- Sticky sidebar table of contents, with the current section highlighted as the
  reader scrolls. Every section and subsection has a stable `id` so links can be
  shared.
- Readable typography: a measure of roughly 70–80 characters, generous line
  height, real hierarchy between heading levels. This is a document, not a
  dashboard — no cards, no metric tiles, no gradient headers.
- Code blocks in a monospace face with a subtle background, horizontally
  scrollable rather than wrapping. File paths inline in monospace too.
- Tables for the directory tour and any field-by-field reference.
- Works in light and dark via `prefers-color-scheme`. Define the light palette on
  `:root` and override it in the dark media query — never leave a colour defined
  only inside the dark block.
- Responsive: the sidebar collapses on narrow screens; nothing scrolls
  horizontally except code blocks and tables.
- Print-friendly enough that Ctrl+P produces something sane.

## Phase 4 — Accuracy rules, non-negotiable

- Every function, class, file, or environment variable you name must actually
  exist. Before writing a symbol into the document, confirm it in the source.
- Describe what the code does, not what it appears intended to do. Where the two
  differ, say so — that gap is exactly what the next developer needs to know.
- Do not document aspirational or half-wired features as though they work. If a
  code path exists but is never reached, say it is unreachable.
- No invented metrics, no invented performance claims, no invented history.
- When behaviour depends on a value in a config or `.env`, name the key.
- Prefer a short honest section over a long padded one. Length is not the goal;
  a reader who finishes it and can then change the code is the goal.

## Phase 5 — Verify before you hand it over

1. Re-read your own document against the source, section by section, and fix
   every claim you cannot immediately point at a line of code for.
2. Check every internal anchor link resolves.
3. Open the file and confirm it renders — sidebar, diagram, code blocks, tables —
   in both light and dark.
4. Then tell me, in the chat: what you documented, what you found that looks like
   a genuine bug or dead path, and what went into Known gaps and why.
