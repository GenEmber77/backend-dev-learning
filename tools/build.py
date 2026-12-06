#!/usr/bin/env python3
"""Build the static learning site from content/ into site/.

    pip install markdown-it-py pyyaml      (Ubuntu: sudo apt install python3-markdown-it python3-yaml)
    python3 tools/build.py

Everything the web server needs ends up in site/. Videos are rendered separately
(tools/render_videos.py) into site/videos/ and are embedded here when present.
"""
from __future__ import annotations

import html
import json
import re
import shutil
import sys
from pathlib import Path

import yaml
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content"
OUT = ROOT / "site"
ASSETS_SRC = ROOT / "assets"

sys.path.insert(0, str(ROOT / "tools"))
try:
    from videos import VIDEOS, transcript  # noqa: E402
except Exception:  # videos are optional for the build
    VIDEOS, transcript = [], lambda v: []

SITE = yaml.safe_load((CONTENT / "site.yaml").read_text())
REFERENCE = yaml.safe_load((CONTENT / "reference.yaml").read_text())
DAYS = SITE["days"]
DAY_BY_ID = {d["id"]: d for d in DAYS}
FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S | re.M)
QUIZ_RE = re.compile(r"```quiz\s*\n(.*?)\n```", re.S)
esc = html.escape
MD = MarkdownIt("commonmark", {"typographer": True}).enable(["table", "strikethrough", "replacements", "smartquotes"])


# ---------------------------------------------------------------- parsing

def split_front_matter(text: str) -> list[tuple[dict, str]]:
    """A file holds one or more blocks, each starting with a --- front matter --- header."""
    items, matches = [], list(FM_RE.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        items.append((yaml.safe_load(quote_plain_values(m.group(1))), text[m.end():end].strip() + "\n"))
    return items


def quote_plain_values(fm: str) -> str:
    """Let titles and summaries contain colons without YAML quoting."""
    out = []
    for line in fm.splitlines():
        m = re.match(r"^(\w+):\s+(.*)$", line)
        if m and not m.group(2).startswith(("[", '"', "'", "{")) and ": " in m.group(2):
            line = f"{m.group(1)}: " + json.dumps(m.group(2))
        out.append(line)
    return "\n".join(out)


def parse_quiz(block: str) -> list[dict]:
    questions, q = [], None
    for raw in block.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        tag, rest = line[:2], line[2:].strip()
        if tag == "? ":
            q = {"q": rest, "options": [], "answer": None, "why": ""}
            questions.append(q)
        elif tag in ("- ", "* ") and q is not None:
            if tag == "* ":
                if q["answer"] is not None:
                    raise ValueError(f"Quiz question has two * answers: {q['q']!r}")
                q["answer"] = len(q["options"])
            q["options"].append(rest)
        elif tag == "> " and q is not None:
            q["why"] = (q["why"] + " " + rest).strip()
        else:
            raise ValueError(f"Unrecognised quiz line: {line!r}")
    for q in questions:
        if q["answer"] is None or len(q["options"]) < 2 or not q["why"]:
            raise ValueError(f"Quiz question needs options, one * answer and a > explanation: {q['q']!r}")
    return questions


def inline_md(text: str) -> str:
    """Markdown for a single line (quiz text): bold, italics, code."""
    return MD.renderInline(text)


def quiz_html(questions: list[dict], qid: str) -> str:
    parts = [f'<div class="quiz" data-quiz="{qid}" data-total="{len(questions)}">']
    for i, q in enumerate(questions):
        name = f"{qid}-q{i + 1}"
        parts.append(f'<fieldset class="q" data-answer="{q["answer"]}">')
        parts.append(f'<legend><span class="q-num">Question {i + 1} of {len(questions)}</span>{inline_md(q["q"])}</legend>')
        for j, opt in enumerate(q["options"]):
            parts.append(
                f'<label class="opt"><input type="radio" name="{name}" value="{j}"><span>{inline_md(opt)}</span></label>'
            )
        parts.append(f'<p class="why" hidden><strong class="verdict"></strong> {inline_md(q["why"])}</p>')
        parts.append("</fieldset>")
    parts.append('<p class="quiz-score" aria-live="polite"></p>')
    parts.append('<button type="button" class="btn quiet quiz-reset" hidden>Try the questions again</button>')
    parts.append("</div>")
    return "\n".join(parts)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"<[^>]+>", "", text).lower()).strip("-")


def render_md(body: str, qid: str) -> tuple[str, int]:
    quizzes: list[str] = []

    def stash(m):
        quizzes.append(quiz_html(parse_quiz(m.group(1)), qid))
        return f"\n\nQUIZPLACEHOLDER{len(quizzes) - 1}\n\n"

    body = QUIZ_RE.sub(stash, body)
    out = MD.render(body)
    out = re.sub(r"<h([23])>(.*?)</h\1>", lambda m: f'<h{m.group(1)} id="{slug(m.group(2))}">{m.group(2)}</h{m.group(1)}>', out)
    for i, qh in enumerate(quizzes):
        out = out.replace(f"<p>QUIZPLACEHOLDER{i}</p>", qh)
    out = re.sub(r"<table>", '<div class="table-wrap"><table>', out)
    out = re.sub(r"</table>", "</table></div>", out)
    out = re.sub(r'<a href="(https?://[^"]+)">', r'<a href="\1" target="_blank" rel="noopener">', out)
    # Task-list checkboxes (projects): "- [ ] text"
    counter = {"n": 0}

    def box(m):
        counter["n"] += 1
        return f'<li class="task"><label><input type="checkbox" data-task="{counter["n"] - 1}"> <span>'
    out = re.sub(r"<li>\[ \] ", box, out)
    out = re.sub(r'(<li class="task"><label>.*?)</li>', lambda m: m.group(1) + "</span></label></li>", out, flags=re.S)
    return out, len(quizzes)


