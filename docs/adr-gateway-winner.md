# ADR: The backup-drive HTTP gateway is the one gateway

Status: Accepted. This record decides the winner; it does not delete anything.
The `gateway/` library is retired only after the checklist in section 4 is
complete, in order.

## 1. Context

Three gateway planes exist in this repository:

| Plane | What it is | Size |
|---|---|---|
| A — library | `gateway/` in-process package: `PolicyEngine`, `ApprovalStore`, bridges, `RepoAdapter`, registry, facade | 5,494 LOC (`find gateway -name '*.py' -not -path 'gateway/tests/*' \| xargs wc -l`), plus 3,928 LOC of library tests |
| B — HTTP gateway | `backup-drive/gateway_api.py`, `gateway_store.py`, `gateway_tasks.py`, `gateway_contract.py`, `gateway_executors.py`, mounted by `backup-drive/api.py` under `/api/gateway/*` | 2,666 LOC total at commit `f1af1ab` |
| C — consumers | `telegram-bot/gateway_client.py` (speaks only `/api/gateway/*`), the future executor sidecar behind `GatewayExecutor`, `session-bridge/`, and `backup-drive/notifications/` providers | — |

Plane B is deployed-shaped and flag-gated (`GATEWAY_ENABLED` default off):
authenticated routes return 503 `gateway_disabled` when off, approvals are
single-use with exact binding, execute kinds additionally require
`GATEWAY_ALLOW_EXECUTE=1` and writable mode (`GATEWAY_READ_ONLY=0`), and read
routes (`/status`, `/projects`, `/projects/{id}`, `/projects/{id}/status`,
`/sessions`, `/sessions/{id}`, `/sessions/{id}/handoff`) delegate fail-closed
to the executor. Plane C already targets plane B: the telegram bot contains an
HTTP client for `/api/gateway/*` and no import of plane A.

Import evidence — no production code imports the `gateway/` library package:

```
$ grep -rnE '^\s*(from|import)\s+gateway([.\s]|$)' --include='*.py' \
    backup-drive telegram-bot session-bridge panel \
  | grep -vE 'gateway_(api|store|tasks|contract|executors)'
NO MATCHES
```

A broader search for library submodule paths outside `gateway/` returns only
hits in `telegram-bot/tests/test_orchestrator.py` where `gateway` is a local
dict variable, not an import. The library's build context is also separate:
`backup-drive/gateway_contract.py` states that its Docker build context does
not include the root `gateway/` tree, so plane A cannot be imported by plane B
in production.

Two gateway implementations of policy/approval semantics therefore exist.
Plane A (`gateway/policy.py`, `gateway/approvals.py`) is thorough but
unconsumed. Plane B re-implements the same core semantics over HTTP + Redis
(`gateway_contract` scopes, `gateway_store` decide/consume, `gateway_api`
guards). Keeping both invites drift: plane A can change semantics that no
production path observes, while its tests stay green.

## 2. Decision

The HTTP gateway in `backup-drive` (plane B) is **the one gateway**.
`gateway_contract` owns scopes, `gateway_store` owns approval state,
`gateway_api` owns HTTP guards, `gateway_tasks`/`gateway_executors` own work.
The `gateway/` library (plane A) is retired after the porting checklist below;
until each item lands, the library stays in-tree and untouched.

Policy/approval semantics ported in this change live in
`backup-drive/tests/test_gateway_policy_ported.py`, exercising real plane-B
functions only. Semantics with no plane-B equivalent are listed in section 5
and must not be faked into passing tests.

## 3. Consequences

- One policy surface to audit: HTTP guards + store record transitions.
  Approvals remain single-use, exact-bound, hashed-nonce, and TTL-limited.
- Plane A tests stop being evidence about production behavior. They remain
  useful as a semantic reference until the library is deleted.
- Executor safety responsibility moves explicitly to the executor contract
  (checklist item 2) instead of living only in `RepoAdapter`.
- Notification rendering responsibility moves to the existing notification
  port (checklist item 3) instead of the library bridge renderers.
- No behavior change in this ADR commit: no route, flag, store, or task is
  modified, and `gateway/` is not deleted yet.

## 4. Retirement checklist (ordered)

1. **Port policy/approval assertions.** Land
   `backup-drive/tests/test_gateway_policy_ported.py` covering the plane-B
   equivalents of plane A's policy/approval semantics (read scopes without
   approval, unknown-scope rejection, execute gating, exact binding,
   wrong-nonce, single-use decide/consume, expiry, project allowlist and
   traversal, read-route flag gating). Done by this ADR commit; keep it green
   in CI where pytest/fastapi exist.
