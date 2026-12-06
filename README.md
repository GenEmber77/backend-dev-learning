# Seven Days to Python Backend on AWS

A self-hosted learning site for becoming competent, in one focused week, on a platform described like this:

> Platform is primarily built in Python and hosted on AWS, incorporating Flask/FastAPI, Pytest, Mypy, Docker, PostgreSQL, SQS/Kafka, S3, and Terraform.

Live at **http://backend.ortecplus.com** once installed (see below).

- **21 tutorials** over 7 days (3 a day, about 2 hours each), each with worked code, a hands-on lab and a 4-question quiz. Labs run locally in Docker, with an AWS sandbox account on day 6.
- **7 short videos** (80–110 seconds, on-screen captions, no voice-over), one per day, rendered from code in `tools/videos.py`.
- **7 practice projects** that grow one portfolio service, *orderflow*, from a typed Python package into an event-driven system on ECS Fargate, deployed with Terraform and GitHub Actions. Each has acceptance criteria you tick off as you go.
- **Practice exam:** a timed 40-question job-readiness exam across all ten technologies in the post, plus a quick quiz drawn from the 84 lesson questions (filterable by day). Exam mode is timed with results by area; practice mode shows each answer as you go.
- **Skills map** with the job post broken down skill by skill, linked to lessons and projects, and a 36-item "I can…" self-check.
- **Quick reference** of about 90 commands and snippets, one table per tool.
- Progress tracking stays in your browser (back it up from the footer to move between phone and laptop).

| Day | Topic | Lessons | Project |
|---|---|---|---|
| 1 | Python, types and tests | uv and modern Python, Mypy strict, Pytest | Typed, tested domain package |
| 2 | APIs with FastAPI and Flask | FastAPI, async without the traps, Flask | HTTP API with a Flask port |
| 3 | PostgreSQL from Python | Schema, indexes, locking; SQLAlchemy 2.0 and psycopg 3; Alembic and real-DB tests | Persistence, migrations, no double payments |
| 4 | Docker and CI | Images for Python, a Compose stack, config, logs, health and CI | Containers, Compose and GitHub Actions |
| 5 | SQS, Kafka and events | SQS, Kafka, outbox and idempotent consumers | Reliable events and workers |
| 6 | S3 and Terraform on AWS | S3, Terraform fundamentals, deploying to ECS Fargate | Invoices in S3; the service on AWS |
| 7 | Production and the interview | Testing strategy, production readiness, interview practice | Hardening and an interview pack |

Facts that change often were checked in December 2026: the newest Python release (3.15), LocalStack's move to an account-only image in March 2026 (the labs use the open-source moto server instead), the SQS 1 MiB message limit, Kafka share groups (production-ready since 4.2), and Terraform's S3 native state locking (DynamoDB locking is deprecated). Code samples that need only the standard library, Flask, Pydantic, Pytest and Mypy were run with Mypy strict and Pytest, and the SQL was run against PostgreSQL.

## Put it on your Lightsail server

The site runs on the same Lightsail server as Meme Radar and the solution-architect site. It adds its own Caddy site block and never touches theirs.

