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
  secret store / CI secrets and must never be committed (see
  `.env.example` and `docs/security.md`).
- Placeholder values in `.env.example`, documentation, and test fixtures
  are intentionally fake and must stay obviously fake.
- Personal data (phone numbers, CPF, personal e-mail addresses, chat IDs)
  must not be committed. Test fixtures use canonical fakes only.
- Runtime services should run with least privilege and bind private
  endpoints only to the private network, per `docs/security.md`.
- Per-front/persona business content is keep-local and never part of this repo.

## Branch and release model

This project has two views of the same tree:

- **`main` — private working recipe.** The maintainer's working branch.
  Fixes, hardening, and documentation land here first. This branch is
  never published as-is: its history may contain instance snapshots.
- **`public-whitelabel` — public snapshot.** A clean, single root commit
  regenerated from reviewed fixes on `main`. This snapshot — not the
  private repository — is what gets published as the public/whitelabel
  repo. Never make the private repository itself public.

There is no long-lived "default branch" promise for published code: each
published snapshot is an immutable point in time. Report issues against
the snapshot commit you deployed; fixes land on `main` and reach the
public tree only through a regenerated snapshot. Personal instance data
(secrets, state, PII) never enters either branch — see `docs/security.md`.

## Supported versions

Only the current `public-whitelabel` snapshot is supported. Older snapshots
receive no security backports; upgrade by redeploying a newer snapshot.
Pin images and CLI versions in Dockerfiles before any production use.
