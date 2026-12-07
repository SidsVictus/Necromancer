# Necromancer

A search engine for the GitHub projects that deserved better.

Popular projects get shown, and shown projects get more popular. Everything
else sinks: finished tools, careful libraries, projects that do one job well
and were never noticed. Necromancer digs for those. It reads projects with
between 10 and 5,000 stars, decides which are alive or finished (as opposed to
abandoned, dead, or a list of links nobody wrote), and makes them findable by
what they do rather than by what they are called.

Two things come out of it:

- **Search by problem.** Describe what you need. Results are ranked by fit.
  Stars are shown and never used.
- **Six projects a day** you have probably never heard of, with no repeats
  for six months.

Status: work in progress. The corpus is a 5,040-project test sample, the
Archivist's models are not chosen yet, and the site is not deployed.
`docs/STATE.md` has today's numbers, generated from the database.

## How it works

```
GitHub ─ sampler ─ evidence ─ database ─ heuristic ─ Archivist ─ embeddings ─ domains
                                                                      │           │
                                                                    search    craft score ─ daily picks ─ export ─ site
                                                                      └──────────── API ──────────────────────────┘
```

1. **Sampler.** Draws projects from every language × star bucket × last-push
   age, so quiet old projects get in as well as busy ones.
2. **Evidence.** One GraphQL query per project: README, file tree, manifests,
   issue and pull-request counts, releases, commit history.
3. **Heuristic.** Settles only the obvious (archived, explicitly deprecated,
   a link dump).
4. **Archivist.** An LLM reads the evidence and answers: alive, finished,
   abandoned, dead or generated, with a reason and a one-line summary. Every
   verdict records which model and prompt made it. An error is stored as
   unknown, never as a guess.
5. **Embeddings.** Cleaned text, embedded locally with sentence-transformers.
6. **Domains.** Found from the data by clustering and named automatically.
   There is no fixed list.
7. **Craft score.** How well made a project looks: README, licence, tests,
   releases, issue handling. No stars in it.
8. **Daily picks.** Six a day, spread across domains and languages.
9. **Search.** Meaning and keywords together, eligible projects only.

The reasons behind the rules are in `docs/DECISIONS.md`.

## Set up

Python 3.11 or newer.

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows; `source .venv/bin/activate` elsewhere
pip install -e ".[dev,api]"
cp .env.example .env              # add a GitHub token; LLM keys only if you classify
python -m pytest tests/unit -q
```

The database (`data/necromancer.db`) and the vector store (`data/chroma/`) are
created on first use and are not in git.

## Commands

Run `necromancer --help` (or `python -m necromancer.cli --help`) for the full list.

| Step | Command |
|------|---------|
| Draw projects from GitHub | `necromancer fetch --per-cell 10` |
| Fill in evidence for stored projects | `necromancer refresh` |
| See what classifying would do, for nothing | `necromancer classify --dry-run --limit 3` |
| Classify | `necromancer classify --providers <name> --model <name>=<model id>` |
| Embed | `necromancer embed` (`--force` to redo everything) |
| Find and name domains | `necromancer domains build`, then `necromancer domains report` |
| Search from the terminal | `necromancer search "split chinese text into words"` |
| Score, pick and export the site data | `necromancer daily` |
| Numbers, and `docs/STATE.md` | `necromancer status --write` |
| Run the site and the API together | `necromancer serve` then open http://127.0.0.1:8000 |

No model is preset. Name the providers to try and give each a model in `.env`:

```
ARCHIVIST_PROVIDERS=nim,groq
ARCHIVIST_NIM_MODEL=<model id>
ARCHIVIST_GROQ_MODEL=<model id>
```

Any OpenAI-compatible endpoint works; see `src/necromancer/agents/providers.py`.

## The site

`FRONTEND/` is a static site with no build step. Open `FRONTEND/index.html`,
or run `necromancer serve` to get the site with live search behind it.
`necromancer daily` regenerates its data files (`FRONTEND/data/repos.js` and
`pool.js`), the RSS feed and the sitemap. `.github/workflows/pages.yml`
publishes it to GitHub Pages when run by hand.

All of the landing page's wording is in `FRONTEND/index.html`.

## The API

`necromancer serve` answers under `/api`; `/api` lists every endpoint and
`/api/docs` describes them.

```
GET /api/search?q=arbitrary+precision+math&language=Python&limit=10
GET /api/feed                    today's six
GET /api/domains                 the domains found in the data
GET /api/repos/{owner}/{name}    one project, and similar ones
GET /api/stats                   the numbers
```

## Contributions

People can sign in with GitHub, hand in a project with a label, and check each
other's labels; a label counts once a second person who cannot see it agrees.
The backend is built and switched off until an OAuth app and a session secret
are configured (see `.env.example`). The page for it is parked in
`FRONTEND-PARKED/contribute/` and is not linked from the site.
Terms: `docs/CONTRIBUTOR_TERMS.md`.

## The benchmark

The Archivist is measured against 200 projects labelled by a person who cannot
see any model's answer.

```bash
necromancer benchmark status                 # how many are labelled
# label in tests/fixtures/eval_labeling_form.html, then export
necromancer benchmark import-labels <export.json>
necromancer benchmark run --provider <name> --model <model id>
```

The headline is precision and recall on the projects that should be buried,
printed beside what "always say eligible" would score.

## Layout

```
src/necromancer/   the package (commands/ holds one module per command group)
alembic/           database migrations
FRONTEND/          the site
FRONTEND-PARKED/   the contribution page, kept aside for now
tests/             unit tests and the benchmark fixtures
docs/              decisions, state, terms, reports
tools/             one-off checks and report generators
```

## Licence

The code is AGPL-3.0-only (`LICENSE`). The name, the logo and the collection of
projects and labels a running service builds up are not licensed by this
repository (`NOTICE`). To change the code, read `CONTRIBUTING.md`.
