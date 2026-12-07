# Handoff, 2026-12-06

A working note for the model that continues this project. It is not a document for the user
(documents for the user are Word files in `docs/`). Delete it when the jobs below are done.

## Where things stand

- Branch `overnight-build`, last pushed commit `ab9f4c3`. About 60 files changed since, none committed.
  Commit or push only when the user asks.
- Tests: 643 pass with `python -m pytest tests/unit -q -m "not slow" -p no:cacheprovider`.
- Database `data/necromancer.db`: MAINTAINED 1,638, COMPLETE 10, ABANDONED 24, DEAD 1, GENERATED 6, UNKNOWN 3,361.
- Backups: `backups/data-2026-12-05-pre-audit/` (before 113 labels were withdrawn) and
  `backups/data-2026-12-06-pre-refresh/` (the state above). Read nothing else in `backups/`.
- The GitHub token in `.env` is new and works (`benchmark status` said so on 2026-12-06). Never read `.env`.
- Finished on 2026-12-05: the pool audit, the kind rules (`src/necromancer/utils/repo_kind.py`, decision 20),
  Archivist prompt v3 with the hold rule (decisions 21 and 22 in `docs/DECISIONS.md`), the security review
  (nine fixes with tests), the check of the labelling form, the check of the sampler.

## Job 1: how many repos each model can classify in an hour and in a day

The user asked for real hour and day numbers for every suitable model, and the time to 1,000,000 repos from
them. Spending provider quota on this is approved ("there is always a tomorrow").

**Done:** `day1` ran the full 24 hours (2026-12-06 10:20 to 2026-12-07 10:20 local, ended "hours reached").
Final numbers are in the plan under "Archivist models, measured for 24 hours"; the report was given to the user
on 2026-12-07. Job 1 is finished apart from the optional solo Bolt hour below. Earlier attempts are kept in
`data/throughput/day1-first-try`, `day1-second-try`, `smoke`, `smoke2`; ignore them for the numbers.

Found in the first minutes (agent's report and the first `report`):

- Gemini daily caps, in Google's words: Flash-Lite 3.1 is 500 a day; 3.6 Flash and 4 Hydrogen are 20 a day and
  5 a minute, so they are useless for volume. All three were already capped by earlier tests when the run began;
  Google said they lift around 08:00 UTC (13:30 local). The first cap count in the report includes that earlier use.
- Flash-Lite 3.5 cap not hit yet. Both Flash-Lite models start at 10 a minute and climb; the 15 a minute limit is
  not confirmed yet.
- Bolt reached 160 a minute after 3 minutes with no refusals. Laguna drew 429s at about 66 a minute.
- Nemotron 3.5 Super VL gives almost only empty answers: it spends the project's 1024 token output limit on
  thinking. That is the project's setting, not changed. Treat its numbers as a config problem, not a model limit.
- The script does not raise the rate after a minute of mostly bad answers, and gives up on a repo after 4
  timeouts or 5xx (429s retry without limit).

The agent was told to deliver:

- Script: `tools/checks/measure_throughput.py` with `run`, `report` and `selftest`.
- One detached 24 hour run named `day1`, output in `data/throughput/day1/` (git ignores `data/`):
  `minutes.jsonl` (one line per model per minute), `answers.jsonl` (what each model said about each repo),
  `limits.jsonl` (every distinct refusal the providers sent), `run.json` (start time, process id).
- It calls the models directly with the v3 prompt for the 5,040 repos in the database, same order for every
  model. It writes nothing to the database.
- Stop everything: create an empty file `data/throughput/day1/STOP`. Stop some models: put their names, one
  per line, in `data/throughput/day1/STOP_MODELS.txt`.
- Read the numbers: `python tools/checks/measure_throughput.py report --name day1`.

Models in the run (provider=model):

- Answered every probe call: `gemini=gemini-3.5-flash-lite`, `gemini=gemini-3.1-flash-lite`,
  `nim=nvidia/nemotron-3.5-bolt-e4b`, `nim=poolside/laguna-xs-2.1`.
- Answered more than half, included to see whether they hold up: `nim=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`,
  `gemini=gemini-3.6-flash`, `gemini=gemini-4-hydrogen`, `nim=nvidia/nemotron-3-ultra-550b-a55b`,
  `nim=nvidia/nemotron-3.5-super-vl-120b-a12b`.
- Left out: minimax (50 seconds an answer), gemma-4, kimi, and every model that never answered. Groq's key is
  refused (401) and Cerebras wants payment (402); both need the user.

What to do with it:

1. When the agent reports, check that the process is alive and `minutes.jsonl` is growing. If the process died
   (a closed session can take it down), start `run --name day1 --hours 24` again; it resumes.
2. One hour after the launch time, run `report` and give the user the hour table.
3. Stop any second group model that mostly fails, through `STOP_MODELS.txt`.
4. If the NVIDIA models were refused while running side by side, the numbers may be depressed by a shared
   limit. Earlier solo tests suggest limits are per model (Bolt held 300 a minute while Laguna was refused at
   100), but that is not proven. Say so, and re-run the best one alone if it matters.
5. After 24 hours, run `report` again and give the user: repos in an hour, repos in a day, days to 1,000,000,
   per model, with any daily cap the provider named in its own words.
6. The laptop must stay on, plugged in, lid open. The script asks Windows not to sleep on idle, and the report
   flags gaps.

Known from short tests on 2026-12-05 (minutes, not hours): Gemini Flash-Lite 15 a minute per model by Google's
own refusal text, daily cap unknown; Bolt 120 a minute for 4 minutes and 300 a minute for 1 minute, no refusals;
Laguna refused after 92 seconds at 100 a minute. The project's own pacing is lower (Gemini 10, NVIDIA 40 a
minute) and was not changed.