# ---------------------------------------------------------------- data

def lesson_href(n: int) -> str:
    return f"l{n:02d}.html"


def load_lessons() -> list[dict]:
    lessons = []
    for day in DAYS:
        for meta, body in split_front_matter((CONTENT / "days" / day["file"]).read_text()):
            if meta["day"] != day["id"]:
                raise SystemExit(f"{day['file']}: lesson {meta['lesson']} says day {meta['day']}")
            meta["d"] = day
            meta["body"] = body
            meta["title"] = meta["title"].replace(" - ", " – ")
            meta["summary"] = meta["summary"].replace(" - ", " – ")
            lessons.append(meta)
    lessons.sort(key=lambda x: x["lesson"])
    nums = [x["lesson"] for x in lessons]
    if nums != list(range(1, len(lessons) + 1)):
        raise SystemExit(f"Lesson numbers must run 1..N without gaps, got {nums}")
    for day in DAYS:
        mine = [x for x in lessons if x["d"]["id"] == day["id"]]
        day["lessons"] = mine
        for i, x in enumerate(mine):
            x["pos"], x["of"] = i + 1, len(mine)
    return lessons


def load_projects() -> list[dict]:
    projects = []
    for meta, body in split_front_matter((CONTENT / "projects" / "projects.md").read_text()):
        meta["body"] = body
        meta["title"] = meta["title"].replace(" - ", " – ")
        projects.append(meta)
    return projects


VIDEO_BY_ID = {v["id"]: v for v in VIDEOS}


def video_files(vid: str) -> tuple[Path, Path]:
    return OUT / "videos" / f"{vid}.mp4", OUT / "videos" / f"{vid}.jpg"


def has_video(vid: str) -> bool:
    return vid in VIDEO_BY_ID and video_files(vid)[0].exists()


def video_duration(vid: str) -> str:
    meta = OUT / "videos" / f"{vid}.json"
    if meta.exists():
        secs = round(json.loads(meta.read_text()).get("seconds", 0))
        return f"{secs // 60}:{secs % 60:02d}"
    return ""


# ---------------------------------------------------------------- layout

NAV = [("index.html", "Route"), ("projects/index.html", "Projects"), ("videos.html", "Videos"),
       ("practice/index.html", "Practice exam"), ("skills.html", "Skills map"), ("reference.html", "Reference")]
TOTAL = 21


def page(title: str, body: str, root: str, active: str, desc: str = "", body_class: str = "", scripts: str = "") -> str:
    nav = "".join(
        f'<a href="{root}{href}"{" aria-current=\"page\"" if href == active else ""}>{label}</a>' for href, label in NAV
    )
    full_title = f"{title} | {SITE['short_title']}" if title != SITE["title"] else title
    return f"""<!doctype html>
<html lang="en-AU">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(full_title)}</title>
<meta name="description" content="{esc(desc or SITE['tagline'])}">
<meta name="theme-color" content="#17202E">
<link rel="icon" href="{root}assets/favicon.svg" type="image/svg+xml">
<link rel="preload" href="{root}assets/fonts/fira-regular.woff" as="font" type="font/woff" crossorigin>
<link rel="stylesheet" href="{root}assets/style.css">
<script defer src="{root}assets/app.js"></script>{scripts}
</head>
<body class="{body_class}" data-root="{root}">
<a class="skip" href="#main">Skip to content</a>
<header class="top">
  <div class="top-inner">
    <a class="brand" href="{root}index.html" aria-label="{esc(SITE['title'])}, home">
      <svg class="brand-mark" viewBox="0 0 32 32" aria-hidden="true"><path d="M5 26 V8 M5 26 H27" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"/><path d="M9 21 L14 15 L19 18 L26 9" fill="none" stroke="currentColor" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/><circle cx="26" cy="9" r="3.2" fill="var(--paper)" stroke="currentColor" stroke-width="2.4"/></svg>
      <span>{esc(SITE['short_title'])}</span>
    </a>
    <nav class="nav" aria-label="Main">{nav}</nav>
    <a class="progress-pill" href="{root}index.html#route" data-progress-pill><span data-done-count>0</span> of {TOTAL}</a>
  </div>
</header>
<main id="main">
{body}
</main>
<footer class="foot">
  <div class="foot-inner">
    <p>Built for one engineer's seven-day plan towards a Python backend role on AWS. Checked against current documentation in December 2026; tools and limits change, so follow the official links when in doubt.</p>
    <p class="foot-actions">
      <button type="button" class="linkish" data-export>Back up my progress</button>
      <label class="linkish">Restore progress<input type="file" accept="application/json" data-import hidden></label>
      <a href="{SITE['repo']}" target="_blank" rel="noopener">Source on GitHub</a>
    </p>
  </div>
</footer>
</body>
</html>
"""


def chips(items) -> str:
    if not items:
        return ""
    lis = "".join(f"<li>{esc(str(i))}</li>" for i in items)
    return f'<div class="chips tools"><span class="chips-label">Tools</span><ul>{lis}</ul></div>'


