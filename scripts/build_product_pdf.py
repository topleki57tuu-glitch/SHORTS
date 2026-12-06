"""
Convert products/100_prompts/prompts.md to a styled HTML file ready for printing
to PDF from any browser (Ctrl+P -> Save as PDF).

Usage:
    python scripts/build_product_pdf.py

Output:
    products/100_prompts/100_prompts.html
"""

from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "products" / "100_prompts" / "prompts.md"
DST = ROOT / "products" / "100_prompts" / "100_prompts.html"


CSS = """
@page { size: A4; margin: 18mm 16mm; }
* { box-sizing: border-box; }
body {
  font-family: 'Inter', -apple-system, 'Segoe UI', Roboto, sans-serif;
  font-size: 11pt; line-height: 1.55; color: #1a1a1a;
  max-width: 760px; margin: 0 auto; padding: 28px;
  background: #fff;
}
h1 { font-size: 26pt; margin: 0 0 6px; color: #0F0F0F; letter-spacing: -0.5px; }
h2 { font-size: 18pt; margin: 32px 0 10px; padding-top: 8px;
     border-top: 2px solid #1a1a1a; color: #1a1a1a; }
h3 { font-size: 13pt; margin: 22px 0 6px; color: #0F0F0F; }
h2:first-of-type { border-top: 0; padding-top: 0; }
p, li { font-size: 11pt; }
blockquote {
  border-left: 3px solid #888; padding: 4px 14px; color: #555;
  margin: 12px 0; font-style: italic; background: #fafafa;
}
code { font-family: 'JetBrains Mono', Consolas, monospace; font-size: 9.5pt;
       background: #f3f3f3; padding: 1px 5px; border-radius: 3px; }
pre {
  background: #0f0f10; color: #e8e8e8; padding: 12px 14px;
  border-radius: 6px; overflow-x: auto; font-size: 9.5pt; line-height: 1.45;
  page-break-inside: avoid;
}
pre code { background: transparent; color: inherit; padding: 0; }
hr { border: 0; border-top: 1px solid #ddd; margin: 24px 0; }
table { border-collapse: collapse; width: 100%; margin: 12px 0; font-size: 10pt; }
th, td { border: 1px solid #ddd; padding: 6px 10px; text-align: left; }
th { background: #f6f6f6; }
a { color: #0066cc; text-decoration: none; }
.cover {
  background: #0f0f1e;
  color: #fff;
  text-align: center;
  margin: 0 0 40px;
  page-break-after: always;
  break-after: page;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
  width: 100%;
  height: 95vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  border-radius: 0;
}
.cover h1 { color: #fff; font-size: 54pt; margin: 0; letter-spacing: -1px; }
.cover .sub { color: #00ffd1; font-size: 22pt; margin-top: 18px; letter-spacing: 4px; font-weight: 600; }
.cover .tag { color: #c9c9d6; font-size: 13pt; margin-top: 36px; letter-spacing: 3px; }
.cover .year { color: #ff3d8b; font-size: 80pt; font-weight: 800; margin: 32px 0 0; letter-spacing: -2px; line-height: 1; }

@media print {
  body { padding: 0; max-width: 100%; }
  pre { font-size: 8.5pt; }
  h2 { page-break-after: avoid; }
  h3 { page-break-after: avoid; }
  .cover {
    height: 100vh;
    margin: 0;
    -webkit-print-color-adjust: exact !important;
    print-color-adjust: exact !important;
  }
}

* { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
"""


def md_to_html(md: str) -> str:
    """Minimal markdown -> HTML converter (good enough for our prompts file)."""
    out = []
    lines = md.split("\n")
    i = 0
    in_code = False
    code_buf = []

    def flush_code():
        if not code_buf:
            return
        body = "\n".join(code_buf)
        body = (body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        out.append(f"<pre><code>{body}</code></pre>")
        code_buf.clear()

    while i < len(lines):
        line = lines[i]

        # Code fences
        if line.strip().startswith("```"):
            if in_code:
                flush_code()
                in_code = False
            else:
                in_code = True
            i += 1
            continue
        if in_code:
            code_buf.append(line)
            i += 1
            continue

        stripped = line.strip()

        # Horizontal rule
        if stripped in ("---", "***"):
            out.append("<hr>")
            i += 1
            continue

        # Headings
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            lvl = len(m.group(1))
            text = inline(m.group(2))
            out.append(f"<h{lvl}>{text}</h{lvl}>")
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append("<blockquote>" + inline(" ".join(buf)) + "</blockquote>")
            continue

        # Tables (very small subset: lines starting with | and | header separator)
        if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            header_cells = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                row_cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append(row_cells)
                i += 1
            html = ["<table><thead><tr>"]
            for h in header_cells:
                html.append(f"<th>{inline(h)}</th>")
            html.append("</tr></thead><tbody>")
            for r in rows:
                html.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>")
            html.append("</tbody></table>")
            out.append("".join(html))
            continue

        # Lists
        if re.match(r"^\s*[-*]\s+", line) or re.match(r"^\s*\d+\.\s+", line):
            ol = bool(re.match(r"^\s*\d+\.\s+", line))
            tag = "ol" if ol else "ul"
            items = []
            while i < len(lines) and (
                re.match(r"^\s*[-*]\s+", lines[i]) or re.match(r"^\s*\d+\.\s+", lines[i])
            ):
                txt = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", lines[i])
                items.append(f"<li>{inline(txt)}</li>")
                i += 1
            out.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
            continue

        # Paragraph (collect until blank)
        if stripped == "":
            i += 1
            continue
        para = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not lines[i].strip().startswith(("#", ">", "-", "*", "|", "```")):
            para.append(lines[i])
            i += 1
        out.append("<p>" + inline(" ".join(para)) + "</p>")

    if in_code:
        flush_code()
    return "\n".join(out)


def inline(text: str) -> str:
    """Inline formatting: code, bold, italic, links."""
    # Escape HTML first (but we'll re-insert tags below)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # Inline code
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    # Bold
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    # Italic (single * or _ but not inside words)
    text = re.sub(r"(?<!\w)\*([^*\n]+)\*(?!\w)", r"<em>\1</em>", text)
    # Links [text](url)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text)
    return text


def main():
    if not SRC.exists():
        print(f"ERROR: {SRC} not found")
        sys.exit(1)
    md = SRC.read_text(encoding="utf-8")
    body = md_to_html(md)

    cover = """
<div class="cover">
  <h1>100 ПРОМПТОВ</h1>
  <div class="sub">ДЛЯ РАЗРАБОТЧИКА</div>
  <div class="year">2026</div>
  <div class="tag">CURSOR &nbsp;·&nbsp; CLAUDE &nbsp;·&nbsp; GPT</div>
</div>
"""

    html = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<title>100 промптов для разработчика 2026</title>
<style>{CSS}</style>
</head><body>
{cover}
{body}
</body></html>
"""
    DST.write_text(html, encoding="utf-8")
    print(f"OK: wrote {DST}")
    print()
    print("Next steps:")
    print("  1. Open this file in your browser:")
    print(f"     {DST}")
    print("  2. Press Ctrl+P -> Destination: Save as PDF -> Save")
    print("  3. Save as: products/100_prompts/100_prompts.pdf")


if __name__ == "__main__":
    main()
