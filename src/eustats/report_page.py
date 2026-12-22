"""Web page of the quality report, published next to the dashboard."""

from __future__ import annotations

import html
import re
from pathlib import Path
from urllib.parse import quote

from markdown_it import MarkdownIt
from markdown_it.token import Token

from eustats.dashboard import ICON, REPOSITORY_URL


def _accessible_tables(tokens: list[Token]) -> list[Token]:
    """Give every table a named box that scrolls, also by keyboard, and scoped headers."""
    result = []
    section, tables = "", 0
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            section = re.sub(r"^\d+\. ", "", tokens[index + 1].content)
        elif token.type == "th_open":
            token.attrSet("scope", "col")
        elif token.type == "table_open":
            tables += 1
            label = html.escape(f"{section} (table {tables})", quote=True)
            box = f'<div class="table" tabindex="0" role="region" aria-label="{label}">\n'
            result.append(Token("html_block", "", 0, content=box))
        result.append(token)
        if token.type == "table_close":
            result.append(Token("html_block", "", 0, content="</div>\n"))
    return result


def build_report_page(report: str) -> str:
    """HTML page of the report written in Markdown, so that the two cannot differ."""
    # The report links to the other documents in docs/ by file name; the site has no copy of them.
    report = re.sub(r"\]\(([\w-]+\.md)\)", rf"]({REPOSITORY_URL}/blob/main/docs/\1)", report)
    markdown = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = _accessible_tables(markdown.parse(report))
    body = markdown.renderer.render(tokens, markdown.options, {})
    return PAGE_TEMPLATE.format(icon=quote(ICON), report=body)


PAGE_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Data quality report - EU regional statistics</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{icon}">
<style>
  body {{ font-family: system-ui, sans-serif; max-width: 1100px; margin: 0 auto;
         padding: 16px; color: #1f2933; background: #ffffff; }}
  h2 {{ border-top: 1px solid #d9e2ec; padding-top: 16px; margin-top: 32px; }}
  .table {{ overflow-x: auto; }}
  p, li {{ overflow-wrap: anywhere; }}
  table {{ border-collapse: collapse; font-size: 0.85rem; font-variant-numeric: tabular-nums; }}
  th, td {{ padding: 4px 10px; text-align: left; border-bottom: 1px solid #d9e2ec; }}
</style>
</head>
<body>
<nav><a href="index.html">Dashboard</a></nav>
<main>
{report}
</main>
</body>
</html>
"""


def write_report_page(report: str, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_report_page(report), encoding="utf-8")