def video_figure(vid: str, root: str) -> str:
    if not has_video(vid):
        return ""
    v = VIDEO_BY_ID[vid]
    lines = "".join(f"<p>{esc(t)}</p>" for t in transcript(v))
    dur = video_duration(vid)
    return f"""<figure class="video" id="video">
  <video controls preload="none" playsinline poster="{root}videos/{vid}.jpg" src="{root}videos/{vid}.mp4"></video>
  <figcaption><strong>{esc(v['title'])}</strong>{f' <span class="dur">{dur}</span>' if dur else ''}</figcaption>
  <details class="transcript"><summary>Read the transcript</summary>{lines}</details>
</figure>"""


# ---------------------------------------------------------------- pages

def route_svg(lessons: list[dict]) -> str:
    """Seven days as columns of three stops; the line snakes down one column and up the next."""
    W, left, step, top, gap = 1200, 96, 168, 112, 82
    pts = []
    for day in DAYS:
        col = day["id"] - 1
        x = left + col * step
        for i, x_lesson in enumerate(day["lessons"]):
            row = i if col % 2 == 0 else len(day["lessons"]) - 1 - i
            pts.append((x, top + row * gap, x_lesson))
    segs, labels, stops = [], [], []
    for i in range(1, len(pts)):
        (x0, y0, _), (x1, y1, cur) = pts[i - 1], pts[i]
        color = cur["d"]["color"]
        if x0 == x1:
            segs.append(f'<path d="M{x0} {y0} V{y1}" stroke="{color}"/>')
        else:  # change of day: a U-turn below or above the columns
            bend = 58 if y0 > top else -58
            segs.append(f'<path d="M{x0} {y0} C{x0} {y0 + bend} {x1} {y1 + bend} {x1} {y1}" stroke="{color}"/>')
    for day in DAYS:
        x = left + (day["id"] - 1) * step
        labels.append(
            f'<a href="lessons/{lesson_href(day["lessons"][0]["lesson"])}" class="dlabel">'
            f'<text x="{x}" y="30" text-anchor="middle"><tspan class="dnum" fill="{day["color"]}">Day {day["id"]}</tspan>'
            f'<tspan x="{x}" dy="21">{esc(day["short"])}</tspan></text></a>'
        )
    for x, y, x_lesson in pts:
        c = x_lesson["d"]["color"]
        n = x_lesson["lesson"]
        stops.append(
            f'<a href="lessons/{lesson_href(n)}" class="stop" data-lesson="{n}" style="--c:{c}">'
            f'<title>Lesson {n}: {esc(x_lesson["title"])}</title>'
            f'<circle cx="{x}" cy="{y}" r="17"/>'
            f'<text x="{x}" y="{y + 5}" text-anchor="middle">{n}</text></a>'
        )
    h = top + 2 * gap + 74
    return (f'<svg class="route-map" viewBox="0 0 {W} {h}" role="img" aria-labelledby="route-title">'
            f'<title id="route-title">Route map: 21 lessons over 7 days</title>'
            f'<g class="lines" fill="none" stroke-width="9" stroke-linecap="round">{"".join(segs)}</g>'
            f'{"".join(labels)}<g class="stops">{"".join(stops)}</g></svg>')


def search_text(x: dict) -> str:
    return esc((x["title"] + " " + x["summary"] + " " + " ".join(map(str, x.get("tools", [])))).lower())


