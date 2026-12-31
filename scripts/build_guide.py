#!/usr/bin/env python3
"""Build the Persian PGClockBot guide into app/web/static/guide/.

Sources:
  docs/guide/pages/*.md
  docs/guide/theme/*
  app/services/guide_catalog.py

Usage:
  python scripts/build_guide.py

The built site is committed so production installs get /help without extra tools.
Re-run this script after editing Markdown, then commit the updated static files.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import sys
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

ROOT = Path(__file__).resolve().parents[1]
IMAGES = ROOT / "docs" / "guide" / "img"
PAGES = ROOT / "docs" / "guide" / "pages"
THEME = ROOT / "docs" / "guide" / "theme"
OUT = ROOT / "app" / "web" / "static" / "guide"
WEB_STATIC = ROOT / "app" / "web" / "static"

sys.path.insert(0, str(ROOT))
from app.services.guide_catalog import NAV_ORDER, TOPICS, nav_topics  # noqa: E402


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    text = text.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    raw = text[3:end].strip()
    body = text[end + 4 :].lstrip("\n")
    meta: dict[str, str] = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip()] = v.strip().strip("\"'")
    return meta, body


def inline_md(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(
        r"\[([^\]]+)\]\(([^)]+)\)",
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>',
        text,
    )
    return text


def md_to_html(src: str) -> str:
    lines = src.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("```"):
            lang = line[3:].strip()
            i += 1
            buf: list[str] = []
            while i < len(lines) and not lines[i].startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            code = html.escape("\n".join(buf))
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            out.append(f"<pre><code{cls}>{code}</code></pre>")
            continue
        m = re.match(r"^:::(tip|warn|error|info)\s*$", line.strip())
        if m:
            kind = m.group(1)
            labels = {
                "tip": "نکته",
                "warn": "هشدار",
                "error": "خطای رایج",
                "info": "راهنما",
            }
            i += 1
            buf = []
            while i < len(lines) and lines[i].strip() != ":::":
                buf.append(lines[i])
                i += 1
            i += 1
            inner = md_to_html("\n".join(buf))
            out.append(
                f'<div class="guide-callout guide-callout--{kind}">'
                f'<strong class="guide-callout-label">{labels[kind]}</strong>'
                f"{inner}</div>"
            )
            continue
        m = re.match(r"^!\[([^\]]+)\]\(([a-z0-9-]+)\)\s*$", line)
        if m:
            out.append(figure_html(m.group(2), m.group(1)))
            i += 1
            continue
        if line.startswith("### "):
            title = line[4:].strip()
            out.append(f'<h3 id="{slugify(title)}">{inline_md(title)}</h3>')
            i += 1
            continue
        if line.startswith("## "):
            title = line[3:].strip()
            out.append(f'<h2 id="{slugify(title)}">{inline_md(title)}</h2>')
            i += 1
            continue
        if line.startswith("# "):
            i += 1
            continue
        if re.match(r"^[-*] ", line):
            items = []
            while i < len(lines) and re.match(r"^[-*] ", lines[i]):
                items.append(f"<li>{inline_md(lines[i][2:].strip())}</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        if re.match(r"^\d+\. ", line):
            items = []
            while i < len(lines) and re.match(r"^\d+\. ", lines[i]):
                text = re.sub(r"^\d+\.\s*", "", lines[i]).strip()
                items.append(f"<li>{inline_md(text)}</li>")
                i += 1
            out.append("<ol>" + "".join(items) + "</ol>")
            continue
        if line.startswith("> "):
            buf = []
            while i < len(lines) and lines[i].startswith("> "):
                buf.append(lines[i][2:])
                i += 1
            out.append(f"<blockquote>{md_to_html(chr(10).join(buf))}</blockquote>")
            continue
        if _is_table_row(line) and i + 1 < len(lines) and _is_table_sep(lines[i + 1]):
            header = _split_table_row(line)
            i += 2  # skip header + separator
            rows: list[list[str]] = []
            while i < len(lines) and _is_table_row(lines[i]):
                rows.append(_split_table_row(lines[i]))
                i += 1
            thead = "<tr>" + "".join(f"<th>{inline_md(c)}</th>" for c in header) + "</tr>"
            tbody = "".join(
                "<tr>" + "".join(f"<td>{inline_md(c)}</td>" for c in row) + "</tr>"
                for row in rows
            )
            out.append(
                '<div class="guide-table-wrap" role="region" '
                'aria-label="جدول" tabindex="0">'
                f"<table><thead>{thead}</thead><tbody>{tbody}</tbody></table>"
                "</div>"
            )
            continue
        buf = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not _starts_block(lines[i]):
            buf.append(lines[i])
            i += 1
        out.append(f"<p>{inline_md(' '.join(x.strip() for x in buf))}</p>")
    return "\n".join(out)


def figure_html(name: str, caption: str) -> str:
    """A picture of the panel from docs/guide/img, one for each theme, with its real size so the page does not jump."""
    data = (IMAGES / f"{name}.webp").read_bytes()
    # A lossy WebP keeps its width and height in 14 bits each right after the start code.
    width, height = (int.from_bytes(data[at : at + 2], "little") & 0x3FFF for at in (26, 28))
    text = html.escape(caption, quote=True)
    return (
        '<figure class="guide-shot">'
        + "".join(
            f'<img class="is-{theme}" src="../img/{file}.webp" alt="{text}" width="{width}" height="{height}" '
            f'loading="lazy" decoding="async">'
            for theme, file in (("light", name), ("dark", f"{name}-dark"))
        )
        + f"<figcaption>{text}</figcaption></figure>"
    )


# Headings every page uses for the same thing, so the reader finds them by colour and icon.
SECTION_KINDS = {"مثال": ("example", "spark"), "خطاهای-رایج": ("errors", "alert")}


def page_sections(body_html: str) -> list[dict]:
    """The page's ``##`` headings, for the row of shortcuts under its title."""
    return [{"id": m.group(1), "title": Markup(m.group(2))} for m in re.finditer(r'<h2 id="([^"]*)">(.*?)</h2>', body_html)]


