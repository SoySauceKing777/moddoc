"""LaTeX to MathML for the reports and the workbench: typeset, sanitised, and never silent.

Every equation a report or the workbench draws comes through here, so there is
one answer to three questions.

HOW IS IT TYPESET?  In block display. latex2mathml defaults to inline style,
which sets every fraction, sum and limit at script size: d_1's fraction and
the binomial sum were legible only zoomed in.

IS IT SAFE?  latex2mathml copies text-mode arguments into the output verbatim,
so ``\\text{<script>...</script>}`` came out as a live <script> inside <mtext>
(an HTML integration point, where the browser runs it), and ``\\href{...}``
became an href attribute. Card LaTeX is written by research agents from web
pages, and the report preview is served from the workbench's own origin,
where a script can call the local API. The output is therefore rebuilt tag by
tag against a whitelist of MathML presentation elements and attributes; any
other tag is dropped and every text run is re-escaped. It is not parsed as
XML, because the converter's output is not always well-formed (``\\text{AT&T}``
yields a bare ampersand) and a parse failure would lose a correct formula.

WHAT IF IT CANNOT BE TYPESET?  The LaTeX source is shown, marked as such.
Falling back to a plain-text expression without saying so is how a report
came to print pseudo-code where a formula belonged.
"""
from __future__ import annotations

import html
import re

MATHML_NS = "http://www.w3.org/1998/Math/MathML"

# MathML Core presentation elements plus the few latex2mathml emits beyond it.
ELEMENTS = frozenset("""
    math mrow mi mn mo ms mtext mspace mfrac msqrt mroot msub msup msubsup munder mover
    munderover mmultiscripts mprescripts none mtable mtr mtd mstyle mpadded mphantom
    menclose merror semantics annotation mlabeledtr maligngroup malignmark mfenced
""".split())

# Presentation attributes only: no href, no event handlers, no style, no src.
ATTRIBUTES = frozenset("""
    xmlns display mathvariant mathsize displaystyle scriptlevel stretchy fence form separator
    separators lspace rspace accent accentunder movablelimits largeop symmetric minsize maxsize
    linethickness width height depth voffset notation open close rowalign columnalign
    rowspacing columnspacing rowlines columnlines frame framespacing equalrows equalcolumns
    columnspan rowspan dir encoding
""".split())

_TAG = re.compile(r"<(/?)([A-Za-z][\w.:-]*)((?:\s+[\w.:-]+\s*=\s*\"[^\"<>]*\")*)\s*(/?)>")
_ATTR = re.compile(r"([\w.:-]+)\s*=\s*\"([^\"<>]*)\"")
_DELIMITERS = ((r"\[", r"\]"), (r"\(", r"\)"), ("$$", "$$"), ("$", "$"))


def strip_delimiters(latex: str) -> str:
    """A card may store the formula with its math-mode delimiters."""
    text = str(latex or "").strip()
    for left, right in _DELIMITERS:
        if len(text) > len(left) + len(right) and text.startswith(left) and text.endswith(right):
            return text[len(left):len(text) - len(right)].strip()
    return text


def _text(run: str) -> str:
    return html.escape(html.unescape(run), quote=False)


def sanitise(markup: str) -> str:
    """Rebuild converter output keeping whitelisted MathML only."""
    out, position = [], 0
    for match in _TAG.finditer(markup):
        out.append(_text(markup[position:match.start()]))
        position = match.end()
        closing, name, attributes, self_closing = match.groups()
        if name.lower() not in ELEMENTS:
            continue
        if closing:
            out.append(f"</{name}>")
            continue
        kept = "".join(f' {key}="{html.escape(html.unescape(value), quote=True)}"'
                       for key, value in _ATTR.findall(attributes) if key.lower() in ATTRIBUTES)
        out.append(f"<{name}{kept}{' /' if self_closing else ''}>")
    out.append(_text(markup[position:]))
    return "".join(out)