def build_index(lessons, projects):
    proj_by_id = {p["id"]: p for p in projects}
    ticks = "".join(
        f'<a href="lessons/{lesson_href(x["lesson"])}" class="tick" data-lesson="{x["lesson"]}" style="--c:{x["d"]["color"]}" '
        f'aria-label="Lesson {x["lesson"]}"></a>' for x in lessons
    )
    days_html = []
    for day in DAYS:
        rows = "".join(
            f'<li class="station" data-lesson="{x["lesson"]}" data-search="{search_text(x)}">'
            f'<a href="lessons/{lesson_href(x["lesson"])}"><span class="dot" aria-hidden="true"></span>'
            f'<span class="d-num">Lesson {x["lesson"]}</span><span class="d-title">{esc(x["title"])}</span>'
            f'<span class="d-time">{esc(str(x.get("time", "")))}</span></a></li>'
            for x in day["lessons"]
        )
        p = proj_by_id[day["project"]]
        rows += (f'<li class="station proj-stop" data-search="{esc((p["title"] + " " + p["summary"]).lower())}">'
                 f'<a href="projects/{p["id"]}.html"><span class="dot sq" aria-hidden="true"></span>'
                 f'<span class="d-num">Project {p["id"][1:]}</span><span class="d-title">{esc(p["title"])}</span>'
                 f'<span class="d-time">{esc(p["effort"])}</span></a></li>')
        vid = VIDEO_BY_ID.get(day.get("video", ""))
        vlink = (f'<a class="mod-video" href="lessons/{lesson_href(day["lessons"][0]["lesson"])}#video">Watch: {esc(vid["title"])}</a>'
                 if vid and has_video(vid["id"]) else "")
        days_html.append(f"""<section class="module" style="--c:{day['color']}" aria-labelledby="day{day['id']}">
  <header><h3 id="day{day['id']}"><span class="m-id">{day['id']}</span> {esc(day['name'])}</h3>
  <p>{esc(day['blurb'])}</p>{vlink}</header>
  <ol class="line">{rows}</ol>
</section>""")
    proj_rows = "".join(
        f'<li><a href="projects/{p["id"]}.html"><span class="p-title">{esc(p["title"])}</span>'
        f'<span class="p-meta"><span>{esc(p["level"])}</span><span>day {p["after_day"]}</span><span>{esc(p["effort"])}</span></span></a></li>'
        for p in projects
    )
    body = f"""
<section class="hero">
  <div class="hero-text">
    <h1>{esc(SITE['title'])}</h1>
    <p class="lede">Seven focused days, three lessons a day, to become competent on a Python platform hosted on AWS. Every lesson has a tutorial, a lab and a quiz; every day has a short video and a project that grows into one portfolio service.</p>
    <blockquote class="jobpost"><p>{esc(SITE['job_post'])}</p><footer>The job post. <a href="skills.html">See how each part is covered</a>.</footer></blockquote>
    <div class="hero-actions">
      <a class="btn primary" href="lessons/l01.html" data-continue>Start lesson 1</a>
      <span class="status" data-status></span>
    </div>
  </div>
  <div class="ticks" aria-hidden="true">{ticks}</div>
</section>
<section class="route" id="route" aria-label="Route map">
  {route_svg(lessons)}
</section>
<section class="plan" aria-labelledby="plan-h">
  <div class="plan-inner">
    <h2 id="plan-h">How each day works</h2>
    <ol class="how">
      <li><strong>Learn</strong> three lessons, about 2 hours each: read the tutorial, run the code, do the lab, take the quiz.</li>
      <li><strong>Build</strong> the day's project, 2–4 hours, in your own <code>orderflow</code> repository. By day 7 it's a working service on AWS.</li>
      <li><strong>Check</strong> yourself on the <a href="skills.html">skills map</a> and mark lessons done. Progress stays in this browser; back it up from the footer to move it to another device.</li>
    </ol>
    <form class="start-date" data-start-form>
      <label for="start">My start date</label>
      <input type="date" id="start" name="start">
      <button class="btn quiet" type="submit">Save</button>
      <span class="start-note" data-start-note>Set it to see whether you're on schedule. Working full time? Take two weeks: one lesson a weekday evening, projects at the weekend.</span>
    </form>
  </div>
</section>
<section class="syllabus" aria-labelledby="syl-h">
  <div class="syllabus-head">
    <h2 id="syl-h">All 21 lessons and 7 projects</h2>
    <label class="filter"><span class="sr">Filter lessons</span><input type="search" placeholder="Filter by topic or tool, e.g. Alembic" data-filter></label>
  </div>
  <p class="filter-empty" data-filter-empty hidden>No lesson matches that search. Try a tool such as “boto3” or a topic such as “migrations”.</p>
  <div class="modules">{''.join(days_html)}</div>
</section>
<section class="projects-teaser" aria-labelledby="px-h">
  <h2 id="px-h">Practice exam</h2>
  <p>A timed 40-question exam across the whole job post, and a quick quiz drawn from the lesson quizzes.</p>
  <ol class="proj-list px-mini">
    <li><a href="practice/readiness.html"><span class="p-title">Job-readiness practice exam</span><span class="p-meta"><span>40 questions</span><span>60 minutes</span><span data-best="readiness"></span></span></a></li>
    <li><a href="practice/mixed.html"><span class="p-title">Quick quiz from the lessons</span><span class="p-meta"><span>25 questions</span><span>30 minutes</span><span data-best="mixed"></span></span></a></li>
  </ol>
</section>
<section class="projects-teaser" aria-labelledby="proj-h">
  <h2 id="proj-h">Practice projects</h2>
  <p>One service, <strong>orderflow</strong>, built a layer a day: typed domain, API, PostgreSQL, containers and CI, events, AWS with Terraform, then production hardening.</p>
  <ol class="proj-list">{proj_rows}</ol>
</section>
"""
    return page(SITE["title"], body, "", "index.html", body_class="home")


