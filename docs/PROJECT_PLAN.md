# Project plan

Rewritten 2026-12-05. This file says what is built, what is waiting, and what
comes next. It holds no figures on purpose: the numbers are in `docs/STATE.md`,
which `necromancer status --write` generates from the database. The reasons
behind the rules are in `docs/DECISIONS.md`. The September plan is in
`docs/archive/`.

## Where it stands

| Part | State |
|------|-------|
| Sampler (language × stars × last push) | Built and tested against fakes. Not yet run: the GitHub tokens in `.env` have expired. |
| Evidence fetch (issues, releases, commits, file tree, README variants) | Built and tested against fakes. Not yet run, same reason. |
| Heuristic | Fixed. Settles only archived, explicitly deprecated and link-dump projects. |
| Archivist (any provider, token-aware pacing, fallback, prompt v2, provenance) | Built and tested against fakes. Not run: no model has been chosen. |
| Embeddings (cleaned text, local model) | Done on the whole corpus. |
| Domains (found from the data, named automatically) | Done on the whole corpus. Names are machine-made and some are clumsy. |
| Search (meaning + keywords, eligible only) | Working, in the terminal, the API and the site. |
| Craft score | Working, but most projects score alike until the evidence is fetched. |
| Daily picks (six a day, 180-day rule) | Working. Fifteen days are built ahead. |
| Site | Runs on real data, static or behind the API. Not deployed. |
| API | Working. `necromancer serve` runs it with the site. |
| Contributions, second looks, medals | Backend built and tested. Switched off until an OAuth app and a session secret exist. The page is parked. |
| Benchmark | 80 of 200 projects drawn. The form and the harness are ready. No labels imported yet. |
| Migrations, tests, CI | In place. |

## Waiting on a decision or an action

1. **A fresh GitHub token** in `.env`. Then, in this order:

   ```bash
   necromancer refresh
   necromancer fetch --languages "Python,JavaScript,TypeScript,Rust,Go,Java,C,C++,C#,Ruby,PHP,Shell,Kotlin,Swift" --strata recent,quiet,dormant --per-cell 10
   necromancer fetch --languages "Java,C,C++,C#,Ruby,PHP,Shell,Kotlin,Swift" --strata fresh --per-cell 5
   necromancer benchmark draw
   ```

   Each one stops cleanly at a rate limit and carries on when re-run.
2. **Label the benchmark set.** Only a person can. Open
   `tests/fixtures/eval_labeling_form.html`, label, export, then
   `necromancer benchmark import-labels <file>`.
3. **Choose the Archivist's models.** Set `ARCHIVIST_PROVIDERS` and a model
   for each, run `necromancer benchmark run` on each candidate, and pick by
   precision and recall on the projects that should be buried.
4. **Decide whether to open contributions**, and have the contributor terms
   read by a lawyer first.
5. **Decide where the site lives.** The GitHub Pages workflow is ready and
   only runs when started by hand.

## Next, in order

1. Refresh the evidence and sample the older push strata (needs the token).
   This is the step that puts dormant projects in the corpus at all.
2. Label the 200 and benchmark the candidate models.
3. Classify the corpus with the chosen model, old labels included
   (`necromancer classify --reclassify-legacy`): the 1,800 existing labels
   came from three providers under prompts that no longer exist.
4. Re-run `necromancer embed`, `necromancer domains build` and
   `necromancer daily`. Summaries from the Archivist then feed the
   embeddings, the search snippets and the pick blurbs.
5. Deploy the static site. Run `necromancer daily` on a schedule
   (`scripts/daily.ps1` or `scripts/daily.sh`).
6. Open contributions.

## Later

- Name domains with an LLM once a model is chosen (`necromancer domains
  rename` already keeps a human or model name across rebuilds).
- Signals of use that are not stars: package downloads and dependents
  against star count.
- A small local classifier trained on the Archivist's labels, so the LLM
  only sees the uncertain ones. Needed before the corpus passes about 50,000.
- A tool endpoint for coding agents ("does a finished project for this
  already exist?"). `/api/search` already answers it; an MCP wrapper is small.
- Semantic search in the browser for the static site (the same model runs
  there through transformers.js against a precomputed vector file).
- Record each pick's stars 30 days later and compare with a matched control.
  `daily_feed.stars_at_feature` already stores the starting point.
- Mark projects that have been deleted on GitHub so `refresh` stops asking
  for them.