def to_mathml(latex: str, display: str = "block") -> str | None:
    """MathML for `latex`, sanitised; None if it cannot be typeset."""
    source = strip_delimiters(latex)
    if not source:
        return None
    try:
        from latex2mathml.converter import convert
        markup = convert(source, display=display)
    except Exception:  # noqa: BLE001 - any converter failure is a formula shown as source
        return None
    return sanitise(markup)


def equation_block(latex: str | None, plain: str | None = None, *, css_class: str = "equation") -> str:
    """The HTML for one equation.

    LaTeX that typesets is drawn as MathML. LaTeX that does not is shown as
    source, labelled. With no LaTeX at all, `plain` is typeset when the whole
    of it parses as one formula in the agents' shorthand; otherwise it is
    shown as prose, which still typesets any formula quoted inside it.
    """
    if latex:
        mathml = to_mathml(latex)
        if mathml:
            return f'<div class="{css_class}">{mathml}</div>'
        return (f'<div class="{css_class} unrendered">{html.escape(strip_delimiters(latex))}</div>'
                '<p class="unrendered-note">This formula could not be typeset; its LaTeX source is shown.</p>')
    derived = shorthand_to_latex(plain)
    mathml = to_mathml(derived) if derived else None
    if mathml:
        return f'<div class="{css_class}">{mathml}</div>'
    return f'<div class="{css_class} plain">{prose(plain)}</div>'


