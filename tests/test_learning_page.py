"""Static checks for the Learning page.

The formulas live as LaTeX inside ``data-tex`` attributes. A past incident
mangled one of them (a backslash was rewritten into a forward slash), which
silently broke the rendering. These tests guard the source of every formula
and make sure the KaTeX assets stay self-hosted, so the page also works on
machines without internet access.
"""

from __future__ import annotations

import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
LEARNING = WEB / "learning.html"
KATEX = WEB / "vendor" / "katex"

# A backslash that was turned into a slash always follows one of these.
BROKEN = re.compile("[:,;\\[{(]/[a-zA-Z]")
CONTROL = re.compile("[" + chr(9) + chr(10) + chr(13) + "]")


def formulas() -> list[str]:
    html = LEARNING.read_text(encoding="utf-8")
    return re.findall('data-tex="([^"]*)"', html)


class TestLearningFormulas:
    def test_formulas_are_present(self):
        assert len(formulas()) >= 10

    def test_no_backslash_was_rewritten(self):
        for tex in formulas():
            assert not BROKEN.search(tex), tex
            assert not CONTROL.search(tex), tex

    def test_braces_are_balanced(self):
        for tex in formulas():
            assert tex.count("{") == tex.count("}"), tex

    def test_every_formula_uses_known_commands(self):
        # Commands that KaTeX does not know would render as red text.
        allowed = {
            "frac", "sqrt", "sum", "prod", "int", "min", "max", "arg", "log",
            "ln", "exp", "sin", "cos", "tau", "lambda", "alpha", "beta", "phi",
            "langle", "rangle", "lVert", "rVert", "left", "right", "cdot",
            "times", "quad", "qquad", "text", "mathrm", "mathbf", "mathcal",
            "hat", "bar", "tilde", "infty", "in", "subset", "leq", "geq",
            "approx", "sim", "propto", "ldots", "dots", "vdots", "lfloor",
            "rfloor", "Big", "bigg", "Bigl", "Bigr", "Bigm", "big", "bigl",
            "bigr", "Bigg", "operatorname", "tilde",
            "frac", "clip", "lfloor", "rfloor", "oplus", "otimes", "odot",
            "mathcal", "mathfrak", "overset", "underset", "hline", "choose",
            "varnothing", "infin", "imath", "jmath", "prime", "circ",
            "lor", "land", "wedge", "vee", "leftrightarrow", "Rightarrow",
            "Rightarrow", "Leftarrow", "to", "gets", "colon", "varepsilon",
            "phi", "psi", "omega", "Omega", "Delta", "Lambda", "Sigma",
            "mathrm", "text", "textbf", "textit", "mathbb", "mathcal", "hbar",
            "dot", "ddot", "vec", "angle", "triangle", "square", "diamond",
            "ldots", "cdots", "vdots", "ddots", "ne", "equiv", "approx",
            "pm", "mp", "ge", "le", "ll", "gg", "subset", "supset", "cap",
            "cup", "setminus", "oplus", "ominus", "otimes", "oslash",
            "pi", "theta", "gamma", "zeta", "eta", "kappa", "rho", "sigma",
            "mu", "nu", "lambda", "tau", "epsilon", "varepsilon", "partial",
            "nabla", "int", "iint", "oint", "iint", "iint", "prod", "sum",
            "pm", "pmatrix", "bmatrix", "cases", "substack", "overset",
            "underset", "stackrel", "binom", "choose", "text", "textnormal",
        }
        for tex in formulas():
            for command in re.findall(r"\\([a-zA-Z]+)", tex):
                assert command in allowed, command


class TestKatexAssets:
    def test_katex_is_self_hosted(self):
        html = LEARNING.read_text(encoding="utf-8")
        assert "/static/vendor/katex/katex.min.css" in html
        assert "/static/vendor/katex/katex.min.js" in html
        assert "cdn.jsdelivr.net/npm/katex" not in html

    def test_assets_exist(self):
        assert (KATEX / "katex.min.css").is_file()
        assert (KATEX / "katex.min.js").is_file()
        fonts = list((KATEX / "fonts").glob("*.woff2"))
        assert len(fonts) >= 10
