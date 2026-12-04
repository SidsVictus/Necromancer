# Decisions

The rules this project is built on. Each one says why it exists and what
would have to be true for it to change, so that nobody (person or coding
agent) ends up defending a rule after the evidence has turned against it.

Last reviewed: 2026-12-05.

| # | Decision | Why | Revisit if |
|---|----------|-----|-----------|
| 1 | The Archivist's verdict is binary underneath: eligible (MAINTAINED, COMPLETE) or not (ABANDONED, DEAD, GENERATED). | Everything downstream only asks "may we show this?". The five labels exist to make the model and the labeller say why. | The feed starts treating "finished" differently from "alive" (for example a Finished shelf). Then COMPLETE recall matters on its own. |
| 2 | No age-based rejection. | A finished tool that has not changed in four years is the thing this project exists to find. | Never as a rejection rule. Age is still evidence: the Archivist sees commits per year, releases and issue handling, not one "days since push" number. |
| 3 | No star weight in any ranking. Stars are shown, never used. | Popularity compounds. Ranking by it is the problem being fixed. | A measure relative to the niche (stars against downloads or dependents) proves to find buried projects better than the craft score. Raw stars, never. |
| 4 | Domains are discovered from the data, never a fixed list. | A fixed list goes stale the day a new kind of project appears, and it bakes in whoever wrote the list. | Never back to a fixed list. The method may change: today it is dimension reduction, then HDBSCAN, then automatic naming. |
| 5 | A project is not shown as a daily pick twice within 180 days, and a short day is never padded. | Repeats are how a feed turns into the same forty names. Padding with weaker picks teaches people to stop reading. | The eligible pool is too small to fill six a day for 180 days (needs about 1,100). Then show fewer per day rather than shorten the window. |
| 6 | An LLM error, a timeout or a contradictory answer becomes UNKNOWN. No silent fallback. | A guessed verdict looks exactly like a real one in the database. | Never. |
| 7 | The heuristic only catches the obvious (archived, an explicit deprecation notice, a list of links). Everything else goes to the Archivist. | In September three loose patterns marked live projects DEAD at 95% confidence because their READMEs said "has been moved to". | A rule can be shown to be right on a labelled sample at least 99 times in 100. |
| 8 | Embeddings are local sentence-transformers. | No cost, no rate limit, no key, and the hosted alternative was broken. | A different small local model retrieves better on a set of real queries. The provider stays local either way. |
| 9 | Sampling is stratified by language, star bucket and last-push age. | Changed 2026-12-05. The old sampler sorted by "recently updated", so all 5,040 projects had been pushed in the same five days and no dormant project could be in the corpus. | The strata stop matching what GitHub holds (for example a bucket that is always empty). |
| 10 | GitHub is paced, not rotated across tokens. | The limit is per account, so extra tokens buy nothing and risk the account. | GitHub changes how limits are counted. |
| 11 | One GraphQL query per project. | Measured: it costs one point, where the REST route costs several calls. | The measured cost changes. `necromancer refresh` reports it. |
| 12 | Discovery by REST search, details by GraphQL, then heuristic, then LLM. | Each step is the cheapest one that can do its job. | The corpus passes about 50,000 projects. An LLM call per project stops scaling there: train a small local classifier on the LLM's labels and send it only the uncertain ones. |
| 13 | In the benchmark a failed call (timeout, error, unparseable) counts as wrong. | A model that answers half the time is not 100% accurate on the half it answered. | Never. |
| 14 | Every stored verdict records who made it, with which prompt, and why (`classified_by`, `prompt_version`, `reason`). | Added 2026-12-05. The first 1,809 labels came from three providers under prompts that later changed, and there was no way to tell them apart or re-run some of them. They are marked `legacy`. | Never. |
| 15 | The benchmark's ground truth is labelled by a person, blind to any model's answer. Coding agents do not label it. | A model graded against labels a model wrote measures agreement, not correctness. | Never. |
| 16 | Community labels count only after a second person, who cannot see the first label, lands on the same side. | One person's guess is not evidence, and medals give people a reason to guess. | Abuse shows the rule is too weak (raise the number of looks) or contributions stall because nobody reviews (then review must earn something too). |
| 17 | The code is AGPL-3.0-only. The name, the logo and the collection of projects and labels are not licensed by the repository. | Anyone can run or change the code and must share their changes; nobody gets to copy the collection or pass a fork off as the original. | The project takes outside funding or contributors who need different terms. |
| 18 | The schema is owned by migrations in `alembic/versions`. | A column was once added to the live table by hand, and nothing recorded it. | Never. |
| 19 | Numbers in documents are generated (`necromancer status --write` makes `docs/STATE.md`), not typed. | Every figure that drifted from reality in the old docs was one somebody typed. | Never. |

## Still open

- **Which models the Archivist uses.** Not chosen. Nothing in the code
  assumes one: provider, model and limits come from settings.
- **Whether "no paid APIs" is a principle or a default.** Classifying 5,000
  projects on a small paid model would cost little; the rate-limit handling
  that avoiding it requires is a large share of the code.
- **Whether the pool stays closed.** `NOTICE` says it is not licensed by the
  repository. The contributor terms should be read by a lawyer before the
  contribution page opens.