# ---------------------------------------------------------------------------
# Prose that quotes formulas.
#
# Agents and researched cards write sentences that quote formulas in three
# notations: the workbook's own cell formula, in Excel notation
# (B5*EXP(-B9*E4)*NORM.S.DIST(E5,TRUE)); a mathematical shorthand, ASCII or
# Unicode (S*e^{-qT}N(d1) - K*e^{-rT}N(d2), σ√Δt, C − P = S − PV(K)); and
# LaTeX between the usual delimiters ($V = e^{-rT}\,N(d_2)$). Printed as plain
# text all three read as pseudo-code. Here each quoted span is found by
# parsing, never by guessing at characters: a shorthand span counts only if
# the whole of it parses as one expression. Excel spans are shown as code,
# because they ARE the cell's content; symbolic spans and delimited LaTeX are
# typeset; everything else - including a span the parser refuses, or one that
# uses prose words as operands - stays as the words the agent wrote.
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<latex>\$\$(?!\s*\$)[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)
             |\$(?![\s$])(?:[^$\n\\]|\\[\s\S])+?(?<![\s\\])\$(?!\d))
  | (?P<cell>(?:'[^'\n]+'!|[A-Za-z_][A-Za-z0-9_]*!)?\$?[A-Z]{1,3}\$?\d{1,7}(?::\$?[A-Z]{1,3}\$?\d{1,7})?(?![A-Za-z_]))
  | (?P<xfunc>[A-Z][A-Z0-9]+(?:\.[A-Z0-9]+)*(?=\())
  | (?P<number>\d{1,3}(?:,\d{3})+(?:\.\d+)?%?|\d+(?:\.\d+)?%?)
  | (?P<ident>[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*|[Α-Ωα-ω])
  | (?P<string>(?<![A-Za-z0-9])'[^'\n]*'|"[^"\n]*")
  | (?P<root>√)
  | (?P<sup>[²³¹⁰⁴-⁹]+)
  | (?P<sub>_(?=\{))
  | (?P<op><=|>=|<>|[-+*/^=<>−·×≤≥≠])
  | (?P<open>[(\[{])
  | (?P<close>[)\]}])
  | (?P<comma>,)
  | (?P<other>.)
""", re.VERBOSE | re.DOTALL)

# Operators as the parser reads them. A token keeps the character the author
# wrote, so a span that is not typeset is printed back exactly; only the
# grammar sees the ASCII form.
_OPS = {"−": "-", "·": "*", "×": "*", "≤": "<=", "≥": ">=", "≠": "<>"}
_SUPERSCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def _op(text):
    return _OPS.get(text, text)


GREEK = {"alpha", "beta", "gamma", "delta", "epsilon", "theta", "kappa", "lambda", "mu", "nu", "pi", "rho",
         "sigma", "tau", "phi", "omega", "Delta", "Phi", "Gamma", "Theta", "Sigma", "Omega", "varepsilon", "varphi"}


def _greek_letters():
    """Each Greek letter to its LaTeX command, from the character's own name."""
    import unicodedata
    out = {}
    for code in (*range(0x391, 0x3AA), *range(0x3B1, 0x3CA)):
        char = chr(code)
        try:
            name = unicodedata.name(char)
        except ValueError:
            continue
        word = name.rsplit(" ", 1)[-1].lower()
        if word == "sigma" and "FINAL" in name:
            word = "varsigma"
        out[char] = "\\" + (word.capitalize() if "CAPITAL" in name else word)
    return out


GREEK_LETTERS = _greek_letters()
FUNCTIONS = {"ln": r"\ln", "log": r"\log", "exp": r"\exp", "max": r"\max", "min": r"\min", "sin": r"\sin", "cos": r"\cos"}
# Identifiers a symbolic formula may use. A long word is prose: typesetting
# "payer-sign * floating" as algebra would misread the agent's sentence.
SYMBOL_NAMES = GREEK | set(FUNCTIONS) | {"sqrt", "abs", "vol", "sig", "dt", "df", "DF", "PV", "NPV", "CF",
                                        "yearfrac", "tenor", "sum", "prod"}
_COMPARE = {"=": " = ", "<": " < ", ">": " > ", "<=": r" \le ", ">=": r" \ge ", "<>": r" \ne "}


class _Parser:
    """Recursive descent over a token list. `parse_at(i)` returns the index
    just past the longest expression starting at token i, or None."""

    def __init__(self, tokens):
        self.tokens = tokens
        # How many brackets or call parentheses the parser is inside. Within
        # them the text cannot be the sentence's own words, so operands may
        # sit apart: exp(-r dt), (2 sigma sqrt(dt)).
        self.inside = 0

    def kind(self, i):
        return self.tokens[i][0] if i < len(self.tokens) else None

    def text(self, i):
        text = self.tokens[i][1]
        return _op(text) if self.tokens[i][0] == "op" else text

    def skip_ws(self, i):
        while self.kind(i) == "ws":
            i += 1
        return i

    def parse_at(self, start):
        i = start
        if self.kind(i) == "op" and self.text(i) == "=":   # an Excel formula's leading "="
            i = self.skip_ws(i + 1)
        end = self.expr(i)
        if end is None:
            return None
        j = self.skip_ws(end)
        while self.kind(j) == "op" and self.text(j) in _COMPARE:
            nxt = self.expr(self.skip_ws(j + 1))
            if nxt is None:
                break
            end, j = nxt, self.skip_ws(nxt)
        return end

    def expr(self, i):
        end = self.term(i)
        if end is None:
            return None
        while True:
            j = self.skip_ws(end)
            if self.kind(j) == "op" and self.text(j) in "+-":
                nxt = self.term(self.skip_ws(j + 1))
                if nxt is None:
                    break
                end = nxt
            else:
                break
        return end

    def adjoins(self, j, end):
        """May the factor at token j be read as multiplied onto the one ending at `end`?

        Without whitespace, any operand does: e^{-qT}N(d1). Across whitespace
        only a token that cannot be a word of the sentence does - a root sign,
        or a name immediately followed by a power or a call (S e^(-qT) N(d1)) -
        so "strike K and" or "price S (the spot)" are never read as products.
        """
        operand = self.kind(j) in ("ident", "number", "cell", "xfunc", "open", "root")
        if j == end or self.inside:
            return operand
        if self.kind(j) == "root":
            return True
        return (self.kind(j) == "ident" and self.kind(j + 1) in ("op", "open")
                and self.text(j + 1) in ("^", "("))

    def term(self, i):
        end = self.factor(i)
        if end is None:
            return None
        while True:
            j = self.skip_ws(end)
            if self.kind(j) == "op" and self.text(j) in "*/":
                nxt = self.factor(self.skip_ws(j + 1))
                if nxt is None:
                    break
                end = nxt
            elif self.adjoins(j, end):
                nxt = self.factor(j)
                if nxt is None:
                    break
                end = nxt
            else:
                break
        return end

    def tight(self, i):
        """A factor and whatever is juxtaposed onto it with no space between:
        what a root sign written as √Δt covers."""
        end = self.factor(i)
        while end is not None and self.kind(end) in ("ident", "number", "cell", "xfunc", "open", "root"):
            nxt = self.factor(end)
            if nxt is None:
                break
            end = nxt
        return end

    def factor(self, i):
        if self.kind(i) == "op" and self.text(i) in "+-":
            return self.factor(self.skip_ws(i + 1))
        if self.kind(i) == "root":                          # √T, √(Δt), √Δt
            return self.tight(self.skip_ws(i + 1))
        end = self.atom(i)
        if end is None:
            return None
        while True:
            j = self.skip_ws(end)
            if self.kind(j) == "op" and self.text(j) == "^":
                nxt = self.factor(self.skip_ws(j + 1))
                if nxt is None:
                    break
                end = nxt
            elif self.kind(j) == "sub":                      # T_{i+1}
                nxt = self.atom(j + 1)
                if nxt is None:
                    break
                end = nxt
            elif j == end and self.kind(j) == "sup":         # σ²
                end = j + 1
            else:
                break
        return end

    def atom(self, i):
        kind = self.kind(i)
        if kind in ("number", "string", "cell"):
            return i + 1
        if kind in ("ident", "xfunc"):
            if self.kind(i + 1) == "open" and self.text(i + 1) == "(":
                return self.args(i + 2)
            # A prose word is not an operand: the expression ends before it,
            # whichever class the run turns out to be.
            return None if kind == "xfunc" or not _symbolic(self.text(i)) else i + 1
        if kind == "open":
            closer = {"(": ")", "[": "]", "{": "}"}[self.text(i)]
            self.inside += 1
            try:
                end = self.expr(self.skip_ws(i + 1))
            finally:
                self.inside -= 1
            if end is None:
                return None
            end = self.skip_ws(end)
            if self.kind(end) == "close" and self.text(end) == closer:
                return end + 1
        return None

    def args(self, i):
        self.inside += 1
        try:
            i = self.skip_ws(i)
            if self.kind(i) == "close" and self.text(i) == ")":
                return i + 1
            end = self.expr(i)
            if end is None:
                return None
            j = self.skip_ws(end)
            while self.kind(j) == "comma":
                nxt = self.expr(self.skip_ws(j + 1))
                if nxt is None:
                    return None
                end, j = nxt, self.skip_ws(nxt)
            if self.kind(j) == "close" and self.text(j) == ")":
                return j + 1
            return None
        finally:
            self.inside -= 1


def _tokens(text):
    return [(m.lastgroup, m.group()) for m in _TOKEN.finditer(text)]


# Short English words a formula never uses as symbols. Without this "the"
# passed as a three-letter symbol and "(Inputs!E7:E10) - the" parsed as one
# expression with a subtraction in it.
STOPWORDS = {"the", "and", "for", "of", "is", "to", "in", "a", "an", "or", "as", "at", "by", "on", "it", "be", "are",
             "was", "not", "but", "its", "per", "vs", "via", "all", "any", "one", "two", "ten", "so", "no", "if",
             "we", "his", "her", "our", "you", "i.e", "e.g"}


def _symbolic(name):
    """A name a formula may use as a symbol: short, indexed (d1), a known
    quantity, a capitalised label the workbook gave a value (ExpiryDate), a
    CamelCase name a card gave a quantity (RiskNeutralProbability), or a
    subscripted symbol (r_d, S_i)."""
    if name.lower() in STOPWORDS and name not in SYMBOL_NAMES:
        return False
    base = name.split("_", 1)[0]
    return (name in SYMBOL_NAMES or len(base) <= 3
            or re.fullmatch(r"[A-Za-z]{1,3}\d{1,3}", base) is not None
            or re.fullmatch(r"[A-Z][A-Za-z]{1,15}", base) is not None
            or re.fullmatch(r"(?:[A-Z][a-z0-9]*){2,}", base) is not None)


def _classify(run):
    """'excel', 'math' or None for a whitespace-free run the parser accepted."""
    kinds = {k for k, _ in run}
    # A cell reference, or a dotted function (NORM.S.DIST), is the workbook's
    # own formula; EXP(-r*T) or PV(K) with neither is mathematics in capitals.
    if "cell" in kinds or any(k == "xfunc" and "." in t for k, t in run):
        return "excel"
    operators = {_op(t) for k, t in run if k == "op"}
    calls = any(k in ("ident", "xfunc") and run[i + 1:i + 2] == [("open", "(")] for i, (k, _) in enumerate(run))
    braces = ("open", "{") in run
    if operators & {"*", "/", "^"} or calls or braces or kinds & {"root", "sup", "sub"}:
        return "math"
    return None


class _Latex:
    """The same grammar again, emitting LaTeX; runs only on a span the parser accepted."""

    def __init__(self, tokens):
        # The raw slice, whitespace included: the emitter skips it, except
        # where a root sign must know how far the author's √Δt reached.
        self.t = tokens
        self.i = 0
        self.last = -1

    def peek(self):
        while self.i < len(self.t) and self.t[self.i][0] == "ws":
            self.i += 1
        if self.i >= len(self.t):
            return (None, None)
        kind, text = self.t[self.i]
        return (kind, _op(text) if kind == "op" else text)

    def take(self):
        token = self.peek()
        self.last = self.i
        self.i += 1
        return token

    def adjacent(self):
        """True when the token after the last one taken follows it with no space between."""
        return self.last + 1 < len(self.t) and self.t[self.last + 1][0] != "ws"

    def run(self):
        if self.peek() == ("op", "="):
            self.take()
        out = self.expr()
        while self.peek()[0] == "op" and self.peek()[1] in _COMPARE:
            out += _COMPARE[self.take()[1]] + self.expr()
        return out

    def expr(self):
        out = self.term()
        while self.peek()[0] == "op" and self.peek()[1] in "+-":
            out += " " + self.take()[1] + " " + self.term()
        return out

    def term(self):
        out = self.factor()
        while True:
            kind, text = self.peek()
            if kind == "op" and text == "*":
                self.take()
                right = self.factor()
                out += (r" \cdot " if right[:1].isdigit() else r"\,") + right
            elif kind == "op" and text == "/":
                self.take()
                right = self.factor()
                # A fraction is stacked when either side is itself a sum or a
                # product; S/K and N(d1)/N(d2) stay on the line.
                stacked = any(mark in out + right for mark in (" + ", " - ", r"\,", r"\cdot", r"\frac"))
                out = rf"\frac{{{self._bare(out)}}}{{{self._bare(right)}}}" if stacked else f"{out}/{right}"
            elif kind in ("ident", "number", "cell", "xfunc", "open", "root"):
                out += r"\," + self.factor()
            else:
                return out

    def factor(self):
        kind, text = self.peek()
        if kind == "op" and text in "+-":
            self.take()
            return text + self.factor()
        if kind == "root":
            self.take()
            inner = self.factor()
            while self.adjacent() and self.peek()[0] in ("ident", "number", "cell", "xfunc", "open", "root"):
                inner += r"\," + self.factor()
            return r"\sqrt{" + self._bare(inner) + "}"
        out = self.atom()
        while True:
            kind, text = self.peek()
            if kind == "op" and text == "^":
                self.take()
                out += "^{" + self._bare(self.factor()) + "}"
            elif kind == "sub":
                self.take()
                out += "_{" + self._bare(self.atom()) + "}"
            elif kind == "sup":
                self.take()
                out += "^{" + text.translate(_SUPERSCRIPT_DIGITS) + "}"
            else:
                return out

    def atom(self):
        kind, text = self.take()
        if kind == "number":
            return text.replace(",", r"{,}").replace("%", r"\%")
        if kind == "string":
            return r"\text{" + text + "}"
        if kind in ("ident", "xfunc"):
            if self.peek() == ("open", "("):
                self.take()
                args = [self.expr()]
                while self.peek()[0] == "comma":
                    self.take()
                    args.append(self.expr())
                self.take()  # the ")" the parser guaranteed
                # EXP(...) or SQRT(...) with no cell in sight is the function
                # written in capitals, not an Excel call.
                name = text.lower() if kind == "xfunc" else text
                if name == "sqrt":
                    return r"\sqrt{" + args[0] + "}"
                if name == "abs":
                    return r"\lvert " + args[0] + r"\rvert"
                head = FUNCTIONS.get(name) or ("\\" + text if text in GREEK else text if len(text) == 1 else rf"\mathrm{{{text}}}")
                return head + r"\left(" + ", ".join(args) + r"\right)"
            return self._ident(text)
        if kind == "open":
            inner = self.expr()
            self.take()  # the matching close
            return {"(": r"\left(" + inner + r"\right)", "[": r"\left[" + inner + r"\right]", "{": "{" + inner + "}"}[text]
        return text

    @staticmethod
    def _ident(name):
        if name in GREEK:
            return "\\" + name
        if name in GREEK_LETTERS:
            return GREEK_LETTERS[name]
        base, _, subscript = name.partition("_")
        if subscript:                              # r_d, S_i, T_a, P_foreign
            return f"{_Latex._ident(base)}_{{{_Latex._ident(subscript)}}}"
        m = re.fullmatch(r"([A-Za-z]+)(\d+)", name)
        if m:
            return f"{_Latex._ident(m.group(1))}_{{{m.group(2)}}}"
        if re.fullmatch(r"[a-z][A-Z]", name):   # qT, rT: a product of two symbols, not a word
            return name[0] + r"\," + name[1]
        return name if len(name) == 1 else rf"\mathrm{{{name}}}"

    @staticmethod
    def _bare(latex):
        """Strip one pair of outer delimiters when they enclose the whole expression."""
        for left, right in ((r"\left(", r"\right)"), ("{", "}")):
            if not (latex.startswith(left) and latex.endswith(right)):
                continue
            depth, closes_at = 0, None
            for m in re.finditer(re.escape(left) + "|" + re.escape(right), latex):
                depth += 1 if m.group() == left else -1
                if depth == 0:
                    closes_at = m.end()
                    break
            if closes_at == len(latex):
                return latex[len(left):-len(right)]
        return latex


def _span(tokens, parser, i):
    """(end, run, label) for the longest formula starting at token i, or (None, [], None)."""
    if tokens[i][0] not in ("ident", "number", "cell", "xfunc", "open", "op", "root"):
        return None, [], None
    end = parser.parse_at(i)
    if end is None:
        return None, [], None
    run = [t for t in tokens[i:end] if t[0] != "ws"]
    return end, run, _classify(run)


def shorthand_to_latex(text: str) -> str | None:
    """LaTeX for a symbolic formula written in the agent's shorthand, or None."""
    tokens = _tokens(str(text or "").strip())
    if not tokens:
        return None
    parser = _Parser(tokens)
    start = parser.skip_ws(0)
    end, run, label = _span(tokens, parser, start)
    if end is None or parser.skip_ws(end) != len(tokens) or label != "math":
        return None
    try:
        return _Latex(tokens[start:end]).run()
    except Exception:  # noqa: BLE001 - a slip in typesetting must never lose the sentence
        return None


# MathML does not break across lines, so a long formula set inline runs off
# the page in print. Past WIDE_FORMULA visible glyphs it is set on a line of
# its own; past LINE_FORMULA glyphs - about what one line of a report holds
# at full size - it is also scaled down to fit, since nothing else can make
# it fit on paper.
WIDE_FORMULA = 48
LINE_FORMULA = 88
SMALLEST_SCALE = 45


def _inline(latex: str, *, block: bool = False) -> str | None:
    """MathML for a formula quoted in a sentence: inline, or on its own line when long."""
    mathml = to_mathml(latex, display="inline")
    if not mathml:
        return None
    glyphs = len(re.sub(r"<[^>]+>", "", mathml))
    if not block and glyphs <= WIDE_FORMULA:
        return mathml
    scale = max(SMALLEST_SCALE, min(100, round(100 * LINE_FORMULA / glyphs)))
    style = "" if scale == 100 else f' style="font-size:{scale}%"'
    return f'<span class="math-wide"{style}>' + to_mathml(latex, display="block") + "</span>"


def _delimited(token: str) -> str:
    """Inline or block MathML for one delimited LaTeX span; its source, marked, if it cannot be typeset."""
    mathml = _inline(token, block=token.startswith(("$$", "\\[")))
    if mathml:
        return mathml
    return ('<span class="unrendered" title="This formula could not be typeset; its LaTeX source is shown.">'
            + html.escape(token) + "</span>")


# Excel's error values. "#DIV/0!" is a value a cell shows, not a division to typeset.
_EXCEL_ERROR = re.compile(r"#(?:DIV/0!|N/A|VALUE!|REF!|NAME\?|NUM!|NULL!|SPILL!|CALC!|FIELD!|BLOCKED!|UNKNOWN!|GETTING_DATA)")


def prose(text: str) -> str:
    """HTML for a sentence that may quote formulas: Excel spans as code,
    symbolic spans and delimited LaTeX as MathML, everything else escaped as written."""
    text = str(text or "")
    if not _EXCEL_ERROR.search(text): return _prose(text)
    out, last = [], 0
    for m in _EXCEL_ERROR.finditer(text):
        out.append(_prose(text[last:m.start()]) + '<code class="cell-formula">' + html.escape(m.group(0)) + "</code>")
        last = m.end()
    return "".join(out) + _prose(text[last:])


def _prose(text: str) -> str:
    tokens = _tokens(str(text or ""))
    parser = _Parser(tokens)
    out, i = [], 0
    while i < len(tokens):
        if tokens[i][0] == "latex":
            out.append(_delimited(tokens[i][1]))
            i += 1
            continue
        if tokens[i][0] == "string" and len(tokens[i][1]) > 2:
            # A formula the agent put in quotes ('=$B$3+$B$7*$B$4') is still
            # the formula: the quotes stay outside, the span is rendered within.
            quote, inner = tokens[i][1][0], tokens[i][1][1:-1]
            sub = _tokens(inner)
            start = _Parser(sub).skip_ws(0)
            end, _, label = _span(sub, _Parser(sub), start) if start < len(sub) else (None, [], None)
            if label and _Parser(sub).skip_ws(end) == len(sub):
                out.append(html.escape(quote) + prose(inner) + html.escape(quote))
                i += 1
                continue
        end, run, label = _span(tokens, parser, i)
        if label == "excel":
            start, stop = i, end
            # "Value = B5*EXP(...)": the label is prose, the formula is code.
            if run[0][0] == "ident" and run[1:2] == [("op", "=")]:
                start = i + 1
                while tokens[start][0] == "ws":
                    start += 1
                out.append(html.escape("".join(t for _, t in tokens[i:start])))
            # "(B4)": the brackets are the sentence's, not the cell's.
            if tokens[start] == ("open", "(") and tokens[stop - 1] == ("close", ")") \
                    and _Parser(tokens).atom(start) == stop:
                out.append("(")
                start, stop = start + 1, stop - 1
                trailing = ")"
            else:
                trailing = ""
            out.append('<code class="cell-formula">' + html.escape("".join(t for _, t in tokens[start:stop])) + "</code>" + trailing)
            i = end
            continue
        if label == "math":
            try:
                mathml = _inline(_Latex(tokens[i:end]).run())
            except Exception:  # noqa: BLE001
                mathml = None
            if mathml:
                out.append(mathml)
                i = end
                continue
        out.append(html.escape(tokens[i][1]))
        i += 1
    return "".join(out)
