"""
Render ISSUE_TRIAGE.md (the source) to ISSUE_TRIAGE.html for previewing.

    uv run --with markdown-it-py python .claude/skills/issue-triage/render_html.py [SOURCE.md]

SOURCE defaults to ISSUE_TRIAGE.md at the repository root; the HTML is
written next to it with an .html suffix.

Issue/PR references like #123 link to GitHub and commit hashes link to
their commits.  Re-run after every edit of the markdown file.
"""

import html
import re
import sys
from datetime import datetime
from pathlib import Path

from markdown_it import MarkdownIt

REPO = "https://github.com/JoelBender/BACpypes3"
ROOT = Path(__file__).resolve().parents[3]  # .claude/skills/issue-triage/ -> repo
SOURCE = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "ISSUE_TRIAGE.md"
TARGET = SOURCE.with_suffix(".html")

ISSUE_RE = re.compile(r"(?<![\w&/])#(\d{1,4})\b")
# 7-12 hex digits with at least one digit and one letter, so plain words don't match
SHA_RE = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,12}\b")


def link_text(text: str) -> str:
    text = ISSUE_RE.sub(rf'<a href="{REPO}/issues/\1">#\1</a>', text)
    return SHA_RE.sub(rf'<a class="sha" href="{REPO}/commit/\g<0>">\g<0></a>', text)


def add_links(body: str) -> str:
    """Link references in text and inline code, but not inside existing links or code blocks."""
    out, depth = [], {"a": 0, "pre": 0}
    for part in re.split(r"(<[^>]+>)", body):
        m = re.match(r"<(/?)(a|pre)\b", part)
        if m:
            depth[m.group(2)] += -1 if m.group(1) else 1
            out.append(part)
        elif part.startswith("<") or depth["a"] or depth["pre"]:
            out.append(part)
        else:
            out.append(link_text(part))
    return "".join(out)


STYLE = """
:root {
  --bg: #fbfbfa; --fg: #1f2328; --muted: #59636e; --line: #d8dee4;
  --head: #f1f3f5; --quote: #f6f8fa; --accent: #0b62c4; --code: #eef1f4;
  color-scheme: light;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #15181c; --fg: #e6e9ec; --muted: #9aa4ae; --line: #343a42;
    --head: #1e2329; --quote: #1b1f24; --accent: #6cb1ff; --code: #232931;
    color-scheme: dark;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--fg);
  font: 15px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
}
main { max-width: 78rem; margin: 0 auto; padding: 2rem 1.25rem 4rem; }
h1 { font-size: 1.7rem; margin: 0 0 .25rem; }
h2 { font-size: 1.3rem; margin: 2.5rem 0 .75rem; padding-bottom: .3rem; border-bottom: 1px solid var(--line); }
h3 { font-size: 1.08rem; margin: 1.8rem 0 .6rem; }
.generated { color: var(--muted); font-size: .85rem; margin: 0 0 1.5rem; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
a.sha { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .88em; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .86em;
       background: var(--code); padding: .1em .35em; border-radius: 4px; }
.table-wrap { overflow-x: auto; margin: .75rem 0 1.25rem; border: 1px solid var(--line); border-radius: 6px; }
table { border-collapse: collapse; width: 100%; font-size: .9rem; }
th, td { text-align: left; vertical-align: top; padding: .45rem .65rem; border-bottom: 1px solid var(--line); }
th { background: var(--head); font-weight: 600; white-space: nowrap; }
tr:last-child td { border-bottom: 0; }
td:first-child { white-space: nowrap; }
blockquote { margin: .5rem 0 1.25rem; padding: .6rem 1rem; background: var(--quote);
             border-left: 3px solid var(--line); border-radius: 0 6px 6px 0; }
blockquote p { margin: .3rem 0; }
li { margin: .2rem 0; }
"""


def main() -> int:
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    body = add_links(md.render(SOURCE.read_text(encoding="utf-8")))
    body = body.replace("<table>", '<div class="table-wrap"><table>').replace(
        "</table>", "</table></div>"
    )

    # the first heading is the page title; note the source and build time under it
    title_match = re.search(r"<h1>(.*?)</h1>", body)
    title = re.sub(r"<[^>]+>", "", title_match.group(1)) if title_match else "Issue triage"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    note = (
        f'<p class="generated">Generated from {html.escape(SOURCE.name)} on {stamp}; '
        "edit the markdown and re-run .claude/skills/issue-triage/render_html.py.</p>"
    )
    body = body.replace("</h1>", "</h1>\n" + note, 1)

    TARGET.write_text(
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n<style>{STYLE}</style>\n</head>\n"
        f"<body>\n<main>\n{body}</main>\n</body>\n</html>\n",
        encoding="utf-8",
    )
    print(f"wrote {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
