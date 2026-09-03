# quantlib_index/harvest.py
#
# Introspection tells us every symbol that exists and how to construct
# it. It cannot tell us the one thing an agent most needs to get right:
# which pricing engine legally attaches to which instrument. The Python
# bindings do not express that - setPricingEngine() accepts any engine
# and only throws at NPV() time - so we mine it from three sources
# outside the module, in descending order of authority.
#
# 1. The QuantLib C++ headers, which state it declaratively:
#
#        class AnalyticEuropeanEngine : public VanillaOption::engine
#        class JamshidianSwaptionEngine
#            : public GenericModelEngine<OneFactorAffineModel,
#                                        Swaption::arguments,
#                                        Swaption::results>
#
#    Most engines reach their instrument through intermediate templates,
#    sometimes only via a defaulted template parameter -
#
#        template <..., class Inst = VanillaOption>
#        class MCVanillaEngine : public Inst::engine
#
#    - so resolution walks the inheritance graph and substitutes
#    template defaults on the way up.
#
# 2. The QuantLib-SWIG .i interface files, which name the Python-visible
#    engines that are really template instantiations:
#
#        %template(BinomialCRRVanillaEngine) BinomialVanillaEngine<...>
#
#    Resolving the alias to its underlying template and re-running (1)
#    recovers the whole Binomial/MC family, which has no class of its
#    own in the headers.
#
# 3. The QuantLib-SWIG Python examples and test suite, which give the
#    same pairings as *verified working code*. Less complete, but it
#    yields runnable snippets in the exact dialect the agent has to
#    emit, which is worth more than any prose description of an API.
#
# 4. nhaga/QuantLib-Python-Docs, a separately maintained, human-curated
#    Sphinx reference for the Python bindings - real constructor
#    signatures and runnable examples, written by someone reading the
#    API rather than mined from it. It fills in wherever (1)-(3) miss,
#    but it is documentation about the bindings, not a declaration in
#    them, so it can upgrade a name-shape guess and never overrides a
#    real header-derived binding.
#
# A name-shape fallback covers whatever all four miss, and is tagged as
# inferred so a caller can tell a guess from a fact.
#
# All three repositories are optional and only needed to regenerate the
# corpus. The harvested result is written to corpus.json and shipped
# alongside the index, so build_index.py runs offline.

import ast
import json
import re
import textwrap
from collections import defaultdict
from pathlib import Path


# template <class RNG = PseudoRandom, class Inst = VanillaOption>
_TEMPLATE = re.compile(r"template\s*<([^>]*(?:<[^>]*>[^>]*)*)>\s*$")
_TPARAM = re.compile(r"(?:class|typename)\s+(\w+)\s*(?:=\s*([\w:]+))?\s*$")

# class Foo : public Bar, public Baz<T>
_CLASS_DECL = re.compile(
    r"\bclass\s+(?:QL_DEPRECATED\s+)?(\w+)\s*:\s*((?:public|protected|private)[^{;]+)"
)
_ACCESS = re.compile(r"\b(?:public|protected|private)\b")

# %template(PythonName) CppTemplate<Args>;
_SWIG_TEMPLATE = re.compile(r"%template\(\s*(\w+)\s*\)\s*(\w+)\s*<")

# .. function:: ql.AnalyticEuropeanEngine(GeneralizedBlackScholesProcess)
# (nhaga/QuantLib-Python-Docs' Sphinx directive for one constructor.)
_PY_DOCS_FUNCTION = re.compile(r"^\.\. function:: ql\.(\w+)\(")
_PY_DOCS_CODE_BLOCK = re.compile(r"^\.\. code-block:: python\s*$")

# The three ways a header names the instrument an engine serves.
_ENGINE_OF = re.compile(r"^(?:typename\s+)?(\w+)::engine$")
_GENERIC_ENGINE = re.compile(r"\bGenericEngine<\s*(?:typename\s+)?(\w+)::arguments")
_GENERIC_MODEL_ENGINE = re.compile(
    r"\bGenericModelEngine<[^,]+,\s*(?:typename\s+)?(\w+)::arguments"
)

