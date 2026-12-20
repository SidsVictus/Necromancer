# Necromancer

Popular projects get shown, and shown projects get more popular. Everything
else sinks: finished tools, careful libraries, things that do one job well and
never got a single star. Necromancer digs through GitHub for those, reads each
one, decides whether anyone is home, and puts the keepers where people can
find them. Stars are printed. They are never used to rank anything.

Live at **https://necromancer.surge.sh**: a static site with six picks a day
and a search box that runs in your browser.

## Status, 20 December 2026

It is early. Here is what is actually true.

| Part | State |
|------|-------|
| Sweep and star search | Running. Add about 740 repos an hour while the one machine they run on is switched on. |
| Database | About 161,000 repos. Most are not judged yet. |
| Judge | Gemini Decision 2. Judging again every verdict the old judge made (about four days), then the unread pile. |
| Card sentences | Gemma 4 E4B, run locally. The daily picks first, then the rest of the site. |
| Site | Live, with about 5,300 judged keepers. Published again whenever the data changes. |
| Daily picks | Rebuilt every day, two days ahead. |
| Fast filter | A small classifier, retrained on Gemini's verdicts only. It decides nothing yet. |
| Full sweep of all of GitHub | Planned. Waits on GitHub's permission. |

## How it works

```
 Sweep: GitHub's list of every public repo    Star search: GitHub search
 random pages, any star count                 10 to 5,000 stars, language x stars x last push
              |                                          |
 the sieve: fork, mirror, archived, disabled,            |
 empty, no README text, not software                     |
              +---------------------+--------------------+
                                    |
             full fetch (GraphQL): README, file tree, manifests,
             issues, pull requests, releases, commits
             (star-search repos meet the same sieve here)
                                    |
                             SQLite database
                                    |
             rule cards, no model: archived, deprecated, a link dump,
             too little written down to judge
                                    |
             the judge: Gemini Decision 2 picks from fixed answers
              +---------------------+--------------------+
   kept: Alive, Finished      held for a person      buried: Abandoned, Dead, Bot-made
              |
   card sentence: Gemma 4 E4B, on a local GPU
              |
   necromancer daily: score, pick six a day, export  ->  static site on surge.sh
```

**Two ways in.** The sweep (called the census in older notes) reads random pages
of GitHub's own list of public repos, mostly repos with no stars. That is the
point: there is no star floor. The star search (once the sampler) draws evenly by
language, star bucket (10 to 5,000) and last push, so quiet old projects get in.