def build_lesson(x, lessons, projects):
    n, day = x["lesson"], x["d"]
    root = "../"
    content, _ = render_md(x["body"], f"l{n}")
    prev_x = lessons[n - 2] if n > 1 else None
    next_x = lessons[n] if n < len(lessons) else None
    first_of_day = x["pos"] == 1
    last_of_day = x["pos"] == x["of"]
    vid = video_figure(day.get("video", ""), root) if first_of_day else ""
    vid_link = ""
    if not first_of_day and has_video(day.get("video", "")):
        vid_link = (f'<p class="video-link">Today’s video is in <a href="{lesson_href(day["lessons"][0]["lesson"])}#video">'
                    f'lesson {day["lessons"][0]["lesson"]}</a>.</p>')
    proj = next(p for p in projects if p["id"] == day["project"])
    callout = ""
    if last_of_day:
        callout = f"""<aside class="callout" aria-labelledby="today-proj">
  <p class="callout-kicker">Day {day['id']} project</p>
  <h2 id="today-proj"><a href="../projects/{proj['id']}.html">Project {proj['id'][1:]}: {esc(proj['title'])}</a></h2>
  <p>{esc(proj['summary'])} About {esc(proj['effort'])}.</p>
</aside>"""
    pager = '<nav class="pager" aria-label="Previous and next lesson">'
    pager += (f'<a class="prev" href="{lesson_href(prev_x["lesson"])}"><span>Previous: lesson {prev_x["lesson"]}</span>{esc(prev_x["title"])}</a>'
              if prev_x else '<span></span>')
    if last_of_day:
        pager += f'<a class="next" href="../projects/{proj["id"]}.html"><span>Next: day {day["id"]} project</span>{esc(proj["title"])}</a>'
    elif next_x:
        pager += f'<a class="next" href="{lesson_href(next_x["lesson"])}"><span>Next: lesson {next_x["lesson"]}</span>{esc(next_x["title"])}</a>'
    pager += "</nav>"
    edit = f'{SITE["repo"]}/blob/main/content/days/{day["file"]}'
    body = f"""
<article class="day" style="--c:{day['color']}" data-lesson-page="{n}">
  <header class="day-head">
    <div class="day-line" aria-hidden="true">{''.join(f'<span class="{"on" if i + 1 == x["pos"] else ""}"></span>' for i in range(x["of"]))}</div>
    <p class="day-where"><a href="../index.html#day{day['id']}">Day {day['id']}: {esc(day['name'])}</a> · lesson {x['pos']} of {x['of']}</p>
    <h1><span class="day-n">Lesson {n}</span> {esc(x['title'])}</h1>
    <p class="lede">{esc(x['summary'])}</p>
    <div class="facts">
      <span class="fact">About {esc(str(x.get('time', '2 h')))}</span>
      <a class="fact proj" href="../projects/{proj['id']}.html">Builds towards project {proj['id'][1:]}</a>
    </div>
    {chips(x.get('tools'))}
  </header>
  {vid}{vid_link}
  <div class="prose">
{content}
  </div>
  {callout}
  <div class="done-bar">
    <button type="button" class="btn primary" data-toggle-done>Mark lesson {n} as done</button>
    <a class="linkish" href="{edit}" target="_blank" rel="noopener">Suggest a fix on GitHub</a>
  </div>
  {pager}
</article>"""
    return page(f"Lesson {n}: {x['title']}", body, root, "", desc=x["summary"], body_class="day-page")


def build_projects(projects):
    rows = []
    for p in projects:
        rows.append(f"""<li><a href="{p['id']}.html">
  <span class="p-title">{esc(p['title'])}</span>
  <span class="p-sum">{esc(p['summary'])}</span>
  <span class="p-meta"><span>{esc(p['level'])}</span><span>day {p['after_day']}</span><span>{esc(p['effort'])}</span></span>
  <span class="p-progress" data-proj-progress="{p['id']}"></span></a></li>""")
    body = f"""<div class="page-head"><h1>Practice projects</h1>
<p class="lede">Seven builds, one a day, that grow a single service called <strong>orderflow</strong> from a typed Python package into an event-driven system deployed on AWS with Terraform. Keep it in a public GitHub repository: it's your evidence in interviews. Tick off acceptance criteria as you go; the list remembers your progress.</p></div>
<ol class="proj-list big">{''.join(rows)}</ol>"""
    yield "projects/index.html", page("Practice projects", body, "../", "projects/index.html")
    for i, p in enumerate(projects):
        content, _ = render_md(p["body"], p["id"])
        day = DAY_BY_ID[p["after_day"]]
        last = day["lessons"][-1]["lesson"]
        nxt = projects[i + 1] if i + 1 < len(projects) else None
        pager = '<nav class="pager" aria-label="Previous lesson and next day">'
        pager += f'<a class="prev" href="../lessons/{lesson_href(last)}"><span>Back to lesson {last}</span>{esc(day["lessons"][-1]["title"])}</a>'
        if nxt:
            first_next = DAY_BY_ID[nxt["after_day"]]["lessons"][0]
            pager += (f'<a class="next" href="../lessons/{lesson_href(first_next["lesson"])}"><span>Next: day {nxt["after_day"]}, lesson {first_next["lesson"]}</span>'
                      f'{esc(first_next["title"])}</a>')
        else:
            pager += '<a class="next" href="../practice/readiness.html"><span>Finally</span>Job-readiness practice exam</a>'
        pager += "</nav>"
        body = f"""<article class="project" data-project="{p['id']}" style="--c:{day['color']}">
  <header class="day-head">
    <p class="day-where"><a href="index.html">Practice projects</a></p>
    <h1><span class="day-n">Project {p['id'][1:]} · day {p['after_day']}</span> {esc(p['title'])}</h1>
    <p class="lede">{esc(p['summary'])}</p>
    <div class="facts"><span class="fact">{esc(p['level'])}</span><a class="fact" href="../index.html#day{day['id']}">Day {day['id']}: {esc(day['name'])}</a><span class="fact">{esc(p['effort'])}</span></div>
    {chips(p.get('tools'))}
  </header>
  <div class="prose">{content}</div>
  {pager}
</article>"""
        yield f"projects/{p['id']}.html", page(f"Project {p['id'][1:]}: {p['title']}", body, "../", "projects/index.html", desc=p["summary"])


def build_videos():
    items = []
    for day in DAYS:
        vid = day.get("video")
        if not has_video(vid):
            continue
        v = VIDEO_BY_ID[vid]
        first = day["lessons"][0]["lesson"]
        dur = video_duration(vid)
        lines = "".join(f"<p>{esc(t)}</p>" for t in transcript(v))
        items.append(f"""<li style="--c:{day['color']}">
  <video controls preload="none" playsinline poster="videos/{vid}.jpg" src="videos/{vid}.mp4"></video>
  <div class="v-text"><h2>{esc(v['title'])}</h2>
  <p class="v-meta"><a href="lessons/{lesson_href(first)}">Day {day['id']}: {esc(day['name'])}</a>{f' <span class="dur">{dur}</span>' if dur else ''}</p>
  <p>{esc(v['summary'])}</p>
  <details class="transcript"><summary>Read the transcript</summary>{lines}</details></div>
</li>""")
    if not items:
        items.append("<li><p>Videos haven't been rendered yet. Run <code>python3 tools/render_videos.py</code>.</p></li>")
    body = f"""<div class="page-head"><h1>Video tutorials</h1>
<p class="lede">Seven short explainers, one per day, each about a minute and a half. Watch one before the day's first lesson. They have captions on screen and no voice-over, so they work on a train or in a library.</p></div>
<ol class="video-list">{''.join(items)}</ol>"""
    return page("Video tutorials", body, "", "videos.html")


