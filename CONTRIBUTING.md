# Contributing to the code

Thanks for looking. This file is about changing the code. Handing in projects
and labels through the site is covered by `docs/CONTRIBUTOR_TERMS.md`.

## Licence

Necromancer's code is licensed under AGPL-3.0-only (see `LICENSE`). By opening
a pull request you agree that your change is licensed the same way. The name,
the logo and the collection of projects are not part of that licence (see
`NOTICE`).

## Setting up

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows; use `source .venv/bin/activate` elsewhere
pip install -e ".[dev,api]"
cp .env.example .env            # then fill in a GitHub token
python -m pytest tests/unit -q
```

The unit tests need no network, no API keys and no database of your own.

## Ground rules

- Read `docs/DECISIONS.md` first. Some choices look odd until you know the
  reason, and each one says what would change it.
- One change per pull request, with a test that would have failed before it.
- The schema is owned by the migrations in `alembic/versions`. If you change
  `src/necromancer/db/models.py`, add a migration.
- Nothing may rank by stars. That is the whole point of the project.
- Never commit a key. `.env`, `.secrets/` and `data/` are ignored for a reason.
- Do not paste in code you cannot license under the AGPL.

## Reporting a problem

Open an issue with what you ran, what you expected and what happened:
https://github.com/SidsVictus/Necromancer/issues

For a security problem, please do not open a public issue. Use GitHub's
private "Report a vulnerability" button on the repository's Security tab.
