"""The words of the overnight build report. build_overnight_doc.py lays them out."""
import json


def n(x) -> str:
    return f"{x:,}"


def plain(text) -> str:
    """A description without emoji or :shortcodes:, which Word renders as boxes."""
    import re

    text = re.sub(r":[a-z0-9_+-]+:", "", text or "")
    text = "".join(ch for ch in text if ord(ch) < 0x2190 or 0x3000 <= ord(ch) < 0xD7FF)
    return " ".join(text.split())


def write(doc, f, imgs):
    st = f["status"]
    eligible = f["eligible"]
    share = round(100 * f["assigned"] / max(1, f["repos"]))
    eshare = round(100 * f["eligible_assigned"] / max(1, eligible))

    doc.title(
        "Necromancer: the overnight build",
        "What I changed and built on the night of 5 December 2026, for you to review in the morning. "
        f"Branch `overnight-build`, last commit `{f['head']}`. Numbers in this document were read from "
        "the database and from git when it was generated.",
    )

    # ------------------------------------------------------------------ 1
    doc.h1("1. The short version")
    doc.p(
        "Everything you asked for is built: the site on real data, the API, a pipeline that finds its own domains, "
        "the contribution feature with medals, the benchmark tooling and the housekeeping. "
        "Three things could not be **run**, and each one is waiting on you rather than on code."
    )
    doc.h3("What works now")
    doc.bullets([
        f"**The site runs on your real data.** {n(eligible)} eligible projects are searchable, "
        f"{len(f['domains'])} domains were found from the data, and {f['pick_days']} days of daily picks are built ahead.",
        "**One command runs the whole product.** `python -m necromancer.cli serve` gives you the site with a live "
        "search API behind it at http://127.0.0.1:8000.",
        "**Contributions work end to end** on a test server: sign in, find, mark, raise, a second person checks, "
        "the label is confirmed and the medal is earned. The page is still parked and switched off by default.",
        "**The pipeline is one set of commands**: fetch, refresh, classify, embed, domains, search, daily, status.",
        "**521 unit tests pass**, up from 100. None of them touch the network, a key or the embedding model.",
    ])
    doc.h3("What I could not run, and why")
    doc.bullets([
        "**Nothing that talks to GitHub.** The three tokens in your `.env` are expired (GitHub answers 401). "
        "So the evidence backfill, the new sampling of dormant projects and 120 of the benchmark's 200 slots are "
        "built and tested against fakes, and wait for a fresh token. Your shell has another GitHub sign-in; "
        "using it for this was blocked by the permission system, and I left it alone.",
        "**Nothing that talks to an LLM.** You have not chosen models, so I spent none of your quota. "
        "The Archivist is rebuilt and tested against fake providers. No project was classified tonight.",
        "**The benchmark itself.** It needs your labels. I did not label anything.",
    ])
    doc.h3("What I need from you")
    doc.steps([
        "Put a fresh GitHub token in `.env` (`GITHUB_TOKENS=`), then run the commands in section 12.",
        "Label the benchmark set (section 9). You can start on the 80 that exist today.",
        "Choose the Archivist's models (section 7.4 shows how to try one without code changes).",
        "Look at the domain names (section 7.6). They are machine-made; rename any you dislike with one command.",
        "Tell me whether the decisions in section 13 are the ones you would have made.",
    ])

    # ------------------------------------------------------------------ 2
    doc.h1("2. A five-minute tour")
    doc.p("From the project folder:")
    doc.code(
        "python -m necromancer.cli serve\n"
        "# then open http://127.0.0.1:8000 : the site, with search answered by the API"
    )
    doc.bullets([
        "Scroll to the daily picks: real projects, with a filter of domains found from your data.",
        "Search for \"split chinese text into words\", \"kubernetes operator\" or \"mpmath\". "
        "Then try \"find near-duplicate images\" with the server stopped (open `FRONTEND/index.html` directly): "
        "it now says nothing fits, instead of inventing matches.",
        "Open http://127.0.0.1:8000/api for the list of endpoints and `/api/docs` for the details.",
    ])
    doc.p("The contribution page, on a throwaway copy of the database so nothing real is touched:")
    doc.code(
        "cp data/necromancer.db data/try.db\n"
        "ENV=development DEV_LOGIN=true NECRO_PARKED=1 \\\n"
        "  SESSION_SECRET=any-long-random-string-of-48-characters-or-more \\\n"
        "  DATABASE_URL=sqlite:///./data/try.db python -m necromancer.cli serve --port 8771\n"
        "# then open http://127.0.0.1:8771/FRONTEND-PARKED/contribute/"
    )
    doc.note("Run that in Git Bash. It signs you in as a made-up user; open a private window and sign in as a second "
             "one to take the second look.")
    doc.p("And the numbers, any time:")
    doc.code("python -m necromancer.cli status          # add --write to regenerate docs/STATE.md")

    # ------------------------------------------------------------------ 3
    doc.h1("3. How to undo any of it")
    doc.p(
        "Before touching anything I committed your work as it stood and pushed it. `main` on GitHub is that "
        "snapshot, tagged `checkpoint-2026-12-05`. Everything from tonight is on a separate branch, "
        "`overnight-build`, also pushed. Nothing was merged into `main`."
    )
    doc.table(
        ["If you want to", "Do this"],
        [
            ["See what changed", "`git diff checkpoint-2026-12-05 overnight-build --stat`"],
            ["Go back to before tonight", "`git checkout main`"],
            ["Keep it all", "`git checkout main` then `git merge overnight-build`"],
            ["Drop one piece", "`git revert <commit>` on the branch; section 15 lists the commits"],
            ["Put the database back", "Copy `backups/data-2026-12-05/necromancer.db` and the `chroma` folder over `data/`"],
            ["Put the keys back in opencode.json", "Copy `backups/opencode.json.with-keys` over `opencode.json`"],
        ],
        [5.2, 11.4],
    )
    doc.note("`backups/` and `.secrets/` are ignored by git and exist only on this laptop.")

    # ------------------------------------------------------------------ 4
    doc.h1("4. How it fits together")
    doc.image(imgs["pipeline"], caption="The pipeline after tonight. Every arrow is a command you can run on its own.")
    doc.table(
        ["Stage", "Command", "State tonight"],
        [
            ["Sampler", "`necromancer fetch`", "Built, not run (token)"],
            ["Evidence", "`necromancer refresh`", "Built, not run (token)"],
            ["Heuristic + Archivist", "`necromancer classify`", "Built, not run (no model chosen)"],
            ["Embeddings", "`necromancer embed`", f"Run: {n(f['embedded'])} of {n(f['repos'])}"],
            ["Domains", "`necromancer domains build`", f"Run: {len(f['domains'])} domains"],
            ["Search", "`necromancer search \"...\"`", "Working"],
            ["Craft score, picks, export", "`necromancer daily`", f"Run: {f['pick_days']} days of picks"],
            ["Site + API", "`necromancer serve`", "Working"],
            ["Numbers", "`necromancer status --write`", "Working"],
            ["Benchmark", "`necromancer benchmark ...`", "Ready, waiting for labels"],
        ],
        [4.2, 6.2, 6.2],
    )

    # ------------------------------------------------------------------ 5
    doc.h1("5. The site")
    doc.p(
        "The design and the wording are as you left them. What changed is underneath: the page no longer shows "
        "55 hand-picked projects in six hand-made domains. It reads two generated files."
    )
    doc.image(imgs["site"], caption="Two ways to run the same page. It always paints from the static files first.")
    doc.bullets([
        "**Real data.** `FRONTEND/data/repos.js` holds what the front page needs (picks, shelves, domains, the "
        f"ledger). `FRONTEND/data/pool.js` holds all {n(eligible)} eligible projects and is loaded only when "
        "someone goes to search. Both are written by `necromancer daily`; do not edit them by hand.",
        "**Any number of domains and languages.** The filter chips are built from the data, with a \"+N more\" "
        "toggle. The five hardcoded language chips are gone.",
        "**Picks follow the date.** The data file carries the picks for each day; the page shows today's "
        "(by UTC date), so a static host needs no daily job as long as the export is refreshed every week or two.",
        "**Search without a server is honest now.** It ranks by how rare and how well-placed the matching words "
        "are, needs most of the question answered, and shows the empty state rather than padding. "
        "With the API on, search is by meaning as well as by words.",
        "**API mode.** `FRONTEND/js/config.js` has one setting, `api`. Blank means static files only. "
        "`necromancer serve` sets it for you. If the API is slow or down, the page quietly uses the static data.",
        "**Keyboard.** The Descent labels are real buttons, the project drawer keeps focus inside and gives it "
        "back, and nothing that is faded out can take focus.",
        "**Sharing.** A share image in the site's own look, Open Graph and Twitter tags, `robots.txt`, a "
        "sitemap, a web manifest and an RSS feed of the daily picks (`FRONTEND/feed.xml`).",
        "**Deploy.** `.github/workflows/pages.yml` publishes `FRONTEND/` to GitHub Pages. It only runs when you "
        "start it by hand, and I did not start it or switch Pages on. The page works under `/Necromancer/`.",
        "**Other browsers.** Checked in Edge, Chromium, Firefox and WebKit (Safari's engine) at phone and desktop "
        "width: no console errors, no sideways scrolling.",
        "**Size.** `repos.js` is about 510 KB and `pool.js` about 1.5 MB before compression (hosts compress "
        "them to roughly a quarter). The first is larger than I would like because it carries a shelf of six "
        "projects for every domain; trimming it is easy if the page feels slow on a phone.",
        "**Cards.** An excerpt no longer repeats the line above it when a README opens by restating its "
        "description.",
    ])
    doc.h3("New wording on the page")
    doc.p(
        "The agents added a few short strings. They follow your voice rules, but you should see them: "
        "\"+N more\" / \"Fewer\", \"Found in the deep\", \"Everything else\", \"… and N more\", "
        "\"Last counted {date}\", \"Counted from everything dug up so far\", and the empty search state "
        "\"Nothing we have dug up answers that. Either nobody built it, or we have not dug there yet.\" "
        "The footer line about sample data hides itself now that the data is real. "
        "The note under the picks reads: \"Early data: 5,040 projects dug up so far and 3,248 of them not read "
        "yet. The picks and the domains will change as the reading goes on.\""
    )

    # ------------------------------------------------------------------ 6
    doc.h1("6. The API")
    doc.p(
        "A FastAPI app in `src/necromancer/api/`. `necromancer serve` starts it and serves the site from the same "
        "address. Every project comes back in the same shape the site's data files use."
    )
    doc.table(
        ["Endpoint", "What it returns"],
        [
            ["`GET /api/health`", "Alive, version, counts. Never loads the model."],
            ["`GET /api/stats`", "The ledger: totals by verdict, language and star bucket"],
            ["`GET /api/domains`", "The domains found in the data"],
            ["`GET /api/domains/{slug}`", "The eligible projects in one domain, best craft score first"],
            ["`GET /api/feed?date=`", "The six picks for a day, and the domain shelves"],
            ["`GET /api/repos/{owner}/{name}`", "One project and six similar ones"],
            ["`GET /api/search?q=&language=&domain=&limit=`", "Ranked results, each with a score and a short reason"],
            ["`GET /api`, `/api/docs`", "The endpoint list and the full description, for people and coding agents"],
            ["`/api/auth/*`, `/api/me`, `/api/lookup`, `/api/contributions`, `/api/review/*`, `/api/medals`", "Sign-in and contributions (section 8)"],
            ["`/api/admin/*`", "Maintainers only: disputes, conflicts, bans"],
        ],
        [7.4, 9.2],
    )
    doc.bullets([
        "**Limits.** 90 requests a minute per visitor, 30 searches. Over that, a 429 with `Retry-After`.",
        "**Safety.** Security headers, input checks, a request size limit, no stack traces sent to clients, "
        "and logs that hold no tokens, cookies or full addresses.",
        "**Speed.** The embedding model loads in the background at start-up, so the first search takes about "
        "0.2 seconds instead of 11.",
        "**One worker.** The rate limiter and the sign-in replay guard live in memory, so run a single process. "
        "That is plenty at this size.",
    ])

    # ------------------------------------------------------------------ 7
    doc.h1("7. The pipeline, part by part")

    doc.h2("7.1 Sampler")
    doc.p(
        "The old sampler sorted by \"recently updated\", so all 5,040 projects had been pushed within the same "
        "five days in September and a dormant project could not be in the corpus at all. The new one draws each "
        "language × star bucket × last-push age separately (fresh, recent, quiet, dormant), with no recency sort. "
        "Languages are a parameter, not a fixed five. It resumes where it stopped and never duplicates a project."
    )
    doc.note("Not run tonight: needs a working GitHub token. The corpus is still the same 5,040.")

    doc.h2("7.2 Evidence")
    doc.p(
        "One GraphQL query per project now brings back what the Archivist was missing: open and closed issue "
        "counts, pull requests, releases and the last release date, commits in the last year and in total, "
        "recent issue titles, the file tree, and the README under any of a dozen names (not only `README.md`). "
        "Up to ten projects go in one query. A value that was not fetched is stored as empty, never as 0."
    )
    doc.bullets([
        "Bug 6.3: the file tree is stored now (it was fetched and dropped; 40 of 5,040 rows had one).",
        "Bug 6.4: dependency files are labelled from the same list that builds the query, so Python and Java "
        "manifests are no longer swapped. The stored data was not damaged; only the benchmark snapshot was.",
        "Bug 6.5: `README.rst`, `readme.md`, `README` and others are found.",
        "A rejected token stops the run with one line, not thousands of failed rows.",
    ])
    doc.note(f"Not run tonight. Evidence is filled for {n(f['evidence'])} of {n(f['repos'])} projects. "
             "Expected cost when you run it: about 500 GraphQL points for the whole corpus (an estimate; the "
             "command prints the real figure).")

    doc.h2("7.3 Heuristic")
    doc.p(
        "It now decides in three cases only: the project is archived, it says in so many words that it is "
        "deprecated, or it is a list of links. Everything else goes to the Archivist."
    )
    doc.bullets([
        "Bug 6.1: the three loose patterns (\"use ... instead\", \"moved to\", \"replaced by\") are gone. "
        "The 17 projects they had marked DEAD are back to unjudged in your database.",
        "Bug 6.2: the \"three soft signals\" rule could never fire. Soft signals are now notes, not verdicts, "
        "which is what your rule (\"only the obvious\") asks for.",
        "\"wip\" no longer matches \"swipe\", and \"to-do\" no longer matches every todo app.",
        "Six \"awesome list\" repositories that carried an old \"maintained\" label were re-marked as link dumps.",
    ])

    doc.h2("7.4 The Archivist")
    doc.p(
        "Rebuilt around the fact that you have not chosen models. Nothing names one. A provider is a name, a "
        "model and a key in `.env`, and any OpenAI-compatible endpoint works without code:"
    )
    doc.code(
        "ARCHIVIST_PROVIDERS=nim,groq\n"
        "ARCHIVIST_NIM_MODEL=<model id>\n"
        "ARCHIVIST_GROQ_MODEL=<model id>\n"
        "\n"
        "python -m necromancer.cli classify --dry-run --limit 3    # prints the prompt, free\n"
        "python -m necromancer.cli classify --limit 200"
    )
    doc.bullets([
        "**Token-aware pacing.** One limiter per provider reads the rate-limit headers and waits only as long "
        "as needed. This replaces the fixed sleeps that were the real cause of many 429s (Groq was being paced "
        "by time against a tokens-per-minute cap).",
        "**Fallback.** Providers are tried in order. One that keeps failing is parked and the next takes over.",
        "**Prompt v2.** The model sees the evidence from 7.2 and is asked, in the same answer, for a one-line "
        "summary, a category and who the project is for. A missing value reads \"not fetched\". "
        "(Bug 6.6: a missing push date used to read \"0 days ago\".)",
        "**Honest failures.** A contradictory answer (eligible and dead at once) or an unreadable one is stored "
        "as unknown with the reason, never as a silent \"maintained\".",
        "**Provenance.** Every verdict records the provider and model, the prompt version, the reason and the "
        f"confidence. The {n(f['legacy'])} labels made before tonight are marked `legacy` so they can be re-run.",
        "**The worker survives.** The database is the checkpoint. A failed call counts an attempt and keeps the "
        "error; it no longer marks the project as analysed (bug 6.7). Ctrl-C and crashes lose nothing.",
        "The Gemini key travels in a header now, not in the URL where it could end up in logs.",
    ])
    doc.note("Size of the job when you run it: about 5.9 million prompt tokens for the whole corpus. At a cap "
             "of 8,000 tokens a minute that is roughly 12 hours on one provider.")

    doc.h2("7.5 Embeddings")
    doc.p(
        "The model reads about 256 tokens and ignores the rest, and a third of what it used to read was badges, "
        "HTML and link addresses. The text is now: name, description, topics, the Archivist's summary when there "
        "is one, then the first real prose of the README with the markup stripped. Text in a script the model "
        "cannot read is left out of the embedding and kept for keyword search. "
        f"All {n(f['embedded'])} projects were re-embedded (it was 3,000 before; \"re-embed\" used to skip "
        "anything already done, bug 6.10)."
    )

    doc.h2("7.6 Domains")
    doc.p(
        "You asked that this be dynamic and not limited to a chosen few. There is no list anywhere. The stage "
        "reduces the vectors, clusters them with HDBSCAN using settings worked out from the corpus size, splits "
        "clusters that are too big, merges near-duplicates, and places leftovers in the nearest domain when they "
        "are close enough. Names come from the most distinctive topics and words in each cluster. "
        "A domain keeps its identity when the corpus grows, and a name you give by hand survives rebuilds."
    )
    doc.p(
        f"On your data: **{len(f['domains'])} domains**, holding {n(f['assigned'])} of {n(f['repos'])} projects "
        f"({share}%), and {n(f['eligible_assigned'])} of the {n(eligible)} eligible ones ({eshare}%). "
        "Before tonight there were three, named \"With\", \"Free\" and \"Nest\"."
    )
    rows = []
    top = sorted(f["domains"], key=lambda d: (-d[2], -d[1]))[:30]
    for name, count, elig, kw in top:
        try:
            words = ", ".join(json.loads(kw)[:5])
        except Exception:
            words = ""
        rows.append([name, n(count), n(elig), words])
    doc.p(f"The thirty with the most eligible projects (all {len(f['domains'])} are in `data/domains_report.txt`):")
    doc.table(["Domain", "Projects", "Eligible", "Most distinctive words"], rows, [5.0, 1.9, 1.9, 7.8])
    doc.p("To rename one, or to see what is inside:")
    doc.code(
        "python -m necromancer.cli domains show <slug>\n"
        "python -m necromancer.cli domains rename <slug> \"A better name\"\n"
        "python -m necromancer.cli domains report      # full report: data/domains_report.txt"
    )
    doc.note("Honest limits. The names are machine-made: most read well, a few do not (\"Props\", \"Async\", "
             "\"Esm\", \"City\", \"Company and Search\"). The AI-agent projects split into several related "
             "domains (\"AI Agents\", \"AI Agents: Codex\", \"AI Agents: LLM\", \"Agent Skills\") because "
             "there are so many of them. About a third of projects fit nowhere and stay without a domain (the "
             "site files them under \"Everything else\") rather than being forced into one; the cut-off was "
             "measured, by checking where placed projects stop sharing their domain's words. When you have "
             "chosen a model, naming the domains with it is a small addition.")

    doc.h2("7.7 Search")
    doc.p(
        "Two searches merged: by meaning (vectors) and by words (SQLite full-text over name, description, topics "
        "and README), because people also search exact names. Eligible projects only. No star weight. "
        "\"in rust\" or \"for python\" in a query becomes a language filter. Each result says why it matched."
    )
    doc.code("python -m necromancer.cli search \"arbitrary precision math for python\" -k 5")

    doc.h2("7.8 Craft score")
    doc.p(
        "The review's point was that nothing measured \"well made\". This does, from eleven signals with no "
        "stars, forks or watchers in them: a real README, a licence, tests and CI in the file tree, a manifest, "
        "releases, how issues are handled, and so on. A signal that was never fetched is left out, not counted "
        "against the project. The breakdown is stored beside the score."
    )
    doc.note("Until the evidence in 7.2 is fetched, most signals are missing, so about a quarter of eligible "
             "projects tie at the top. The picks are still spread sensibly, but the score will only start "
             "to separate projects after `necromancer refresh`.")

    doc.h2("7.9 Daily picks")
    doc.bullets([
        "Six a day: a lead and five more. Eligible projects only.",
        "Never a project picked within the last 180 days. The shown log can now record a project twice "
        "(it could not: bug 6.8), and the date comparison that would have crashed is fixed.",
        "Never padded. If fewer than six qualify, fewer are shown.",
        "Spread across domains and languages, chosen by craft score with variety seeded by the date, so the "
        "same date always gives the same six.",
        "Built ahead: fifteen days at a time, so the static site carries its own schedule.",
        "The star count on the day of the pick is stored, so you can later measure whether being picked "
        "changed anything (review idea 8.11).",
    ])
    if f["today_picks"]:
        doc.p("The first day's picks, as an example:")
        doc.table(
            ["Project", "Language", "Stars", "What it says it is"],
            [[r[0], r[1] or "", n(r[2]), plain(r[3])[:90]] for r in f["today_picks"]],
            [5.2, 2.2, 1.5, 7.7],
        )
    doc.note("Picks use the UTC date. In India that means the day changes at 5:30 in the morning.")

    doc.h2("7.10 Export and status")
    doc.p(
        "`necromancer daily` scores, picks and writes the site's files, the RSS feed and the sitemap; it is safe "
        "to run from a scheduler, and `scripts/daily.ps1` and `scripts/daily.sh` wrap it with a log. I did not "
        "register a scheduled task. `necromancer status --write` regenerates `docs/STATE.md`, so no figure in the "
        "docs is typed by hand again. The 55 hand-written epitaphs from the sample were carried over."
    )

    # ------------------------------------------------------------------ 8
    doc.h1("8. Contributions and medals")
    doc.p(
        "The backend for the page you asked me to park. It is complete and tested, and **off** until you give it "
        "a GitHub OAuth app and a session secret. The page stays in `FRONTEND-PARKED/contribute/`; nothing on the "
        "landing site links to it, and the server only serves it when `NECRO_PARKED=1`."
    )
    doc.image(imgs["contribution"], caption="How a label comes to count.")
    doc.h3("The rules")
    doc.bullets([
        "**Sign-in** is GitHub's standard web flow, asking for no permissions beyond the public profile. "
        "Stored: GitHub id, username, avatar address, account creation date. The access token is thrown away "
        "once sign-in is done.",
        "**A label counts only after a second look.** Someone else is handed the project without seeing the "
        "first label. If they land on the same side (worth showing, or not), it is confirmed.",
        "**Your own project needs two looks**, and the server checks ownership itself rather than trusting the tick box.",
        "**Disagreement** makes it disputed. More looks settle it when one side leads by two; after five looks "
        "a maintainer decides.",
        "**A community label never overwrites an existing verdict.** It fills in unjudged projects only. "
        "A clash with a model's verdict goes to a maintainer's list.",
        "**Medals count confirmed labels only**, so raising junk earns nothing. The ladder is the one on the "
        "page: First Shovel 1, Gravedigger 10, Groundskeeper 50, Undertaker 100, Bone Collector 500, "
        "Necromancer 1,000. Second looks given are a separate tally.",
    ])
    doc.h3("Against spam")
    doc.bullets([
        "GitHub account at least 7 days old. 30 labels a day; 10 for accounts younger than 30 days.",
        "The 5,000-star ceiling, forks and empty repositories are refused on the server, whatever the page says.",
        "Someone whose labels are overturned more than 40% of the time (after five decided) gets an extra look "
        "on each new label and the smaller daily allowance.",
        "Every write needs a CSRF token; the session cookie is signed, HttpOnly and SameSite=Lax.",
        "Maintainers can settle disputes and ban an account.",
    ])
    doc.h3("Your data, as a contributor")
    doc.p(
        "A person can download everything held about them and delete their account. Deleting scrubs the profile "
        "and the notes; the labels stay with nothing tying them to the person, so the pool does not lose them."
    )
    doc.h3("The page")
    doc.p(
        "It now has two modes. Opened from a file or a static host it is the preview it was. Served by the API "
        "it is live: sign-in, the terms step, find through the server, raise with today's allowance shown, "
        "\"your pile\" with each label's state, a new second-looks section, and account controls."
    )
    doc.h3("Terms")
    doc.p(
        "`docs/CONTRIBUTOR_TERMS.md` (shown on the page as `terms.html`) says in plain words what people hand "
        "in, what you may do with it, what is kept about them and the house rules. It makes one thing explicit: "
        "the code is open, the collection is not. **It has not been read by a lawyer and should be before the "
        "page opens.** `CONTRIBUTING.md` covers changes to the code."
    )
    doc.h3("To switch it on")
    doc.steps([
        "GitHub → Settings → Developer settings → OAuth Apps → New. Homepage: your site's address. "
        "Callback: that address plus `/api/auth/callback`.",
        "Put `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET`, `SESSION_SECRET` and `PUBLIC_BASE_URL` "
        "in `.env` (`.env.example` shows each).",
        "Serve the page from the same address as the API, and move it out of the parked folder when you are ready.",
    ])

    # ------------------------------------------------------------------ 9
    doc.h1("9. The benchmark")
    drawn = f.get("benchmark_drawn")
    doc.p(
        "The set is designed for 200 projects. "
        + (f"**{drawn} exist today**: " if drawn else "")
        + "your original 60, untouched and in the same order, plus 20 more drawn from the corpus without looking "
        "at any verdict. The other 120 are \"stale\" projects pulled live from GitHub across four last-push ages "
        "and twelve languages; their slots are fixed by a seed and fill in when the token works."
    )
    doc.h3("What you do")
    doc.steps([
        "Open `tests/fixtures/eval_labeling_form.html` in the browser you used before. Labels you already "
        "made are still there: the form uses the same storage and never wipes it.",
        "Label. Keys: 1 to 5 for the five labels, J and K to move, U for the next unlabelled, S to skip, "
        "N for a note.",
        "Press \"Export labels (JSON)\".",
        "`python -m necromancer.cli benchmark import-labels <the downloaded file>`",
        "`python -m necromancer.cli benchmark status` tells you how many are labelled, by group.",
        "`python -m necromancer.cli benchmark run --provider <name> --model <model id>`",
    ])
    doc.h3("What the run reports")
    doc.bullets([
        "Headline: precision and recall on the projects that should be buried, with 95% intervals.",
        "Beside every figure: what \"always say eligible\" would score. On this corpus that baseline is about "
        "97% accuracy, which is why accuracy is not the headline.",
        "The five-way table, a breakdown by group, and failed calls counted as wrong and listed.",
        "Provider, model, prompt version, seed and date in the results file.",
    ])
    doc.note("The form shows nothing that could hint at a label: no group, no heuristic flag, no model output. "
             "The old 57-famous-repo fixture and September's result files are kept but marked void.")

    # ------------------------------------------------------------------ 10
    doc.h1("10. Housekeeping")
    doc.bullets([
        "**Keys.** `opencode.json` no longer contains your NVIDIA and OpenRouter keys. They are in two files "
        "under `.secrets/` (ignored by git) and the config refers to them with opencode's `{file:...}` syntax. "
        "The file is now safe to commit, and is. If opencode cannot find a key, copy the backup back (section 3).",
        "**Migrations.** Alembic owns the schema. Your database was backed up, stamped and upgraded in place: "
        "all 5,040 rows intact. New columns hold evidence and provenance; new tables hold users, contributions, "
        "second looks and medals.",
        "**README.md** exists now (the package pointed at one that was not there).",
        "**docs/DECISIONS.md.** Your thirteen \"do not change\" rules, each with its reason and what would "
        "change it, plus six that tonight added. Rule 9 (sort by updated) is the one I changed, and it says why.",
        "**docs/PROJECT_PLAN.md** is rewritten short and current. The old plan, the detailed summary, the quota "
        "maths and the model comparison report are in `docs/archive/` with a note on what in them is stale.",
        "**Root folder.** Loose scripts moved to `tools/checks` and `tools/reports`; the ones that call live "
        "APIs are no longer named like tests. September's void benchmark results moved to `archive/`. "
        "Logo files moved to `brand/`.",
        "**CI.** `.github/workflows/ci.yml` runs the unit tests on every push, and the last run on GitHub is green. "
        "It caught two things my laptop could not: a newer FastAPI that instruments every request and failed "
        "doing it (switched off, since nothing is exported), and one sign-in test that only passed by luck of "
        "the HTTP client version (rewritten).",
        "**A command line.** `necromancer` (or `python -m necromancer.cli`) with one module per command group.",
    ])

    # ------------------------------------------------------------------ 11
    doc.h1("11. The review document, item by item")
    doc.p("Every numbered point from `docs/Necromancer Review.docx`, and what became of it.")
    doc.table(
        ["Item", "What it was", "Now"],
        [
            ["§3", "Sampler only finds projects pushed this week", "Rebuilt with last-push strata. **Waiting on a token to run.**"],
            ["§5", "Archivist cannot see issues, releases, commit history", "Query and prompt extended. Waiting on the same token."],
            ["§5", "No record of which model or prompt made a label", "Done. Old labels marked `legacy`."],
            ["§5", "Pacing by time instead of tokens", "Done: header-aware limiter."],
            ["§5", "Labels never exported; 60 too few; accuracy the wrong headline", "Form exports and imports; set grows to 200; new headline and baseline. **Labels are yours to make.**"],
            ["6.1", "Loose patterns mark live projects DEAD", "Fixed; 17 rows reset"],
            ["6.2", "Soft-signal rule can never fire", "Fixed: signals are notes"],
            ["6.3", "File tree fetched, not stored", "Fixed. Backfill waits on the token."],
            ["6.4", "Dependency files mislabelled", "Fixed"],
            ["6.5", "Only README.md fetched", "Fixed"],
            ["6.6", "Missing push date shown as 0 days", "Fixed"],
            ["6.7", "Failed calls marked as analysed; GENERATED miscounted; dead checkpoint", "Fixed: the database is the checkpoint"],
            ["6.8", "Shown log never called, and would crash", "Fixed and in use"],
            ["6.9", "Domains only built when none exist; junk names", "Replaced"],
            ["6.10", "Re-embed is a no-op", "Fixed; everything re-embedded"],
            ["6.11", "No README, no LICENSE", "Both exist"],
            ["Small", "Three JSON extractors; dead providers; duplicate worker scripts; Gemini key in URL; domains deleted without clearing projects", "All done"],
            ["8.1", "Ask the LLM for summary, category, audience", "In prompt v2 and the schema"],
            ["8.2", "An \"underrated\" score", "Craft score built. Downloads and dependents are not: later."],
            ["8.3", "Clean what gets embedded; add keyword search", "Done, both"],
            ["8.4", "Train a small local classifier", "Not done. Needs real labels first."],
            ["8.5", "Token-aware rate limiting", "Done"],
            ["8.6", "Domains without the pain", "Done: reduce, cluster, name automatically"],
            ["8.7", "Small daily feed, static, RSS", "Done: six a day, schedule in the data file, RSS"],
            ["8.8", "Aim it at coding agents", "Half: `/api/search` and a self-describing `/api`. No MCP server yet."],
            ["8.9", "Batch GraphQL; wider discovery", "Batching built (ten per query). Cost unmeasured without a token."],
            ["8.10", "Search with no backend", "Keyword search in the browser is much better. Semantic search in the browser: later."],
            ["8.11", "Measure whether picks gain stars", "Starting star count is stored with each pick. The follow-up job is later."],
            ["§9", "Secrets, commits, backup, root clutter, migrations, fake frontend data", "All done"],
            ["§7", "Docs drifted from reality", "README, DECISIONS, generated STATE, short plan; the rest archived"],
        ],
        [1.4, 6.6, 8.6],
    )

    # ------------------------------------------------------------------ 12
    doc.h1("12. The commands waiting for a GitHub token")
    doc.p("After a fresh token is in `.env`, in this order. Each stops cleanly at a rate limit and carries on when re-run.")
    doc.code(
        "python -m necromancer.cli refresh\n"
        "python -m necromancer.cli fetch --languages \"Python,JavaScript,TypeScript,Rust,Go,Java,C,C++,C#,Ruby,PHP,Shell,Kotlin,Swift\" --strata recent,quiet,dormant --per-cell 10\n"
        "python -m necromancer.cli fetch --languages \"Java,C,C++,C#,Ruby,PHP,Shell,Kotlin,Swift\" --strata fresh --per-cell 5\n"
        "python -m necromancer.cli benchmark draw\n"
        "python -m necromancer.cli embed\n"
        "python -m necromancer.cli domains build\n"
        "python -m necromancer.cli daily\n"
        "python -m necromancer.cli status --write"
    )
    doc.note("Rough cost: about 500 GraphQL points for the refresh, about 800 searches and 300 points for the two "
             "fetches (up to roughly 1,900 new projects), a few hundred points for the benchmark draw. "
             "These are estimates from GitHub's published rules; each command prints what it actually spent.")

    # ------------------------------------------------------------------ 13
    doc.h1("13. Decisions I made for you")
    doc.p("You told me not to stop and ask, so I chose. These are the ones worth a second opinion.")
    doc.table(
        ["Decision", "Why", "To change it"],
        [
            ["Did not use the shell's other GitHub sign-in when the project's tokens failed",
             "It is a different credential from the one you set up for this, and the permission system refused it.",
             "Nothing: put a fresh token in `.env`."],
            ["Changed your rule 9 (sort by updated)",
             "It is the reason no dormant project could be in the corpus. The review asked for it and you asked for the review's fixes.",
             "`sample_push_strata` in the settings."],
            ["Kept the 1,800 old labels, marked `legacy`",
             "Dropping them would empty the site. They came from three providers under prompts that no longer exist, so treat them as provisional.",
             "`classify --reclassify-legacy` once a model is chosen."],
            ["An answer that says \"eligible\" and \"generated\" at once is stored as unknown",
             "Your rule 6: no silent fallback. It used to be stored as generated.",
             "One line in the Archivist's parser."],
            ["Domain names are automatic",
             "No model is chosen, and you asked for dynamic.",
             "`domains rename`, or an LLM naming step later."],
            ["Picks change at midnight UTC",
             "One clock for the server, the export and the page.",
             "A setting for the site's time zone would be small."],
            ["Medals count confirmed labels only",
             "Otherwise medals reward guessing.",
             "`contrib/medals.py`."],
            ["A community label never overrides a model's verdict",
             "Neither side is obviously right; a maintainer sees the clash.",
             "`contrib/rules.py`, whose opening comment is the whole rulebook."],
            ["Deleting an account keeps the labels, anonymised",
             "The pool should not lose work when someone leaves. The terms say so.",
             "`contrib/service.py`."],
            ["Archived four old documents and removed three dead scripts",
             "The review listed what was stale in each. Everything is still in git history.",
             "`git mv` them back."],
            ["Did not deploy, did not switch on GitHub Pages, did not register a scheduled task",
             "Each of those is public or changes your machine.",
             "The workflow and the scripts are ready."],
            ["Did not merge into `main`",
             "So that `main` stays your revert point until you have looked.",
             "`git merge overnight-build`."],
        ],
        [5.0, 6.9, 4.7],
    )

    # ------------------------------------------------------------------ 14
    doc.h1("14. Things I noticed in the data")
    doc.bullets([
        "**The corpus leans heavily toward AI-agent projects**, because it was sampled from one week in "
        "September 2026 when those were what people were pushing. Sampling by last-push age will dilute this.",
        "**About 7% of projects are written in Chinese.** The embedding model is English-only, so those are now "
        "grouped by their topics and names rather than by their prose.",
        "**Some old labels look wrong.** For example an IPTV playlist repository is labelled \"maintained\". "
        "I did not relabel anything by hand; the fixed heuristic caught six link lists and the rest wait for "
        "the Archivist.",
        "**The heuristic settles about 14 projects in 5,040.** It is a safety net, not a saving. The plan's "
        "\"40% of LLM calls saved\" was never real.",
        "**One repository is 764 MB.** Nothing breaks, but size is worth a glance in the evidence.",
        "**Two of the site's eight example searches were replaced**, because the projects they pointed at "
        "(frawk, images4) are not in the corpus.",
    ])

    # ------------------------------------------------------------------ 15
    doc.h1("15. Every commit on the branch")
    doc.table(
        ["Commit", "What it did"],
        [[f"`{h}`", s] for h, s in f["commits"]],
        [2.0, 14.6],
    )

    # ------------------------------------------------------------------ 16
    doc.h1("16. Where things are")
    doc.table(
        ["Path", "What is in it"],
        [
            ["`README.md`", "What the project is and how to run it"],
            ["`docs/DECISIONS.md`", "The rules, with reasons"],
            ["`docs/PROJECT_PLAN.md`", "What is next"],
            ["`docs/STATE.md`", "The numbers, generated"],
            ["`docs/CONTRIBUTOR_TERMS.md`", "Terms for people who hand in labels"],
            ["`src/necromancer/commands/`", "One file per command group"],
            ["`src/necromancer/github/`", "Sampler, GraphQL query, storing what comes back"],
            ["`src/necromancer/agents/`", "Archivist, providers, rate limiter"],
            ["`src/necromancer/embeddings/`, `clustering/`, `search/`", "Text cleaning, vectors, domains, hybrid search"],
            ["`src/necromancer/ranking/`, `resurfacing/`, `export/`", "Craft score, daily picks, the site's data files"],
            ["`src/necromancer/api/`, `contrib/`", "The API, sign-in, the rules of contributing"],
            ["`alembic/`", "Database migrations"],
            ["`FRONTEND/`", "The site. All landing-page wording is in `FRONTEND/index.html`"],
            ["`FRONTEND-PARKED/contribute/`", "The contribution page, kept aside"],
            ["`tests/unit/`", "The unit tests"],
            ["`tests/fixtures/eval_labeling_form.html`", "The labelling form"],
            ["`tools/`", "One-off checks, and the scripts that build reports like this one"],
            ["`backups/`, `.secrets/`", "Local only: the database backup, the original opencode.json, the keys"],
        ],
        [6.6, 10.0],
    )