def build_skills(lessons, projects):
    by_n = {x["lesson"]: x for x in lessons}
    proj_by_id = {p["id"]: p for p in projects}
    task = 0
    cards = []
    total = sum(len(s["can"]) for s in SITE["skills"])
    for s in SITE["skills"]:
        color = by_n[s["lessons"][0]]["d"]["color"]
        lesson_links = ", ".join(
            f'<a href="lessons/{lesson_href(n)}" title="{esc(by_n[n]["title"])}">{n}</a>' for n in s["lessons"])
        proj_links = ", ".join(
            f'<a href="projects/{pid}.html" title="{esc(proj_by_id[pid]["title"])}">P{pid[1:]}</a>' for pid in s["projects"])
        items = []
        for c in s["can"]:
            items.append(f'<li class="task"><label><input type="checkbox" data-task="{task}"> <span>{esc(c)}</span></label></li>')
            task += 1
        cards.append(f"""<section class="skill" style="--c:{color}" id="{slug(s['name'])}">
  <h2>{esc(s['name'])}</h2>
  <p class="skill-links"><span>Lessons {lesson_links}</span><span>Projects {proj_links}</span></p>
  <p class="skill-can">I can…</p>
  <ul class="checklist">{''.join(items)}</ul>
</section>""")
    body = f"""<div class="page-head"><h1>The job post, skill by skill</h1>
<blockquote class="jobpost"><p>{esc(SITE['job_post'])}</p></blockquote>
<p class="lede">Each technology in the post, where this course teaches it, and what "competent" looks like. Tick a line only when you could do it in front of an interviewer without notes.</p>
<p class="skill-total"><strong data-skill-count>0</strong> of {total} ticked</p></div>
<article class="skills" data-project="skills">{''.join(cards)}</article>"""
    return page("Skills map", body, "", "skills.html", desc="Every technology in the job post mapped to lessons, projects and a self-check list.")


def build_reference():
    groups = []
    for cat, rows in REFERENCE.items():
        trs = "".join(
            f'<tr data-search="{esc((task + " " + cmd + " " + note).lower())}"><th scope="row">{esc(task)}</th>'
            f'<td><code>{esc(cmd)}</code></td><td class="note">{esc(note)}</td></tr>'
            for task, cmd, note in rows
        )
        groups.append(f"""<section class="map-group" id="{slug(cat)}"><h2>{esc(cat)}</h2>
<div class="table-wrap"><table class="map ref"><thead><tr><th scope="col">Task</th><th scope="col">Command or code</th><th scope="col">Note</th></tr></thead>
<tbody>{trs}</tbody></table></div></section>""")
    toc = "".join(f'<a href="#{slug(c)}">{esc(c)}</a>' for c in REFERENCE)
    body = f"""<div class="page-head"><h1>Quick reference</h1>
<p class="lede">The commands and snippets you'll reach for most, one table per tool. Keep it open in a tab while you work through the labs.</p>
<label class="filter wide"><span class="sr">Filter the reference</span><input type="search" placeholder="Search, e.g. migration, presigned, offsets" data-map-filter></label>
<nav class="map-toc" aria-label="Tools">{toc}</nav></div>
<p class="filter-empty" data-map-empty hidden>Nothing matches. Try a broader word such as “test” or “queue”.</p>
{''.join(groups)}"""
    return page("Quick reference", body, "", "reference.html")


def build_404():
    body = """<div class="page-head"><h1>That page isn't on the route</h1>
<p class="lede">The address may have a typo, or the page moved. Go back to the <a href="/index.html">route map</a> to find the lesson you want.</p></div>"""
    return page("Page not found", body, "/", "")


# ---------------------------------------------------------------- practice exams