# Last resort when nothing above resolves: the engine's own name. Longest
# suffix wins, so DoubleBarrierEngine is not swallowed by BarrierEngine.
NAME_SHAPE = {
    "DoubleBarrierEngine": "DoubleBarrierOption",
    "BarrierEngine": "BarrierOption",
    "VanillaEngine": "VanillaOption",
    "EuropeanEngine": "VanillaOption",
    "AmericanEngine": "VanillaOption",
    "ConvertibleEngine": "ConvertibleFixedCouponBond",
    "SwaptionEngine": "Swaption",
    "CapFloorEngine": "CapFloor",
    "CdsEngine": "CreditDefaultSwap",
    "BondEngine": "Bond",
    "SwapEngine": "Swap",
    "ForwardEngine": "FxForward",
    "AsianEngine": "DiscreteAveragingAsianOption",
    "BasketEngine": "BasketOption",
    "CliquetEngine": "CliquetOption",
    "VarianceSwapEngine": "VarianceSwap",
}


def _strip_template(name: str) -> str:
    """MCVanillaEngine<SingleVariate,PseudoRandom> -> MCVanillaEngine"""

    return name.split("<")[0].strip().split("::")[-1].strip()


def _split_bases(base_text: str) -> list:
    """Split a base-class list on the access specifiers, not on commas.

    Commas are unreliable separators here because they also appear inside
    template arguments - `public Inst::engine, public McSimulation<MC,RNG,S>`
    has to yield two bases, while `McSimulation<MC,RNG,S>` must stay whole.
    """

    return [
        part.strip().rstrip(",").strip()
        for part in _ACCESS.split(base_text)
        if part.strip().rstrip(",").strip()
    ]


def parse_headers(root: Path) -> dict:
    """Map every C++ class to its base classes and template defaults."""

    graph = {}

    for path in root.rglob("*.hpp"):
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue

        # Collapse whitespace so a declaration wrapped across lines still
        # matches, but keep the text before each class so its template
        # header can be recovered.
        text = re.sub(r"\s+", " ", text)

        for match in _CLASS_DECL.finditer(text):
            name, base_text = match.groups()

            if name in graph:
                continue

            bases = _split_bases(base_text)

            if not bases:
                continue

            graph[name] = {
                "bases": bases,
                "tparams": _template_params(text[:match.start()]),
            }

    return graph


def _template_params(preceding: str) -> dict:
    """Defaulted template parameters from the `template <...>` before a class."""

    match = _TEMPLATE.search(preceding.strip())

    if not match:
        return {}

    params = {}

    for part in match.group(1).split(","):
        param = _TPARAM.match(part.strip())

        if param and param.group(2):
            params[param.group(1)] = param.group(2)

    return params


def resolve_instrument(engine: str, graph: dict, seen=None) -> str | None:
    """Walk up the inheritance graph until an instrument binding appears."""

    seen = seen if seen is not None else set()

    if engine in seen or engine not in graph:
        return None

    seen.add(engine)

    entry = graph[engine]
    tparams = entry["tparams"]

    for base in entry["bases"]:
        base = base.strip()

        for pattern in (_ENGINE_OF, _GENERIC_ENGINE, _GENERIC_MODEL_ENGINE):
            match = pattern.search(base)

            if match:
                name = match.group(1)

                # `public Inst::engine` where Inst is a defaulted template
                # parameter of this very class.
                return tparams.get(name, name)

        # Not a binding itself - try the base's own ancestry.
        found = resolve_instrument(_strip_template(base), graph, seen)

        if found:
            return found

    return None


def parse_swig_aliases(root: Path) -> dict:
    """Python engine name -> underlying C++ template name."""

    aliases = {}

    for path in Path(root).rglob("*.i"):
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue

        for alias, template in _SWIG_TEMPLATE.findall(text):
            aliases.setdefault(alias, template)

    return aliases


def infer_from_name(engine: str, instruments: set) -> str | None:
    """Fallback: read the instrument off the engine's own name."""

    for suffix in sorted(NAME_SHAPE, key=len, reverse=True):
        if engine.endswith(suffix) and NAME_SHAPE[suffix] in instruments:
            return NAME_SHAPE[suffix]

    return None


def harvest_headers(header_root, swig_root, engines: set, instruments: set) -> dict:
    """engine name -> {"instrument", "provenance"} for every bound engine."""

    graph = parse_headers(Path(header_root)) if header_root else {}
    aliases = parse_swig_aliases(swig_root) if swig_root else {}

    resolved = {}

    for engine in engines:
        instrument = resolve_instrument(engine, graph, set())
        provenance = "cpp-header"

        # Python-visible name is a SWIG template instantiation: resolve
        # the C++ template it stands for instead.
        if instrument not in instruments and engine in aliases:
            instrument = resolve_instrument(aliases[engine], graph, set())
            provenance = "swig-template"

        if instrument not in instruments:
            instrument = infer_from_name(engine, instruments)
            provenance = "inferred-from-name"

        if instrument in instruments:
            resolved[engine] = {"instrument": instrument, "provenance": provenance}

    return resolved


