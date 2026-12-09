# Contributing

Thanks for your interest. This repository is a deployment recipe (see
`README.md`); keep changes small, focused, and behavior-preserving.

## Setup

Prerequisites: Python 3.12, Node 20, and git (`gitleaks` is optional
locally — CI installs it).

You do not need to create virtualenvs by hand: `bash scripts/check.sh`
creates per-service venvs (`panel/.venv`, `bridge/.venv`, both
gitignored) and installs the test dependencies — `pytest` is installed
explicitly for `panel/` (which has no `requirements-dev.txt`), and
`bridge/requirements-dev.txt` is used for `bridge/`.

## Run the checks

Before pushing, run the canonical validation from the repository root:

```sh
bash scripts/check.sh
```

That single script — compileall, pytest for `panel`/`bridge`, a
per-file `node --check` loop, gitleaks when available, and
`git diff --check` — is the source of truth. GitHub CI is intentionally not
included; run it locally (a separate Railway-hosted CI/CD project is the
intended runner).
See [docs/validation.md](docs/validation.md) for what each step does
and for its scope (legacy components keep their own suites). Please
link there instead of copying a diverging variant of the commands.

## Ground rules

1. Work on a branch/worktree; one owner per file at a time; one concern
   per change (see also the pull-request notes below).
2. Never commit secrets, tokens, personal ids, e-mails, live hostnames,
   absolute operator paths, or business/personal vault material. Use
   placeholders in `.env.example` and generic defaults in code
   (`BOT_NAME`, `BOT_FRONT`, `BOT_PERSONA_FILE`, ...); legacy env
   aliases stay working so branded deployments keep working via env
   overrides.
3. Do not hand-edit generated files (for example the generated vault /
   graph files under `docs/vault/`); regenerate them with the tooling
   that owns them.
4. Do not deploy, rewrite history, or publish a scrubbed tree without
   an explicit maintainer decision.

## Pull requests

- Keep the diff minimal: the smallest change that fully solves the
  issue, no speculative abstraction or unrelated refactors.
- Run `bash scripts/check.sh` and mention what you ran (and anything
  you could not run) in the pull-request description.
- Do not include secrets, personal data, or absolute local paths in
  code, docs, commits, or the pull-request text — names and
  placeholders only.