def parse_exam(path: Path) -> dict:
    """content/exams/*.md: front matter, then @domain lines, '? ' stems, '- '/'* ' options (* = correct),
    '> ' explanations, and ':: case Title' ... '::' ... ':: endcase' case-study blocks."""
    (meta, body), = split_front_matter(path.read_text())
    questions, cases = [], []
    domain, q, case_idx, case_lines, in_case_text = None, None, None, [], False
    for n, raw in enumerate(body.splitlines(), 1):
        line = raw.rstrip()
        where = f"{path.name}:{n}"
        if in_case_text:
            if line.strip() == "::":
                cases[-1]["html"] = MD.render("\n".join(case_lines))
                in_case_text, case_lines = False, []
            else:
                case_lines.append(line)
            continue
        if not line.strip():
            continue
        if line.startswith(":: case "):
            cases.append({"title": line[8:].strip(), "html": ""})
            case_idx, in_case_text = len(cases) - 1, True
        elif line.strip() == ":: endcase":
            case_idx = None
        elif line.startswith("@"):
            domain = line[1:].strip()
            if domain not in meta["domains"]:
                raise SystemExit(f"{where}: unknown domain {domain!r}")
        elif line.startswith("? "):
            if domain is None:
                raise SystemExit(f"{where}: question before any @domain line")
            q = {"d": domain, "q": line[2:].strip(), "o": [], "a": [], "w": "", "c": case_idx}
            questions.append(q)
        elif line[:2] in ("- ", "* ") and q is not None:
            if line[:2] == "* ":
                q["a"].append(len(q["o"]))
            q["o"].append(line[2:].strip())
        elif line.startswith("> ") and q is not None:
            q["w"] = (q["w"] + " " + line[2:].strip()).strip()
        else:
            raise SystemExit(f"{where}: can't read this line: {line!r}")
    for i, q in enumerate(questions, 1):
        label = f"{path.name} question {i} ({q['q'][:50]}...)"
        if len(q["o"]) < 3 or not q["a"] or not q["w"]:
            raise SystemExit(f"{label}: needs 3+ options, a * answer and a > explanation")
        if len(set(q["o"])) != len(q["o"]):
            raise SystemExit(f"{label}: duplicate options")
        m = re.search(r"\(Choose (two|three)\.\)", q["q"])
        expected = {"two": 2, "three": 3}[m.group(1)] if m else 1
        if len(q["a"]) != expected:
            raise SystemExit(f"{label}: has {len(q['a'])} answers but the stem asks for {expected}")
    meta["questions"], meta["cases"] = questions, cases
    return meta


def load_exams() -> list[dict]:
    return [parse_exam(p) for p in sorted((CONTENT / "exams").glob("*.md"))]


def mixed_quiz(lessons) -> dict:
    questions = []
    for x in lessons:
        for block in QUIZ_RE.findall(x["body"]):
            for q in parse_quiz(block):
                questions.append({"d": f"d{x['d']['id']}", "q": q["q"], "o": q["options"], "a": [q["answer"]],
                                  "w": q["why"] + f" (Lesson {x['lesson']})", "c": None, "t": [f"D{x['d']['id']}"]})
    return {"id": "mixed", "code": "Quick quiz", "title": "Quick quiz from the lessons",
            "summary": f"25 random questions from the {len(questions)} lesson quizzes, with results by day. About 30 minutes.",
            "minutes": 30, "pass": 75, "after_day": 1, "vendor": "both", "sample": 25,
            "domains": {f"d{d['id']}": f"Day {d['id']}: {d['name']}" for d in DAYS}, "questions": questions, "cases": []}


def exam_json(e: dict) -> str:
    data = {
        "id": e["id"], "code": e["code"], "minutes": e["minutes"], "pass": e["pass"], "sample": e.get("sample"),
        "domains": e["domains"], "cases": e["cases"],
        "questions": [{"d": q["d"], "q": inline_md(q["q"]), "o": [inline_md(o) for o in q["o"]], "a": q["a"],
                       "w": inline_md(q["w"]), "c": q["c"], **({"t": q["t"]} if "t" in q else {})} for q in e["questions"]],
    }
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


def exam_facts(e: dict) -> str:
    n = e.get("sample") or len(e["questions"])
    multi = sum(1 for q in e["questions"] if len(q["a"]) > 1)
    facts = [f"{n} questions", f"{e['minutes']} minutes", f"{e['pass']}% to pass"]
    if multi and not e.get("sample"):
        facts.append(f"{multi} choose-two questions")
    return "".join(f"<li>{esc(f)}</li>" for f in facts)


