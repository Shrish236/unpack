"""Draws the diagram of the README, once for a light and once for a dark page: python docs/images/diagram.py"""

from __future__ import annotations

from pathlib import Path

# Logos belong to their owners. Kiro: kiro.dev; Claude Code and GitHub: simpleicons.org.
KIRO = (
    (
        ("M398.554 818.914C316.315 1001.03 491.477 1046.74 620.672 940.156C658.687 1059.66 801.052 970.473 852.234 877.795C964.787 673.567 919.318"
        " 465.357 907.64 422.374C827.637 129.443 427.623 128.946 358.8 423.865C342.651 475.544 342.402 534.18 333.458 595.051C328.986 625.86 325."
        "507 645.488 313.83 677.785C306.873 696.424 297.68 712.819 282.773 740.645C259.915 783.881 269.604 867.113 387.87 823.883L399.051 818.914"
        "H398.554Z"),
     "white"),
    (
        ("M636.123 549.353C603.328 549.353 598.359 510.097 598.359 486.742C598.359 465.623 602.086 448.977 609.293 438.293C615.504 428.852 624.697"
        " 424.131 636.123 424.131C647.555 424.131 657.492 428.852 664.447 438.541C672.398 449.474 676.623 466.12 676.623 486.742C676.623 525.998 "
        "661.471 549.353 636.375 549.353H636.123Z"),
     "black"),
    (
        ("M771.24 549.353C738.445 549.353 733.477 510.097 733.477 486.742C733.477 465.623 737.203 448.977 744.41 438.293C750.621 428.852 759.814 4"
        "24.131 771.24 424.131C782.672 424.131 792.609 428.852 799.564 438.541C807.516 449.474 811.74 466.12 811.74 486.742C811.74 525.998 796.58"
        "8 549.353 771.492 549.353H771.24Z"),
     "black"),
)
CLAUDE_CODE = "M21 10.5h3v3h-3v3h-1.5v3H18v-3h-1.5v3H15v-3H9v3H7.5v-3H6v3H4.5v-3H3v-3H0v-3h3v-6h18Zm-15 0h1.5v-3H6Zm10.5 0H18v-3h-1.5z"
GITHUB = (
    "M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1."
    "61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.7"
    "76.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.2"
    "67 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-"
    "2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5."
    "373-12-12-12"
)
LIGHT = {"bg": "#ffffff", "panel": "#f4f6f8", "card": "#ffffff", "line": "#d5dae1", "ink": "#1e293b", "quiet": "#566375", "flow": "#94a3b8",
         "gold": "#f5b301", "gold_soft": "#fef3d0", "gold_ink": "#7a5a00", "slate": "#475569", "slate_soft": "#e9edf2", "ok": "#1f7a4d", "ok_soft": "#e2f1e9",
         "bad": "#b4232f", "bad_soft": "#f8e6e8", "pr": "#1e293b", "pr_ink": "#ffffff", "pr_quiet": "#cbd5e1"}
DARK = {"bg": "#0d1117", "panel": "#151b23", "card": "#1f2630", "line": "#364150", "ink": "#e6e8ec", "quiet": "#a8b3c4", "flow": "#64748b",
        "gold": "#ffc633", "gold_soft": "#3d3214", "gold_ink": "#ffd56b", "slate": "#a8b3c4", "slate_soft": "#2b3440", "ok": "#5dbb87", "ok_soft": "#1b3529",
        "bad": "#f27474", "bad_soft": "#3d2226", "pr": "#ffc633", "pr_ink": "#1a1405", "pr_quiet": "#4d3d0a"}
SHIELD = "M12 3l7 3v5c0 4.6-2.9 8.2-7 10-4.1-1.8-7-5.4-7-10V6zM9 12l2.2 2.2L15.2 10"
CHECKS = "M4 6.5l1.6 1.6L8.5 5M4 13l1.6 1.6 2.9-3.1M4 19.5l1.6 1.6 2.9-3.1M12 6.5h8M12 13h8M12 19.5h8"
TURNS = "M4 5h11v7H9l-3 3v-3H4zM18 9h2v7h-2v3l-3-3h-4"
TARGET = "M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M12 8a4 4 0 1 0 0 8a4 4 0 0 0 0-8M12 12h.01"
REPEAT = "M4 11a7 7 0 0 1 12.5-4L19 9.5M19 4.5v5h-5M20 13a7 7 0 0 1-12.5 4L5 14.5M5 19.5v-5h5"