# ---------------------------------------------------------------------------
# Python corpus
# ---------------------------------------------------------------------------

def _called_class(node: ast.AST) -> str | None:
    """Class name for `ql.Foo(...)` / `Foo(...)`, else None."""

    if not isinstance(node, ast.Call):
        return None

    func = node.func

    if isinstance(func, ast.Attribute):
        return func.attr

    if isinstance(func, ast.Name):
        return func.id

    return None


def _variable_types(tree: ast.AST) -> dict:
    """Best-effort map of local variable name -> constructed class name.

    Deliberately naive: a single flat map per file, first assignment
    wins. The corpus is example code, not production software - a
    variable is assigned once and read a few lines later. Everything is
    filtered against the real bindings afterwards, so a local helper
    function picked up here (build_swap(...)) is discarded rather than
    recorded as a QuantLib class.
    """

    types = {}

    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue

        class_name = _called_class(node.value)

        if not class_name:
            continue

        for target in node.targets:
            if isinstance(target, ast.Name):
                types.setdefault(target.id, class_name)

    return types


def _snippet(lines: list, start: int, end: int, limit: int = 22) -> str:
    """Source between two 1-indexed line numbers, trimmed to `limit` lines."""

    start = max(1, min(start, end))
    block = lines[start - 1:end]

    if len(block) > limit:
        block = ["# ..."] + block[-limit:]

    return textwrap.dedent("\n".join(block)).strip()


def harvest_corpus(roots: list, engines: set, instruments: set) -> tuple:
    """Mine .py files for setPricingEngine pairings and usage snippets.

    Returns (pairs, snippets) where pairs is {engine: {instrument: count}}
    and snippets is {symbol: [{source, code}]}.
    """

    pairs = defaultdict(lambda: defaultdict(int))
    snippets = defaultdict(list)

    for root in roots:
        for path in sorted(Path(root).rglob("*.py")):
            try:
                source = path.read_text(errors="ignore")
                tree = ast.parse(source)
            except (OSError, SyntaxError):
                continue

            lines = source.splitlines()
            types = _variable_types(tree)

            # Where each variable was first constructed, so a snippet can
            # start at the instrument rather than mid-expression.
            origin = {}

            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and _called_class(node.value):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            origin.setdefault(target.id, node.lineno)

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue

                func = node.func

                if not isinstance(func, ast.Attribute):
                    continue

                if func.attr != "setPricingEngine" or not node.args:
                    continue

                if not isinstance(func.value, ast.Name):
                    continue

                instrument = types.get(func.value.id)
                engine = _called_class(node.args[0])

                if engine is None and isinstance(node.args[0], ast.Name):
                    engine = types.get(node.args[0].id)

                # Anything that isn't a real bound engine/instrument is a
                # local helper in the example, not evidence about QuantLib.
                if instrument not in instruments or engine not in engines:
                    continue

                pairs[engine][instrument] += 1

                start = min(
                    origin.get(func.value.id, node.lineno),
                    origin.get(getattr(node.args[0], "id", ""), node.lineno),
                )

                code = _snippet(lines, start, node.lineno)
                label = f"{path.parent.name}/{path.name}"

                for symbol in (engine, instrument):
                    bucket = snippets[symbol]

                    if len(bucket) < 3 and all(s["code"] != code for s in bucket):
                        bucket.append({"source": label, "code": code})

    return (
        {e: dict(v) for e, v in pairs.items()},
        dict(snippets),
    )


# ---------------------------------------------------------------------------
# QuantLib-Python-Docs (github.com/nhaga/QuantLib-Python-Docs)
# ---------------------------------------------------------------------------

def _match_section_instrument(section: str, instruments: set) -> str | None:
    """'Asian Options' -> DiscreteAveragingAsianOption, if exactly one
    known instrument name contains one of the section header's words.

    Checked word-by-word (not the whole phrase) so "Interest Rate
    Swaptions" still finds Swaption via its last word, and each word is
    required to be unambiguous on its own - "Vanilla Options" matches on
    "vanilla" (unique) but not "options" (matches everything). No match
    is better than a wrong one, so anything still ambiguous after that is
    left unresolved rather than guessed.
    """

    if not section:
        return None

    candidates = set()

    for word in section.split():
        word = word.rstrip("s").lower()

        if len(word) <= 3:
            continue

        matches = {name for name in instruments if word in name.lower()}

        if len(matches) == 1:
            candidates |= matches

    return candidates.pop() if len(candidates) == 1 else None