def build_practice(exams: list[dict], mixed: dict):
    rows = []
    for e in exams + [mixed]:
        rows.append(f"""<li class="px"><a href="{e['id']}.html">
  <span class="px-code">{esc(e['code'])}</span>
  <span class="px-title">{esc(e['title'])}</span>
  <span class="px-sum">{esc(e['summary'])}</span>
  <span class="px-when">{'Any time' if e['id'] == 'mixed' else f"Best after day {e['after_day']}"}</span>
  <span class="px-best" data-best="{e['id']}"></span></a></li>""")
    body = f"""<div class="page-head"><h1>Practice exam</h1>
<p class="lede">Scenario questions in the style of a technical screen, across every technology in the job post. Every answer comes with an explanation. Take it in exam mode for a realistic score, or in practice mode to learn as you go.</p></div>
<ol class="px-list">{''.join(rows)}</ol>
<section class="px-history" aria-labelledby="hist-h"><h2 id="hist-h">Your attempts</h2>
<p class="px-empty" data-hist-empty>No attempts yet. Your scores will appear here, saved in this browser.</p>
<div class="table-wrap" data-hist-wrap hidden><table><thead><tr><th scope="col">Date</th><th scope="col">Exam</th><th scope="col">Mode</th><th scope="col">Score</th></tr></thead><tbody data-hist></tbody></table></div></section>
<section class="prose px-tips"><h2>How to use it</h2>
<ul>
<li>Take the quick quiz at the end of each day, filtered to that day. Take the full exam on day 7, then again a day before any interview.</li>
<li>Aim for 80% or more in exam mode. Below that, the results show your weakest area; revisit those lessons and their labs.</li>
<li>Questions and answer options are shuffled on every attempt. If you leave the page, the attempt and its timer pause until you come back.</li>
</ul></section>"""
    yield "practice/index.html", page("Practice exam", body, "../", "practice/index.html",
                                       desc="A timed job-readiness exam and a quick quiz for Python backend work on AWS.")
    for e in exams + [mixed]:
        domains = "".join(
            f"<li><span class=\"dom\">{esc(name)}</span><span class=\"w\">{sum(1 for q in e['questions'] if q['d'] == k)} questions</span></li>"
            for k, name in e["domains"].items()
        ) if not e.get("sample") else ""
        source = ""
        if e.get("sample"):
            opts = "".join(f'<option value="D{d["id"]}">Day {d["id"]}: {esc(d["name"])}</option>' for d in DAYS)
            source = f"""<label class="source"><span>Draw questions from</span><select data-source>
<option value="all">All 7 days</option>{opts}</select></label>"""
        body = f"""<article class="exam-page" data-exam="{e['id']}">
<header class="page-head"><p class="day-where"><a href="index.html">Practice exam</a></p>
<h1><span class="day-n">{esc(e['code'])}</span> {esc(e['title'])}</h1>
<p class="lede">{esc(e['summary'])}</p></header>
<section data-view="intro" class="exam-intro">
  <ul class="exam-facts-list">{exam_facts(e)}</ul>
  <fieldset class="mode"><legend>Choose a mode</legend>
    <label><input type="radio" name="mode" value="exam" checked><span><strong>Exam mode</strong>Timed, with your score and every explanation at the end.</span></label>
    <label><input type="radio" name="mode" value="practice"><span><strong>Practice mode</strong>No timer. Check each answer and read why as you go.</span></label>
  </fieldset>
  {source}
  <div class="intro-actions"><button type="button" class="btn primary" data-start>Start {'the quiz' if e.get('sample') else 'the exam'}</button>
  <button type="button" class="btn quiet" data-resume hidden></button></div>
  <div data-history class="exam-history"></div>
  {f'<details class="dom-mix"><summary>Questions per area</summary><ul class="dom-list">{domains}</ul></details>' if domains else ''}
</section>
<section data-view="run" class="exam-run" hidden>
  <div class="run-bar">
    <span class="pos" data-pos></span>
    <span class="timer" data-timer role="timer" aria-live="off"></span>
    <button type="button" class="chip-btn" data-flag aria-pressed="false">Flag for review</button>
    <button type="button" class="chip-btn" data-map-toggle aria-expanded="false" aria-controls="qmap">Question map</button>
  </div>
  <div class="qmap-wrap" id="qmap" data-map-wrap><div class="qmap" data-map hidden></div></div>
  <p class="map-summary" data-map-summary></p>
  <details class="case" data-case hidden><summary></summary><div class="case-body prose"></div></details>
  <div class="exam-q" data-q></div>
  <p class="feedback" data-feedback tabindex="-1" hidden></p>
  <div class="run-nav">
    <button type="button" class="btn quiet" data-prev>Previous</button>
    <button type="button" class="btn quiet" data-check hidden>Check answer</button>
    <button type="button" class="btn primary" data-next>Next question</button>
  </div>
  <div class="confirm" data-confirm role="alertdialog" aria-labelledby="confirm-h" hidden>
    <h2 id="confirm-h">Submit your answers?</h2><p data-confirm-text></p>
    <div class="intro-actions"><button type="button" class="btn primary" data-submit-now>Submit answers</button>
    <button type="button" class="btn quiet" data-keep-going>Keep going</button></div>
  </div>
  <p class="finish-early"><button type="button" class="linkish" data-finish>Finish and see my score</button></p>
</section>
<section data-view="results" class="exam-results" hidden></section>
</article>
<script type="application/json" id="exam-data">{exam_json(e)}</script>"""
        yield f"practice/{e['id']}.html", page(e["title"], body, "../", "practice/index.html", desc=e["summary"],
                                               scripts='\n<script defer src="../assets/exam.js"></script>')


# ---------------------------------------------------------------- main

def write(rel: str, text: str):
    p = OUT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def main():
    lessons, projects = load_lessons(), load_projects()
    if [p["id"] for p in projects] != [d["project"] for d in DAYS]:
        raise SystemExit("Each day needs one project, in order (site.yaml days[].project vs projects.md)")
    # Clean generated HTML but keep rendered videos and fonts.
    for folder in (OUT, OUT / "lessons", OUT / "projects", OUT / "practice"):
        for p in folder.glob("*.html"):
            p.unlink()
    (OUT / "assets").mkdir(parents=True, exist_ok=True)
    for f in ASSETS_SRC.iterdir():
        if f.is_file():
            shutil.copy2(f, OUT / "assets" / f.name)
    write("index.html", build_index(lessons, projects))
    for x in lessons:
        write(f"lessons/{lesson_href(x['lesson'])}", build_lesson(x, lessons, projects))
    for rel, text in build_projects(projects):
        write(rel, text)
    exams = load_exams()
    mixed = mixed_quiz(lessons)
    for rel, text in build_practice(exams, mixed):
        write(rel, text)
    write("videos.html", build_videos())
    write("skills.html", build_skills(lessons, projects))
    write("reference.html", build_reference())
    write("404.html", build_404())
    write("robots.txt", "User-agent: *\nAllow: /\n")
    nx = ", ".join(f"{e['code']} ({len(e['questions'])} questions)" for e in exams)
    print(f"Built {len(lessons)} lessons, {len(projects)} projects, {len(VIDEOS)} video definitions, "
          f"{len(mixed['questions'])} lesson quiz questions, exams: {nx}, into {OUT}")


if __name__ == "__main__":
    main()