1. **DNS:** at your DNS provider, add an **A record** for `backend` (so `backend.ortecplus.com`) pointing at the server's static IP, the same IP that `gg.ortecplus.com` uses. Check it with `ping backend.ortecplus.com`. (Any other name works too; pass it to the installer.)
2. **Install:** open the Lightsail console, click **Connect using SSH** on the instance, and paste:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/GenEmber77/backend-dev-learning/main/deploy/install.sh -o bd-install.sh
   sudo bash bd-install.sh backend.ortecplus.com
   ```
3. Open **http://backend.ortecplus.com**.

**Auto-deploy** is on: the server checks GitHub every 2 minutes and goes live with whatever is on `main`. To update by hand: `sudo bash /opt/backend-dev-learning/deploy/update.sh`.

### HTTPS (recommended)

1. In Lightsail → instance → **Networking**, make sure **HTTPS (443)** is open in the IPv4 firewall.
2. Run: `sudo BD_HTTPS=1 bash /opt/backend-dev-learning/deploy/install.sh backend.ortecplus.com`

Caddy gets and renews a free Let's Encrypt certificate for that name only.

### Without GitHub (deployment package)

```bash
bash tools/package.sh                       # on your machine: dist/backend-dev-learning-deploy-<version>.tar.gz
# copy it to the server (Lightsail's browser SSH has an upload button), then:
tar xzf backend-dev-learning-deploy-*.tar.gz
sudo bash backend-dev-learning/deploy/install.sh backend.ortecplus.com
```

Package installs don't auto-deploy; install a newer package the same way to update.

### What the installer changes on the server

| Path | What |
|---|---|
| `/opt/backend-dev-learning` | A shallow git checkout of this repo; Caddy serves `/opt/backend-dev-learning/site` |
| `/etc/caddy/sites.d/backend-dev-learning.caddy` | This site's Caddy block, generated from `deploy/Caddyfile.site` |
| `/etc/caddy/Caddyfile` | `import /etc/caddy/sites.d/*.caddy`, added only if it isn't there already (the sa-training installer adds the same line) |
| `/etc/systemd/system/backend-dev-learning-update.{service,timer}` | Auto-deploy every 2 minutes |

Every Caddy change is validated first. If validation fails, the previous config is put back and Caddy isn't reloaded, so the other sites keep running. If Meme Radar's installer ever rewrites `/etc/caddy/Caddyfile`, this site's updater puts the import line back within 2 minutes.

Logs: `sudo journalctl -u backend-dev-learning-update -n 20` and `sudo journalctl -u caddy -n 50`.

## Repository layout

```
content/
  site.yaml              days, colours, the job post, the skills map
  days/d1-…d7-….md       the 21 lessons (3 per file, each with front matter)
  projects/projects.md   the 7 practice projects
  exams/readiness.md     the 40-question practice exam
  reference.yaml         the quick-reference tables
assets/                  CSS, JavaScript, favicon (copied into site/assets)
tools/
  build.py               builds site/ from content/ (and checks every quiz and exam question)
  videos.py              video scripts (scenes, diagrams, captions)
  render_videos.py       renders site/videos/*.mp4 with Pillow + ffmpeg
  check_links.py         internal link checker
  package.sh             builds the deployment tarball
deploy/                  install.sh, update.sh, Caddy template, systemd units
tests/deploy-test.sh     end-to-end test of the deploy scripts in a sandbox
site/                    the built website (committed, so the server needs no build tools)
```

## Editing content

Lessons are Markdown. Each starts with front matter:

```yaml
---
lesson: 8
day: 3
title: SQLAlchemy 2.0 and psycopg 3
summary: One sentence shown under the title.
time: 2 h
tools: [SQLAlchemy 2.0, psycopg 3]
project: p3
---
```

Quizzes are fenced blocks (one `*` answer and a `>` explanation per question):

````markdown
```quiz
? Question text
- Wrong option
* Correct option
- Wrong option
> Explanation shown after answering.
```
````

The practice exam uses the same markers plus `@area` lines; stems that say "(Choose two.)" must have exactly two `*` answers, and the build checks this.

Then rebuild and check:

```bash
pip install markdown-it-py pyyaml    # once
python3 tools/build.py
python3 tools/check_links.py
```

Commit both `content/` and `site/`. After a push to `main`, the server picks it up within 2 minutes.

### Videos

Video scripts live in `tools/videos.py`. To re-render (needs Pillow and ffmpeg, about a minute for all seven on two cores):

```bash
python3 tools/render_videos.py --stills          # review PNG stills first, in build-stills/
python3 tools/render_videos.py --only v3         # one video
python3 tools/render_videos.py                   # all
python3 tools/build.py                           # embed durations and transcripts
```

## Tests

```bash
bash tests/deploy-test.sh      # 22 checks: install, idempotency, Caddyfile repair, updates, bad-config rollback, HTTPS, package mode
python3 tools/check_links.py
```

CI runs the build, checks that the committed `site/` matches the content, checks links, lints the shell scripts and runs the deploy tests.

## Credits

Fira Sans by Carrois Apostrophe and Mozilla, under the SIL Open Font License (`site/assets/fonts/OFL-FiraSans.txt`). Product and service names belong to their owners; this is an independent study guide.