def sections_html(body_html: str) -> str:
    """One card per ``##`` heading; a ``###`` inside it is a question that opens its answer."""
    out: list[str] = []
    for part in re.split(r"(?=<h2 )", body_html):
        if not part.strip():
            continue
        head, *questions = re.split(r"(?=<h3 )", part)
        answers = "".join(
            re.sub(
                r'^<h3 id="([^"]*)">(.*?)</h3>(.*)$',
                rf'<details class="guide-qa" id="\1"><summary>\2{icon_svg("chev-down")}</summary>'
                r'<div class="guide-answer">\3</div></details>',
                q.strip(),
                flags=re.S,
            )
            for q in questions
        )
        kind, picture = SECTION_KINDS.get(re.match(r'<h2 id="([^"]*)"', head).group(1) if head.startswith("<h2") else "", ("", ""))
        if kind:
            head = re.sub(r"(<h2 [^>]*>)", lambda found, svg=str(icon_svg(picture)): found.group(1) + svg, head, count=1)
        cls = f"guide-card guide-card--{kind}" if kind else "guide-card"
        out.append(f'<section class="{cls}">{head.strip()}{answers}</section>')
    return "\n".join(out)


def _is_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.endswith("|") and s.count("|") >= 3


def _is_table_sep(line: str) -> bool:
    s = line.strip()
    if not _is_table_row(s):
        return False
    cells = _split_table_row(s)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", c.replace(" ", "")) for c in cells)


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _starts_block(line: str) -> bool:
    return bool(
        line.startswith("#")
        or line.startswith("```")
        or line.startswith(":::")
        or line.startswith("![")
        or line.startswith("> ")
        or re.match(r"^[-*] ", line)
        or re.match(r"^\d+\. ", line)
        or (_is_table_row(line))
    )


def slugify(text: str) -> str:
    s = text.strip().lower()
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"[^\w\u0600-\u06ff\-]+", "", s, flags=re.UNICODE)
    return s or "section"


ROLE_FA = {
    "owner": "مالک",
    "admin": "ادمین",
    "reseller": "نماینده",
    "pg_staff": "ادمین پاسارگارد",
    "principal": "زیرنماینده",
}

@lru_cache(maxsize=1)
def _icon_macro():
    """The panel's own icon set (app/web/templates/_icons.html), so the guide shows the pictures the panel shows."""
    env = Environment(
        loader=FileSystemLoader(str(ROOT / "app" / "web" / "templates")),
        autoescape=select_autoescape(["html"]),
    )
    return env.get_template("_icons.html").module.icon


def icon_svg(name: str) -> Markup:
    return _icon_macro()(name or "help", "guide-ico")


# The coloured tile of each group (the .tile--* names of the panel).
GROUP_TONES: dict[str, str] = {
    "شروع": "blue",
    "کار روزانه": "green",
    "فروشگاه": "orange",
    "نمایندگان": "violet",
    "تنظیمات ربات": "cyan",
    "پنل و سرور": "gray",
    "پاسارگارد": "blue",
    "کمک": "red",
}


def nav_groups_list():
    groups: OrderedDict[str, list] = OrderedDict()
    for t in nav_topics():
        g = t.get("nav_group") or "سایر"
        item = dict(t)
        item["icon_svg"] = icon_svg(item.get("icon") or "help")
        item["tone"] = GROUP_TONES.get(g, "")
        groups.setdefault(g, []).append(item)
    return [
        {
            "title": title,
            "tone": GROUP_TONES.get(title, ""),
            "topics": items,
        }
        for title, items in groups.items()
    ]


def roles_label(roles: list[str]) -> str:
    return "، ".join(ROLE_FA.get(r, r) for r in roles)