Quality, for the model choice (21 non-projects and 30 real projects read by a coding agent, not the benchmark),
prompt v3 with the hold: junk shown 0 of 21 on both Gemini models, 1 on Laguna and Nano Omni, 2 on Bolt; real
projects turned away 1 or 2 of 30 on Gemini, 0 on the others.

## Progress on 2026-12-06 (Opus session)

- 10:31: Super VL stopped through `STOP_MODELS.txt` (2 usable of 123). Run alive.
- 11:20: hour table given to the user (Bolt 16,614 usable, held at the script's 300 a minute ceiling, never
  refused; Laguna 3,141; Nano Omni 3,119; Ultra 2,713, held by the script's 16 slots; Gemini Flash-Lite 35 and
  33 before the 500 a day cap; 3.6 Flash and 4 Hydrogen about 0). Bolt took 300 a minute with no 429 while the
  others ran, so NVIDIA limits look per model, not shared.
- Still open for job 1: Bolt's and Ultra's real limits are unknown because the script's ceiling and slot count
  held them back. Offer a solo Bolt hour with a higher ceiling after `day1` ends.
- Job 2 step 1 done: draw is 200 of 200, form rebuilt, nothing labelled.
- Job 2 step 2: `refresh --limit 20` left the status counts unchanged (1 point per 10 repos). Full refresh started
  about 10:46; gone repos are left untouched and are retried next time. Log in the session scratchpad.
- Refresh finished: 4,937 refreshed, 81 gone from GitHub, 7 names now another repo, 503 points. Status counts
  unchanged. Eligible 1,648 to 1,642 because 6 MAINTAINED repos are now archived on GitHub (labels kept).
- Refresh copies GitHub's current main language onto each row: 63 rows moved out of the five sampled languages
  (HTML, Shell, Lean, MDX and so on). `fetch` with no `--languages` then plans 26 languages and 416 cells, so it
  was run as `fetch --languages Go,JavaScript,Python,Rust,TypeScript` (80 cells, about 800 repos).
- Fixed `export/state.py`: the fresh push bucket stopped at midnight, so 1,201 rows pushed today were in no
  bucket. Test added in `tests/unit/test_status.py`; 644 pass.
- 12:25: fetch added 800 (200 per push stratum, 80 points). `status --write` and `export site` done. Pool now
  5,840: UNKNOWN 4,161, MAINTAINED 1,638, ABANDONED 24, COMPLETE 10, GENERATED 6, DEAD 1; eligible 1,642.
  Job 2 steps 1 to 4 are done; step 5 (classify) waits for the user's model choice.
- Left for this job: the 24 hour `report` after 2026-12-07 10:20 local, then the day table for the user.
- 15:10: the user now aims at every public GitHub repo (about 395 million), not 1M. Plan v4 (census funnel from
  ecosyste.ms, sieve, fetch, judge, watch) and a version history v1 to v4 were appended to
  `docs/archive/PROJECT_PLAN-2026-09.md` at the user's request. Measured: ecosyste.ms holds 355,588,341 GitHub
  repos (CC BY-SA 4.0 data); GH Archive hour files fell from 125 MB (2024-12) to about 4 MB (2026-12) and the
  hour checked had no push events. GH Archive hour names have no leading zero (`2026-12-05-3`).
  The user thinks Interpreter and Scout are intake stages; in the plan they are search side. Agent count is the
  next decision, after the structure is agreed.
