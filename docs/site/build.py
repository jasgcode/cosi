import re
from html import escape
from pathlib import Path

from markdown_it import MarkdownIt
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LIFECYCLE = "docs/reference/command-lifecycle.md"
PAGES = {
    "Start here": [
        ("start", "Getting started", "docs/index.md"),
        ("handoff", "Compare two handoffs", "docs/researcher.md"),
        ("policy", "Custom policies", "README.md#Run a Python experiment"),
        ("agent", "Agent CLI", "docs/agent.md"),
    ],
    "Experiments": [
        ("manifest", "Experiment manifests", LIFECYCLE + "#Experiment manifests"),
        ("episodes", "Scientific episodes", LIFECYCLE + "#Scientific episodes"),
        (
            "journal",
            "Journal and replay",
            LIFECYCLE + "#Choosing a journal writer|Experiment manifests",
        ),
    ],
    "System design": [
        ("architecture", "Architecture", "docs/architecture.md"),
        (
            "supervision",
            "Supervision",
            LIFECYCLE + "#What the kernel checks today|Choosing a journal writer",
        ),
        ("execution", "Execution protocol", LIFECYCLE + "#Bounded execution|"),
    ],
    "Robot packs": [
        ("packs", "Pack design", "docs/reference/pack-design.md"),
        ("ur7e", "UR7e observations", "packs/ur7e/README.md"),
    ],
    "Development": [
        ("checks", "Verification", "README.md#Check the handoff"),
        ("contribute", "Contributing", "CONTRIBUTING.md"),
    ],
}


def code(source: str, language: str, _: str) -> str:
    if language == "mermaid":
        language = "text"
        source = (
            "Agents → Supervisor → Robot pack → Controller\n"
            "             ↑             │\n"
            "             └── reports ──┘\n"
            "Supervisor → Journal → Offline replay"
        )
    tokens = highlight(
        source, get_lexer_by_name(language or "text"), HtmlFormatter(nowrap=True)
    )
    return f"<pre><span>{escape(language)}</span><code>{tokens}</code></pre>"


def chapter(source: str, title: str) -> tuple[Path, str]:
    name, _, section = source.partition("#")
    path = ROOT / name
    body = path.read_text()
    if section:
        start, multi, stop = section.partition("|")
        body = body.split("\n## " + start + "\n")[1]
        if multi:
            body = "## " + start + "\n" + body
            if stop:
                body = body.split("\n## " + stop + "\n")[0]
        else:
            body = body.split("\n## ")[0]
        body = f"# {title}\n\n" + body
    return path, body


def slug(text: str) -> str:
    return re.sub(r"[^\w -]", "", text.lower()).replace(" ", "-")


def build() -> None:
    parser = MarkdownIt("commonmark", {"highlight": code}).enable("table")
    links = {}
    sections = []
    nav = []
    for group, pages in PAGES.items():
        nav.append(f"<h2>{group}</h2>")
        for key, title, source in pages:
            path, body = chapter(source, title)
            nav.append(f'<a href="#{key}">{title}</a>')
            tokens = parser.parse(body)
            sections.append((path, key, group, tokens))
            anchor = source.partition("#")[2].partition("|")[0]
            links[path, slug(anchor)] = key
            for i, token in enumerate(tokens):
                if token.type == "heading_open" and token.tag != "h1":
                    fragment = slug(tokens[i + 1].content)
                    target = f"{key}-{fragment}"
                    token.attrSet("id", target)
                    links[path, fragment] = target

    articles = []
    for path, key, group, tokens in sections:
        for block in tokens:
            for token in block.children or []:
                if token.type != "link_open":
                    continue
                href = token.attrGet("href")
                if href.startswith(("https://", "http://")):
                    continue
                name, _, anchor = href.partition("#")
                dest = (path.parent / name).resolve() if name else path
                if target := links.get((dest, anchor)):
                    token.attrSet("href", "#" + target)
                else:
                    del token.attrs["href"]
                    token.attrSet(
                        "title",
                        str(dest.relative_to(ROOT)) + ("#" + anchor if anchor else ""),
                    )
        html = parser.renderer.render(tokens, parser.options, {})
        articles.append(f'<article id="{key}"><small>{group}</small>{html}</article>')

    page = (HERE / "shell.html").read_text()
    for marker, value in {
        "STYLE": (HERE / "style.css").read_text(),
        "NAV": "".join(nav),
        "PAGES": "".join(articles),
        "SCRIPT": (HERE / "app.js").read_text(),
    }.items():
        page = page.replace("{{" + marker + "}}", value)
    output = ROOT / "target/docs/index.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page)
    print(output)


if __name__ == "__main__":
    build()