def main() -> int:
    if not PAGES.is_dir():
        print(f"missing pages dir: {PAGES}", file=sys.stderr)
        return 1

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    shutil.copy2(THEME / "guide.css", OUT / "guide.css")
    shutil.copy2(THEME / "guide.js", OUT / "guide.js")
    shutil.copy2(THEME / "guide-theme.js", OUT / "guide-theme.js")
    shutil.copy2(WEB_STATIC / "fonts.css", OUT / "fonts.css")
    fonts_dir = WEB_STATIC / "fonts"
    if fonts_dir.is_dir():
        shutil.copytree(fonts_dir, OUT / "fonts")
    for name in ("logo-64.png", "logo.png"):
        src = WEB_STATIC / name
        if src.is_file():
            shutil.copy2(src, OUT / name)

    shutil.copytree(IMAGES, OUT / "img")

    fonts_css = (OUT / "fonts.css").read_text(encoding="utf-8")
    fonts_css = fonts_css.replace('url("/static/fonts/', 'url("fonts/')
    fonts_css = fonts_css.replace("url('/static/fonts/", "url('fonts/")
    (OUT / "fonts.css").write_text(fonts_css, encoding="utf-8")

    env = Environment(
        loader=FileSystemLoader(str(THEME)),
        autoescape=select_autoescape(["html"]),
    )
    env.globals["icon"] = icon_svg

    page_files = {p.stem: p for p in PAGES.glob("*.md")}
    built: list[dict] = []
    search_items: list[dict] = []
    groups = nav_groups_list()

    for tid in NAV_ORDER:
        meta = TOPICS[tid]
        path = page_files.get(tid) or page_files.get(meta["slug"])
        if not path:
            print(f"warn: no markdown for topic {tid}", file=sys.stderr)
            body_src = "## به‌زودی\n\nآموزش این بخش به‌زودی تکمیل می‌شود.\n"
        else:
            _fm, body_src = parse_frontmatter(path.read_text(encoding="utf-8"))
        body_html = md_to_html(body_src)
        built.append(
            {
                "id": tid,
                "slug": meta["slug"],
                "title": meta["title"],
                "summary": meta["summary"],
                "panel": meta.get("panel") or "",
                "roles": meta.get("roles") or [],
                "icon": meta.get("icon") or "help",
                "icon_svg": icon_svg(meta.get("icon") or "help"),
                "sections": page_sections(body_html),
                "body_html": Markup(sections_html(body_html)),
                "body_text": re.sub(r"<[^>]+>", " ", body_html),
                "aliases": meta.get("aliases") or [],
            }
        )

    page_tpl = env.get_template("page.html")
    for idx, page in enumerate(built):
        prev = built[idx - 1] if idx > 0 else None
        nxt = built[idx + 1] if idx + 1 < len(built) else None
        dest = OUT / page["slug"]
        dest.mkdir(parents=True, exist_ok=True)
        html_out = page_tpl.render(
            title=page["title"],
            summary=page["summary"],
            body_html=page["body_html"],
            sections=page["sections"],
            page_id=page["id"],
            icon_svg=page["icon_svg"],
            page_tone=GROUP_TONES.get(TOPICS[page["id"]]["nav_group"], "blue"),
            page_group=TOPICS[page["id"]]["nav_group"],
            root="../",
            nav_groups=groups,
            panel_path=page["panel"],
            panel_href=page["panel"] or "#",
            roles_label=roles_label(page["roles"]),
            prev=prev,
            next=nxt,
        )
        (dest / "index.html").write_text(html_out, encoding="utf-8")
        search_items.append(
            {
                "id": page["id"],
                "title": page["title"],
                "summary": page["summary"],
                "group": TOPICS[page["id"]]["nav_group"],
                "tone": GROUP_TONES.get(TOPICS[page["id"]]["nav_group"], "blue"),
                "icon": str(page["icon_svg"]),
                "aliases": page["aliases"],
                "body": page["body_text"][:4000],
                "href": f"{page['slug']}/index.html",
            }
        )

    index_md = PAGES / "index.md"
    if index_md.is_file():
        _, index_body = parse_frontmatter(index_md.read_text(encoding="utf-8"))
        index_html_body = Markup(md_to_html(index_body))
    else:
        index_html_body = Markup("<p>از فهرست کناری یا کارت‌های زیر موضوع را انتخاب کنید.</p>")

    featured_ids = ["start", "menu", "finance", "delivery-failed", "plans", "resellers", "backup", "troubleshooting"]
    by_id = {p["id"]: p for p in built}
    featured = [by_id[tid] for tid in featured_ids]
    home_html = env.get_template("home.html").render(
        root="./",
        nav_groups=groups,
        body_html=index_html_body,
        featured=featured,
    )
    (OUT / "index.html").write_text(home_html, encoding="utf-8")

    (OUT / "search-index.json").write_text(
        json.dumps(search_items, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    catalog = {
        tid: {
            "title": TOPICS[tid]["title"],
            "summary": TOPICS[tid]["summary"],
            "slug": TOPICS[tid]["slug"],
            "panel": TOPICS[tid].get("panel") or "",
        }
        for tid in NAV_ORDER
    }
    (OUT / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Every page loads guide.js from the guide root and fetches the one index next to it
    # (guideRoot in guide.js), so pages need no copy of their own.
    for page in built:
        (OUT / page["slug"] / "search-index.json").unlink(missing_ok=True)

    print(f"built {len(built)} pages → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