- Later on 2026-12-06 the user adopted v4 (decision 23), set no star floor (decision 24), asked for production
  prices of Bolt and Laguna, and asked to start M1 to M3.
  - Tokens per call, measured (`tools/checks/measure_tokens.py`, 20 real v3 prompts each, `data/throughput/tokens.json`):
    Bolt 2,164 in and 119 out; Laguna 2,149 in and 145 out; no reasoning tokens; 3.5 characters a token.
  - Prices (agent research, spot-checked): Laguna XS 2.1 at OVHcloud AI Endpoints $0.06 in, $0.12 out per million,
    400 requests a minute per project, batch API in beta. Poolside's own API ($0.10 / $0.20) reportedly closed
    2026-10-31. OpenRouter has 0 endpoints for Laguna and 404 for Bolt (checked live). Bolt has no per-token
    seller anywhere; NIM production needs NVIDIA AI Enterprise ($4,500 a GPU a year, or $1 a GPU hour on cloud
    marketplaces plus the instance). Both have open weights under OpenMDW-1.1 (commercial use allowed). Bolt's
    4 GB Q4 build peaks at 3.1 to 5.0 GB of VRAM, so it may run on the user's RTX 3050 6 GB: not tested.
  - M1 done and written into the plan ("Results so far"): no current ecosyste.ms repos dump (newest 2023-08-30);
    the listing API caps at 100 pages of 1,000 sorted by name and times out on recent date filters. GitHub's
    own list implies about 532 million public repos, 27.4% forks; listing it all is 44 days on one account.
  - M2 and M3 done and in the plan (`tools/checks/measure_census.py`, output `data/census_probe/`): 37.2%
    survive every rule, about 198 million; 128 GraphQL points per 10,000 repos; ecosyste.ms knows 55.1% of
    random public repos (99.0% of the pool), median 768 days since it refreshed one. Census source: GitHub's
    own list, after the owner asks GitHub.
  - Decision 25 (owner, 2026-12-06): nothing is paid for. Memory file zero-spend-principle.md.
  - Local Bolt: `tools/local/get_bolt.py` downloaded and checksummed llama.cpp b11459 (CUDA 13.4) and the
    6.18 GB Q4_K_M model into `D:\Launchers\OPENCODE\local-llm` (outside the repo). Provider preset `local`
    (127.0.0.1:8080, no key) added with a test. The permission check refused to let the model start the server
    itself, twice; the owner starts it with `tools\local\start_bolt.cmd` (double-click). Then run
    `python tools/checks/measure_local.py` (200 repos, 4 at a time, verdicts compared with hosted Bolt from
    day1) and report repos an hour, peak GPU memory and agreement. If it runs out of GPU memory, lower -ngl.
  - Emails drafted in chat for the owner to send: ecosyste.ms (support@ecosyste.ms) about a fresh repos dump
    and the licence when used only as a list; GitHub Support about listing every public repo once.
  - Local Bolt measured (results in the plan, `data/throughput/local/` and `local8/`): 4 at once 1,611 repos an
    hour, 8 at once 1,695, 4 with `--swa-full` 1,641 (42% of prompt tokens reused, no real gain); show or
    hide agrees with hosted Bolt 98.0% each time. Writing is the limit (54 tokens a second across 4 slots,
    39 alone). NVIDIA's DFlash drafter made it slower (1,068 an hour at 4, 590 at 1; 25% of guesses kept;
    5.9 GB). `tools/local/bolt_flags.txt` (first line appended to the server's flags by start_bolt.cmd) is
    now empty: plain 4 slots is the setting to use. Ceiling about 40,000 repos a day. Left: shorter bulk-pass
    answers (owner's call), Kaggle once phone-verified, and the local classifier.
  - Kaggle: the owner made a free account; the token is in `~/.kaggle/access_token` (never read it). `pip install
    kaggle` done (2.2.5). `python tools/checks/measure_kaggle.py prepare|push|status|fetch` runs the same 200
    requests on 2 T4s via `tools/kaggle/run_bolt.py` (private dataset siddddark/necromancer-bolt-requests,
    private script necromancer-bolt-speed). Run 1 got no GPU and no internet (account not phone-verified).
    Run 2, after verification: 2,778 repos an hour at 4 per card, 2,955 at 8 per card, show or hide 98 to 99%
    agreement. About 1.8 times the laptop; about 85,000 repos a week on the 30-hour quota. Results in
    `data/throughput/kaggle/kaggle.json`.

## Trial on 2026-12-07: Bolt, a local classifier, and census repos

Testing only, cleared by the owner ("we are not using anything for production"). Hosted Bolt is allowed for
this under NVIDIA's API Trial Terms (internal testing and evaluation, sections 1.2 and 1.4). Its answers may
not go into production or be handed to others (1.2, 4.2), so a classifier for real use must be retrained on
labels from Bolt run locally. Live page: `data/trial/status.html`, written by `tools/checks/trial_status_page.py`
from `data/trial/notes.json` and the logs; the owner watches that page, not the terminal.

- **Bolt on the 4,161 never judged repos:** done in 34 minutes. 3,834 shown, 146 hidden, 181 without a verdict.
  Log `data/trial/classify_4k.log`.
- **Intake** (`tools/checks/trial_intake.py run --hours 12`, from 11:05): census repos (source `census-trial`,
  stratum `census-random`) plus extra sampler cells, hourly. Every added repo is in
  `data/trial/intake/added.jsonl`. Stop with an empty `data/trial/intake/STOP`.
- **Bolt on the new repos:** `data/trial/judge_new_loop.ps1` runs `classify` every 10 minutes for 13 hours.
  Stop with `data/trial/intake/STOP_JUDGING`. First census pass: 3,180 repos, 76% got a verdict, mostly
  Finished; 573 held, 560 of them on "too little written down to judge"; 178 Bolt contradicting itself (nearly
  all "a personal page, and Finished").
- **Trial classifier** (`tools/checks/trial_classifier.py`, built by an agent, scikit-learn on Bolt's labels):
  looks excellent in cross validation, but on repos it never saw it can safely settle only about 1 in 5, all as
  show (the cut that lets at most 5% of Bolt's hides through). Its first version, trained on the speed test
  alone, did worse than "always show" on new repos: every speed test repo had been pushed within days.
  `tools/checks/trial_rounds.py run` grades it on new repos after each Bolt pass, then retrains
  (`data/trial/classifier/rounds.jsonl`, `test_round*.txt`). Stop with `data/trial/classifier/STOP_ROUNDS`.
- **Decision 26, chosen by the owner:** repos with too little written down are stored as NOTHING_TO_READ:
  hidden, no model call, no hold, back in the queue when a fetch finds more written. Code in
  `utils/repo_kind.py` (`too_little_to_judge`), `agents/archivist.py`, `github/store.py`
  (`requeue_if_now_readable`), `commands/corpus.py` (`settle-thin`), `export/shape.py`; tests in
  `tests/unit/test_nothing_to_read.py`.

## Job 2: the rest of the pipeline, in this order

1. `python -m necromancer.cli benchmark draw` fills the 120 empty benchmark slots from GitHub and rebuilds
   `tests/fixtures/eval_labeling_form.html`. Then `benchmark status`. Do not label anything; the user labels.
2. `python -m necromancer.cli refresh --limit 20`, then compare the status counts with the ones above. They
   must not change. Read the cost line it prints, then run `refresh` for the rest. If it stops on a rate limit,
   the same command resumes.
3. `python -m necromancer.cli fetch --dry-run`, then `fetch` (80 cells, 10 repos a cell).
4. `python -m necromancer.cli status --write` and `export site`.
5. `classify` waits for the user's model choice, which waits for job 1. Do not use `--reclassify-legacy`
   without the user saying so.

## Questions still open with the user

- Which model classifies the pool.
- Are data sets, agent skill packs and courses in or out. Today they are in.
- The labelling rubric has no line for personal sites, dotfiles and profile pages; prompt v3 files them under DEAD.
- `FRONTEND-PARKED/contribute/terms.html` and `docs/CONTRIBUTOR_TERMS.md` still say "nothing left that ties
  them to you". The server now keeps a scrambled marker. May need a terms version bump.
- Security items left for a decision: logout only clears the cookie; maintainers matched by login name; a
  short `SESSION_SECRET` is accepted; a maintainer can settle a conflict on their own label; no daily lookup
  budget per person.
- Whether to commit.

## Rules that bite here

The memory index carries the standing rules. The ones most often tripped over:

- No em or en dashes in anything written, project or chat.
- Never read `.env`, `.secrets/` or the key files in `backups/`. Never print a key. The shell's `GITHUB_TOKEN`
  and `gh` login are not for the project's GitHub fetching.
- `FRONTEND/index.html` holds the user's own edits. Change nothing there that the user did not name.
- Agents: Opus at high effort, never run git, only touch files they own.
- Git Bash heredocs mangle backslashes on this machine. Write Python files with the Write tool.
- No deploy, no GitHub Pages, no scheduled tasks, no merge into `main`.