def _following_code_block(lines: list, function_line: int) -> str | None:
    """The `.. code-block:: python` immediately after a `.. function::`
    line, if any - blank lines inside the block are kept, collection
    stops at the first non-blank, non-indented line."""

    start = None

    for j in range(function_line + 1, min(function_line + 5, len(lines))):
        if _PY_DOCS_CODE_BLOCK.match(lines[j]):
            start = j + 1
            break

    if start is None:
        return None

    code_lines = []

    for line in lines[start:]:
        if line.strip() == "" or line.startswith("    "):
            code_lines.append(line)
            continue

        break

    code = textwrap.dedent("\n".join(code_lines)).strip()

    return code or None


def harvest_python_docs(docs_root, engines: set, instruments: set) -> tuple:
    """Mine nhaga/QuantLib-Python-Docs' Sphinx source for engine names,
    the section they're documented under, and their runnable example -
    the same role harvest_corpus plays for QuantLib-SWIG's own examples,
    but for separately curated, human-written reference documentation
    instead of test/example code. docs_root is a local clone's root (the
    directory containing docs/pricing_engines/).

    Returns (pairs, snippets) in harvest_corpus's exact shape:
    {engine: {instrument: count}}, {symbol: [{source, code}]}.
    """

    if not docs_root:
        return {}, {}

    pairs = defaultdict(lambda: defaultdict(int))
    snippets = defaultdict(list)

    for rst_path in sorted(Path(docs_root).glob("docs/pricing_engines/*.rst")):
        try:
            lines = rst_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue

        section = None

        for i, line in enumerate(lines):
            # A subsection header: a text line immediately followed by an
            # all-'*' underline (RST convention; distinguishes it from
            # the per-engine '-' underlines and the file's '#' title).
            if i + 1 < len(lines):
                underline = lines[i + 1].strip()

                if line.strip() and underline and set(underline) == {"*"}:
                    section = line.strip()
                    continue

            match = _PY_DOCS_FUNCTION.match(line)

            if not match:
                continue

            engine = match.group(1)

            if engine not in engines:
                continue  # not a real, bound pricing engine (e.g. blackFormula)

            instrument = _match_section_instrument(section, instruments)

            if instrument:
                pairs[engine][instrument] += 1

            code = _following_code_block(lines, i)

            if code:
                bucket = snippets[engine]

                if len(bucket) < 3 and all(s["code"] != code for s in bucket):
                    bucket.append({"source": f"QuantLib-Python-Docs/{rst_path.name}", "code": code})

    return (
        {e: dict(v) for e, v in pairs.items()},
        dict(snippets),
    )


def write_corpus(header_root, swig_root, corpus_roots, python_docs_root,
                 engines: set, instruments: set, out_path: Path) -> dict:
    """Harvest every source and persist the result for offline index builds."""

    header_pairs = harvest_headers(header_root, swig_root, engines, instruments)
    corpus_pairs, snippets = harvest_corpus(corpus_roots or [], engines, instruments)
    python_docs_pairs, python_docs_snippets = harvest_python_docs(python_docs_root, engines, instruments)

    # Fill gaps and upgrade name-shape guesses; never override a real
    # cpp-header/swig-template binding, which is a declaration, not a guess.
    for engine, pair in python_docs_pairs.items():
        existing_provenance = header_pairs.get(engine, {}).get("provenance")

        if existing_provenance in (None, "inferred-from-name"):
            instrument = max(pair, key=pair.get)
            header_pairs[engine] = {"instrument": instrument, "provenance": "python-docs"}

    for symbol, entries in python_docs_snippets.items():
        bucket = snippets.setdefault(symbol, [])

        for entry in entries:
            if len(bucket) < 3 and all(s["code"] != entry["code"] for s in bucket):
                bucket.append(entry)

    payload = {
        "header_pairs": header_pairs,
        "corpus_pairs": corpus_pairs,
        "snippets": snippets,
    }

    Path(out_path).write_text(json.dumps(payload, indent=1), encoding="utf-8")

    return payload