**Rules first.** Forks, mirrors, archived, disabled or empty repos, repos with no
README or a README with no text, and repos whose name and description alone show
they are not software (a profile page, a website's source) never reach the judge.
The sweep drops them before they are stored; the star search marks them after the
fetch. The fetcher reads a README under any of its usual names (README.rdoc,
README.adoc, ReadMe.md and so on), so a repo is not dropped for our mistake.
Before the judge, more rules settle what a plain fact can: archived, deprecated in
so many words, a generated list of links. Repos with too little written down to
judge are hidden without a model call. Hidden, not condemned: they go back in the
queue when someone writes a README.

## The judge

**Google's Gemini Decision 2**, on the free tier. It does not write; it picks from
fixed answers, what a repo is (a project, a script's output, a catalogue, a
personal page or site, or nothing) and what state it is in, and gives each a
probability. A repo is kept when the chance it is alive or finished is 0.60 or
more, it is a project, and no rule doubts it. Below 0.40 it is buried. Anything in
between waits for a person. A sweep find with fewer than six commits waits too:
too many of those turned out to be coursework.

Every verdict records the model, the prompt and the reason. An error or a
contradiction is stored as not judged. We do not guess. Verdicts made under
NVIDIA's trial terms, and verdicts from before 5 December 2026, never reach the
site (`PUBLIC_HIDDEN_JUDGES` in `src/necromancer/config.py`).

The earlier judge, Nemotron 3.5 Bolt, is retired. Blind checks found it wrong too
often, so every verdict it made is being judged again by Gemini.

**The sentence on each card** is written by **Gemma 4 E4B**, open weights, run
locally through llama.cpp: a note of the facts, four candidate sentences, Gemma
checking its own claims, code checks, up to three rewrites, and the repo's own
cleaned description when nothing passes. In a blind test it beat Bolt's sentences
39 to 10.

## The full sweep, planned

GitHub's own list holds about 532 million public repos, estimated from a random
sample of 10,000. About 92% of them have no stars at all. The free rules above
leave about 198 million, and every one of those needs reading. The sweep already
samples that list at random; reading all of it waits on GitHub's permission. One
model call per repo does not stretch to 198 million, which is why the small
classifier exists: settle the easy ones cheaply, send the judge only the unsure.

## Who pays

Not the owner. No paid APIs, rented GPUs, paid data or paid hosting come out of
the owner's pocket. Everything runs on free tiers, free
data and open-weight models on the owner's own machine. Sponsors, donated
credits and GPU time are welcome, provided the project survives the gift ending.

## Set up

```bash
python -m venv .venv              # Python 3.11 or newer
.venv\Scripts\activate            # Windows; `source .venv/bin/activate` elsewhere
pip install -e ".[dev,api]"
cp .env.example .env              # add a GitHub token; GEMINI_API_KEY only if you judge
python -m pytest tests/unit -q    # no network, no keys, no database needed
```

The database (`data/necromancer.db`) and the vector store (`data/chroma/`) are
created on first use. `data/` is not in git.

## Commands

| Step | Command |
|------|---------|
| Star search: sample repos by language, stars and last push | `necromancer fetch --per-cell 10` (`--dry-run` shows the plan) |
| Fill in evidence for stored repos | `necromancer refresh` |
| See what judging would send, for nothing | `python tools/checks/gemini_judge.py run --queue unread --dry-run` |
| Judge a few unread repos with Gemini | `python tools/checks/gemini_judge.py run --queue unread --limit 50` |
| Write card sentences with Gemma (local GPU) | `python tools/checks/card_writer.py run --picks` |
| Score, build the daily picks, export the site | `necromancer daily` |
| Export the site's data files only | `necromancer export site` |
| Numbers | `necromancer status` |
| Search from the terminal | `necromancer search "split chinese text into words"` |
| Run the site and the API together | `necromancer serve`, then open http://127.0.0.1:8000 |

`necromancer --help` lists the rest. The older free-text judge,
`necromancer classify`, still works with any OpenAI-compatible endpoint
(`src/necromancer/agents/providers.py`). `gemini_judge.py restore --yes` puts
back every verdict Gemini replaced.

The sweep and the star search run in `tools/checks/trial_intake.py`.
`trial_keeper.py` restarts it and the other jobs unless a stop file in
`data/trial/` says no, and `site_autopublish.py` exports and publishes when the
data changed, and runs `necromancer daily` once a day. These scripts are written
for one Windows machine: expect to change paths.

## Left over from the first design

The first version was a search engine over a 5,040-repo sample. These parts
still cover that sample only, and have not been rebuilt for the larger database:

- **Embeddings and domains** (`necromancer embed`, `necromancer domains build`):
  local sentence-transformers, then clusters named automatically. The site's
  domain shelves come from here.
- **Meaning-based search**: `necromancer search` and the API, over embedded
  repos only. The live site's search matches words, in the browser, over every
  judged keeper. It does not read minds.

Also built: contributions (sign in with GitHub, label projects, check other
people's labels), switched off with the page parked in `FRONTEND-PARKED/contribute/`;
and a benchmark of 200 repos for a person to label blind. None labelled yet.
The craft score (`necromancer score`: how well made a repo looks, no stars in it)
did outgrow the sample: `necromancer daily` scores every stored repo, and the
score orders the picks and the search pool.

## Layout

```
src/necromancer/   the package (commands/ holds one module per command group)
alembic/           database migrations
FRONTEND/          the live site: static, no build step
FRONTEND-PARKED/   the contribution page, kept aside
tests/             unit tests and the benchmark fixtures
tools/checks/      the sweep and star search, the judge, the card writer, the jobs
                   that keep them running, and one-off measurements
tools/local/       download and start the retired Bolt judge locally
scripts/           daily.sh and daily.ps1, for whatever scheduler you trust
```

## Licence

The code is AGPL-3.0-only (`LICENSE`). The name, the logo and the collection of
projects and labels a running service builds up are not licensed by this
repository (`NOTICE`). To change the code, read `CONTRIBUTING.md`.
