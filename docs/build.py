#!/usr/bin/env python3
"""Build docs/codelab.html and docs/index.html (static, self-contained apart from images) from docs/codelab.md.

  python3 docs/build.py        # needs python-markdown (apt install python3-markdown / pip install markdown)

The codelab is split into steps at each `## ` heading; a `Duration: m:ss` line under a heading becomes the step's time.
No JavaScript: every step is on one page with a table of contents, so it reads well on phones and when printed.
"""
import html
import os
import re

import markdown

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = "https://github.com/swiftbotlabs/qnx-qgate"

CSS = """
:root{--bg:#fbfaf7;--fg:#1b1b1d;--mut:#66645f;--line:#e5e2da;--code:#f1efe9;--acc:#b86e00;--card:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--fg:#eceae4;--mut:#a3a099;--line:#2c2c30;--code:#1f1f23;--acc:#ffb224;--card:#1a1a1d}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.65 system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:820px;margin:0 auto;padding:28px 16px 80px}
header .kick{font:600 13px/1 ui-monospace,monospace;letter-spacing:.06em;color:var(--acc);text-transform:uppercase}
h1{font-size:clamp(28px,5vw,40px);line-height:1.15;letter-spacing:-.02em;margin:10px 0 8px}
.meta{color:var(--mut);font-size:15px}
nav.toc{border:1px solid var(--line);border-radius:12px;padding:14px 18px;margin:26px 0;background:var(--card)}
nav.toc ol{margin:6px 0 0;padding-left:22px}
nav.toc a{color:var(--fg);text-decoration:none}
nav.toc a:hover{text-decoration:underline}
nav.toc .d{color:var(--mut);font-size:14px;margin-left:6px}
section.step{border-top:1px solid var(--line);padding-top:18px;margin-top:34px}
section.step h2{font-size:24px;margin:0 0 2px;letter-spacing:-.01em}
section.step .dur{color:var(--mut);font:500 13px ui-monospace,monospace;margin-bottom:10px}
code{font:14.5px/1.5 ui-monospace,"JetBrains Mono",Menlo,monospace;background:var(--code);padding:1px 5px;border-radius:5px}
pre{background:var(--code);border:1px solid var(--line);border-radius:10px;padding:14px 16px;overflow-x:auto}
pre code{background:none;padding:0;font-size:14px}
.tbl{overflow-x:auto;margin:16px 0}
table{border-collapse:collapse;width:100%;font-size:15px}
th,td{border-bottom:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top}
thead th{border-bottom:2px solid var(--fg);white-space:nowrap}
img{max-width:100%;height:auto;border-radius:10px;border:1px solid var(--line)}
a{color:var(--acc)}
footer{margin-top:60px;color:var(--mut);font-size:14px;border-top:1px solid var(--line);padding-top:16px}
"""


def page(title, body, desc):
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<meta name="description" content="{html.escape(desc)}"><style>{CSS}</style></head>
<body><div class="wrap">{body}
<footer>qgate · Apache-2.0 · <a href="{REPO}">source on GitHub</a>. QNX is a trademark of its owner; this is an independent
project. Numbers shown come from a demo app under QEMU emulation and are not QNX performance measurements.</footer>
</div></body></html>
"""


def build_codelab():
    src = open(os.path.join(HERE, "codelab.md")).read()
    fm = re.match(r"^---\n(.*?)\n---\n", src, re.S)
    meta = dict(re.findall(r"^(\w+):\s*(.+)$", fm.group(1), re.M)) if fm else {}
    src = src[fm.end():] if fm else src
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    title = meta.get("title", "Codelab")
    body = re.split(r"^# .*$", src, maxsplit=1, flags=re.M)[-1]
    parts = re.split(r"^## (.+)$", body, flags=re.M)
    steps = []
    for i in range(1, len(parts), 2):
        name, text = parts[i].strip(), parts[i + 1]
        m = re.search(r"^Duration:\s*([\d:]+)\s*$", text, re.M)
        dur = m.group(1) if m else ""
        text = re.sub(r"^Duration:.*$", "", text, count=1, flags=re.M)
        steps.append((name, dur, markdown.markdown(text, extensions=["fenced_code", "tables"])))
    def secs_of(d):
        return int(d.split(":")[0]) * 60 + int(d.split(":")[1])
    total = sum(secs_of(d) for n, d, _ in steps if d and not n.startswith("Optional"))   # optional steps not counted
    extra = sum(secs_of(d) for n, d, _ in steps if d and n.startswith("Optional"))
    toc = "".join(f'<li><a href="#s{i}">{html.escape(n)}</a><span class="d">{d}</span></li>' for i, (n, d, _) in enumerate(steps, 1))
    secs = "".join(f'\n<section class="step" id="s{i}">\n<h2>Step {i}. {html.escape(n)}</h2>\n<div class="dur">Time: {d}</div>\n{h}\n</section>\n'
                   for i, (n, d, h) in enumerate(steps, 1))
    secs = secs.replace("<table>", '<div class="tbl"><table>').replace("</table>", "</table></div>")
    # links to repo files: ../demo/x -> GitHub blob, ../README.md -> repo
    secs = re.sub(r'href="\.\./README\.md"', f'href="{REPO}#readme"', secs)
    secs = re.sub(r'href="\.\./([^"]+)"', lambda m: f'href="{REPO}/blob/main/{m.group(1)}"', secs)
    body = (f'<header><div class="kick">Codelab · QNX 8.0 · QEMU</div><h1>{html.escape(title)}</h1>'
            f'<div class="meta">{len(steps)} steps · about {round(total / 60)} minutes'
            f'{f" + {round(extra / 60)} optional" if extra else ""}</div></header>'
            f'<nav class="toc"><strong>Steps</strong><ol>{toc}</ol></nav>{secs}')
    open(os.path.join(HERE, "codelab.html"), "w").write(page(title, body, meta.get("description", "")))


def build_index():
    body = f"""<header><div class="kick">qgate</div><h1>A real-time regression gate for QNX 8.0, built on the kernel's own trace</h1>
<div class="meta">Causal checks (priority inversion, directly or through message-passing servers) stay exact under QEMU, so
they can fail a build on any CI machine. Wall-clock limits are enforced on hardware and under QEMU -icount, and reported
under plain emulation.</div></header>
<nav class="toc"><ol><li><a href="codelab.html">Codelab: catch a priority inversion in a QNX 8.0 app with the kernel trace</a></li>
<li><a href="{REPO}">Source, README and build instructions</a></li></ol></nav>
<p><img src="img/report-nopi.png" alt="qgate report: the no-priority-inheritance run fails on priority inversion"></p>"""
    open(os.path.join(HERE, "index.html"), "w").write(page("qgate", body, "Real-time regression gate for QNX 8.0"))


if __name__ == "__main__":
    build_codelab()
    build_index()
    print("built docs/codelab.html docs/index.html")