2. **Port `RepoAdapter` safety bits into the executor contract.** Before
   deletion, restate in the executor boundary (`gateway_executors` protocol
   docs/contract tests): fixed git argv with `shell=False` and timeout,
   `safe.operation.directory` handling, realpath containment inside the
   project, symlink-escape rejection, extension allowlist + denied
   names/dirs, size/binary guards, and redaction. The sidecar implements
   them; backup-drive must not re-implement workspace access.
3. **Reuse bridge renderers in the notification port.** Port the useful plain
   text renderers from `gateway/bridges/telegram.py` (project, session,
   handoff, job status, approval requested, alert) into
   `backup-drive/notifications/` behind the existing provider protocol, with
   their tests. Do not create a second notification stack.
4. **Repoint any remaining imports.** Re-run the zero-import grep from
   section 1, plus a repo-wide search for `from gateway import`,
   `import gateway.`, and `gateway.(policy|approvals|facade|registry|
   adapters|bridges|sessions|models|errors|config|ports)` in production
   paths (excluding `gateway/` itself and the local-variable hits noted in
   section 1). Zero production imports must hold before deletion.
5. **Delete the `gateway/` tree.** Remove the library and its tests in one
   commit, after items 1–4 are verified. Update docs that present `gateway/`
   as the P0 implementation (`docs/gateway.md` ownership table) in the same
   or a follow-up commit.

## 5. Semantics with no plane-B equivalent today

These plane-A semantics have no real equivalent in backup-drive code today.
They are recorded here instead of being tested dishonestly; each needs an
explicit decision (adopt, adapt, or drop) before or during item 2–3:

- **Bridge capability gating.** `PolicyEngine` resolves bridges through a
  registry, denies disabled bridges, denies scopes outside declared
  capabilities/`supports()`, and blocks look-alike objects bypassing a
  registered disabled bridge. Plane B has no bridge registry; the executor
  is the only downstream seam and `GATEWAY_KINDS`/`EXECUTE_KINDS` are the
  coarse equivalent.
- **`PolicyDecision` + `REASON_*` vocabulary.** Plane A returns a serializable
  decision (`allowed`, `requires_approval`, `reason`, …) and `require()`
  raises `ApprovalRequired`/`PolicyDenied`. Plane B models outcomes as HTTP
  status + error codes (`execute_disabled`, `approval_required`,
  `approval_used`, `approval_scope_mismatch`, `approval_expired`,
  `approval_invalid`), which are not 1:1 with the `REASON_*` set.
- **Approval audit log, SQLite storage, threaded single-winner.**
  `ApprovalStore` keeps an append-only audit trail, optional SQLite with
  restrictive permissions, `BEGIN IMMEDIATE` transactions, and purge
  semantics. Plane B keeps approvals in Redis (or memory in tests) with
  atomic Lua marker updates, event appends, and TTL eviction — related, but
  not the same guarantees.
- **Project allowlist predicates and read-default-deny mode.** Plane A allows
  callable allowlist predicates and `default_read_allow=False` with a read
  allowlist or bridge capability. Plane B uses the exact env set
  `GATEWAY_PROJECTS` (empty = deny all at the API layer).
- **Hard-denied projects.** Plane A always denies `z2/distributed-config`
  (plus configured exclusions) for every scope, with case/slash-tolerant key
  matching, before any approval is consumed. Plane B relies on
  `GATEWAY_PROJECTS` omission plus `validate_project_id` syntax/traversal
  rules; there is no built-in denied-project constant.
- **Explicit deploy opt-in.** Plane A denies `deploy` even with a valid
  approval unless `allow_deploy=True`. Plane B recognizes the `deploy`
  scope but maps no execute kind to it; the equivalent gate is the
  `EXECUTE_KINDS` allowlist, not a policy flag.
- **Check/require compatibility helpers.** `PolicyEngine.check(approval=…)`
  accepting grants/tuples and `requires_approval()` classification have no
  plane-B counterparts.

## 6. Alternatives rejected

- **Keep the library as the core.** Rejected: nothing in production imports
  it, its build context is excluded from the backup-drive image, and plane C
  already speaks HTTP. Making plane B import plane A would couple the
  deployed service to a second policy/approval implementation and its SQLite
  store, duplicating the Redis store that already owns approvals.
- **New standalone gateway service.** Rejected: the repository rule is one
  FastAPI/Celery/Redis mesh. A new service would add a broker, store, deploy
  unit, and auth surface for no capability plane B lacks, and would fight
  the existing `gateway` queue and `gateway:` Redis namespace.

## 7. References

- `docs/gateway.md` — original P0 library contract and scope matrix.
- `docs/gateway-api-celery.md` — plane-B HTTP/Celery contract and flag table.
- `backup-drive/tests/test_gateway_policy_ported.py` — ported assertions
  against plane-B functions (this change).
- `gateway/policy.py`, `gateway/approvals.py`, `gateway/tests/test_policy.py`,
  `gateway/tests/test_approvals.py` — plane-A semantics being retired.