def draw(c: dict[str, str]) -> str:
    out: list[str] = []
    add = out.append

    def text(x: float, y: float, words: str, size: int = 16, fill: str = "ink", weight: int = 400, anchor: str = "start") -> None:
        add(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{c[fill]}" text-anchor="{anchor}">{words}</text>')

    def box(x: float, y: float, w: float, h: float, fill: str = "card", r: int = 16, line: str = "line") -> None:
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{c[fill]}" stroke="{c[line]}"/>')

    def flow(path: str) -> None:
        add(f'<path class="flow" d="{path}" fill="none" stroke="{c["gold"]}" stroke-width="3" stroke-dasharray="7 7" marker-end="url(#tip)"/>')

    def step(x: float, y: float, w: float, icon: str, head: str, lines: tuple[str, ...], soft: str = "gold_soft", ink: str = "gold_ink") -> None:
        box(x, y, w, 176)
        add(f'<rect x="{x + 18}" y="{y + 18}" width="44" height="44" rx="12" fill="{c[soft]}"/>')
        add(f'<path transform="translate({x + 28} {y + 28})" d="{icon}" fill="none" stroke="{c[ink]}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>')
        text(x + 18, y + 90, head, 19, weight=650)
        for n, words in enumerate(lines):
            text(x + 18, y + 114 + 21 * n, words, 16, "quiet")

    add(f'<rect width="1200" height="640" rx="20" fill="{c["bg"]}"/>')
    box(20, 20, 1160, 270, "panel", 24)
    text(44, 56, "Your computer", 20, weight=650)
    box(20, 350, 700, 270, "panel", 24)
    add(f'<g transform="translate(44 368)"><rect x="1" y="1" width="16" height="16" rx="4" fill="{c["slate"]}"/><rect x="9" y="9" width="16" height="16" rx="4" fill="{c["gold"]}"/></g>')
    text(80, 388, "Unpack server", 20, weight=650)

    box(44, 84, 208, 176)
    text(62, 116, "Agentic harness", 19, weight=650)
    add('<g transform="translate(62 134) scale(.0317)"><rect width="1200" height="1200" rx="260" fill="#9046FF"/>'
        + "".join(f'<path d="{d}" fill="{fill}"/>' for d, fill in KIRO) + "</g>")
    text(112, 159, "Kiro", 17, weight=600)
    add(f'<rect x="62" y="194" width="38" height="38" rx="8" fill="#D97757"/><path transform="translate(69 201)" d="{CLAUDE_CODE}" fill="#ffffff"/>')
    text(112, 210, "Claude Code", 17, weight=600)
    text(112, 230, "in progress", 15, "quiet")

    step(284, 84, 192, SHIELD, "Clean log", ("One common format,", "passwords and", "keys removed"), "slate_soft", "slate")
    step(508, 84, 192, CHECKS, "Fixed checks", ("Facts found by", "code, without AI"), "slate_soft", "slate")
    step(732, 84, 192, TURNS, "Tier 1", ("AI reads each turn", "and judges what the", "checks found"))
    step(956, 84, 200, TARGET, "Tier 2", ("AI compares the", "whole session with", "your request"))
    for x in (252, 476, 700, 924):
        flow(f"M{x + 3} 172H{x + 24}")
    flow("M1056 262V304Q1056 320 1040 320H262Q246 320 246 336V404")
    add(f'<rect x="556" y="305" width="88" height="30" rx="15" fill="{c["bg"]}" stroke="{c["line"]}"/>')
    text(600, 325, "results", 16, "quiet", anchor="middle")

    step(44, 414, 224, REPEAT, "Tier 3", ("AI finds what repeats", "across sessions,", "and why"))
    flow("M271 502H304")
    box(314, 414, 382, 176)
    text(334, 446, "Suggested change", 19, weight=650)
    text(676, 446, "on the website", 15, "quiet", anchor="end")
    add(f'<g font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"><rect x="334" y="464" width="342" height="34" rx="6" fill="{c["bad_soft"]}"/>'
        f'<rect x="334" y="502" width="342" height="34" rx="6" fill="{c["ok_soft"]}"/>')
    text(346, 486, "- Run the tests.", 15, "bad")
    text(346, 524, "+ One test: make test T=name", 15, "ok")
    add("</g>")
    text(334, 566, "A small edit to your rules or skills", 16, "quiet")

    flow("M699 502H770")
    add(f'<rect x="780" y="414" width="376" height="176" rx="20" fill="{c["pr"]}"/>')
    add(f'<path transform="translate(804 438) scale(1.75)" d="{GITHUB}" fill="{c["pr_ink"]}"/>')
    text(862, 456, "One-click", 21, "pr_ink", 700)
    text(862, 482, "pull request", 21, "pr_ink", 700)
    text(804, 520, "Into your own repository.", 17, "pr_quiet")
    text(804, 543, "You review and merge it, and the", 17, "pr_quiet")
    text(804, 566, "next session has better rules.", 17, "pr_quiet")

    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 640" role="img" aria-labelledby="t" '
        "font-family=\"-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif\"><title id=\"t\">How Unpack works</title>"
        "<style>.flow{animation:f 1.2s linear infinite}@keyframes f{to{stroke-dashoffset:-14}}@media (prefers-reduced-motion:reduce){.flow{animation:none}}</style>"
        '<defs><marker id="tip" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="4" markerHeight="4" orient="auto">'
        f'<path d="M0 0L10 5L0 10z" fill="{c["gold"]}"/></marker></defs>' + "\n".join(out) + "</svg>\n"
    )


if __name__ == "__main__":
    for name, colours in (("light", LIGHT), ("dark", DARK)):
        (Path(__file__).parent / f"how-it-works-{name}.svg").write_text(draw(colours), encoding="utf-8")
