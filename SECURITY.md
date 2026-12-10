# Security policy

## Reporting a vulnerability

Please report suspected vulnerabilities privately through GitHub:
use **Security → Report a vulnerability** on this repository (private
vulnerability reporting), or contact the repository owner through their
GitHub profile. Do not open a public issue for a suspected secret leak or
vulnerability, and do not attach real credentials, tokens, or personal data
to a report.

If a real secret may have been exposed, treat it as compromised: revoke
and rotate it first, then report what was exposed (names and commit
references only, never the values).

## Scope and expectations

- This repository is a deployment recipe. Real values live in the host
  secret store and must never be committed (see
  `.env.example` and `docs/security.md`).
- Placeholder values in `.env.example`, documentation, and test fixtures
  are intentionally fake and must stay obviously fake.
- Personal data (phone numbers, CPF, personal e-mail addresses, chat IDs)
  must not be committed. Test fixtures use canonical fakes only.
- Runtime services should run with least privilege and bind private
  endpoints only to the private network, per `docs/security.md`.
- Per-front/persona business content is keep-local and never part of this repo.

## Branch and release model

- **`develop`** is the integration branch; changes land there first.
- **`main`** is the stable/release branch; deploy from `main` after
  `bash scripts/check.sh` passes.
- The maintainer's private orchestrator workspace is a separate repository
  and is never published. This repository contains only the generic recipe;
  operator-specific modules, live state, secrets, and personal data stay out.
- Published releases are tagged snapshots of `main`; older snapshots get no
  security backports. Report issues against the commit you deployed.

Nothing from the private workspace is merged into this repository; the public
tree is the reusable whitelabel recipe.

## Supported versions

Only the current `main` (latest release/tag) is supported. Older snapshots
receive no security backports; upgrade by deploying a newer commit/tag.
Pin images and CLI versions in Dockerfiles before any production use.
