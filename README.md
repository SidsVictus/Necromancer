# Necromancer

Good code doesn't die. It gets buried.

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
| Collector | Running. Adds a few hundred repos an hour while the one machine it runs on is switched on. |
| Database | About 150,000 repos. Most are not judged yet. |
| Judge | Paused. Only the collector runs while a new judge is tested. |
| Site | Live, with about 5,000 judged keepers. Automatic publishing is paused too, so the site lags the database. |
| Daily picks | Built ahead by `necromancer daily`, which is not on a schedule yet. When the built days run out, the site keeps showing the last one. |
| Fast filter | A small classifier, in trial. Paused. |
| Census of all of GitHub | Planned. Not started. |

## How it works

```
 GitHub's list of every public repo         GitHub search (the sampler)
 random pages, any star count               language x stars x last push
              |                                          |
 free rules: fork, mirror, archived,                     |
 disabled, empty, no README, not software                |
              +---------------------+--------------------+
                                    |
             full fetch (GraphQL): README, file tree, manifests,
             issues, pull requests, releases, commits
                                    |
                             SQLite database
                                    |
             rules, no model: archived, deprecated, a link dump,
             too little written down to judge
                                    |
             small classifier (planned fast filter, paused)
                                    |
             the judge: one model reads the evidence and answers
              +---------------------+--------------------+
   kept: Alive, Finished                   buried: Abandoned, Dead, Bot-made
              |
   necromancer daily: score, pick six a day, export  ->  static site on surge.sh
```

**Two ways in.** The collector reads random pages of GitHub's own list of public
repos, mostly repos with no stars. That is the point: there is no star floor. It
also runs the older sampler (`necromancer fetch`), which draws evenly by language,
star bucket (10 to 5,000 by default) and last push, so quiet old projects get in.

**Rules first.** From the random pages, forks, mirrors, archived, disabled or
empty repos, repos with no README, and repos whose name and description alone
show they are not software (a profile page, a website's source) are dropped
before they are stored. Before the judge, more rules settle what a plain fact
can: archived, deprecated in so many words, a generated list of links. Repos with
too little written down to judge are hidden without a model call. Hidden, not
condemned: they go back in the queue when someone writes a README.

## The judge

The model first says what a repo is: a project, a script's output, a catalogue,
a personal page or site, or nothing. Only a project can be kept, and when the
rules disagree with a "keep", a person decides. Every verdict records the model,
the prompt and the reason. An error or a contradiction is stored as not judged.
We do not guess.

- **Nemotron 3.5 Bolt E4B**, open weights (OpenMDW-1.1), run locally through
  llama.cpp (`tools/local/`). Every keeper on the site was judged this way.
  Switched off for now.
- **NVIDIA's hosted copy of Bolt** was used for testing only, as NVIDIA's trial
  terms require. Its verdicts never reach the site (`PUBLIC_HIDDEN_JUDGES` in
  `src/necromancer/config.py`). Neither do verdicts from before 5 December 2026,
  because nobody recorded which model made them.
- **Google's Gemini Decision 2**, free tier, is on trial against a fixed exam of
  3,000 repos. It does not write; it picks from fixed answers (kind and status)
  and gives each a probability. Nothing it says is stored or shown yet.

## The census, planned

GitHub's own list holds about 532 million public repos, estimated from a random
sample of 10,000. About 92% of them have no stars at all. The free rules above
leave about 198 million, and every one of those needs reading. The collector
already samples that list at random. Reading all of it has not started. One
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
cp .env.example .env              # add a GitHub token; model keys only if you judge
python -m pytest tests/unit -q    # no network, no keys, no database needed
```

The database (`data/necromancer.db`) and the vector store (`data/chroma/`) are
created on first use. `data/` is not in git.

## Commands

| Step | Command |
|------|---------|
| Sample repos by language, stars and last push | `necromancer fetch --per-cell 10` (`--dry-run` shows the plan) |
| Fill in evidence for stored repos | `necromancer refresh` |
| See what judging would send, for nothing | `necromancer classify --dry-run --limit 3` |
| Judge with a local Bolt server | `necromancer classify --providers local --model nemotron-bolt --concurrency 4` |
| Score, build the daily picks, export the site | `necromancer daily` |
| Export the site's data files only | `necromancer export site` |
| Numbers | `necromancer status` |
| Search from the terminal | `necromancer search "split chinese text into words"` |
| Run the site and the API together | `necromancer serve`, then open http://127.0.0.1:8000 |

`necromancer --help` lists the rest. No judge model is preset, and any
OpenAI-compatible endpoint works (`src/necromancer/agents/providers.py`).

The collector is `tools/checks/trial_intake.py`. `trial_keeper.py` restarts it
and the other trial jobs unless a stop file in `data/trial/` says no, and
`site_autopublish.py` exports and publishes when the data changed. All three are
written for one Windows machine: expect to change paths.

## Left over from the first design

The first version was a search engine over a 5,040-repo sample. These parts
still run on that sample only, and have not been rebuilt for the larger database:

- **Embeddings and domains** (`necromancer embed`, `necromancer domains build`):
  local sentence-transformers, then clusters named automatically. The site's
  domain shelves come from here.
- **Craft score** (`necromancer score`): how well made a repo looks, no stars in
  it. It orders the picks and the search pool.
- **Meaning-based search**: `necromancer search` and the API, over embedded
  repos only. The live site's search matches words, in the browser, over every
  judged keeper. It does not read minds.

Also built: contributions (sign in with GitHub, label projects, check other
people's labels), switched off with the page parked in `FRONTEND-PARKED/contribute/`;
and a benchmark of 200 repos for a person to label blind. None labelled yet.

## Layout

```
src/necromancer/   the package (commands/ holds one module per command group)
alembic/           database migrations
FRONTEND/          the live site: static, no build step
FRONTEND-PARKED/   the contribution page, kept aside
tests/             unit tests and the benchmark fixtures
tools/checks/      the collector, the trial jobs and one-off measurements
tools/local/       download and start Bolt locally (Windows, NVIDIA GPU)
scripts/           daily.sh and daily.ps1, for whatever scheduler you trust
```

## Licence

The code is AGPL-3.0-only (`LICENSE`). The name, the logo and the collection of
projects and labels a running service builds up are not licensed by this
repository (`NOTICE`). To change the code, read `CONTRIBUTING.md`.
