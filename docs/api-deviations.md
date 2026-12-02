# API contract: deviations and clarifications (backend, Milestone 1)

The backend implements the API as first designed (that design is not published) without changing
any documented shape. This file is the reference for where the original design was silent or
ambiguous, and for the decisions the backend made. Items marked **Deviation** depart from the
original design; everything else is a clarification.

The [hosted OpenAPI schema](https://spanlight.dev/api/openapi.json) describes the deployed routes.

## Versioning

- The dashboard API is served under `/api/v1`, for example `GET /api/v1/projects/{project_id}/traces`.
  The earlier unversioned `/api/<resource>` paths no longer exist and return 404.
- Not part of the versioned surface, and unchanged: ingestion (`POST /v1/traces`, `POST /v1/otlp/traces`,
  versioned on its own), `/health/*`, `/metrics`, and the OpenAPI document and docs UI
  (`/api/openapi.json`, `/api/docs`).
- A breaking change ships as `/api/v2`. From then on `/api/v1` keeps working for at least 12 months
  and its responses carry a `Deprecation` header. Additive changes (new fields, endpoints, optional
  parameters) stay in `/api/v1`. See [ADR 5](decisions/0005-public-api-under-api-v1.md).
- The `route` label of `spanlight_http_requests_total` and `spanlight_http_request_duration_seconds`
  is the full route template, so it carries the prefix (for example
  `/api/v1/projects/{project_id}/traces`).

## Errors

- Every error is `application/problem+json`: `{type:"about:blank", title, status, detail, code, request_id, errors?}`.
  Every response also carries an `X-Request-ID` header (an incoming valid `X-Request-ID` is echoed back).
- Codes in use: `UNAUTHORIZED` (401), `INVALID_CREDENTIALS` (401, login), `KEY_EXPIRED` (401, an API key
  past its `expires_at`), `TOKEN_EXPIRED` (401, a personal access token past its `expires_at`),
  `FORBIDDEN` (403), `KEY_SCOPE` (403, an API key used outside its scopes),
  `TOKEN_SCOPE` (403, a read-only personal access token used to change something),
  `SESSION_REQUIRED` (403, a personal access token used on a route that needs a signed-in session),
  `CSRF_FAILED` (403), `ORIGIN_NOT_ALLOWED` (403), `NOT_FOUND` (404), `EMAIL_TAKEN` (409),
  `EMAIL_ALREADY_VERIFIED` (409), `EMAIL_UNVERIFIED` (409, an action needs a verified email address while
  email is configured), `LAST_OWNER` (409), `NOT_CONFIGURED` (409, a request needs an
  optional integration the operator has not set up; `detail` names the setting to change),
  `LAST_SIGN_IN_METHOD` (409, unlinking the only way to sign in),
  `TOTP_ALREADY_ENABLED` / `TOTP_NOT_ENABLED` (409, two-factor setup state),
  `TWO_FACTOR_NOT_ENABLED` (409, an owner requires two-factor for the org without having it),
  `TWO_FACTOR_REQUIRED` (403, the org requires two-factor and the caller has not turned it on),
  `INVALID_TOTP_CODE` (422 when enabling, disabling or re-proving the owner, 401 when signing in),
  `TOTP_CODE_REQUIRED` (422, an email change or account deletion by an account with two-factor on, sent
  without `code`),
  `TOTP_CHALLENGE_INVALID` (401, the second step of signing in),
  `INVALID_PASSWORD` (422, two-factor setup, an email change or account deletion with a missing or wrong
  current password),
  `REAUTH_REQUIRED` (403, two-factor setup, an email change or account deletion by an account without a
  password whose sign-in is older than 10 minutes),
  `TOO_MANY_EXPORTS` (409, a project already has 5 exports queued or running),
  `EE_LICENSE_REQUIRED` (403, an enterprise-edition feature the instance's license does not grant; the
  `feature` member names it, see "Enterprise edition" below),
  `CONFIRMATION_MISMATCH` (422, a deletion whose typed `confirm` is not the slug of what it deletes),
  `IDEMPOTENCY_MISMATCH` (422, an `Idempotency-Key` first used for a different request),
  `IDEMPOTENCY_IN_PROGRESS` (409, the first request with that key has not answered yet),
  `IDEMPOTENCY_OUTCOME_UNKNOWN` (409, the original operation may have completed and will not be repeated),
  `SLUG_UNAVAILABLE` (409), `PAYLOAD_TOO_LARGE` (413),
  `UNSUPPORTED_MEDIA_TYPE` (415), `VALIDATION_ERROR` (422, with `errors[].field`),
  `RATE_LIMITED` (429, with `Retry-After`), `INVALID_JSON` / `INVALID_OTLP` / `BAD_REQUEST` (400),
  `INTERNAL_ERROR` (500), `SERVICE_UNAVAILABLE` (503, with `Retry-After`, the database could not take or
  finish the request in time).
- The codes of prompts, scores, datasets, review queues, evaluators and experiments are listed in the section
  "Prompts, scores, datasets, evaluators and experiments" below; those of billing sources in "Auditable cost: tiers,
  fees, cut streams, explanation, billing sources, reconciliation".
- Validation `errors[].field` is the dotted path without the `body.`/`query.` prefix (e.g. `password`).
- **NUL in a text parameter is a 422** (added 2026-10-10). Postgres text cannot hold NUL, so a query or path value with
  one could not be bound. The insights, releases and users parameters refuse it as `422 VALIDATION_ERROR` with the
  field named; any other text value that reaches the database with NUL also answers `422 VALIDATION_ERROR` (without
  `errors`) instead of a 500.
- **A busy database is a 503, not a 500** (added 2026-10-09). A request answers `503 SERVICE_UNAVAILABLE` with
  `Retry-After: 5` in four cases: it waited longer than `API_POOL_TIMEOUT_SECONDS` (default 1) for a database
  connection, one of its statements ran longer than `API_STATEMENT_TIMEOUT_SECONDS` (default 10) and the
  database cancelled it, the pooled connection it was given had died, or no connection could be opened because Postgres was restarting or unreachable (both added 2026-10-18). The request pool does
  not test a connection before use (that was a `SELECT 1` per request), so after Postgres restarts, the first
  request on each stale connection, at most the pool size (10) per api process, meets the dead connection once; the
  pool is then refreshed. The same holds for `/gw/*` in the provider envelope. Before this, the first case waited 30 seconds and then answered `500 INTERNAL_ERROR`, and
  the second ran until the client gave up, holding its connection the whole time. The server logs each as a
  warning (`db_pool_timeout`, `db_statement_timeout`, `db_connection_lost`, `db_unreachable`) and not as an unhandled exception. Clients may retry after
  the delay; the Python SDK already does for every `5xx`. Both limits apply to the database session of every
  `/api` and ingestion request, with two exceptions: deleting an organization or a project is not subject to the statement limit
  (the foreign keys remove all its spans in one statement, which on a large project takes longer than any
  request limit), and the work that runs on its own engine has no statement limit: the worker, exports and the
  idempotency and rate-limit pools (the last two have their own pool settings). The statement limit is a setting of
  the api's connections, so the audit-log CSV stream (`GET /api/v1/orgs/{org_id}/audit/export.csv`, one short
  statement per batch) and the gateway's span writes are under it too. Any other database failure stays a `500
  INTERNAL_ERROR`. Separately, a process that is already serving `API_MAX_IN_FLIGHT` (default 64) `/api` and `/v1`
  requests answers the next one `503 SERVICE_UNAVAILABLE` with `Retry-After: 1` at once, before reading its body
  or authenticating it (added 2026-10-18); `/gw` and `/health` are not counted.
- **Request body limit:** every `/api/v1` request body is limited to **1 MiB**. Over the limit is `413
  PAYLOAD_TOO_LARGE`, answered without reading the body when `Content-Length` already declares too much, and
  while reading when the body is chunked or understates its length. Ingestion (`/v1/traces`,
  `/v1/otlp/traces`, `/v1/scores`) is outside this limit and keeps its own 5 MB. The dataset upload route
  (`POST …/datasets/{dataset_id}/items/upload`) has its own limit of 5 MB of file plus 64 KB of multipart framing.

## Auth, CSRF, sessions

- **Cookie names (2026-11-01).** Over https (`APP_BASE_URL` with `https`) the session and CSRF cookies are
  `__Host-spl_session` and `__Host-spl_csrf`; over plain http they are `spl_session` and `spl_csrf`. Over https
  the plain names are ignored (no fallback). Below, `spl_session` and `spl_csrf` stand for either form.
- `spl_csrf` is a signed token bound to the session; the SPA echoes the cookie value in `X-CSRF-Token`.
  `GET /api/v1/auth/me` re-issues `spl_csrf` if it is missing or stale, so the SPA can recover.
- State-changing `/api/` requests (every version) **without an `Origin` header are rejected** (403 `ORIGIN_NOT_ALLOWED`),
  not only those with a foreign Origin. Browsers always send Origin on POST/PUT/PATCH/DELETE. A request that
  carries `Authorization: Bearer …` is exempt from this check and from CSRF (see API key scopes, expiry and
  bearer requests); other `Authorization` schemes are not.
- CSRF is required on every authenticated unsafe method, including `POST /api/v1/auth/logout` and
  `POST /api/v1/invites/accept`. Exempt (Origin check only): `signup`, `login`, `POST /api/v1/demo/session`,
  `POST /api/v1/auth/email/verify/confirm`, `POST /api/v1/auth/password/forgot`,
  `POST /api/v1/auth/password/reset`, `POST /api/v1/auth/email/change/confirm`, `POST /api/v1/auth/totp/verify`.
- `POST /api/v1/auth/signup` is limited to **10 attempts per IP per hour**; the 11th is 429 `RATE_LIMITED`
  with `Retry-After`. Every attempt counts, including one refused with `409 EMAIL_TAKEN`, so probing for
  registered addresses is limited too.
- Login throttle (changed 2026-11-01): `POST /api/v1/auth/login` and the two-factor step share one failure
  budget per 15-minute window: **5** failures per (email, client IP), **50** per email and **20** per client IP.
  When the client IP is unknown, the limit of 5 applies per email. Any limit reached answers 429 with
  `Retry-After` set to the seconds until the oldest counted failure leaves the window. Successful sign-ins never
  count, and throttled attempts are not recorded. The count and the record are serialised per email (an advisory
  lock on the lowercased address), so parallel guesses cannot exceed the limit. Independently, at most **20**
  password checks per (email, client IP) run per window, successful or not; the 21st answers 429 with
  `Retry-After`. Wrong two-factor codes count as failed sign-ins too (see Two-factor authentication).
- `POST /api/v1/demo/session` → **200 `User`** and sets the same cookies as login (`Max-Age` 3600).
  404 when the demo is disabled; 429 after 10 per IP per hour.
- `DELETE /api/v1/auth/sessions/{id}` returns 404 for sessions that are not the caller's.
- **Addition:** `DELETE /api/v1/auth/sessions` → 204 signs out everywhere else: it deletes every session of
  the caller except the one making the request, which keeps working. It needs a session and the CSRF header like
  any authenticated unsafe method, and it is a no-op (still 204) when there are no other sessions. Other users'
  sessions are never touched.
- **The shared demo account's sessions are not manageable.** Every demo visitor is the same user, so their
  sessions belong to other people. For the demo user, `GET /api/v1/auth/sessions` lists only the caller's own
  session (so other visitors' addresses and browsers are not shown), and `DELETE /api/v1/auth/sessions` and
  `DELETE /api/v1/auth/sessions/{id}` answer `403 FORBIDDEN` without ending anything. A visitor can still
  `POST /api/v1/auth/logout` to end their own session.

## Orgs, members, invites

- `PATCH /api/v1/orgs/{org_id}/members/{user_id}` → 200 `{user: User, role, created_at, read_keys}` (same shape as a
  member list item). `read_keys` counts unrevoked project API keys created by that person in
  this organization with any read scope, including expired keys, in one scalar subquery. A signed-in session and owner confirmation are required for a role change;
  an unchanged role remains a no-op without proof.
- **Owner confirmation (2026-11-08, API break):** `POST /api/v1/orgs/{org_id}/invites` and
  `PATCH /api/v1/orgs/{org_id}/members/{user_id}` require a session before the member permission
  check: personal access tokens get `403 SESSION_REQUIRED`, including write tokens. Both bodies
  accept `password` and `code`. Password accounts must prove their current password; passwordless
  accounts must have signed in within 10 minutes (`403 REAUTH_REQUIRED` otherwise). Two-factor
  accounts also need an authenticator or unused recovery code. Invalid proof is `422 INVALID_PASSWORD`,
  `TOTP_CODE_REQUIRED` or `INVALID_TOTP_CODE`. Each action allows five failed proofs per user in
  15 minutes (`invite_create_reauth`, `member_role_reauth`); the sixth is `429 RATE_LIMITED`.
  Successful proofs do not count. Role-assignment and last-owner refusals happen before proof.
  An email-budget refusal after proof still spends the authentication code.
  Audit-stream `PUT`, `POST …/audit/stream/rotate-secret` and `DELETE …/audit/stream` also
  require a session and the same owner proof, under `audit_stream_reauth`. Every PUT is gated,
  including re-enabling. Tokens get `403 SESSION_REQUIRED` before the organization permission
  check. GET and test retain their existing authorization and do not ask for proof.
- **Member removal, organization and project deletion (2026-11-08, API break):**
  `DELETE /orgs/{org_id}/members/{user_id}`, `DELETE /orgs/{org_id}` and
  `DELETE /projects/{project_id}` require a session
  before permission checks; all tokens get `403 SESSION_REQUIRED`, including self-leave.
  Removing another member of any role and deleting an organization or project require the current password
  (or a passwordless sign-in within 10 minutes), plus an authenticator or unused recovery code
  when two-factor authentication is enabled. Proof uses `member_remove_reauth`,
  `org_delete_reauth` and `project_delete_reauth`, respectively (five failed proofs per user
  in 15 minutes). Project deletion remains available to admins and owners.
  Removal accepts an optional JSON body with `password` and `code`; unknown fields are refused.
  An absent body supplies no proof and gives `422 INVALID_PASSWORD` for a password account.
  Self-leave needs no body or proof, but cannot remove the last owner. Organization or project deletion
  accepts `confirm`, `password` and `code`. Demo, permission, missing-resource, role and
  last-owner refusals precede removal proof; demo, missing-resource and slug
  (`CONFIRMATION_MISMATCH`) refusals precede deletion proof. Demo removal, including leaving,
  is refused. Read access on the removed person's project API keys is still stripped.
  With email configured, removal notifies verified owners except the actor and removed person,
  and the removed person only if their email address is verified, including self-leave.
  Deletion notifies verified owners except the actor. Notices contain no links or secrets and
  commit with the change. Organization deletion queues notices before the membership cascade;
  project deletion queues them before deleting project rows and keeps its `project.delete` audit event.
- **Read-key owner confirmation (2026-11-08, API break):** Creating a project API key with
  `traces:read` or `prompts:read` requires a session and the same owner proof described above,
  after the key-creation permission check and before locking or creating the key. A write token
  gets `403 SESSION_REQUIRED`; API keys remain refused with `403 KEY_SCOPE`. Failed proofs use
  the separate `read_key_reauth` counter (five per user in 15 minutes). Keys with only
  `ingest:write` or `scores:write` still accept sessions and write tokens without owner proof.
  Existing keys keep working on upgrade. A project key outlives its creator's session, token
  revocation and password reset; removal and account deletion strip its read scopes as below.
- **Gateway-key owner confirmation (2026-11-08, API break):** Every gateway key creation and
  every widening edit requires a signed-in session and the same owner proof described above.
  Write tokens cannot create or widen gateway keys (`403 SESSION_REQUIRED`); they can still
  tighten, rename, tag, change cache TTL, attach/detach fault profiles, revoke keys and purge the
  cache. Both request bodies accept `password` and `code`, excluded from stored changes, audit
  metadata and logged fields.
  Failed proofs share `gateway_key_reauth` (five per user in 15 minutes). Create checks the
  project's route without a row lock before proof, so a missing default or invalid route does
  not spend a code. Successful proof stays in the transaction holding the project RLS binding;
  proof refusals end the request. A key-service refusal after valid proof commits the spent code.
  Existing gateway keys keep working, including after sign-out, password reset, token revocation
  and the creator's removal. Revoke the key under Gateway when its spending must stop.
- **Credential owner confirmation (2026-11-08, API break):** Creating a credential with a
  `base_url` requires a session and the same owner proof described above; write tokens get
  `403 SESSION_REQUIRED`. The body accepts `password` and `code`, stripped before the service
  call and never included in audit metadata or logs. Failed proofs use `credential_reauth`
  (five per user in 15 minutes). Crypto configuration, URL syntax and the host policy are
  checked before proof, so an invalid or blocked URL does not spend a code. A credential-service
  refusal after proof commits the spent code. No owner email is sent. Credentials without a
  `base_url`, routes, keys, rotate, check and delete keep their existing behavior. Existing
  credentials keep working; review Credentials for hosts you do not recognise.
- When a new member accepts an invite and email is configured, the accept transaction queues a
  notice to every verified owner except the joiner, including the inviter if they are an owner.
  It names the joiner, role and inviter, carries no link, and is delivered asynchronously. Creating
  an invite and changing a role send no owner notice. Member removal sends the notices described above.
- Only owners may grant the owner role, change an owner's role, remove an owner, or invite as owner;
  admins get 403 for those.
- `DELETE …/members/{user_id}` removes the membership and strips `READ_KEY_SCOPES`
  (`traces:read`, `prompts:read`) from the unrevoked API keys that person created in the org's
  projects, in the same transaction after the last-owner check. Read-only keys are revoked;
  mixed keys keep their remaining scopes in their original order. Keys without read scopes
  and all gateway keys are untouched. Expired but unrevoked keys follow the same rule.
  `member.remove` metadata adds `revoked_keys` and `narrowed_keys`. Each changed key records
  `key.revoke` or `key.scopes_change`, with `name`, `prefix`, `project_id`, `reason`
  (`member_remove`) and `member_user_id`; scope changes also include `from` and `to` arrays.
  `DELETE …/members/{own user id}` lets any member **leave** with a session and no proof, still subject
  to `LAST_OWNER`. Demotion does not change keys. Account deletion applies the same rule in
  every current org only after all sole-owner checks pass, before deleting the user row, with
  reason `account_delete`. Changed prefixes are evicted after commit on the serving process;
  other processes refresh within `API_KEY_CACHE_TTL_SECONDS`. Existing orphaned keys are not
  changed on upgrade; review them with the [runbook query](runbooks/revoke-key.md).
- Accepting an invite as an existing member keeps the existing role (never downgrades).
- Invalid, used, expired or revoked invite tokens → 404.
- **Addition:** `POST /api/v1/invites/preview` with body `{"token": "<token>"}` → 200
  `{org: {id, name, slug}, role, expires_at}`, so the invite page can show the organization and role **before**
  the user accepts. It requires a signed-in session (401 otherwise; 403 `SESSION_REQUIRED` with a bearer),
  changes nothing (no audit event, the invite stays usable) and returns the same 404 `NOT_FOUND` for unknown,
  used, expired and revoked tokens. **Changed 2026-11-01:** it was `GET …/invites/preview?token=…`; `GET` now
  answers 405. A POST keeps the token out of any URL that access logs or `Referer` record.
- **Addition (invite emails, 2026-10-08):** `POST /api/v1/orgs/{org_id}/invites` takes an optional
  `email` (a valid address, else 422 `VALIDATION_ERROR`) next to `role`. The create response and
  `GET /api/v1/orgs/{org_id}/invites` items gain `email`, which is `null` for an invite created without
  one. The response still returns `url`, whether or not anything was mailed.
  - **Mailing.** With an `email` and a configured email sender, the invitation is also queued for
    delivery. The invite, its `invite.create` audit event and the queued email are one transaction.
    The email names the inviter (the caller's name), the organization and the role, and carries the
    same `url`. Without an `email`, or when email is not configured, nothing is queued and the invite is
    created as before; the address, if given, is still stored and listed. The create response includes `emailed: boolean`, true only when the invitation email was queued.
  - **Limit.** At most **20 mailed invites per organization per hour**, counted only for invites that
    are mailed (link-only invites and invites created while email is not configured do not count).
    The 21st gets 429 `RATE_LIMITED` with `Retry-After` (whole seconds, rounded up) and **no invite is
    created**. Refused requests are not recorded, so retrying early does not extend the wait. The
    counts live in Postgres (`throttle_events`), so they hold across API replicas. The limit exists
    because anyone can sign up, create an organization and invite arbitrary addresses; unlimited, that
    would let strangers send mail from the instance's sender address.
  - **Accepting is unchanged.** Mailing does not tie an invite to the address it was sent to: any
    signed-in holder of the link can accept it, as for a link shared by hand. **Changed 2026-11-01:** the
    link is `{APP_BASE_URL}/invite#token=<token>`, the token in the URL fragment like the verification and
    reset links, so it stays out of access logs and `Referer` headers. Links in the old
    `{APP_BASE_URL}/invite/<token>` shape (mailed before the change, valid up to 7 days) are redirected in
    the browser to the fragment form and keep working. A signed-out invitee's token waits in the browser
    tab's session storage while they sign in, instead of in the `next` parameter.
- **Addition (2026-10-08):** `PATCH /api/v1/orgs/{org_id}` → 200 `Org` takes `{"require_2fa": bool}` (see
  Two-factor authentication) and, since 2026-10-09, `name` (see Organization and project administration).
  `Org` (in `memberships[].org`, `POST /orgs`, this response and `GET /orgs/{id}`) gains a `require_2fa`
  boolean, false by default.
- Audit actions: `org.create, org.update, member.add, member.role_change, member.remove, invite.create,
  invite.revoke, invite.accept, project.create, project.update, project.delete, key.create, key.revoke, key.scopes_change,
  user.password_reset, user.oauth_link, user.oauth_unlink, user.totp_enable, user.totp_disable`.
  `actor` is null for CLI actions.
- Internal: a permission `org:read` (held by every role) guards org-level reads; it does not change
  which roles can do what.

## Projects, keys

- Creating a project requires `project:write` (admin/owner). Listing keys requires `project:read`.
- `prefix` is the displayable start of the key, `spl_live_<12 chars>`; the full key is
  `<prefix>_<32 chars>`. `secret` appears only in the 201 response.
- `last_used_at` is updated at most once per minute, by ingestion and by reads alike.
- Keys have scopes and an optional expiry; see API key scopes, expiry and bearer requests.
- Projects can be deleted (`DELETE /api/v1/projects/{project_id}`); see Organization and project
  administration.

## Traces, sessions, metrics

- Non-members get 404 for every project route; members lacking a permission get 403.
- `from`/`to` default to the last 24 h; `from >= to` or a window > 90 days → 422.
- Sessions: `last_at` is the latest trace `ended_at`; ordering and cursors use it (desc).
- Sessions `has_unpriced` (addition, 2026-10-19): `true` when any trace in the session has `has_unpriced`. A
  session's `cost_usd` sums the known trace costs only, so with the flag set a known `cost_usd` is a lower bound,
  and the UI marks it as one. Before this, a session with an unpriced call showed the smaller sum as if exact.
  `recent_sessions` of the end-user detail carries the same flag.
- Sessions `environment` (addition): `GET …/sessions?environment=` keeps only traces of that environment before the
  traces are grouped, exactly as the trace list does. A session that spans environments is listed with the
  `trace_count`, `cost_usd`, `error_count`, `first_at` and `last_at` of its matching traces only, and `last_at`
  (so the order and the cursor) follows those traces. A session with no trace in the environment is not listed.
- KPI definitions (overview, timeseries, models):
  - `llm_calls`, `errors`/`error_rate`, `p50_ms`/`p95_ms` (`percentile_cont`) and `unpriced_calls` are
    computed over spans of kind `llm` started in the window.
  - `cost_usd` and token totals are over **all** spans in the window (matching trace rollups);
    `cost_usd` is `null` when nothing in the window was priced. `error_rate`/percentiles are `null`
    when there are no LLM calls.
  - `traces` counts traces started in the window. `environment` filters by the trace's environment.
  - `cost_usd` has no $1,000,000 cap (2026-11-02): the hourly rollups store the exact sum (their column is plain
    `numeric`), so the overview, cost alerts and budget spend count a large hour in full. Trace totals and
    attribution are `null` from $1,000,000 up because their columns are `numeric(14, 8)`.
  - Timeseries buckets are gapless (empty buckets have zero counts and `null` cost/p95/tokens), in UTC.
- Metrics source and `approximate` (any window length): whole UTC hours that closed at least
  10 minutes before the project's last rollup run are read from the hourly rollups; everything else
  (the partial first hour, the partial last hour, and every hour from the last fully rolled-up one
  to now) is read from the raw spans. The previous period is split the same way. The raw part never
  reaches back more than 24 h: if the rollups are further behind, older hours are read as they
  are; a project with no rollup row yet is read raw. Counts, errors, tokens, cost, `unpriced_calls`
  and traces are exact sums of the two parts, except that a span stored more than 10 minutes after
  it started can be missing from a rolled-up hour until that hour is rolled up again: within
  5 minutes while the hour is one of the last three, otherwise within about an hour. When a window
  reads any rollup hour, its p50/p95 are estimated from merged latency histograms and `approximate` is true; otherwise percentiles are exact (`percentile_cont`) and
  `approximate` is false. `overview` carries a top-level `approximate: bool`, true when either
  period used a rollup hour (then every percentile of the response is an estimate); `timeseries`
  and `models` stay plain lists (an envelope would break clients), so each item carries
  `approximate: bool`: per bucket for `timeseries` (a bucket of raw spans only keeps its exact
  p95), and the window's value for every `models` row. `models` merges both parts per provider and
  model before ranking, then keeps the top 100.
- Histogram percentile correction (2026-11-03): use continuous ranks `q * (n - 1)`, then
  interpolate harmonic bucket representatives. For observations in bounded interior buckets,
  the worst-case relative error is about 20.066%. The first bucket and final open-ended bucket
  have no such guarantee; estimates remain capped at 300,000 ms. This replaces the former
  unconditional approximate 25% claim. Stored boundaries and exact sums are unchanged; no
  backfill is needed. Estimated latency and TTFT alert decisions near thresholds can change.
- Trace `status=ok|error` filters on `error_count = 0 | > 0`. `q` matches the trace name
  (case-insensitive substring), an exact trace id, or (2026-10-19, `q` of 3+ characters) span content:
  a case-insensitive substring of a preview of a span's input and output (the last 2,000 characters of
  the input and the first 2,000 of the output, as JSON text, so newlines and quotes inside strings appear
  as `\n` and `\"`). Only spans that started inside `[from, to)` are searched, so a span that starts
  after `to` does not make its trace match. The trace-list query of a search runs under a 5 s statement
  limit; a search too broad to finish in it (typically a word found in most spans of a long window) is
  answered `422 SEARCH_TOO_BROAD`, not retried, and the dashboard shows its `detail`. Exports apply
  the same `q`. The search index is only usable under row-level security when the migrations (and
  `spanlight ensure-app-role`) run as a superuser, which marks the search functions LEAKPROOF (migration
  1007 explains why that is safe). Otherwise content search covers only the spans that started in the last
  hour of the window (name and id matches still cover the whole window), so it stays well under the timeout.
- Money is a decimal string with up to 8 fractional digits, e.g. `"0.00021000"`.

## Ingestion (`POST /v1/traces`)

- Both ingestion routes need a key with the `ingest:write` scope (403 `KEY_SCOPE` otherwise). The scope is checked
  before the per-key rate limit, so a key that may not ingest spends nothing from it.
- **Token convention (shared with the SDK):** `usage.input_tokens` is the total prompt size
  *including* cache reads and cache writes; `usage.cached_tokens` is the part read from the
  provider's prompt cache. Since 2026-10-15, `usage.cache_write_tokens` is the part written to it
  (every TTL) and `usage.cache_write_1h_tokens` the subset of those writes made with the 1-hour
  TTL; both are optional. Cost = `uncached × input_rate + reads × cached_rate + writes_5m ×
  write_5m_rate + writes_1h × write_1h_rate + output × output_rate`, with `uncached = input -
  reads - writes` and `writes_5m = writes - writes_1h`. A missing cached or write rate falls back
  to the input rate, so a model without published write rates prices as before. A missing
  `cache_write_1h_tokens` means every write was 5-minute; a missing `cache_write_tokens` means
  none were reported (priced as before).
- **Usage checks (per span, the batch continues):** `cached_tokens > input_tokens` rejects the span
  (`usage.cached_tokens: cannot exceed usage.input_tokens`); so does `cached_tokens +
  cache_write_tokens > input_tokens` (`usage.cache_write_tokens: cached_tokens + cache_write_tokens
  cannot exceed usage.input_tokens`) and `cache_write_1h_tokens > cache_write_tokens`
  (`usage.cache_write_1h_tokens: cannot exceed usage.cache_write_tokens`). A
  `cache_write_1h_tokens` sent without `cache_write_tokens` is rejected too
  (`usage.cache_write_1h_tokens: requires usage.cache_write_tokens`): the database check
  `cache_write_1h_tokens <= cache_write_tokens` compares with NULL and would let a subset of
  nothing through. A span that reports no `input_tokens` skips these sum checks, as the
  `cached_tokens` check always has; it is unpriced anyway.
- **Span read model:** `GET /traces/{trace_id}` spans carry `cache_write_tokens` and
  `cache_write_1h_tokens`, `null` when the span did not report them (every span stored before
  2026-10-15, and every OTLP span's `cache_write_1h_tokens`).
- Cost is `null` (never 0) for unknown models or when input/output tokens are missing; such
  LLM spans set the trace's `has_unpriced`.
- **Implausible token counts are unpriced (2026-10-19, owner decision).** A span whose `input_tokens` or
  `output_tokens` is over 100,000,000 (`MAX_PRICED_TOKENS`, far above any model's context window) is stored as sent,
  tokens included, with `cost_usd` and `pricing_version` `null` (a priced web search fee is kept, as for any span
  whose tokens are not priced), so it sets the trace's `has_unpriced` and counts in `unpriced_calls`. It is not
  rejected: an agent span that sums its children (a usage rollup) can pass the bound legitimately, and rejecting it
  would orphan its children. One buggy client (a span claiming 2,000,000,099 tokens in under a millisecond was priced
  at $40,409) can no longer wreck a project's spend, budgets, projections and alerts; token totals still include
  the count. The cost explanation reports such a span as `no_price` with its own message, and `unpriced-models`
  leaves it out (its model has a price). The bound applies on every path (native, OTLP, the gateway) and to the
  judge and playground costs, which share the price book. Spans priced before the change keep their stored cost
  until they are sent again.
- **Deviation — model matching:** a price pattern matches the model exactly, or followed by a
  snapshot suffix (`-YYYYMMDD`, `-YYYY-MM-DD`, `-latest`); longest pattern wins. Plain prefix
  matching (as in the original design) would price e.g. `gpt-4.1-nano` as `gpt-4.1`. Matching is
  case-sensitive (since 2026-10-13, see "Owner decisions 2026-10-13"); the provider is compared
  case-insensitively, and when `provider` is sent it must match the price's provider. Since 2026-10-16 the
  provider is compared after its aliases are folded onto the seeded name (see "Provider aliases for pricing
  only" under "Auditable cost").
- Unknown span fields are ignored (forward compatible) rather than rejected.
- Per-span rejections (`rejected[].reason` is `"<field>: <message>"`): schema errors; `end_time`
  before `start_time`; `start_time` older than 90 days; `end_time` more than 10 minutes in the
  future; a span parenting itself; attributes over 64 KB; all-zero ids. Timestamps must be ISO-8601
  **with an offset** or integer unix nanoseconds. Ids are lowercased.
- A value the database cannot store is rejected with the span, never by failing the batch: a
  timestamp whose offset moves it outside years 1–9999, a `time_to_first_token_ms` larger than a
  double, and a cost of $1,000,000 or more (`usage: the cost at this model's price is too large to
  store`; only an organization's price override can price a call that high). Any other unexpected
  failure while preparing a span rejects that span alone with `span: could not be processed`; it is
  logged by type and origin and counted in `spanlight_span_normalization_failures_total`.
- A trace's `cost_usd` is `null` when the sum of its spans' costs reaches $1,000,000, the most the
  column holds; the spans keep their own costs.
- A `span_id` repeated within one batch keeps the **last** occurrence; earlier ones are reported in
  `rejected` with reason `duplicate span_id in batch…`.
- Trace fields: last non-null wins (within a batch and across batches); `null` never overwrites.
  `tags` are unioned. Rollups are always recomputed from stored spans, so re-sending is idempotent.
- **Replaying a batch.** Sending the same spans again leaves every column of their rows and of their traces
  as it was, including `ingested_at`, as long as prices have not
  changed. The spans are priced again with the prices in force at that moment (the price table and the
  organization's overrides), so a price change between two sends changes a span's `cost_usd` and
  `pricing_version` and the trace's totals with it.
- Payloads: secrets are redacted first, then `input`/`output` over 1 MiB (1,048,576 bytes of JSON text, each) are
  replaced by a **string** holding the first 1 MiB of their JSON text, with `truncated: true` (32 KB before
  2026-10-19).
  A span may also send `truncated: true` itself (the Python SDK does when it cut a long string, a
  long list, deep nesting or an attribute before sending); the stored flag is set when either side cut.
- The body may be `Content-Encoding: gzip` or `deflate`; the 5 MB limit applies after decompression.
  NaN/Infinity and NUL characters are rejected/stripped.
  JSON nested more than 64 levels deep, or holding a number of more than 4300 digits or one past
  a double (`1e999`, which would be an infinity), is `400 INVALID_JSON`.

## OTLP (`POST /v1/otlp/traces`)

- Model: `gen_ai.response.model` is preferred over `gen_ai.request.model` (it is the billed snapshot).
- Kind: `llm` if any `gen_ai.*` attribute; `http` for client spans with `http.*`/`url.*`
  attributes; `retrieval` with `db.*`; otherwise `other`. (Superseded on 2026-10-17 by the convention kinds in
  "OTLP (`POST /v1/otlp/traces`) conventions, usage rollups and usage state" below.)
- Trace name: the root span's name (falling back to `service.name`); non-root spans do not set it.
- Cached input: `gen_ai.usage.cache_read.input_tokens` (current conventions, LiteLLM) is read first,
  then the older `gen_ai.usage.cache_read_input_tokens`. Either way `gen_ai.usage.input_tokens` is
  taken to include the cached part. Reading only the older name priced LiteLLM cache reads at the
  full input rate (+43% on a real LiteLLM workload, 2026-10-14).
- Cache writes (since 2026-10-15): `gen_ai.usage.cache_creation.input_tokens` is read first, then
  the older `gen_ai.usage.cache_creation_input_tokens`, into `cache_write_tokens`; `input_tokens`
  is taken to include the written part. OpenTelemetry has no attribute for the TTL split, so
  `cache_write_1h_tokens` stays `null` and every OTLP cache write is priced at the 5-minute rate.
- Legacy `gen_ai.usage.prompt_tokens`/`completion_tokens` are accepted. Content attributes are parsed
  as JSON when they are JSON strings and are removed from `attributes`; `service.name` is copied into
  `attributes`.
- A double that is NaN or infinite (protobuf, or the OTLP/JSON strings `"NaN"`, `"Infinity"`,
  `"-Infinity"`) is stored as that string, since `jsonb` has no such numbers. Inside JSON-encoded
  content, NaN, Infinity and a number past a double (`1e999`) become such a string the same way.
  A malformed `intValue`/`doubleValue`, or a value where a JSON object belongs, is
  `400 INVALID_OTLP`.
- An OTLP/JSON body in which a number is written past a double (`"doubleValue": 1e999`, a number literal and
  not the string `"Infinity"`) is not usable JSON for the server: the whole request is `400 INVALID_JSON`, as on
  `POST /v1/traces`, and no span of it is stored.
- JSON ids may be hex (as in the original design) or base64. Response: `{}` or
  `{"partialSuccess": {"rejectedSpans": "<n>", "errorMessage": "…"}}`; protobuf mirrors this.

## Health and metrics

- `/metrics` returns 404 when `METRICS_TOKEN` is unset, 401 for a wrong/missing bearer.
- `/health/ready` reports `migrations: "pending"` (503) when the DB is not at the Alembic head.
- `/health/ready` reports `gateway_spans_lost`: the gateway spans this process answered a call for but could
  not store since it started (the write failed after up to four tries, a span for a deleted project being not retried;
  its payloads could not be prepared; ingestion refused it; or the write backlog was full). It is
  per process (the standalone gateway reports its own), resets on restart, and never makes the probe `503`; the
  same spans are in `spanlight_gateway_record_failures_total`.
- `/health/ready` reports `aggregate_coverage` (2026-11-04): `"active"` once
  `spanlight activate-aggregate-coverage` has run (the `projects.aggregate_history_unverified_before`
  column default is the epoch boundary), `"inactive"` before that (rollup reads stay unknown), and
  `"unknown"` when the database is unreachable or the check itself fails. It is informational: it never
  changes `status` or the status code.
- `alert_evaluation_lag_s` is the age of the newest finished evaluation job. It is `null` before the first one, with
  `ALERTS_EVALUATION_ENABLED` off, and also once the cleanup job has deleted every finished evaluation job (finished
  jobs are kept 7 days). A worker that has been stopped for more than a week therefore reads `null`, not a large
  number; the worker heartbeat age is the signal that stays.

## Worker / demo

- **The demo job's LLM calls go through the gateway, in process.** It calls `execute` directly (no
  HTTP hop) with the demo project's own gateway key `demo` (environment `demo`, default tag `demo`),
  so its `llm` spans carry `spanlight.gateway.key_id` like any keyed call. That key has no rate
  limits, cache TTL or fault profile, and the in-process call checks no limits; its route `demo`
  sends every call once to the credential `demo-anthropic` (one attempt, no fallback, 20 s). The job
  creates all three on first run and seals `ANTHROPIC_API_KEY` into the credential, sealing it again
  (a `credential.rotate`) only when the configured key differs from the stored one. Those audit
  events have no actor. The root `chain` span and the `faq-lookup` retrieval span are still written
  by calling the ingestion pipeline function, into the same trace; the gateway spans are named
  `messages <model>`, as every gateway span is.
- The demo job skips (`skipped_not_configured`, reason "credentials key not configured") without
  `CREDENTIALS_KEYS`, as it does without `ANTHROPIC_API_KEY`. An existing `demo` route and key are
  reused as they are, so before any provider call the job checks them: one attempt, no fallback,
  a single target on `demo-anthropic`, the key on that route, no cache TTL and no fault profile.
  Anything else skips the run (`skipped_not_configured`, reason "demo gateway configuration
  changed") without calling the provider.
- The demo job also skips (with a warning) if any billed demo LLM call this month is unpriced, since
  the budget could not be enforced. It runs at most one attempt per period (no paid retries).
- `cleanup_sessions` also prunes login attempts and throttle events older than a day, email tokens that
  are used or expired and older than a day, finished jobs older than 7 days, and completed idempotency
  outcomes past their 24 hours. Pending or ambiguous operation identities are retained indefinitely.

## Trace summaries: `error_message` (added 2026-10-08)

`TraceSummary` (trace list items and trace detail) gains `error_message: string | null` — the
status message of the earliest failed span (ties broken by span id), truncated to 500 characters.
`null` when no span failed or the failed span sent no message. Used by the Overview "Recent errors"
card and the trace list. Computed with a correlated subquery on the spans primary key.

## Price catalogue (added 2026-10-09)

- `GET /api/v1/prices` lists every row of the price table ordered by provider, `model_pattern`,
  `effective_from` and `min_prompt_tokens`; money is a decimal string. Since 2026-10-15 each row
  also carries `cache_write_5m_per_mtok` and `cache_write_1h_per_mtok` (`null` when the provider
  bills cache writes at the input rate, and for every row of the 2026-10-01 snapshot) and
  `min_prompt_tokens`, the smallest prompt the row prices (0 for the base tier). A model with a
  prompt-length tier has one row per tier; the row with the highest `min_prompt_tokens` not above
  the span's `input_tokens` prices the whole prompt. Any signed-in user may read it (session or access
  token); API keys get 403 `KEY_SCOPE`. There is no write endpoint: prices change through
  `spanlight sync-prices`.
- `GET /api/v1/projects/{project_id}/unpriced-models` needs `project:read` (an API key with
  `traces:read` may read its own project) and takes the usual `from`/`to` window. It groups LLM
  spans started in the window by provider and model, counting those with a model, both token
  counts and a NULL cost: the model matched no price at ingestion. Spans missing a model or a
  token count, and spans over the implausible token bound, are NULL-cost for another reason and are not listed, so the list can be shorter
  than the overview's `unpriced_calls`. Most-called first, at most 100 models.

## Price overrides (added 2026-10-09)

An organization can set its own rates for a model. The routes are under
`/api/v1/orgs/{org_id}/price-overrides`: `GET` (`org:read`) lists them ordered by provider,
`model_pattern`, `effective_from` and `min_prompt_tokens`, `POST` (`prices:override`, owners only) adds one and
returns 201, `DELETE /{override_id}` returns 204. Non-members get 404, and so does an override of
another organization.

- Body: `provider`, `model_pattern`, `input_per_mtok`, `output_per_mtok`, optional
  `cached_input_per_mtok`, `cache_write_5m_per_mtok` and `cache_write_1h_per_mtok` (USD per
  million tokens, not negative, below 1,000,000, at most six decimals; a missing cached or write
  rate falls back to the input rate), optional `min_prompt_tokens` (an integer >= 0, default 0;
  a negative or non-integer value is `422 VALIDATION_ERROR`) and optional `effective_from`
  (defaults to now; a time without an offset is UTC). `provider` and `model_pattern` are trimmed
  and stored lower-case, as in the price table. The response and the list echo all three new
  fields (the rates `null` when not set).
- The same provider, pattern, `effective_from` and `min_prompt_tokens` twice in one organization
  is `409 PRICE_OVERRIDE_EXISTS`; the same pattern with another `min_prompt_tokens` is a second
  tier of the override.
- **Tiers (since 2026-10-15):** an override is one tier of a model. Among the seed rows and
  overrides that match a span, the row with the highest `min_prompt_tokens` not above the span's
  `input_tokens` wins; ties keep the precedence below (longest pattern, override over seed, latest
  `effective_from`). So an organization that overrides only the base tier (`min_prompt_tokens: 0`)
  of `claude-haiku-5-5` keeps the seed price for prompts over 100,000 tokens, and must add a
  second override with `min_prompt_tokens: 100001` to change that tier too.
- Matching follows the seed prices: a pattern matches a model exactly or with a snapshot suffix
  (`-YYYYMMDD`, `-YYYY-MM-DD`, `-latest`), never by prefix. The longest matching pattern wins
  whatever its source; for equal patterns an override beats the seed row. An override applies to a
  span whose start time is at or after its `effective_from`.
- A span priced by an override stores `pricing_version` `override:<id>`. Spans already stored keep
  the cost they were priced with; adding or deleting an override affects spans ingested afterwards.
  Replaying a span (sending the same span id again through native ingestion) re-prices it with the
  overrides in force at replay time. A span the gateway recorded is never replayed over (see Span
  attribution under Gateway keys), so its cost stays as the gateway priced it.
- Audit events `price_override.create` and `price_override.delete` have target type
  `price_override` and the provider, pattern and `min_prompt_tokens` in their metadata.

## Email verification (added 2026-10-08)

Verification is soft: an unverified user uses the product normally. Two actions need a verified email address when email is configured (`409 EMAIL_UNVERIFIED`): turning on two-factor authentication and linking a sign-in provider.

- `User` gains `email_verified: boolean`, true once the owner of the address has proven it. It is on
  every response that embeds a user: signup, login, `GET /api/v1/auth/me` (as `user.email_verified`), members, API key creators and audit actors.
- `GET /api/v1/auth/me` gains a top-level **`email_verification_required`** boolean, next to `has_password`:
  true only when the server can send email, the caller's address is not yet verified and the caller is not the
  shared demo account (which is never asked and cannot receive email). It exists so the dashboard knows whether
  to ask for verification at all, since on a server without email no link can arrive.
- `POST /api/v1/auth/email/verify/request` (session and CSRF) → **202 `{"status": "accepted"}`** and
  queues a verification email for the signed-in user. The body is the `AcceptedOut` shape, meant for
  any request whose work is finished later by the worker. Checked in this order:
  1. 409 `NOT_CONFIGURED` when email is not configured. `detail` names `EMAIL_PROVIDER` and
     `EMAIL_CONSOLE_FILE`; the `console` provider counts as configured only when `EMAIL_CONSOLE_FILE`
     is set, since logging an address delivers nothing.
  2. 403 `FORBIDDEN` for the shared demo user. Everyone who starts a demo session is signed in as that
     one anonymous account, so no visitor may make the server send mail to its address.
  3. 409 `EMAIL_ALREADY_VERIFIED`.
  4. 429 `RATE_LIMITED` with `Retry-After` (whole seconds, rounded up) after **3 requests per user per
     hour**. The email sent at signup is not counted, and refused requests are not recorded, so
     retrying early does not extend the wait. The count lives in Postgres, so it holds across API
     replicas.
- `POST /api/v1/auth/email/verify/confirm` with `{"token"}` → **200 `User`**. It needs no session,
  because the link is often opened in a browser that is not signed in; the Origin check still applies
  and CSRF does not (there is no session to bind it to).
  - **404 `NOT_FOUND`, the same response for every bad token**: unknown, already used, expired, or
    issued for another purpose (a password-reset token). Nothing tells a caller which. A token
    presented to the wrong route is not spent.
  - Confirming an address that is already verified (with a second valid token) returns 200 and keeps
    the original verification time.
- **The link** is `{APP_BASE_URL}/verify-email#token=<token>`. The token is in the URL fragment, which
  browsers send neither to the server nor in a `Referer` header, so it stays out of access logs; the
  page reads the fragment and posts it to the confirm route.
- **The token** is 32 random bytes in URL-safe base64 (43 characters), stored only as its SHA-256,
  single use, and valid for 24 hours. Concurrent confirmations with one token succeed exactly once.
- Signup queues the verification email in the signup transaction when email is configured, so the
  account, its token and the queued email commit together. Without email configured nothing is
  queued and the user stays unverified.

## Password reset (added 2026-10-08)

Both routes need no session, because the person has forgotten their password. The Origin check still
applies and CSRF does not (there is no session to bind it to). Neither sets a cookie.

- `POST /api/v1/auth/password/forgot` with `{"email"}` → **202 `{"status": "accepted"}`** (`AcceptedOut`).
  - **The answer is the same for every address.** A known address, an unknown one and the demo user's
    get the same status and the same body; only a known, non-demo address also gets a token and a
    queued email. Unknown addresses queue nothing. Both kinds are counted by the limits below first,
    so hitting a limit says nothing about whether an account exists.
  - 409 `NOT_CONFIGURED` when email is not configured, with the same `detail` as the verification
    request. It is the operator's state, so it is the same for every address and is checked before
    the limits (such a request is not counted).
  - 429 `RATE_LIMITED` with `Retry-After` (whole seconds, rounded up) after **3 requests per email
    address per 15 minutes**, or **10 per client IP per 15 minutes**. The email address is compared
    case-insensitively. The email limit is checked first, then the IP limit, always in that order.
    Refused requests are not recorded, so retrying early does not extend the wait. The counts live in
    Postgres (`throttle_events`), so they hold across API replicas. The sign-in throttle is separate
    and unchanged: it still counts failed sign-ins in `login_attempts`.
  - Asking again retires the reset links sent before: **at most one reset link is live per user**.
    Verification links are not affected.
  - Validation: `email` must be a valid address (422 `VALIDATION_ERROR`).
- `POST /api/v1/auth/password/reset` with `{"token", "password"}` → **204**, no body. `password` is
  10–256 characters, the same rule as signup.
  - **404 `NOT_FOUND`, the same response for every bad token**: unknown, already used, expired, or
    issued for another purpose (a verification token). A token presented to the wrong route is not
    spent. A password that fails validation (422) does not spend the token either, so the link can be
    used again with a better one.
  - A successful reset is one transaction. It sets the new password hash; **ends every session** of
    the user; sets `email_verified_at` if it was unset, since the link reached the inbox (an earlier
    verification time is kept); marks the user's other unused reset links as used; and writes a
    `user.password_reset` audit event, with `actor` the user, `target` the user and `metadata`
    `{"via": "email"}`, to each org the user belongs to.
  - **No session survives the change.** A sign-in that was verifying the old password while the reset
    committed either is refused (401 `INVALID_CREDENTIALS`) or has the session it created ended by the
    reset; it never keeps one. The same holds for `spanlight reset-password`.
  - **It does not sign the user in.** The person signs in afterwards with the new password.
- **The link** is `{APP_BASE_URL}/reset-password#token=<token>`, with the token in the URL fragment for
  the same reason as the verification link. The page reads the fragment and posts it to the reset route.
- **The token** has the same format as the verification token (43 characters, stored only as its
  SHA-256, single use) and is valid for **1 hour**. Concurrent resets with one token succeed exactly once.
- **The demo user** cannot be reset by email: `forgot` treats its address like an unknown one, and it
  sends nothing.
- The reset email body, which holds the link, is kept in the notification outbox only until the row is
  settled. Once it is sent, or has failed for good, the stored payload is reduced to the subject.

## Sign in with GitHub and Google (added 2026-10-08)

A provider is **configured** when both its `OAUTH_<PROVIDER>_CLIENT_ID` and `OAUTH_<PROVIDER>_CLIENT_SECRET`
are set (a blank value counts as unset). Setting only one of a pair stops the app at startup, and the
message names the two variables, not their values. The callback URL to register with the provider is
`{APP_BASE_URL}/api/v1/auth/oauth/{provider}/callback`.

| Route | Auth | Behaviour |
|---|---|---|
| `GET /api/v1/auth/oauth/providers` | none | `[{"provider": "github"}, {"provider": "google"}]`, configured providers only, in that order |
| `GET /api/v1/auth/oauth/identities` | session | `[{"provider", "email", "created_at", "last_used_at"}]`, the caller's linked accounts, oldest first |
| `GET /api/v1/auth/oauth/{provider}/start?next=&intent=sign_in` | none | `302` to the provider; `404 NOT_FOUND` for an unknown or unconfigured provider; `410 OAUTH_LINK_NEEDS_CONFIRMATION` for `intent=link`, before any session check and without setting a state cookie; `422` for another `intent` |
| `POST /api/v1/auth/oauth/{provider}/link` | session + CSRF | Body `{password?, code?, next?}`; `200 {"url": "…"}` and `spl_oauth` after confirmation; `404 NOT_FOUND` for an unknown or unconfigured provider; `403 FORBIDDEN` for demo, `409 EMAIL_UNVERIFIED` for unverified accounts when email is configured; reauthentication errors below |
| `GET /api/v1/auth/oauth/{provider}/callback?code&state` | the `spl_oauth` cookie | `302`, always (see below); `404` for an unconfigured provider |
| `DELETE /api/v1/auth/oauth/{provider}` | session + CSRF | `204`; `404 NOT_FOUND` if that provider is not linked; `409 LAST_SIGN_IN_METHOD` if the user has no password and no other linked provider |

- **`start` signs in through a browser redirect; `intent=link` instead answers with a 410 problem+json.**
  Linking starts with the JSON POST above. A failed callback is a `302` to
  `{APP_BASE_URL}/login?error=<CODE>`, with `<CODE>` one of
  `OAUTH_STATE`, `OAUTH_PROVIDER_ERROR`, `EMAIL_UNVERIFIED_AT_PROVIDER`, `ACCOUNT_EMAIL_UNVERIFIED` or
  `OAUTH_ALREADY_LINKED`. Every query parameter of the callback is optional, so a malformed callback gets
  this redirect rather than a `422`. All of these responses carry `Cache-Control: no-store`.
- **The state cookie `spl_oauth`** is set by sign-in `start` or the confirmed link POST and cleared by
  every callback, whatever its outcome. It is httpOnly, `SameSite=Lax`, `Secure` when `APP_BASE_URL` is https, scoped to `Path=/api/v1/auth/oauth`
  and lives 10 minutes. Its value is signed with `SECRET_KEY` (HMAC-SHA256) and holds the `state` sent to
  the provider, the PKCE verifier, the provider, the intent, `next` and, for a link, the user who started
  it. The callback needs the cookie to be present, correctly signed, unexpired and for the same provider,
  and its `state` to equal the `state` query parameter (compared in constant time); otherwise it redirects
  with `OAUTH_STATE`, before anything is sent to the provider. This is what stops a login CSRF: a callback
  URL built from someone else's `code` has no matching cookie in the victim's browser.
- **`next`** must be a path that starts with exactly one `/`. Anything else (`//host`, `/\host`, a scheme,
  a control character anywhere, more than 2048 characters) becomes `/`. The default is `/` for a sign-in and
  `/settings/security` for a link. The redirect is always `{APP_BASE_URL}{next}`.
- **The provider exchange** uses the authorization-code flow with PKCE (`S256`). The access token is used
  for the profile calls only and is neither stored nor logged. Calls time out after 10 seconds. A refused
  code, an unreachable provider, a bad status or a malformed answer is `OAUTH_PROVIDER_ERROR`, as is the
  user declining at the provider (`error=access_denied`). Scopes: GitHub `read:user user:email`, Google
  `openid email profile`.
- **The profile**: GitHub's `/user` (id, name, login) plus `/user/emails` (the primary address and its
  `verified` flag); Google's userinfo (`sub`, `email`, `email_verified`, `name`). An email counts as
  verified only when the provider says so. A provider that reports no primary address gives no email.

**Resolution of a sign-in**, in this order:

1. An identity with this `(provider, subject)` exists: that user signs in. The subject is the provider's
   stable account id; a changed or unverified email does not matter.
2. Otherwise, if a user has the same email: the provider must say it is verified (else
   `EMAIL_UNVERIFIED_AT_PROVIDER`) and the local account's email must be verified (else
   `ACCOUNT_EMAIL_UNVERIFIED`); with both, the identity is linked and the user signs in. A user that already
   has a different account of the same provider linked gets `OAUTH_ALREADY_LINKED`. The shared demo account
   is never matched.
3. Otherwise, if the provider says the email is verified, a **new user** is created with no password,
   `email_verified_at` set, and the provider's name (the part of the email before `@` if there is none; at
   most 100 characters). If the email is not verified, or there is none, **no account is created**
   (`EMAIL_UNVERIFIED_AT_PROVIDER`): GitHub lets anyone attach an unverified address to their account, and an
   account created for it would keep that GitHub identity after the real owner of the address recovered it.

On success the callback creates a session exactly like password login (same cookies, same lifetimes) and
redirects to `{APP_BASE_URL}{next}`. Concurrent first sign-ins for one account create one user.

For a user with **two-factor authentication** on, the callback creates no session and sets no session
cookie. It redirects to `{APP_BASE_URL}/login/two-factor#challenge=<challenge>` instead (the challenge is in
the fragment, so no server sees it), and the page finishes with `POST /api/v1/auth/totp/verify`. `next` is
not carried over. What the callback wrote before that point stays: a new user, or an identity linked
because both emails are verified. That identity is the user's own provider account, and every sign-in
through it still needs the second factor.

**Linking** starts with `POST /api/v1/auth/oauth/{provider}/link`: the current password is required
when the account has one (`422 INVALID_PASSWORD`); an account without one needs a sign-in within the
last 10 minutes (`403 REAUTH_REQUIRED`). Two-factor accounts also need an authenticator or unused
recovery code (`422 TOTP_CODE_REQUIRED` or `INVALID_TOTP_CODE`). Failed password and second-factor proofs
are throttled per user under
`oauth_link_reauth` (5 in 15 minutes, then `429 RATE_LIMITED`); successful confirmation records no
attempt and commits any accepted code as spent before returning the authorization URL with `Cache-Control: no-store`.
The demo and email-verification checks run before confirmation. The old GET never falls through to sign-in.

The identity attaches to the signed-in user, who must be the user who started the flow, else `OAUTH_STATE`.
The provider's email is not checked: account ownership was confirmed before starting, and sign-in never
goes by that email. An account already linked to someone else, or a different account of the same provider
than the one the user already linked, is `OAUTH_ALREADY_LINKED`. Linking the same account is a no-op.
When email is configured, a newly attached identity queues a notice to the account's own address, not the
provider's address; no notice is queued for a no-op relink. Delivery runs asynchronously and never blocks
the link. The notice has no link and tells the owner to sign in, disconnect the provider under Settings,
Security, and reset the password if the connection was not theirs.

- **Only verified accounts can link, when email is configured.** Anyone can register an address that is not
  theirs, and a provider attached to that unproven account would keep a way in after the address's real
  owner recovered the account. So with email configured (`EMAIL_PROVIDER` set up, see `NOT_CONFIGURED`),
  `POST /auth/oauth/{provider}/link` answers **409 `EMAIL_UNVERIFIED`** for an unverified user, and the
  callback checks again and redirects with `ACCOUNT_EMAIL_UNVERIFIED`, linking nothing. Without email nobody
  can verify an address, and the email recovery that makes this dangerous cannot run, so linking stays
  allowed for unverified accounts.
- **The demo account cannot link**: `POST /auth/oauth/{provider}/link` answers **403 `FORBIDDEN`**,
  whether or not email is configured, and the callback refuses with `ACCOUNT_EMAIL_UNVERIFIED`. It is shared and
  anonymous, so a visitor's provider account would otherwise stay bound to it, show up in its identity
  list for later visitors and put the visitor's IP in the demo org's audit log.
- **Ruling: a link returns to `next`.** The login page sends signed-in users away, which would lose an error
  shown there, so for `intent=link` both success and failure redirect to `{APP_BASE_URL}{next}`; a failure
  appends `error=<CODE>` to the query string (`next` keeps its own query and fragment).
- **Unlinking** takes a lock on the user, so two simultaneous unlinks cannot remove every way to sign in.
  It works whether or not the provider is still configured.
- **Audit**: `user.oauth_link` (`metadata`: `provider`, and `via` of `email_match` or `link`) and
  `user.oauth_unlink` (`metadata`: `provider`) are written to each org the user belongs to, with `actor` and
  `target` the user. Creating a user through a provider writes nothing, since the user has no org yet.

**Users without a password**
- `GET /api/v1/auth/me` gains a top-level **`has_password`** boolean: false for a user who signed up with a
  provider and never set a password, and for the shared demo account. It is not on `UserOut`, which other
  people's profiles are also shown through.
- `POST /api/v1/auth/login` for such a user answers exactly as for an unknown address: **401
  `INVALID_CREDENTIALS`**, after a dummy password verification so it takes as long, and counted as a failed
  attempt.
- Such a user can set a password with the password reset flow; the email proves the inbox.

## Password reset and linked providers (added 2026-10-08)

A password reset that **verifies a previously unverified email** (the first time the address is proven) also
**removes every sign-in provider linked to that user**, in the same transaction, and writes a
`user.oauth_unlink` audit event per removed provider to each org the user belongs to, with `metadata`
`{"provider", "reason": "password_reset"}`. Until then the address was unproven, so whoever registered it
could have attached a provider that would otherwise stay on the account after the owner recovered it. The
owner can link their own providers again afterwards. A reset for an account whose email was already
verified leaves its providers alone. `spanlight reset-password` (the admin CLI) changes neither.

## Two-factor authentication (added 2026-10-08)

Time-based one-time passwords (RFC 6238: HMAC-SHA1, 6 digits, 30-second steps) with recovery codes. It
needs `CREDENTIALS_KEYS`, which seals the secret in the database (AES-256-GCM, see `NOT_CONFIGURED`).

| Route | Auth | Request | Response |
|---|---|---|---|
| `GET /api/v1/auth/totp` | session | | `{"enabled", "enabled_at", "recovery_codes_remaining", "legacy_recovery_codes"}` |
| `POST /api/v1/auth/totp/setup` | session + CSRF | | `{"secret", "otpauth_url"}`; replaces a pending secret; `409 TOTP_ALREADY_ENABLED`; `409 NOT_CONFIGURED` without `CREDENTIALS_KEYS`; `403 FORBIDDEN` for the demo account |
| `POST /api/v1/auth/totp/enable` | session + CSRF | `{"code"}` | `{"recovery_codes": [10 strings]}`; `422 INVALID_TOTP_CODE`; `409 TOTP_ALREADY_ENABLED`; `409 EMAIL_UNVERIFIED`; `403 FORBIDDEN` for the demo account |
| `POST /api/v1/auth/totp/disable` | session + CSRF | `{"code"}` (TOTP or recovery) | `204`; `422 INVALID_TOTP_CODE`; `409 TOTP_NOT_ENABLED`; `429` |
| `POST /api/v1/auth/totp/verify` | none (Origin check) | `{"challenge", "code"}` | `200` `LoginOut` with cookies; `401 INVALID_TOTP_CODE`; `401 TOTP_CHALLENGE_INVALID`; `429` |

- **`legacy_recovery_codes`** is `true` when two-factor authentication is on and at least one unused
  recovery code is in the legacy 10-character format (`recovery_codes.code_length` NULL or 10); `false`
  when every unused code is in the 28-character format, when none is left, and when two-factor
  authentication is off. Sign-in, disable and every other route that accepts a recovery code accept both
  formats; enable still issues 10-character codes.
- **Login now returns `LoginOut`**, a union discriminated by `status`: `{"status": "signed_in", "user": User}`
  with the session cookies set, as before but wrapped, or `{"status": "totp_required", "challenge",
  "expires_at"}` with **no cookies** when the password was right and the account has two-factor
  authentication. A wrong password still answers `401 INVALID_CREDENTIALS` before any of this, so the
  challenge only ever means "the first step passed".
- **The challenge** is signed with `SECRET_KEY` (HMAC-SHA256, its own signing context) over the user id, an
  expiry, a random nonce and a fingerprint of the user's password, and lasts 5 minutes. It is not stored. It
  signs nobody in by itself; it names whom a code is for. Expired, forged, malformed, for a user that does
  not exist, for a user whose two-factor authentication has been turned off since, and issued before the
  user's password changed: all `401 TOTP_CHALLENGE_INVALID`.
- **Ruling: a challenge does not outlive a password change.** The fingerprint is the first 16 bytes
  (hex) of SHA-256 over the stored password hash, or a fixed value for an account with no password. `verify`
  recomputes it from the user row it has locked, so any change of the password (a reset by email, the
  admin CLI, setting a first password on a provider-only account) ends every open challenge of that user,
  and the person signs in again with the new password. A password is often replaced because it leaked, and
  a sign-in that passed the first step with the old one must not become a session afterwards. The token is
  signed, not encrypted, and carries only the truncated digest, never the hash. The refused attempt is
  not counted as a failed sign-in.
- **Ruling: a sign-in sees two-factor authentication being turned on while it runs.** The password check is
  slow, so a person can finish enabling two-factor authentication in another browser while a password
  sign-in (or a GitHub/Google callback) for the same account is in flight. Both read the user row under a
  shared lock after the first step and decide from that read whether to issue a challenge or a session, so
  the late sign-in gets `totp_required` (or the redirect to the second step) and never a password-only
  session.
- **Codes.** A code is accepted for the current 30-second step and one step either side. It is accepted
  once: the step of the last accepted code is stored, and a code for an earlier or equal step is refused,
  so a code that was seen cannot be replayed. The code that enables two-factor authentication counts as
  used, so signing in right after enabling needs the next code. Spaces and hyphens in a typed code are
  ignored.
- **Recovery codes.** `enable` returns 10 codes of 10 characters from `a-z2-7`, shown as `abcde-fghij`,
  once and never again. Only their SHA-256 is stored. A recovery code is accepted wherever a code is
  (`verify`, `disable`), case-insensitively and without the hyphen, and works once. `GET /auth/totp`
  reports how many are left. `disable` deletes all of them, and `enable` makes a fresh set.
- **Two checks on one account never both succeed with one code.** `verify`, `enable` and `disable` read the
  user row `FOR NO KEY UPDATE`, so two requests presenting the same code run one after the other and the second is
  refused.
- **Throttling.** Wrong codes at `verify` are recorded as failed sign-ins for the account's email and the
  client IP, so they share the password's limit: 5 failures per email (20 per IP) in 15 minutes, and the next
  attempt is `429` with `Retry-After`, checked before the code is looked at. The user row is locked before
  the failures are counted, so concurrent attempts cannot overshoot the limit. A throttled request records
  nothing. `disable` needs a code too, and a stolen session must not be able to try them all, so it allows
  **5 attempts per user per 15 minutes** (`429 RATE_LIMITED`); this limit is independent of the sign-in one.
- **Ruling: `enable` needs a verified email when email is configured** (`409 EMAIL_UNVERIFIED`, checked
  before the code), for the reason given under linking providers: anyone can register an address that is
  not theirs, and a second factor set on that account would outlast the real owner's recovery. Without
  email configured nobody can verify an address, so the rule does not apply.
- **Ruling: `enable` without a `setup` is `422 INVALID_TOTP_CODE`**, with a `detail` that says to start the
  setup first; there is no secret for any code to be right for. `setup` never reveals an existing secret:
  it answers `409 TOTP_ALREADY_ENABLED` once enabled, and replaces the secret before that.
- **Ruling: the demo account cannot set up or enable two-factor authentication** (`403 FORBIDDEN`): it is a
  single shared, anonymous account, and one visitor turning it on would lock every later visitor out.
- **Secrets are returned once and never logged.** The `setup` response carries `secret`, the `enable`
  response carries the recovery codes, and both are sent with `Cache-Control: no-store`. The secret is
  stored sealed, with the id of the key it was sealed under. If the secret can no longer be opened (the key
  left `CREDENTIALS_KEYS`), signing in fails closed instead of skipping the second factor; recovery codes
  still work.
- **Operator recovery.** Someone who lost both the authenticator app and the recovery codes cannot turn
  two-factor authentication off themselves, since that needs a code. `spanlight reset-2fa --email <address>`
  does it from the host: it clears the secret, the stored step and every recovery code in one transaction
  and writes a `user.totp_disable` audit event to each org of the user with no actor and `metadata`
  `{"via": "cli"}`, then prints one line. An unknown address exits non-zero and changes nothing; a user
  without two-factor authentication exits zero, says so and writes nothing. The password and the sessions
  are not touched (`spanlight reset-password` revokes sessions). The user then signs in with the password
  alone and can enrol again; in an org that requires two-factor, they must.
- **`GET /api/v1/auth/me` gains a top-level `totp_enabled` boolean**, next to `has_password`. It is not on
  `User`, which other people's profiles are also shown through.
- **Audit**: `user.totp_enable` and `user.totp_disable` are written to each org the user belongs to, with
  `actor` and `target` the user and no `metadata`. A failed attempt writes nothing.

**Requiring it for an organization**

- `PATCH /api/v1/orgs/{org_id}` with `{"require_2fa": true|false}` needs the owner-only permission
  `org:security` (admins get `403 FORBIDDEN`, non-members `404`). `require_2fa` must be a boolean: `null`
  or anything else is `422 VALIDATION_ERROR`. Setting it to its current value is a no-op: `200`, no audit
  event. The same route also renames the organization; see Organization and project administration.
- Turning it **on** needs `CREDENTIALS_KEYS` (else `409 NOT_CONFIGURED`) and two-factor authentication on the
  owner's own account (else `409 TWO_FACTOR_NOT_ENABLED`), so the owner can always meet the rule they set.
  Turning it off needs neither. Each change writes an `org.update` audit event whose `metadata` has
  `"require_2fa": {"from": <bool>, "to": <bool>}`.
- While it is on, a member of that org without two-factor authentication gets **`403 TWO_FACTOR_REQUIRED`**
  on every route scoped to the org or one of its projects. Membership is checked first, so a non-member
  still gets `404`; the check comes before the role check. `/api/v1/auth/*` is not affected, which is how
  the member turns two-factor on, and `GET /auth/me` still lists the org. Ingestion with an API key is not
  affected: a key is not a person signing in.
- A member who turns their own two-factor authentication off while an org of theirs requires it is locked
  out of that org until they enable it again. Nothing prevents it.

## API key scopes, expiry and bearer requests (added 2026-10-08)

A project API key (`spl_live_…`) used to do one thing, ingest. It now carries scopes and may expire, and a
key can read its own project through the dashboard API.

| Scope | Allows |
|---|---|
| `ingest:write` | `POST /v1/traces` and `POST /v1/otlp/traces` |
| `traces:read` | the read routes listed below, for the key's own project |
| `scores:write` | `POST /v1/scores` (added 2026-10-11) |
| `prompts:read` | `GET /v1/prompts/{name}` (added 2026-10-11) |

- **Creating a key.** `POST /api/v1/projects/{project_id}/keys` takes `{"name", "scopes"?, "expires_at"?, "password"?, "code"?}`.
  Read scopes require session-based owner confirmation as described above; write-only keys do not.
  `scopes` is a non-empty list of the values above and defaults to `["ingest:write"]`; repeated values are
  stored once, in the order first given. An unknown scope, an empty list, or an `expires_at` that is not in the
  future is `422 VALIDATION_ERROR` (`errors[].field` is `scopes…` or `expires_at`). `expires_at` is an ISO-8601
  time; one without an offset is read as UTC, and `null` (the default) means the key never expires. The
  database enforces the scope list as well (`api_keys_scopes_check`).
- **Shapes.** `ApiKey` gains `scopes` (list of strings) and `expires_at` (time or `null`), in the list and in
  the 201 response. The `key.create` audit event's `metadata` gains `scopes` and `expires_at`. Keys created
  before this change have `["ingest:write"]` and no expiry, so none of them changes behaviour.
- **Ingestion.** A key without `ingest:write` gets `403 KEY_SCOPE` on both ingestion routes.
- **Expiry.** A key at or past its `expires_at` is `401 KEY_EXPIRED`, on ingestion and on reads. This is only
  said to a caller who proved they hold the key: a wrong secret is `401 UNAUTHORIZED` whatever the key's state,
  and a revoked key is `401 UNAUTHORIZED` even if it has also expired.
- **Revocation delay.** Each api process caches the key rows it has looked up for `API_KEY_CACHE_TTL_SECONDS`
  (default 10, `0` turns it off), so revocation takes effect within `API_KEY_CACHE_TTL_SECONDS` on each api
  process. The process that served the revoke, or the deletion of the key's project or organization, drops its
  copy at once; a revocation through SQL waits out the TTL everywhere. The secret, `revoked_at` and
  `expires_at` are still checked on every request, so a wrong secret and a key whose expiry has passed are
  refused at once; only rows that exist are cached. Personal access tokens and sessions are not cached.
- **Reading with a key.** A key with `traces:read` may call these routes, and only for its own project:
  `GET /api/v1/projects/{project_id}/traces`, `…/traces/{trace_id}`, `…/sessions`, `…/filters`,
  `…/metrics/overview`, `…/metrics/timeseries`, `…/metrics/models`, `…/releases`, `…/releases/compare`, `…/users` and
  `…/users/{external_user_id}`. Responses are the same as for a session.
  - The project in the path must be the key's. Any other project, existing or not, is `404 NOT_FOUND`, the same
    answer a non-member gets, and the check comes before the scope check. Row-level security is bound to the
    key's project for the request, as it is for a member.
  - For its own project, a key without `traces:read` is `403 KEY_SCOPE`.
  - Every other `/api/v1` route answers an API key with `403 KEY_SCOPE`. That includes the routes that only a
    session may use (`/auth/*`, creating an organization, accepting an invite) and the routes that need no
    sign-in at all (signup, login, email verification, password reset, `POST /auth/totp/verify`,
    `POST /demo/session` and the `/auth/oauth/…` routes): a key is refused there rather than served as an
    anonymous request, and nothing is created or signed in. A key never has an organization role, so it
    cannot manage keys, members or projects.
  - A bearer that is not a valid, unrevoked, unexpired key is `401` on every `/api/v1` route (`UNAUTHORIZED`,
    or `KEY_EXPIRED` for an expired key), before any of the above.
  - A key is not a user, so reads with it are not subject to `TWO_FACTOR_REQUIRED`, which is a check on a
    person's account. Creating the key is: it needs a session, and an organization that requires two-factor
    authentication refuses a member without it (see Two-factor authentication).
  - Reads update `last_used_at` like ingestion (at most once a minute), including requests that are then
    refused with 403 or 404, since the key did authenticate.
- **Bearer requests ignore cookies.** When a request to `/api` has an `Authorization: Bearer …` header, its
  `Cookie` header is dropped before routing and the CSRF and `Origin` checks are skipped: a bearer credential
  is not attached by the browser on another site's behalf. The header is never combined with, or replaced by,
  a cookie. A bearer that is empty or carries a key that is malformed or unknown is `401 UNAUTHORIZED` even
  when the request also has a valid session cookie. The scheme name is matched case-insensitively. A page on
  another site cannot add the header to a request without a CORS preflight, and the API sends no CORS headers.
- **Only `Bearer` counts.** Any other `Authorization` scheme (Basic, Negotiate, Digest, or an empty value) is
  ignored: the request keeps its cookies and is checked as if the header were absent, including the `Origin`
  check and CSRF. Browsers attach Basic and Negotiate credentials by themselves when a proxy in front of the
  app asks for them, so treating those as a bearer would let a cross-site request skip the `Origin` check
  (a login CSRF). A signed-in dashboard request that happens to carry such a header keeps working through its
  cookie.

## Personal access tokens (added 2026-10-08)

A personal access token (PAT, `spl_pat_<12 characters>_<32 characters>`, lowercase base32) is a credential a
person creates for scripts and tools. It acts as that person on the dashboard API, with their organization
roles, and never as more than its own scope allows. It is sent as `Authorization: Bearer spl_pat_…`. Only a
signed-in browser session manages tokens.

| Route | Auth | Request | Response |
|---|---|---|---|
| `GET /api/v1/auth/tokens` | session | none | `[{id, name, prefix, scope, created_at, expires_at, last_used_at}]`, active tokens, newest first |
| `POST /api/v1/auth/tokens` | session | `{"name", "scope", "expires_at"?, "password"?, "code"?}` | `201`, the same object plus `"token"`; `422 INVALID_PASSWORD`, `TOTP_CODE_REQUIRED`, `INVALID_TOTP_CODE`; `403 REAUTH_REQUIRED`; `429 RATE_LIMITED`; `409 NOT_CONFIGURED` |
| `DELETE /api/v1/auth/tokens/{token_id}` | session | none | `204` |

- **Creating.** `name` is 1 to 100 characters. `scope` is `read` or `write` and has no default: leaving it out,
  or sending another value, is `422 VALIDATION_ERROR`. `expires_at` follows the rules for API keys: an ISO-8601
  time in the future (one without an offset is UTC), or `null` (the default) for a token that never expires.
  The 201 carries `Cache-Control: no-store`.
- **Reauthentication applies to both scopes.** Creating a token requires the current `password` when the account has one, plus an authenticator or unused recovery `code` when two-factor authentication is enabled; passwordless accounts need a sign-in within the last 10 minutes. Failed password and second-factor proofs are limited to five per user per 15 minutes under `token_create_reauth`; successful proofs do not count; missing two-factor encryption configuration returns `409 NOT_CONFIGURED`.
  This prevents a stolen password-account session from becoming a durable bearer token; signing out other sessions ends sessions only, so existing tokens must be revoked separately.
- **The secret is shown once.** `token` is in the 201 response and nowhere else. The list, `GET /auth/me` and
  every later response omit it, and the database keeps only the SHA-256 of the secret. The `prefix`
  (`spl_pat_` and 12 characters) is what the list shows to tell tokens apart. A token cannot be recovered; create
  another.
- **Listing** returns the caller's tokens that can still be used: revoked and expired tokens are not listed.
- **Revoking** sets `revoked_at` and is idempotent: revoking a revoked token is another `204` and keeps the first
  time. A token that does not exist, or belongs to someone else, is `404 NOT_FOUND`, and revoking never reveals
  which. The revoked token is `401 UNAUTHORIZED` from its next use.
- **The demo account cannot create tokens** (`403 FORBIDDEN`). Every demo visitor is the same user, so a token
  would outlive the visit and be usable by anyone who saw it.
- **Creating and revoking are logged**, not audited: the structured logs `pat_created` and `pat_revoked` carry
  the user id, token id and scope (and the expiry, for creation), and never the token or its secret. A token
  belongs to a user and not to an organization, so there is no organization audit event for it.

**What a token may do**

- **Memberships are read on every request.** A token has no permissions of its own. The organization or
  project in the path is looked up against the owner's memberships on each call, so removing the member, or
  changing their role, takes effect on the next request. A project or organization the owner does not belong to
  is `404 NOT_FOUND`, the answer a session gets, and that is decided before the scope or the role.
- **Scope.** Every permission is classed `read` or `write`. `org:read`, `project:read` and `audit:read` are
  `read`; every other permission is `write`. A `write` token may use non-session-only routes allowed by its owner's role; it cannot invite, change member roles, remove members, leave an organization, delete an organization or project, or create API keys with read scopes. A `read`
  token is refused with `403 TOKEN_SCOPE` on a `write` permission, and also on any method other than GET, HEAD
  and OPTIONS. Member removal (`DELETE /orgs/{org_id}/members/{user_id}`), including self-leave,
  organization deletion (`DELETE /orgs/{org_id}`) and project deletion (`DELETE /projects/{project_id}`)
  are session-only, so both token scopes get
  `403 SESSION_REQUIRED` before permission checks. Note that listing invites needs `member:manage`, which is a
  `write` permission, so a `read` token cannot list invites. The checks run in this order: a non-member is
  `404`, then `403 TWO_FACTOR_REQUIRED`, then `403 FORBIDDEN` for a role without the permission, then
  `403 TOKEN_SCOPE`. A token is therefore never told anything a session of the same user would not be.
- **Two-factor authentication applies.** In an organization that requires it, a token whose owner has not
  turned it on gets `403 TWO_FACTOR_REQUIRED` on the organization's routes, like their session. `GET /auth/me`
  still answers, so a tool can tell whose token it is.
- **Bearer requests ignore cookies, `Origin` and CSRF**, as for API keys: the `Cookie` header is dropped and a
  token is never combined with a session. A request that carries a token and the cookies of another user is
  served as the token's user. A bearer that is malformed, unknown, or revoked is `401 UNAUTHORIZED`, even when
  a valid session cookie is also sent.
- **Expiry.** A token at or past its `expires_at` is `401 TOKEN_EXPIRED`, on every `/api/v1` route. As for API
  keys this is only said to a caller who proved they hold the token: a wrong secret is `401 UNAUTHORIZED`
  whatever the token's state, and a revoked token is `401 UNAUTHORIZED` even if it has also expired.
- **`last_used_at`** is written at most once a minute, including for requests that are then refused with 403 or
  404, since the token did authenticate.

**Where a token is accepted**

- Organization and project routes guarded by permissions, except session-only routes, including invite creation, member role changes, member removal (also self-leave), organization or project deletion and creating API keys with read scopes, under the rules above.
  These include the read routes an API key with `traces:read` may use, which a token reaches in every project
  its owner belongs to and not only one.
- `GET /api/v1/auth/me`, which answers with the owner's account and memberships. It does not set cookies for a
  token.
- Nowhere else. Every route that needs a signed-in session answers a token with `403 SESSION_REQUIRED`: all of
  `/api/v1/auth/*` except `GET /auth/me` (so a token cannot create, list or revoke tokens, change two-factor
  authentication, or manage sessions or linked accounts), `POST /orgs`, `POST /orgs/{org_id}/invites`,
  `PATCH /orgs/{org_id}/members/{user_id}`, `DELETE /orgs/{org_id}/members/{user_id}`,
  `DELETE /orgs/{org_id}`, `DELETE /projects/{project_id}`, `POST /invites/preview` and `POST /invites/accept`. So do the routes that need no sign-in (signup, login, email verification, password
  reset, `POST /auth/totp/verify`, `POST /demo/session`, `/auth/oauth/…`): a token is refused there rather than
  served as an anonymous request. An API key gets `403 KEY_SCOPE` on all of these, as before.
- A token is not an API key: on `POST /v1/traces` and `POST /v1/otlp/traces` it is `401 UNAUTHORIZED`, and an
  API key on the token routes is `403 KEY_SCOPE`.

Bearer reads of `/api/v1` (`GET` and `HEAD`, with a token or an API key) are rate limited per credential: 20
requests a second with bursts of 40, counted once the credential is known to be valid. Over the limit the answer
is `429 RATE_LIMITED` with `Retry-After`. Bearer writes and signed-in browsers are not limited per credential.

## Organization and project administration (added 2026-10-09)

| Route | Permission | Request | Response |
|---|---|---|---|
| `PATCH /api/v1/orgs/{org_id}` | `org:update` (admin, owner); `org:security` (owner) for `require_2fa` | `{"name"?, "require_2fa"?}` | `200` `Org`; audit `org.update` |
| `DELETE /api/v1/orgs/{org_id}` | `org:delete` (owner session and account-owner proof) | `{"confirm": "<org slug>", "password": "<current password>", "code": "<code when 2FA is on>"}` | `204` |
| `DELETE /api/v1/projects/{project_id}` | `project:delete` (admin or owner session and account-owner proof) | `{"confirm": "<project slug>", "password": "<current password>", "code": "<code when 2FA is on>"}` | `204`; audit `project.delete` |

**Renaming**

- `PATCH /orgs/{org_id}` takes `name`, `require_2fa`, or both. At least one is required: an empty body is
  `422 VALIDATION_ERROR`. A field that is left out is left alone, and `null` is not a way to leave it out: it
  is a `422` too (the OpenAPI document lists the fields as nullable, but the route refuses `null`). Unknown
  fields are `422`. `name` follows the rules for creating an organization: trimmed, 1 to 100 characters.
- A rename changes the name only. The `slug` stays as it was, because it is what a deletion asks to be typed
  out and what links and the audit log refer to.
- Each field has its own permission and a request with both needs both: an admin who sends `require_2fa`,
  alone or with a `name`, gets `403 FORBIDDEN` and nothing is applied. If turning `require_2fa` on is
  refused (`409 NOT_CONFIGURED`, `409 TWO_FACTOR_NOT_ENABLED`), a `name` sent with it is not applied either.
- Only values that change are applied. Sending the current values is a no-op: `200`, no audit event. A change
  writes one `org.update` event whose `metadata` lists just the changed fields, each as
  `{"from": …, "to": …}`: `{"name": {"from": "Acme", "to": "Acme Labs"}}`, or both `name` and `require_2fa`.

**Deleting**

- The caller types the slug of the organization (or project) being deleted as `confirm`. It is compared
  exactly as typed: not trimmed, and case-sensitive, so the display name does not match. A wrong value is
  `422 CONFIRMATION_MISMATCH` and nothing is deleted. A body without `confirm`, or with something that is
  not a string of at most 200 characters, is `422 VALIDATION_ERROR`. Permission is checked first, so a caller
  who may not delete gets `403 FORBIDDEN` (a non-member `404`) whatever they typed.
- **Organization.** Its projects are deleted first, with their traces, spans and API keys, and then the
  organization, with its memberships, invites and audit events, all in one transaction: either all of it is
  deleted or none is. It is synchronous, which is fine for the organizations this serves. People are not
  deleted: they simply no longer belong to it, so `GET /auth/me` stops listing it. Its API keys stop working
  (`401`). An organization has no audit log left to write to, so the deletion is logged instead: the structured
  log `org_deleted` carries `org_id`, `project_ids` and `actor_user_id`, and nothing else.
- **Project.** Its traces, spans and API keys are deleted with it. The organization's audit log keeps a
  `project.delete` event, written in the same transaction, with `target_type` `project`, `target_id` the
  project's id and `metadata` `{"name": "<name>", "slug": "<slug>"}`, since the project can no longer be looked
  up. Its slug can be used again by a new project.
- **The demo organization** cannot be renamed, have its settings changed, or be deleted, and neither can its
  projects: `403 FORBIDDEN`.
- Organization and project deletion are session-only and check account-owner proof after the slug.
  Every token gets `403 SESSION_REQUIRED`. Renames still accept a personal access token with the
  `write` scope. An API key is `403 KEY_SCOPE`.

## Idempotency keys (added 2026-10-09)

A `POST` route that accepts an `Idempotency-Key` header can be retried safely: it runs once, and a retry is
answered with the first answer. A route that accepts the header says so and lists it among its parameters in
the OpenAPI document; on any other route the header is ignored.

- **The header** is optional. A key is 1 to 128 visible ASCII characters (no spaces, control characters or
  non-ASCII); anything else is `422 VALIDATION_ERROR` with `errors[].field` `Idempotency-Key`, and the route
  does not run. A request without the header behaves as it always did and nothing is stored.
- **Whose key it is.** A key belongs to the caller that sent it: to the user for a browser session or a
  personal access token, so a script and the dashboard acting as the same user share their keys, and to the
  API key for an API key. Different callers can use the same key without affecting each other.
- **Which request it was.** Two requests are the same when their method, path and body match. A JSON body is
  compared as JSON, so key order and whitespace do not matter. The query string is not part of the
  comparison, so routes that accept the header take their parameters in the body.
- **First request.** The route runs. Its status, JSON body and `Content-Type` are kept for 24 hours.
- **Same key, same request, after the first has answered.** The kept status and body are returned with the
  original `Content-Type` and `Idempotent-Replayed: true`, and the route does not run again. Other response
  headers are not replayed: the replay has the `X-Request-ID` of the retry.
- **Same key, different request.** `422 IDEMPOTENCY_MISMATCH`, whether the first request has answered or not.
  Send a new key for a different request.
- **Same key while the first request is still running.** `409 IDEMPOTENCY_IN_PROGRESS`; retry in a moment. A
  first request that has not answered after 60 seconds returns `409 IDEMPOTENCY_OUTCOME_UNKNOWN`.
  Time passing never authorizes another execution. A still-live original request may later complete;
  retrying with the same key checks for its result.
- **What is kept.** Every `2xx` and `4xx` answer, including a `422` for a body the route rejects, so a client
  that fixes a rejected request must send it under a new key. A `5xx` is never kept, but its operation
  identity remains pending because external effects may already have occurred. Authentication failures (`401`, `403 CSRF_FAILED`, `403 ORIGIN_NOT_ALLOWED`) and refusals
  by the route's permission check (`403`, `404`) come before the key is looked at, so they are never kept.
- **A replay is authorized like the request it replays.** The permission check runs again before the key is
  looked at, so a caller who has lost access since, such as a member who was removed or a token that was
  revoked, gets the `401`, `403` or `404` the original request would now get, not the kept answer.
- **JSON only, up to 1 MiB.** The kept body is JSON. If a route answers with anything else (another content
  type, a file), or with a JSON body of more than 1 MiB, the answer is delivered as it is but cannot be kept,
  and the operation identity remains pending.
- **Commit and recovery.** Export, experiment and erasure receipts commit atomically with their domain
  work. Alert tests commit an honest pending delivery receipt with their outbox rows, then update it
  with the final delivery outcome. Playground results persist before returning; replay results commit
  with their ledger settlement. A retry recovers these receipts even if HTTP response persistence fails.
  Process death after an external success but before its result is stored remains explicitly unknown;
  it never silently repeats the external call. This does not promise exactly-once provider execution.
- **Retention.** Known completed outcomes retain the existing 24-hour key reuse contract, counted from
  reservation. Pending or ambiguous operations are retained indefinitely, including by cleanup.
  No retry without a key is deduplicated.

## Exports (added 2026-10-09)

- **Trace exports** are asynchronous. `POST /api/v1/projects/{id}/exports` answers `202` with the export in
  status `queued`; the `create_export` job writes the file to object storage and moves it to `running`, then to
  `done` or `failed`. Poll `GET .../exports/{export_id}` (or the list) for the status. It needs object storage:
  without `S3_BUCKET`, `S3_ACCESS_KEY` and `S3_SECRET_KEY` the request is `409 NOT_CONFIGURED`.
- **Who may export.** `export:create` is held by members, admins and owners; a viewer is `403`. A session or a
  personal access token with the `write` scope can create one; an API key cannot (`403 KEY_SCOPE`). The routes
  accept an `Idempotency-Key`: a retry with the same key and body returns the same export.
  Like any answer to a keyed request, a `409 NOT_CONFIGURED` is kept for 24 hours and replayed for the same key and
  body, so after turning object storage on, retry with a new key.
- **Filters.** `filters` takes the trace-list filters under the same names (`from`, `to`, `environment`, `release`,
  `model`, `status`, `error_class`, `user_id`, `session_id`, `tag`, `q`) with the same meaning (`error_class` is one of
  the nine classes and keeps traces with at least one span of that class). `from` and `to` are required and
  `to - from` is at most 90 days; a time without an offset is UTC. An unknown filter is `422`.
- **Size limit.** More than 100 000 matching traces end the export as `failed` with `error_code`
  `EXPORT_TOO_LARGE`, and the job does not retry. The `error_code` values are `EXPORT_TOO_LARGE`, `NOT_CONFIGURED`
  (storage was switched off after the request), `EXPORT_TIMEOUT` (a read ran past two minutes; not retried) and
  `EXPORT_FAILED` (every attempt failed, or the job was lost and cleanup gave up on it after 24 hours).
- **Download links.** `download_url` is present only while the status is `done`, in the list as well as on a single
  export, and is a presigned link valid for one hour. Fetch the export again (`GET .../exports/{export_id}`) for a
  fresh link; none is given once `expires_at` has passed. A file is deleted 7 days after the export completed and
  the export becomes `expired`, with no link. Deleting a project deletes its export files too.
- **File contents.** CSV has one row per trace with the columns `trace_id, name, started_at, ended_at, duration_ms,
  status, environment, release, user_id, session_id, span_count, error_count, input_tokens, output_tokens,
  cost_usd, tags`, CRLF line ends and UTF-8. `status` is `error` when the trace has a failed span, else `ok`. An
  unknown value is an empty cell, `cost_usd` is a decimal string, and tags are joined with `;`. A cell that starts
  with `=`, `+`, `-`, `@`, a tab or a carriage return is prefixed with `'` so that a spreadsheet does not run it as
  a formula. JSONL has one JSON object per line: the fields of the trace detail endpoint plus `status`, with the
  spans nested under `spans`. Both are ordered newest trace first.
- **Audit log filters.** `GET /api/v1/orgs/{id}/audit` accepts `action` (exact match), `actor_id`, `from`
  (inclusive) and `to` (exclusive); all are optional. `from` must be earlier than `to`.
- **Audit log CSV.** `GET /api/v1/orgs/{id}/audit/export.csv` takes the same filters and streams the matching
  events as CSV (`id, created_at, action, actor_id, actor_email, target_type, target_id, ip, metadata`, with
  `metadata` as JSON), newest first, under the same formula protection. More than 50 000 matching events are
  `422 EXPORT_TOO_LARGE`, answered before anything is sent; narrow the filters. Like the other audit routes it
  needs `audit:read`.

## Provider credentials (added 2026-10-09)

- **Routes.** `GET /api/v1/orgs/{id}/credentials` needs `org:read` (any member). Adding (`POST`), rotating
  (`POST .../{credential_id}/rotate`), checking (`POST .../{credential_id}/check`) and deleting (`DELETE
  .../{credential_id}`) need `credentials:manage`, which only owners hold; an admin is `403`, a non-member `404`.
  The check calls the provider with the organization's key, so it is an owner action too.
- **Owner proof for a new host.** Creating a credential with `base_url` also requires a session
  and account-owner confirmation: `password` (or a sign-in within 10 minutes for passwordless
  accounts), plus `code` when two-factor authentication is enabled. Tokens get
  `403 SESSION_REQUIRED`. Crypto configuration and URL/host validation precede proof; a
  service refusal after proof still spends the code. Proof fields never reach the service,
  audit metadata or logs. Creating without `base_url`, rotating, checking and deleting are
  unchanged. A credential's base URL cannot be changed; routes only select a `credential_id`.
- **The key is write-only.** `api_key` is accepted in the create and rotate bodies, trimmed of surrounding
  whitespace, and never returned. Responses that describe a credential carry `Cache-Control: no-store`. The routes
  take no `Idempotency-Key`, so that no copy of a request body with a key in it is kept anywhere.
- **Base URL.** `base_url` is required for `openai_compatible` and refused for `openai` and `anthropic` (`422`,
  field `base_url`). It must be `https://`, without a user name, password, query or fragment, and its host must
  resolve to public addresses only; trailing slashes are removed. Any failure is `422 VALIDATION_ERROR` with
  `errors[].field` `base_url`, including a host that does not resolve. With `GATEWAY_ALLOW_INSECURE_BASE_URLS=true`
  `http://` and private addresses are accepted. Rotating re-checks the stored base URL against the current policy.
- **Errors.** `409 NOT_CONFIGURED` when `CREDENTIALS_KEYS` is not set (create, rotate and check); `409
  CREDENTIAL_NAME_TAKEN` for a name already used in the organization (names are compared exactly, after trimming);
  `409 CREDENTIAL_IN_USE` when deleting a credential that a gateway route targets.
- **Check.** `POST .../check` lists the provider's models with the key (`GET /v1/models`) without following
  redirects, with a 10 second timeout. It answers `200` either way: `{"status": "ok", "checked_at", "error": null}`
  or `{"status": "error", "checked_at", "error": "401 Unauthorized"}`. `error` is a short status line (the HTTP
  status and its standard phrase, `timeout`, `connection error`, `host not found`, `blocked address` or `key
  cannot be decrypted`), never the provider's response body. The outcome is stored as `last_checked_at` and
  `last_error`; both are `null` for a credential never checked. Rotating clears them, since they described the old
  key. `last_used_at` is `null` until the gateway uses the credential, then moves at most once a minute, like a
  key's. A call uses the credential of every attempt it sent upstream; an attempt refused by the egress rules sent
  nothing and does not count.
- **In use.** Only a route's current config counts when deleting a credential. An older version may still name a
  deleted credential; reverting to it is then `422` on `config.targets.<i>.credential_id`.

## Gateway stream case evidence (2026-11-26)

When enabled, an eligible HTTP 200 Chat Completions span carries `spanlight.gateway.stream_case` in its attributes. Version 1 records the order of assistant-role and text-delta frames and a successful final ASGI send before a finish reason or `[DONE]`. A role with text in the same frame has its own label. The server can attest to its HTTP send boundary. Application persistence and receipt by a remote client require separate evidence.

This exact attribute is reserved. Native and OTLP ingestion discard caller-supplied values. The gateway attaches it to the existing project, trace, span and gateway key after the span write is acknowledged. Missing evidence means the stream cannot be classified from this field. The operator flag and limits are documented in the [configuration reference](../docs-site/src/content/docs/configuration.md).

The immediate download is `GET /api/v1/projects/{project_id}/traces/{trace_id}/spans/{span_id}/stream-case`. It uses the existing `export:create` project permission and accepts a session or a write-scoped personal access token. The selected row must belong to the project, trace and span and have stored gateway provenance. A missing span or an inaccessible project returns the usual 404. An authorized request for an existing span with unusable evidence returns `409 STREAM_CASE_UNAVAILABLE`. Its top-level `reason` is `not_gateway_owned`, `evidence_missing` or `evidence_invalid`.

The response is a JSON attachment named `stream-case.json`, with private caching disabled. Its five fields are `version` (1), `protocol` (`openai.chat.completions.sse`), `status` (200), `events` and `termination` (`clean_http_end_before_finish_and_done`). A case contains 1–64 ordered frame labels and at least one text-bearing frame. An optional assistant role, including a role combined with text, may occur only in the first frame. Repeat downloads of the same evidence produce the same bytes. Span retention and deletion govern availability.

## Gateway routes (added 2026-10-09)

- **Routes.** Under `/api/v1/projects/{id}/gateway/routes`: `GET` (list, by name, unpaginated), `GET /{route_id}`
  and `GET /{route_id}/versions` (newest first, unpaginated) need `project:read`; `POST`, `PUT /{route_id}`, `POST
  /{route_id}/revert`, `POST /{route_id}/default` and `DELETE /{route_id}` need `gateway:write` (owners and
  admins).
- **Config.** Unknown fields anywhere in `config` are `422`. Counts and times are strict integers: `true` or `2.0`
  is refused. `retry` and `fallback` are required objects, but every field inside them has a default, so `{}`
  takes the defaults. `max_backoff_ms` must be at least `backoff_ms` even when it is left at its default, so
  `{"backoff_ms": 5000}` alone is `422`. Every field path is relative to the request body: schema errors and the
  organization check on credentials alike (`config.targets.<i>.credential_id`; the spec writes it relative to
  the config, `targets.<i>.credential_id`). A revert, whose body has no config, reports the same `config.` paths
  for the saved config it would restore.
- **Reading stored configs.** Responses return a stored config as it was saved, without applying today's bounds
  again, so a rule tightened later never makes a route unreadable; saving it again (a revert) meets the new rules.
- **Versions.** Creating a route stores version 1; each `PUT` and each revert stores the next version, so the
  history is never rewritten. `PUT` carries `expected_version`; when the route has moved on it is `409
  ROUTE_VERSION_CONFLICT`, and the problem body carries the current version as an extension member,
  `current_version`, as well as naming it in `detail`. A revert to a version the route never had is
  `404`; a revert whose old config no longer validates (a credential deleted since, or a tightened rule) is `422`.
- **Default.** The project's first route becomes its default. `POST .../default` moves the default and is not a
  new version: `version`, `updated_by` and `updated_at` describe the last config save. It is audited as
  `gateway_route.update` with `{"is_default": true}`. Deleting the default route leaves the project with no
  default until another route is made default.
- **Errors.** `409 ROUTE_NAME_TAKEN` for a name already used in the project (compared exactly, after trimming);
  `409 ROUTE_IN_USE` when deleting a route a gateway key uses.
- **Revoked keys.** Only an active gateway key makes a route in use. Deleting a route clears it from the revoked
  keys that still name it, so their `route_id` reads `null` from then on.

## Gateway keys (added 2026-10-09)

- **Routes.** Under `/api/v1/projects/{id}/gateway/keys`: `GET` (list, newest first, revoked keys included,
  unpaginated) needs `project:read`; `POST`, `PATCH /{key_id}` and `DELETE /{key_id}` need `gateway:write` (owners
  and admins). Creation additionally needs a session and owner confirmation; widening edits
  need the same proof. Non-widening edits and revocation continue to accept write tokens.
- **Creator membership.** Responses include `creator_is_member`: false if the creator is missing
  or no longer belongs to the project's organization. The list computes this in its existing
  query. Active keys with a departed creator show "Creator left"; they remain usable.
  Organization member responses and removal audit metadata do not include a gateway-key count:
  the current project-only RLS policy cannot support the org-wide scalar count without a bypass.
  No request handler enables that bypass.
- **The key is shown once.** The `POST` response is the only one with `secret`, the full `spl_gw_…` key, and it
  carries `Cache-Control: no-store`. Every other response shows `prefix` (`spl_gw_` and the key's 12 character id),
  which is not secret.
- **Fields.** `name` 1–100 characters and `environment` 1–64, both trimmed; `rpm_limit` 1–100 000 and `tpm_limit`
  1–100 000 000, `null` for no limit; `cache_ttl_seconds` 1–86 400, `null` for no cache; `allowed_models` at most
  100 model names, empty for any model; `default_tags` at most 20 tags of 1–64 characters, the bounds of
  `x-spanlight-tags`. Numbers are strict integers; repeated models or tags are `422`. `fault_profile_id` is the
  fault profile the key runs (see Gateway Lab below), `null` for none.
- **Bounds differ from the plan.** `allowed_models` holds at most 100 names and `default_tags` at most 20 tags;
  the plan said 64 and 10. The backend's values stand: 20 tags is also the bound of `x-spanlight-tags`, which
  default tags are merged into.
- **Route.** Without `route_id` a new key uses the project's default route, and the request is `422
  NO_DEFAULT_ROUTE` when the project has none. A `route_id` that is not one of the project's routes is `422
  VALIDATION_ERROR` on `route_id`. The key keeps its route when the default moves later.
- **Edits.** `PATCH` changes only the fields sent. `rpm_limit`, `tpm_limit` and `cache_ttl_seconds` are cleared by
  sending `null`, and so is `fault_profile_id` (detach); `null` for any other field is `422`. An edit that changes
  nothing is not audited. A revoked key cannot be edited (`404`). Widening means changing the
  route or environment, raising or clearing a set RPM/TPM limit, clearing a restricted model
  list, or adding a model to it. Restricting an
  unrestricted list is tightening. Name, tags, cache TTL, fault profiles and tightening need no proof.
  A fault profile only makes a key fail or slow; Lab can still attach profiles with its multi-key
  PATCH flow. An invisible or revoked key is refused before proof. The decision is checked again under lock:
  a concurrent edit that turns an unconfirmed session patch into widening returns
  `409 KEY_CHANGED` (reload and retry); a token gets `403 SESSION_REQUIRED`.
- **Revoking.** `DELETE` revokes the key (`204`); revoking a revoked key is a `204` that changes nothing. The key
  stays listed with `revoked_at` set, so the spans sent with it keep their attribution.
- **On `/api/v1`.** A gateway key authenticates the gateway only. Sent as a bearer to an `/api/v1` route it is an
  unknown credential: `401 UNAUTHORIZED`, like any credential that is not a project API key or an access token.
- **Span attribution.** Spans written by the gateway record the key in `spans.source_key_id`. Native and OTLP
  ingestion leave it `null`: a project API key is not a gateway key. A span the gateway recorded belongs to the
  gateway: native or OTLP ingestion of a span with the same trace and span id is accepted (counted in `accepted`,
  so a replay stays idempotent) but never overwrites it, so its cost, tokens and key cannot be rewritten from an
  SDK.

## Gateway cache (added 2026-10-09)

- **Cache key covers the route.** The key is the SHA-256 of the surface, the route id, the route's saved version and the canonical body, not the surface and body alone as the design listed. Routes carry the model aliases and credentials that decide which model answers, so two routes never share an answer, and saving or reverting a route (a new version) leaves its earlier entries unreachable until they expire. Entries stay scoped by project as well.
- **Ignored body fields depend on the surface (2026-10-19).** Chat Completions and Responses leave `stream`,
  `stream_options`, `user` and `metadata` out of the key; Anthropic `/messages` leaves out only `stream` and
  `metadata`. A field the surface does not accept (`user` or `stream_options` on `/messages`) stays in the key, so a
  request the provider would reject is never answered from an entry made without it. Changing the set made the
  earlier `/messages` entries carrying such a field unreachable; they expire.
- **Answers without usage are not stored.** A `200` whose body reports no token usage (some OpenAI-compatible servers omit it) is never cached: a hit must report the original usage of the answer it replays. Such calls always reach the provider.
- **Purge.** `POST /api/v1/projects/{id}/gateway/cache/purge` (`gateway:write`, owners and admins) answers `204` and deletes every cache entry of the project, expired or not. Purging an empty cache succeeds. The audit event `gateway_cache.purge` targets the project and records `{"deleted": n}`.

## Gateway Lab: fault profiles (added 2026-10-09)

- **Routes.** Under `/api/v1/projects/{id}/gateway/fault-profiles`: `GET` (by name, unpaginated) needs
  `project:read`; `POST`, `PATCH /{profile_id}` and `DELETE /{profile_id}` need `gateway:write`. Audit events
  `fault_profile.create|update|delete` target the profile.
- **Fields.** `name` 1–100 characters, trimmed, unique per project (`409 FAULT_PROFILE_NAME_TAKEN`); `scenario` one of
  the nine of the design; `probability` a JSON number from 0 to 1 with at most three decimals (default 1, a float in
  the response); `enabled` (default `true`); `expires_at` optional, timezone-aware, `422` on `expires_at` when it is
  not in the future (an unchanged `expires_at` echoed back in a `PATCH` is not re-checked); `null` removes it.
- **Params.** Validated per scenario with the design's bounds; omitted `params` are the scenario's defaults, and the
  response always shows every param. A param that does not belong to the scenario, or a value out of bounds, is `422`
  on `params.<name>`. In a `PATCH`, `params` must be sent with `scenario` (`422` on `params` otherwise), and a
  different `scenario` sent without `params` resets them to that scenario's defaults.
- **Output.** `active` is `enabled` and not expired at the time of the request; `attached_key_ids` lists the active
  (not revoked) keys that run the profile, newest first.
- **Production guard.** Attaching a profile (`PATCH` of a key with `fault_profile_id`) to a key whose `environment`
  is `production`, or setting `environment` to `production` on a key that has a profile, is
  `422 FAULT_PROFILE_ON_PRODUCTION_KEY`. A `fault_profile_id` that is not a profile of the project is `422` on
  `fault_profile_id`. The check runs under the key's row lock.
- **Production means any casing.** The guard compares `environment` trimmed and case-insensitively, so
  `Production`, ` PRODUCTION ` and `production` all count as production, at attach time and again when the gateway
  decides a fault.
- **Reads are lenient.** Stored params are loaded without validation, so a bound tightened later never fails a `GET`;
  a `PATCH` or `POST` meets the current bounds.
- **Delete.** Deleting a profile is `204`; the keys that ran it are detached by the database (`ON DELETE SET NULL`
  on the profile column), and the audit event lists their ids.

## Gateway overview (added 2026-10-09)

- **Route.** `GET /api/v1/projects/{id}/gateway/overview?from&to&environment` (`project:read`). The window is at most 7 days, else `422 VALIDATION_ERROR` on field `from`. It is always read from the raw spans of gateway keys (spans with `source_key_id`), never the hourly rollups.
- **Cache hit rate.** `cache.hit_rate` is `hits / (hits + misses)`, not hits over all requests as the plan's example had it. Calls of keys with the cache off and streams never look in the cache, so they are not in the denominator; neither is a call answered with anything but a `200` (since 2026-10-19: errors are never stored, so it reports `X-Spanlight-Cache: bypass`, not `miss`, in the header and on its span); when `hits + misses` is zero the rate is `null` (the UI shows "—"), so a project without caching does not read as 0 %.
- **Errors include Lab faults.** `errors` and `error_rate` count calls failed by a Lab fault; `faults` lists the per-scenario counts so a client can show how many.
- **Fallbacks and retries are event counts.** `fallbacks` sums the switches to another target and `retries` the repeated tries on one target, over all requests. A request with two fallbacks adds 2.
- **Targets.** `by_target` groups by the credential name recorded on the span and finds the credential id by organization and name (names are unique and cannot change). `credential_id` is `null` once the credential was deleted. Calls that never chose a target (blocked by a budget, rejected before routing) count in the totals but appear in no target.
- **Unknown values.** A ratio is `null` when its denominator is zero, `cost_usd` is `null` when no call of the key was priced, and a latency is `null` when no call measured it.

## Gateway HTTP layer: `/gw/` (added 2026-10-09)

### Native Gemini (2026-11-18)

- `POST /gw/v1beta/models/{model}:generateContent` accepts Gemini REST bodies. `POST /gw/v1beta/models/{model}:streamGenerateContent` always streams SSE. `GET /gw/v1beta/models` lists key-visible Gemini models. These routes are mounted in the embedded and standalone gateway.
- Send the Spanlight gateway key in `x-goog-api-key`. Conflicting credential headers produce 401. The upstream Gemini key is sent only in the provider header. The URL identifies the requested model and streaming action. Conflicting body fields return 400. The gateway checks the key allowlist before resolving a route alias.
- `GET /gw/v1beta/models` uses the key allowlist when present, then aliases on eligible Gemini targets. When neither restricts results, it forwards only `pageSize` and `pageToken` to Google's model listing. Gateway-generated errors use `{ "error": { "code", "message", "status" } }` and retain `X-Spanlight-Code` for the stable gateway code.
- Protected native calls use conservative project and per-run reservations, including the documented prompt bound, each output candidate and thinking headroom. The gateway injects a missing output cap and dispatches at most once per reservation. Supported models and text request shapes are defined in `app/budgets/gemini.py`. Requests with unknown exposure return 402 before dispatch. Unprotected requests with unmodeled billing dimensions still record reported usage, with cost left unknown.
- Native spans use provider `google`. Reported cached tokens are included in the prompt total, and thoughts count as output. Incomplete SSE usage leaves the output count and cost unknown even when intermediate frames reported a count. The original Google prompt-block reason and reported response id are retained as span attributes.

### Azure and fixed-host providers (2026-11-18)

- Azure OpenAI and Mistral, Groq, DeepSeek, xAI and Together support `/gw/v1/chat/completions` and OpenAI-shaped discovery at `/gw/v1/models`. xAI also supports JSON and SSE on `/gw/v1/responses`, its preferred surface for new integrations. Use the Spanlight gateway key for incoming requests. Fixed-host credentials send the stored provider key as bearer auth. Azure sends its stored key in `api-key` on the resource's versionless `/openai/v1` API. [Azure v1](https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle) · [xAI Responses](https://docs.x.ai/developers/rest-api-reference/inference/responses) · [Together compatibility](https://docs.together.ai/docs/inference/openai-compatibility)
- Azure credentials require `https://<resource>.openai.azure.com/openai/v1` on the default HTTPS port. Creating one requires the existing session and owner proof. The upstream `model` and the stored accounting model are the deployment name resolved from the route. Azure charges use an exact `azure_openai` deployment price override. A successful `GET /openai/v1/models` probe verifies key access to the model list.
- Groq and Together forward streamed chat without injecting OpenAI usage options. The gateway reads Groq's terminal `x_groq.usage` when needed. Together's bare model arrays are wrapped in the OpenAI list envelope. DeepSeek cache hits are part of the reported prompt total. [Groq SDK stream example](https://github.com/groq/groq-python/blob/main/examples/chat_completion_streaming.py) · [DeepSeek usage](https://api-docs.deepseek.com/api/create-chat-completion/)
- When a project or run spend limit applies, the route needs a verified bound for every eligible target. Admission reserves the full documented text windows and allows one upstream attempt. DeepSeek uses published peak rates for reservation. Its stored cost stays unknown because actual rates vary by time and Chinese public holidays. Hosted tools and unsupported billing dimensions on the expanded providers retain reported usage with unknown cost. [DeepSeek pricing](https://api-docs.deepseek.com/quick_start/pricing/) · [xAI pricing](https://docs.x.ai/developers/pricing)

Every error under `/gw/` uses the provider envelope of the path (OpenAI, or Anthropic for `/messages` and for `/models` with `anthropic-version`), with `X-Request-ID` and `X-Spanlight-Code`, never problem+json. The design's error table covers the gateway's own checks; these cover the HTTP layer around them.

- **Unknown path.** `404`, `spanlight_code: "NOT_FOUND"`, message `Invalid URL (<METHOD> <path>).` with the path cut to 200 characters. OpenAI type `invalid_request_error`, Anthropic type `not_found_error`. A known path with a trailing slash (`/gw/v1/messages/`) is such an unknown path, not the framework's bare `307` redirect (2026-10-19).
- **Wrong method.** `405`, `spanlight_code: "METHOD_NOT_ALLOWED"`, with an `Allow` header. Type `invalid_request_error` in both envelopes.
- **Database too busy.** A pool timeout or a statement timeout while the key is checked is `503`, `spanlight_code: "SERVICE_UNAVAILABLE"`, with `Retry-After: 5`. OpenAI type `server_error`, Anthropic type `overloaded_error`. Both SDKs retry it.
- **Other HTTP statuses.** Any other status the framework raises is rendered with `spanlight_code: "ERROR"` (type `invalid_request_error` below 500, `server_error` / `api_error` from 500). A dashboard `ProblemError` raised under `/gw/` keeps its own code as the `spanlight_code`. An unexpected exception is `500 INTERNAL_ERROR` with the request id in the message.
- **`Retry-After`.** Whole seconds, rounded up, at least 1.
- **`/models`.** No `X-Spanlight-Cache` header: listing models is never cached and is not a model call. A passed-through answer carries `X-Spanlight-Attempts: 1`.
- **Compressed bodies.** A request body may be sent with `Content-Encoding: gzip` or `deflate`; the 10 MB limit applies to the decompressed size as well (`413 PAYLOAD_TOO_LARGE`). Another encoding, or a body that does not decompress, is `400 INVALID_REQUEST` with `param: null`.
- **Streams.** Streamed answers add `Cache-Control: no-cache` and `X-Accel-Buffering: no`, so no cache keeps them and no proxy buffers them. A `truncated_stream` fault ends the response with a clean end of stream after the last forwarded frame (the connection is not aborted); the stream lacks its final event (`[DONE]` or `message_stop`). Its span is recorded as failed (`status = error`, message `200 FAULT_TRUNCATED_STREAM: …`, error class `unknown`) when the fault withheld anything; a stream with no more frames than `after_chunks` passes whole and its span stays `ok`.
- **Usage chunk the client did not ask for.** On adapters that request final usage, a streaming chat completion without `stream_options` is sent upstream
  with `stream_options.include_usage: true`, so its span has tokens and a cost. OpenAI then ends the stream with a
  chunk whose `choices` is empty and which carries `usage`. The gateway reads that chunk for the span and does not
  forward it, so the client gets the stream it asked for (code that reads `chunk.choices[0]` keeps working). A
  client that sets `stream_options` itself, with or without `include_usage`, gets the stream unchanged.
- **Provider answers over 10 MB.** A non-streaming provider answer longer than 10 MB ends the attempt with `502
  UPSTREAM_UNREACHABLE` (message: the answer exceeds the gateway's 10 MB limit), never retried or fallen back from.
- **Compressed provider answers.** The gateway asks providers for no content-encoding. An answer that carries one
  anyway (anything but `identity`) is closed unread and ends the attempt with `502 UPSTREAM_UNREACHABLE` (message:
  unsupported content-encoding), never retried or fallen back from, so a small compressed body cannot expand past the
  10 MB limit in memory. A credential check against such a host reports "unsupported content-encoding".
- **Non-strict JSON.** A request body with `NaN` or an infinite number is `400 INVALID_REQUEST` (`param: null`),
  with no upstream attempt: it cannot be sent as strict JSON. Its span is still recorded, with each such number
  stored as the string `"NaN"`, `"Infinity"` or `"-Infinity"`.
- **NUL and lone surrogates (added 2026-10-13).** A `model` holding NUL or a lone UTF-16 surrogate is `400
  INVALID_REQUEST` (`param: "model"`) before the call starts, with no span, like any body without a usable `model`.
  Elsewhere in the body both are forwarded as sent (a lone surrogate as its `\uXXXX` escape); the call's span
  stores the body with NUL removed and each lone surrogate replaced by `?`, as ingestion does.
- **`NO_COMPATIBLE_TARGET` names the surface.** The message names the surface (`chat_completions`, `responses`,
  `messages` or `models`), not the request path: `Route 'support' has no target that serves messages.`
- **Rate limiter fails open.** When the gateway's rate-limit buckets cannot be read (their pool is exhausted or the
  database refuses), the call is let through rather than refused, as for the dashboard's limiters; the failure is
  logged and counted in the rate-limit metrics.
- **Overhead counts from authentication.** `spanlight.gateway.overhead_ms`, the overhead metric and the span's
  start time count from when the gateway started checking the key, so authentication, limits and reading the body
  are part of the overhead. `time_to_first_token_ms` counts from the same moment. The route's `timeout_ms` budget
  still starts when the call is routed.
- **Spans can be lost under overload or a long database outage.** The gateway writes spans after the answer,
  with at most `GATEWAY_RECORD_BACKLOG` waiting and at most `GATEWAY_RECORD_BACKLOG_MB` of their payloads (stored JSON),
  each holding its input and output already redacted and cut to 1 MiB as stored. A failed write is retried after 0.1, 0.5 and 2 s (up to four tries; a span for a deleted project is not
  retried), each try one transaction that first checks whether an earlier try was stored after all; a span still
  not stored is counted as `spanlight_gateway_record_failures_total{reason="error"}`,
  and a span past the backlog is dropped and counted as `{reason="overflow"}`. Both also count in
  `gateway_spans_lost` on `/health/ready`. A span whose input or output cannot even be prepared for the queue is
  counted as `{reason="error"}` too, and logged by error type only. The client's answer is not affected.
- **A retried call can be billed twice.** On a stored route, a read timeout or a connection error before the first
  byte of the answer can lead to a second request for the same call, and the provider may already have received
  and billed the first one; the gateway cannot tell. A retry (by default one more attempt on the target,
  `max_attempts` up to 5) happens only while the route's `timeout_ms` budget has room for the wait. A fallback to
  the next target happens when the error matches the route's `fallback.on` conditions (by default `status_5xx`,
  `rate_limited`, `timeout` and `connection_error`; `auth_error` only when the route lists it).
  The span records the usage and cost of the attempt that answered, counts every attempt in
  `spanlight.gateway.attempts` and lists them in `spanlight.gateway.attempt_log`, so the failed attempt's spend, if any, is not in Spanlight's totals. A request
  that hangs uses the whole budget and is never retried, so it cannot be billed twice that way. Calls Spanlight
  makes for itself (judges, Explain with Claude, the playground, experiment items and the demo traffic job) go
  through a single-target route with one attempt and are never retried.
- **No CORS.** `/gw/` sends no CORS headers and answers a preflight `OPTIONS` with `405`, so browsers cannot call the gateway from another origin. On purpose: a gateway key is a server-side secret and does not belong in a browser.

## Alert channels (added 2026-10-10)

- **Routes.** `GET /api/v1/orgs/{id}/alert-channels` and `GET .../{channel_id}` need `org:read` (any member).
  Adding, editing, deleting and testing need `alerts:write` (admins and owners); a member is `403`, a non-member
  `404`. Channels are listed by name, unpaginated (at most 20 per organization).
- **Body.** `{kind, name, config, secret}`. `config` and `secret` are validated for the `kind` sent with them, and
  errors name `config.<field>` and `secret` (not the kind). `config` may be omitted for `slack` (`{}`) and
  `pagerduty` (`{"severity": "error"}`). `secret` is required for `slack` (the incoming-webhook URL, which must
  start with `https://hooks.slack.com/`) and `pagerduty` (a routing key of 32 letters and digits), and refused for
  `email` and `webhook`. Names are trimmed and compared exactly (`409 CHANNEL_NAME_TAKEN`).
- **Secrets are write-only.** Responses carry `has_secret`, never a Slack URL or routing key. A webhook's signing
  secret (`whsec_` and 32 base64url characters) is generated by the server and returned as `secret` only by the
  create and by a `PATCH` with `rotate_secret: true`; every other response has `secret: null` or no such field.
  Those two routes take no `Idempotency-Key` and answer with `Cache-Control: no-store`.
- **Email recipients.** 1 to 10 addresses, lower-cased and de-duplicated. Each must belong to a current member with
  a verified email (`422 RECIPIENT_NOT_MEMBER`, field `config.to`, naming the refused addresses) unless
  `ALERT_EMAIL_ANY_RECIPIENT=true`.
- **Webhook URL.** `https://` only, no user name or password, no fragment (a query string is allowed), and the host
  must resolve to public addresses only; any failure is `422 UNSAFE_URL` on `config.url`, including a host that
  does not resolve. Any `@` before the path is refused, an empty user name included.
  `WEBHOOK_ALLOW_PRIVATE_TARGETS=true` allows `http://` and private addresses, but never link-local or cloud
  metadata addresses (see Security and legal hardening below).
- **Edits.** `PATCH {name?, config?, secret?, rotate_secret?}`; the kind never changes. `config` replaces the
  whole config. `rotate_secret` on a non-webhook channel is `422` on `rotate_secret`. A new config or secret clears
  `verified_at`, since the last test reached the old target. A `PATCH` that changes nothing writes no audit event.
- **Test.** `POST .../{channel_id}/test` takes an `Idempotency-Key`. It answers `200 {delivery_id, status,
  error}` with `status` `sent`, `failed` or `pending` (a failure a retry might fix, left to the worker; also when
  the worker claimed the row first). An email channel sends to each recipient who is still a verified member,
  skipping the others; when none is left it is `422 RECIPIENT_NOT_MEMBER` and nothing is sent. `delivery_id` is
  the first row that did not go out, else the first row. A channel of another organization is `404` before the
  rate limit (10 per channel per hour, `429 RATE_LIMITED` with `Retry-After`) is consulted.
- **Errors.** `409 NOT_CONFIGURED` for a Slack, webhook or PagerDuty channel (create, new secret, rotation) when
  `CREDENTIALS_KEYS` is not set, and for testing an email channel when no email provider is configured; `422
  LIMIT_EXCEEDED` for the 21st channel of an organization.
- **Verified.** A test that goes through sets `verified_at` only if the channel was not edited while the test was
  being delivered.
- **The webhook URL is not a secret.** `config.url`, query string included, is shown to every member. Receivers
  should authenticate deliveries with the signature, not with a token in the URL.
- **Delivery log.** `GET /api/v1/orgs/{id}/alert-channels/{channel_id}/deliveries?status&limit&cursor` needs
  `org:read` and lists the channel's outbox rows newest first (`created_at`, then `id`), one row per recipient for an
  email channel. Items are `{id, kind, status, attempts, next_attempt_at, last_error, created_at, summary, retryable}` with
  `summary: {event, event_id?, rule_id?, rule_name?} | null`, read from the payload's `summary` key, which settled rows
  keep, and `retryable`, whether a retry would be taken (a `failed` row with a message to send that recovery has not
  quarantined). A row's target (addresses) and payload are never returned. A channel of another organization is `404`.
- **Retry.** `POST .../deliveries/{delivery_id}/retry` needs `alerts:write` and answers the delivery as it now
  stands. Only a `failed` row of the channel can be retried: its attempts reset to 0 and it is due at once, with the
  same id (so `X-Spanlight-Delivery` is stable) and its `last_error` until the next attempt. Any other status is `409
  NOT_RETRYABLE` ("Only a delivery that failed can be retried."); so is an email whose recipient is no longer a
  verified member of the organization (unless `ALERT_EMAIL_ANY_RECIPIENT` is on), without naming the address, a row
  `spanlight restore-reconcile` quarantined, and an email that was never rendered (below), each with its own
  `detail`; a delivery that is not the channel's is `404`. Audit action `alert_channel.retry_delivery`.
- **Render failures (2026-11-02).** An alert email that cannot be rendered is written to the delivery log at once as
  a `failed` row (`attempts` 1, `last_error` "The alert could not be rendered as an email", `summary` only,
  `retryable: false`), one per recipient, and the worker never sends it. Retrying it answers `409 NOT_RETRYABLE` with
  `detail` "This delivery could not be rendered and cannot be retried."; the dashboard shows no Retry for it and its
  attempts without the "of 8". An email row with no `text` (one a recovery replay put back in the queue) fails for
  good on its first attempt instead of being retried. A Slack, webhook or PagerDuty payload that cannot be rendered
  or read fails after one attempt instead of being retried.

## Alert rules and events (added 2026-10-10)

- **Routes.** `GET /api/v1/projects/{id}/alert-rules`, `GET .../{rule_id}`, `POST .../alert-rules/preview` and
  `GET /api/v1/projects/{id}/alert-events` need `project:read`. Creating, editing, muting and deleting rules and
  acknowledging events need `alerts:write` (admins and owners).
- **Budget rules are hidden.** A budget owns a rule with `kind: budget`. It is not listed, every `/alert-rules/{id}`
  route answers `404` for it, and it does not count toward the limit of 100 rules per project (budgets have their
  own limit). Its events are listed under `/alert-events` with `rule_kind: budget`.
- **Body.** `POST` and `PATCH` take the whole rule: `{name, kind, metric, comparator, threshold, window_minutes,
  baseline_windows, sensitivity, filters, cooldown_minutes, enabled, channel_ids}`. A `PATCH` replaces the rule (its
  kind may change) and writes no audit event when nothing changed. `kind` is `threshold` or `anomaly`. A threshold rule needs `threshold` and refuses `baseline_windows`
  and `sensitivity`; an anomaly rule needs `baseline_windows`, defaults `sensitivity` to `3.0` and refuses
  `threshold`. `metric` cannot be `spend`. `filters` keys are `environment`, `provider` and `model`, values 1 to 200
  characters. `channel_ids` (at most 10, repeats dropped) must be channels of the project's organization, else `422
  UNKNOWN_CHANNEL` naming the ids on `channel_ids`. Rule names need not be unique.
- **Editing, disabling or deleting a firing rule resolves it and sends `alert.resolved`.** When a `PATCH` changes
  `kind`, `metric`, `comparator`, `threshold`, `window_minutes`, `filters`, `baseline_windows` or `sensitivity`, or
  sets `enabled` to `false`, and when a rule is deleted, its open event is resolved at that moment, its state becomes
  `ok` (so the cooldown starts) and `alert.resolved` is queued for the rule's current channels unless it is muted,
  all in the same transaction as the change. Renaming, changing `channel_ids` or `cooldown_minutes`, and enabling
  keep the state.
- **Recovery window (2026-11-02).** `firing -> ok` needs three consecutive clear minute passes (`RECOVERY_MINUTES =
  3`, counted in whole minutes, so the first and third clear pass are two minutes apart). A breach resets the window;
  an unknown value or a missing anomaly baseline leaves it unchanged. `resolved_at` of the event and of
  `alert.resolved` is the pass that completes the window, not the first clear pass; the cooldown counts from it.
  Edits, disabling, deleting and a budget's period rollover still resolve at once. The start of the window is kept in
  `alert_states.clear_since` (migration 1036). Not configurable.
- **List.** Firing rules first, then by name, unpaginated. Each rule embeds `state: {state, since, last_value,
  last_evaluated_at}`, `null` before its first evaluation.
- **Mute.** `POST .../{rule_id}/mute {"until": <datetime> | null}`. `until` must be after the server's clock and at
  most 30 days ahead, else `422` on `until`; `null` unmutes. The response is the rule.
- **Preview.** The body is the rule without `name` and `channel_ids`. Points are spaced by the smallest multiple of
  `window_minutes` that is at least 60 minutes, over the last 7 days (at most 168 points: 168 for 60 or 5 minutes,
  160 for 7 (every 63 minutes), 56 for 180). The last point ends at the current minute for windows under an hour and at the start of
  the current hour for longer ones, so older points read hourly rollups. Each `value` is the metric over the rule's own window ending at
  `window_end`. An anomaly rule's `threshold` at a point is computed as evaluation computes it: from the
  `baseline_windows` back-to-back windows of `window_minutes` right before that point's window, `null` while fewer
  than 3 of them are known. Values and thresholds are decimal strings without an exponent; anomaly thresholds are
  rounded to 6 decimal places, as stored on events. At most 30 previews per person a minute (`429 RATE_LIMITED`).
  The route is a `POST`, so a personal access token needs the `write` scope: a read-scope token gets `403
  TOKEN_SCOPE`, as on every non-GET route.
- **Anomaly baseline uses the sample standard deviation.** The spec says "standard deviation" without a divisor.
  The baseline's spread is the sample standard deviation of its known windows (divisor `n - 1`, not `n`), floored
  at 10% of their mean, so a baseline of few windows is judged a little more cautiously. At least 3 known windows
  are needed, so `n - 1` is never 0.
- **Events.** `GET .../alert-events?rule_id&state=firing|resolved&limit&cursor`, newest first (`started_at`, then
  `id`), keyset-paginated. `state` is derived: `firing` while `resolved_at` is null. `POST
  .../alert-events/{event_id}/acknowledge` works on open and resolved events and answers the event; the second time
  is `409 ALREADY_ACKNOWLEDGED`.

## Budgets (added 2026-10-10)

- **Routes.** `GET /api/v1/projects/{id}/budgets` and `GET .../budgets/{budget_id}` need `project:read`; `POST`,
  `PATCH` and `DELETE` need `alerts:write` (admins and owners). The list is sorted by name and unpaginated (at most
  50 budgets per project, `422 LIMIT_EXCEEDED` past that).
- **Body.** `POST` takes `{name, scope, scope_id, period, amount_usd, action, enabled, channel_ids}`: `scope` is
  `project`, `gateway_key`, `user` or `model`; `scope_id` is absent or `null` for `project` and required (1 to 200
  characters) otherwise; `period` is `daily` or `monthly`; `amount_usd` is above 0 with at most 4 decimal places;
  `action` is `notify` or `block`. Names are unique per project (`409 BUDGET_NAME_TAKEN`). A `gateway_key` scope must
  be the id of a gateway key of the project, revoked or not (`422 UNKNOWN_SCOPE` on `scope_id`); it is stored in its
  canonical form. `channel_ids` follow the rule's rules (`422 UNKNOWN_CHANNEL`).
- **Edit.** `PATCH` is partial: fields left out are kept, `null` is refused except for `scope_id`, and `scope_id` can
  only be sent together with `scope`. Channels are checked only when sent, and the scope only when sent, so renaming
  a budget whose gateway key or channel is gone still works. An edit that changes nothing writes no audit event.
- **Periods.** UTC calendar periods: a daily budget starts again at 00:00 UTC, a monthly one at 00:00 UTC on the 1st.
  Spend is the `spend` metric (priced spans, like `cost_usd`) over the period so far, filtered by the scope only. The
  budget fires when spend is strictly above `amount_usd`, sends `budget.exceeded`, and resolves with `alert.resolved`
  once three consecutive minute passes measure it at or below the amount (the alerts recovery window). A budget still
  firing from an earlier period resolves on the first pass of the new period whatever that pass measures (spend of
  blocked, unpriced calls is unknown), then may fire again if the new period's spend is already over.
- **State.** Each budget embeds `state: {spent_usd, period_start, resets_at, state, last_evaluated_at}`, `null` before
  its first evaluation. `period_start` and `resets_at` are the current period by the server's clock. When the last
  evaluation belongs to an earlier period (the first minute of a new one, or evaluation stopped), `spent_usd` is
  `null` and `state` is `ok` until the next evaluation. `spent_usd` is also `null` when spans exist and none was
  priced. `state` also carries `reserved_usd` and `gateway_settled_usd` (2026-11-02): the budget's gateway counter
  for the current period (estimates held in flight, and charges settled with the span). Only a `block` budget has a
  counter, so both are `null` for `notify`; a `block` budget that admitted no gateway call this period reads `"0"`
  for both.
- **Edits that reset.** Changing `amount_usd`, `scope`, `scope_id` or `period` of a firing budget, disabling it, or
  deleting it resolves the alert at that moment and sends `alert.resolved` (with `budget` as it was), in the same
  transaction. Changing `scope`, `scope_id` or `period` also clears the measured spend, so `state` is `null` until
  the next evaluation, about a minute later.
- **A model with no price never fires.** Spend counts priced spans only. A call to a model with no price in the
  price table or the organization's overrides (see `unpriced-models`) has an unknown cost and adds nothing, so a
  budget whose spend comes from such calls stays at 0 (`spent_usd` is `null` while spans exist and none was
  priced), never fires and, with `action: block`, never blocks. Add a price override for the model to put its
  calls under the budget.
- **Admission history (2026-10-29).** Priced gateway admission uses fresh period history plus disjoint retained
  settled/reaped correlation and held reservations. Cached evaluation values are not an admission baseline.
  Eligible scope edits preserve identities and reclassify them using current stored scope dimensions; period
  edits use immutable admission time. Correlation remains while raw spans exist and for at least 90 days
  from admission; natural-ID resurrection after both retention horizons is outside bounded deduplication.
  A scope/period edit that would discard pending, conservative unclassifiable, or relevant legacy charges returns
  `409 BUDGET_RESERVATIONS_PENDING`. Enabled daily/monthly block budgets require 1/31 days of project retention
  (`422 BUDGET_HISTORY_RETENTION`), rechecked at admission. Deleted priced spend of the current UTC month
  (retention, an end-user erasure, a trace deletion) is kept as money in a ledger and still counts at admission,
  so a `402 BUDGET_EXCEEDED` after a deletion carries the ordinary `would be exceeded` reason. User-, trace-name-
  and metadata-scoped budgets count all deleted spend of the period conservatively, since the trace is gone.
  Only projects that migration 1031 found evidence of current-month loss for (retention short enough, an erasure
  or a retention change this month) have their current period marked unknown, and refuse with an actionable `402`
  until the next UTC period. Legacy charges are preserved conservatively. None of this extends telemetry
  retention. See ADR 0017 for overlap, correction, and estimate-guarantee boundaries.
- **Hidden rule.** Each budget owns an alert rule (`kind: budget`) that is not reachable through `/alert-rules`. It
  is written in the same transaction as the budget, and deleting the budget deletes it with its events.

## Weekly digest (added 2026-10-10)

- **Project field.** `Project` carries `weekly_digest_enabled` (boolean, default `true`); `PATCH /projects/{id}` accepts it
  with `project:write` and records it in the `project.update` audit `changes` like the other fields.
- **Schedule and switches.** The `weekly_digest` job runs on Monday 08:00 UTC and exists only while
  `WEEKLY_DIGEST_ENABLED` is on. Without an email provider (`EMAIL_PROVIDER=console` with no `EMAIL_CONSOLE_FILE`) it ends
  `done` with the outcome `skipped_not_configured` and queues nothing.
- **Week.** The seven whole UTC days that ended at the latest Monday 00:00 (a retry on Tuesday summarises the same
  week); changes compare against the seven days before. The opening line names the first and last day of the week.
- **Who gets it.** A project qualifies when its switch is on and its hourly rollups hold at least one span in the week
  (so a span ingested in the last few minutes may not count); the demo organization is excluded. Each organization
  member with a verified email gets one message per project, except the shared demo account.
- **Copy.** An unknown figure is "—" with no change. A change against an unknown or zero earlier value reads "new",
  error rate included; when both weeks are zero the figure shows no change text. Spend and call counts change in
  whole percent, error rate in percentage points. "Top models by cost" lists up to five priced models by summed cost
  and is omitted when none was priced. The alerts line reads "No alerts fired this week.", "1 alert fired this week."
  or "N alerts fired this week.". The subject collapses line breaks in the project name.
- **Delivery.** Rows are transactional mail (`channel_id` null). Each row's `summary.digest_key`
  (`weekly_digest:<project>:<week start>`) makes a retried run skip projects already queued. A run handles about 40
  seconds of projects per attempt and has three attempts; projects left after the last attempt are logged as
  `weekly_digest_incomplete` and wait for the next week.

## Span error class, request hash and finish reason (added 2026-10-10)

- **Error class.** Spans carry `error_class` (`SpanOut.error_class`): one of `auth`, `rate_limit`, `timeout`,
  `context_length`, `content_filter`, `provider_5xx`, `network`, `client`, `unknown` (and `gateway` since 2026-10-15;
  see "Provider path", which also amends the rules below), and `null` exactly when the span did not fail. Ingestion computes it. A numeric status decides first, read from the first of the attributes
  `spanlight.gateway.upstream_status`, `http.status_code`, `error.status` that holds a whole number (an integer, a
  whole float or a string of digits): 401 and 403 are `auth`, 429 `rate_limit`, 408, 499 and 504 `timeout`, 413
  `context_length`, any 5xx (529 included) `provider_5xx`, any other 4xx `client` unless the message says the context
  was too long or the content was filtered, which wins. Otherwise case-insensitive message patterns decide, in the
  order auth, rate limit, timeout (which includes "client disconnected" and "aborted"), context length, content
  filter, network, provider 5xx; anything else is `unknown`. The message matched is the stored (redacted) one. Spans
  ingested before the column existed keep `null` even when they failed.
- **Trace summaries.** `TraceSummary` gains `error_class`: the class of the span that supplies `error_message` (the
  earliest failed span, ties broken by span id). `null` when no span failed or that span has no class.
- **Filter.** `GET /projects/{id}/traces?error_class=<class>` keeps traces with at least one span of that class
  (not only the earliest). Any other value is `422 VALIDATION_ERROR`.
- **Request hash.** Spans carry `request_hash` (32 lowercase hex), stored but not returned by the explorer. A span
  may send its own (`SpanIn.request_hash`, 32 hex; uppercase is lowercased) and it is stored as sent. A malformed
  value is ignored, never a reason to reject the span: the server computes its own instead. Otherwise the server
  computes it from the span's `model` and `input` as received, before payload capture drops the input, so projects
  that store no payloads still get it: the first 32 hex characters of the SHA-256 of the canonical JSON (sorted
  keys, `,` and `:` separators, non-ASCII kept) of `{"model": model, "input": cleaned}`, where `cleaned` is `input`
  without the top-level keys `stream`, `stream_options`, `user`, `metadata`, `idempotency_key`, `extra_headers`,
  `extra_query`, `extra_body`, `timeout`, `api_key`, `http_client` when `input` is an object. `null` when the span
  has no input.
- **Finish reason.** `SpanOut.finish_reason` is canonical: `stop`, `length`, `tool_calls`, `content_filter` or
  `other` (`null` when the span reported none). The raw value comes from the first present of `SpanIn.finish_reason`
  (at most 64 characters), the attribute `finish_reason`, `response.finish_reasons[0]`, `response.stop_reason` and
  `gen_ai.response.finish_reasons[0]` (OTLP spans keep that attribute as sent). OpenAI `stop`, `length`,
  `tool_calls`/`function_call`, `content_filter` and Anthropic `end_turn`/`stop_sequence` (`stop`), `max_tokens`
  (`length`), `tool_use` (`tool_calls`), `refusal` (`content_filter`) map as named; `pause_turn` and every other
  value are `other`. Matching ignores case and padding. The raw value stays in `attributes`; a span that sent it only
  as `SpanIn.finish_reason` gets it as the `finish_reason` attribute.
- **Gateway spans.** A fault that answers before the upstream call (`auth_expired`, `scope_denied`, `rate_limited`,
  `unsupported_parameter`, `provider_5xx`, `timeout`) now sets `spanlight.gateway.upstream_status` to the status the
  gateway answered with, and `spanlight.gateway.retry_after_s` to its `Retry-After` (`rate_limited` only).
  `spanlight.gateway.attempts` stays `0`, which tells a simulated status from a provider's. The gateway computes the
  span's `request_hash` from the client's body and the requested model (not the model that answered, so a fallback
  keeps the hash). A provider's `Retry-After` is read from `retry-after-ms` (divided by 1000) when present and valid,
  else from `retry-after`; both headers are passed back to the client. A `malformed_json` fault answers `200`, but
  its span is recorded as failed (`status = error`, message `200 FAULT_MALFORMED_JSON: …`, error class `unknown`): the
  client received a body it cannot parse.
- **`x-spanlight-release`.** The gateway reads the header into the trace's `release`: 1 to 128 characters after
  trimming, as `TraceIn.release`; a value outside those bounds is dropped, not rejected.

## Releases

- **Scope.** A release is the `release` of a trace. `GET /projects/{id}/releases` and `GET /projects/{id}/releases/compare`
  read the raw traces that started inside `from`/`to` (default last 24 h) and all spans of those traces, for any
  window up to 30 days; a longer window is `422 RELEASE_WINDOW_TOO_LARGE` (a window over 90 days is still
  `422 VALIDATION_ERROR` first). There is no rollup path, so percentiles are always exact. `environment` filters on the
  trace's environment. Both routes are also readable by an API key with `traces:read`, for its own project.
- **`ReleaseStats`.** `traces` counts the release's traces in the window; `first_seen_at`/`last_seen_at` are the
  earliest and latest trace start. `llm_calls`, `unpriced_calls`, `error_rate` (`null` without calls), `p50_ms` and
  `p95_ms` are over spans of kind `llm`; `cost_usd` and token totals are over all spans of those traces, the same
  definitions as the metrics overview. `cost_usd` (a decimal string) is the sum of the priced spans: `null` only when
  nothing was priced, and a lower bound while `unpriced_calls` is above 0. `unpriced_calls` is an addition to the
  spec's field list. The list holds at most 200 releases, the one seen last first.
- **`compare`.** `a` is the baseline and `b` the candidate; `a == b` is `422 SAME_RELEASE` (checked before the lookup)
  and a release with no traces in the window is `404 UNKNOWN_RELEASE`. `deltas` has one entry per headline figure
  (`traces`, `llm_calls`, `error_rate`, `p50_ms`, `p95_ms`, `cost_usd`, `input_tokens`, `output_tokens`) with
  `absolute = b - a` and `relative = absolute / a` (rounded to four places), both decimal strings; the entry is `null`
  when either side is unknown and `relative` is `null` when `a` is 0.
- **`model_mix`.** Each model's share of each side's LLM calls (`llm_calls` of that release; at most the 100 busiest
  models per side are listed); a side without calls has `null` shares, and a model absent from a side has share `0`.
  A span without a model is the entry with `model: null`.
- **`error_classes`.** Exact counts of failed spans (any kind) per `error_class`, `null` for failed spans that carry no
  class (ingested before the column existed).
- **`new_errors`.** Every failed span's status message of the two releases is normalised in the database (UUIDs, hex
  ids of 12 or more digits and runs of 16 or more letters and digits with at least one of each become `…`, so a
  provider id such as `req_011CgBHmV…` reads `req_…`; other digit runs become `#`; whitespace is collapsed; at most 200
  characters). The top 10
  messages that at least one failed span of `b` has and no failed span of `a` has are returned, most frequent first,
  with the number of `b` spans as `count` and the id of one `b` trace as `example_trace_id`.

## Insight notifications (added 2026-10-10)

- **Payload.** `insight.opened` follows the alert payload's conventions (`version`, `event_id`, `occurred_at`, `org`,
  `project`, `url`; datetimes `YYYY-MM-DDTHH:MM:SSZ`). `insight` carries one addition to the spec's field list:
  `fingerprint`, the stable 32-hex name of the problem within the project, which PagerDuty's `dedup_key`
  (`spanlight-insight-<fingerprint>`) needs at send time. `evidence.metrics` values are decimal strings, integers or
  `null`. `occurred_at` is the detection that opened the insight (its `last_seen_at`).
- **Link.** `url` is `<APP_BASE_URL>/<org_id>/<project_id>/doctor/<insight_id>`: the app's routes are keyed by ids, as
  the alert payload's links are, not by slugs.
- **Who is told.** Only an insight that opens (new, reopened, or a mute that ended) with severity `critical` notifies,
  once per channel in the project's `insight_channel_ids`; a channel deleted since is skipped. PagerDuty gets
  `trigger` with severity `critical` whatever the channel's severity, and never `resolve`.
- **Delivery log.** `summary` gains `insight_id`, `project_id` and `title` for `insight.opened` rows (`rule_id` and
  `rule_name` are `null` on them). A channel belongs to the organization, so its log lists rows from every project
  that uses it; `project_id` lets a client link to the insight in the right project. Rows queued before it was kept
  lack it (`null`).
- **Weekly digest.** "Open" in the Insights section means status `open` or `acknowledged`, as in the health score
  (muted and resolved insights are not counted). Listed insights are critical first, then the most recently seen. The
  section is shown when the project has an open insight or one first seen during the week; a reopened insight counts
  through the first condition only.
- **Evidence decimals.** `evidence.metrics` decimals are written in the canonical form everywhere (stored evidence,
  API and payload): normalised, no exponent, zero as `"0"`.

## Insights (added 2026-10-10)

- **Reads.** The list, one insight, the summary and the detector runs need `project:read` and are not open to API keys;
  the actions (acknowledge, resolve, mute and unmute) and `explain` need `insights:manage` (owner, admin). A non-member gets `404`.
- **Filters.** `status` may repeat (`?status=open&status=acknowledged`); `severity`, `kind` and `trace_id` take one
  value. `trace_id` keeps insights whose `evidence.trace_ids` contains the id exactly. An unknown `status` or `severity`
  is `422`. The cursor is the `(last_seen_at, id)` of the last item.
- **Summary.** `open_critical`, `open_warning` and `open_info` count insights in status `open` or `acknowledged` (the ones
  that still need a person), despite the `open_` prefix. A muted insight is not counted, even with its mute ended.
- **Evidence.** `metrics` values are decimal strings, integers or `null`. `label` is the catalogue's name for the kind, or
  the kind itself when the catalogue no longer has it.
- **Detector rules the spec left open.** The per-hour baselines (`cost_usd_per_hour`, `llm_calls_per_hour`) divide by
  the baseline period's active hours, those with at least one call, not by every hour, so a diurnal or batch
  workload is compared with its own busy hours. `retry_storm` only counts spans of one flow (the same trace, or traces
  that share a non-null session): identical prompts from unrelated traces are not a retry. `client_timeout_misconfigured`
  compares the abort cluster with the model's successes in the environments of the clustered aborts, leaving out
  fault-injected and cache-hit successes. Tool-span input hashes are SHA-256 of the stored jsonb's text form, computed
  in the database; they are compared only with each other, never with a request hash. Every detector returns its
  findings in fingerprint-key order.
- **`error_spike` without a baseline (2026-11-02).** When a slice has no `error_rate` baseline (fewer than 100 calls
  in the baseline period, or no rollup yet), the check warns when the last 24 hours hold at least 50 calls and an
  error rate of at least 25 %; it is never critical, `baseline_error_rate` is `null`, the title reads "Error rate is
  …" and the summary says there is no baseline yet. It uses the same fingerprint key as the baselined rule, so an
  open no-baseline warning on a slice is the same insight a later baselined finding updates: a baselined critical on
  that slice escalates it and does not notify as an opening (as with any warning-to-critical escalation).
  `detector_runs.window_start` for `error_spike` is now 24 hours before `window_end` for every project, because the
  detector reads 24 hours; baselined findings still carry a 15-minute evidence window. `latency_regression` and
  `cost_spike` have no fallback: no absolute threshold means the same across models.
- **Mute.** `until` must carry a UTC offset (`422` otherwise, the usual validation error); a past or too distant value, or an
  empty, blank or over-500-character reason, is `422 INVALID_MUTE`. A mute may be set from any status, including to change the end or the reason of one
  that is already muted.
- **Detector runs.** `limit` is 1–100 (default 100), newest first. `findings` is `null` when the run failed and `error`
  says why.
- **Detail.** `explanations` lists the insight's explanations that have an answer, newest first, at most 20; one still
  being written, or a paid call that returned no answer, is not shown.
- **Explain.** `POST /projects/{id}/insights/{insight_id}/explain` answers `201` with the explanation; it needs no
  `Idempotency-Key` (a repeat is a second, separately budgeted call). Checks run in this order: `404` for an unknown
  insight, `409 NOT_CONFIGURED` (budget `0`, no `CREDENTIALS_KEYS`, no Anthropic credential in the organization),
  `409 EXPLAIN_MODEL_UNPRICED` (also when the model's price, an organization override included, is zero),
  `402 EXPLAIN_BUDGET_EXCEEDED`, then the call (one attempt, no fallbacks; `502 EXPLAIN_FAILED` when it fails or its
  answer has no text). A failed call stays in the month's spend as an explanation without text, which the detail never lists,
  whenever the provider may have billed it: at the cost of its reported usage, or at the worst case after a timeout,
  a connection error, an answer without usage or the client going away once the request was sent. Only a call the
  gateway never sent (refused before the provider, such as a project `block` budget) or one the provider answered with
  an HTTP error status and no usage is not counted. Each excerpt is cut to 2048 characters and each payload to its first 1024 characters of compact
  JSON; every field is redacted before it is cut. The excerpt of a trace is its first failed span (llm spans first), else its first llm span,
  else its first span; a cited trace with no stored span is left out. `cost_usd` is the cost of the answer's token usage;
  when the provider reported no usage it is the reserved worst case, so the budget never counts a call as free. A
  project's `block` budgets apply to the call like any gateway call (a blocked call is `502 EXPLAIN_FAILED`). An insight
  deleted while the call ran answers `404`. A reservation still open after 10 minutes (its request died before it
  settled, for example a process killed mid-call) is completed by the cleanup job at its worst-case cost, without text;
  it is never deleted, because the provider may have billed it.
- **Health.** `GET /projects/{id}/health` needs `project:read` (no API keys). `from`/`to` default to the last 24 h like the
  metrics routes; the baseline is the window of equal length before it. `value` is `null` when the window has no LLM calls
  (and `components` is then empty). Components are `findings`, `errors`, `latency` and `cost`; `observed` and `baseline` are
  decimal strings or `null` (`findings` observes the count of open critical and warning insights; `findings` and `errors`
  have no baseline). `error_rate` is a fraction. `approximate` is true when any metric read was a histogram estimate.
  Its inputs are the `/metrics/overview` KPIs of the window and the previous window (2026-11-05), so they follow the same
  split, coverage and pending rules as the Overview tiles: an hour not rolled up yet or awaiting aggregate repair still
  counts. Alert rules, budgets and the digest keep the alert reader (fixed split `floor_hour(now) - 1 h`, `null` until the
  aggregates are complete).

## Users (added 2026-10-10)

- **Reads.** `GET /projects/{id}/users` and `GET /projects/{id}/users/{external_user_id}` need `project:read` and are also
  open to an API key with `traces:read` for its own project, like the metrics routes. A non-member gets `404`.
- **Source.** The figures come from `user_stats_daily`, one row per UTC day and end user (`traces.external_user_id`), which the
  `refresh_user_stats` job recomputes for the last three UTC days (today, yesterday and the day before) every 15 minutes, and
  the `refresh_user_stats_deep` job for the last eight days once a day (runnable from 02:00 UTC), each for the projects with a
  user-tagged trace since the first day it recomputes (`USER_STATS_ENABLED` turns both off; until 2026-10-16 the 15-minute
  pass covered yesterday and today only and there was no nightly pass). A trace counts for the day it started. `llm_calls`, `errors` and `tokens` are over the
  trace's spans of kind `llm` (an error is a span with status `error`, so `errors` differs from the `error_count` of `recent_sessions`, which counts
  failed spans of every kind; tokens are input plus output, input already
  including cached tokens). A day older than eight days is only as complete as the jobs were while it was in their window:
  a span that arrives later is not counted, and there is no backfill. Rows older than the project's `retention_days` are deleted by the retention job.
- **Window.** `from`/`to` (default last 24 h, at most 90 days) are widened to whole UTC days: `from` floored, `to` ceiled.
  The response's `window` (`start`, `end`, midnights in UTC, `end` exclusive) says which days were summed.
- **`cost_usd`.** The sum of the priced calls over the days with activity: `null` when calls were made and none was priced,
  a lower bound when only some were (`unpriced_calls` counts the calls without a price, as on releases). A user (or a day) with no LLM call has cost `"0"`.
- **List.** `sort` is `cost` (default), `errors` or `traces`, always descending, users without a value (unknown cost) last,
  then by `external_user_id` ascending. `limit` is 1–200 (default 50). The cursor encodes the sort value and the id of the
  last item; one issued for another `sort` is not rejected but pages meaninglessly. A cursor that does not decode is
  `422 VALIDATION_ERROR`, like every other keyset cursor, not the `INVALID_CURSOR` the spec named. `first_seen_day`
  and `last_seen_day` are the first and last day in the window with activity.
- **Detail.** `daily` has one entry per UTC day of the window: a day with no traces is all zeros with `cost_usd` `"0"`, a day
  with calls but none priced has `cost_usd` `null`. `recent_sessions` is the user's 20 sessions with the latest activity,
  over all time (not limited to the window), in the shape of `GET /sessions`. A user with no activity in the window is
  `404 NOT_FOUND`. The id is URL-encoded by the client; a `/` in it is accepted. Browsers resolve `.` and `..` path
  segments even when percent-encoded, so the id has a one-character escape: the client prefixes `~` when the id is `.`
  or `..` or starts with `~`, and the route strips exactly one leading `~` before the lookup (`~~a` names the user
  `~a`, `~.` names `.`, `a` names `a`). A path with NUL is `422 VALIDATION_ERROR`.

## Prompts, scores, datasets, evaluators and experiments (added 2026-10-11)

These routes follow the conventions above (problem+json, keyset pagination, decimal-string money, `null` for an
unknown value). Dashboard routes are under `/api/v1/projects/{project_id}`; `POST /v1/scores` and
`GET /v1/prompts/{name}` are key-authenticated routes beside the ingestion ones. Permissions: viewers read;
members hold `prompts:write`, `datasets:write`, `scores:write`, `annotations:write` and `experiments:run`;
`evaluators:write` is admin and owner only (a judge spends money unattended). A personal access token with the
`read` scope can use none of the write permissions.

**New problem codes.** `NAME_TAKEN`, `KIND_MISMATCH`, `NO_CHANGES`, `PROMPT_IN_USE`, `DATASET_IN_USE`,
`SCORE_CONFIG_IN_USE`, `RUN_IN_PROGRESS`, `ITEM_NOT_ASSIGNED_TO_YOU`, `ITEM_NOT_PENDING` (all 409);
`LABEL_RESERVED`, `DATASET_FULL`, `SCORE_NOT_IN_QUEUE`, `SCORE_REQUIRED`, `UNKNOWN_SCORE_CONFIG`,
`SCORE_FILTER_NEEDS_NAME`, `BUDGET_REQUIRED`, `RULE_NEEDS_EXPECTED_OUTPUT`, `CHANNEL_KIND`,
`JUDGE_TEMPLATE_VARIABLES`, `EVALUATOR_MODEL_UNPRICED`, `EXPERIMENT_MODEL_UNPRICED`, `TARGET_OVERRIDE_INVALID`
(all 422); `UNSUPPORTED_FILE` (415); `EVALUATOR_BUDGET_EXCEEDED` (402); `EVALUATOR_FAILED` (502).

### Prompts

- **Names.** A prompt name is 1 to 128 characters, case-sensitive and unique in the project (`409 NAME_TAKEN`). It
  is segments joined by `/`; every segment matches `[A-Za-z0-9][A-Za-z0-9_.-]*`. A segment starting with a letter or
  digit means `.` and `..` can never be a segment, which matters because HTTP clients and browsers resolve those
  before sending. A segment may not be `versions` or `labels`, the words that follow a name in the routes, so
  `a/versions/b` is never ambiguous (`422 VALIDATION_ERROR`). The database repeats both rules in a CHECK.
- **The `~` escape.** The dashboard routes strip exactly one leading `~` from the name segment before the lookup,
  the same helper the Users routes use. No valid prompt name starts with `~` or `.`, so the escape is never needed
  for one; it is kept so the two families of routes behave alike. The key route `GET /v1/prompts/{name}` does not
  strip it.
- **A prompt keeps its kind.** A version whose `template.kind` differs from the prompt's is `409 KIND_MISMATCH`.
  `POST /prompts` repeats the kind as `kind`, and `kind` must equal `template.kind` (`422`).
- **No duplicate versions.** A new version whose `template` and `model_config` equal the latest version's is
  `409 NO_CHANGES`. At most 100 versions per prompt per UTC day; the 101st is `429 RATE_LIMITED` with `Retry-After`
  set to the seconds until midnight UTC.
- **Versions are immutable.** The database rejects any `UPDATE` of a `prompt_versions` row; a delete of the whole
  prompt cascades. `variables` is filled by the server and cannot be sent.
- **Labels.** A label is `[a-z0-9][a-z0-9_-]{0,31}`. `PUT …/labels/latest` is `422 LABEL_RESERVED`: `latest` always
  means the highest version. Pointing a label at a version of another prompt, or deleting a label that does not
  exist, is `404`.
- **`PROMPT_IN_USE`.** Deleting a prompt is `409 PROMPT_IN_USE` while an evaluator's `config.prompt_version_id` or an
  experiment's `config.target.prompt_version_id` names one of its versions.
- **Reading with a key.** `GET /v1/prompts/{name}?label=|version=` needs the `prompts:read` scope (`403 KEY_SCOPE`
  without it) and shares the per-key request limit with ingestion. `label` defaults to `production`. **`latest`
  is accepted here as a read alias** for the highest version, although it cannot be set as a label. `label` and `version`
  together are `422 VALIDATION_ERROR`. An unknown name, label or version, and a name that exists only in another project,
  are `404 NOT_FOUND`. The response is `{name, version, version_id, kind, template, variables, model_config, labels}`
  with `ETag: "<version_id>-<label hash>"` and `Cache-Control: private, max-age=60`; a matching `If-None-Match` (weak or
  strong, a list, or `*`) is an empty `304` with the same headers. **The spec's ETag was the version id alone;** the
  body lists the version's labels, so the tag adds the first 12 hex digits of the SHA-256 of the sorted labels, and
  moving a label onto or off the served version changes it.
- **Compiled size.** A compiled prompt (the text, or all messages together) is at most 256 KB of UTF-8, checked before
  anything is rendered, so a small template repeating a large variable cannot allocate hundreds of megabytes. Past it
  the server raises `TemplateTooLargeError` (the SDK raises the same name): a playground config gets the error
  `prompt_too_large`, an experiment item the item error `prompt_too_large`, and a judge run fails with
  `judge_prompt_too_large`. The shared template fixture has no case near the cap.
- **`GET /prompt-versions/{version_id}`.** The dashboard route that reads a version by its id, with the name of its
  prompt (`project:read`). Evaluators and experiments store version ids, so a client needs it to show their names. A
  version of another project's prompt is `404`.
- **Usage.** `GET …/versions/{version}/usage` covers the last 7 days of raw spans. `cost_usd` and `p95_ms` are
  `null` when unknown; `has_unpriced` says some LLM calls had no cost, which makes `cost_usd` a lower bound.
- **Spans.** A span may carry `prompt_version_id` (native JSON ingestion only). There is no foreign key: the id of a
  version the server has not seen, or that was deleted, is stored as sent. `GET …/traces` accepts
  `prompt_version_id` to keep traces with a span of that version.
- **The SDK's one exception.** `spanlight.prompts.get` raises `PromptUnavailableError` (a plain `Exception`) when
  nothing is cached, the fetch failed (including `401`, `404` and `5xx`) and no valid `fallback` was passed, and also,
  without a request, for a name that is empty or has an empty, `.` or `..` segment. Every other SDK call still
  never raises into your code.

### Scores

- **Implicit score configs.** A score with a name that has no config creates one (`implicit: true`) with the type
  the first score implies: `string_value` is categorical, a JSON `true`/`false` boolean, any other number numeric,
  with no range and no category list. Two first scores racing agree on one config (the loser re-reads it). Editing
  a config, or creating one in the dashboard, makes it explicit. `POST /score-configs` for a name that already has
  a config, implicit or not, is `409 NAME_TAKEN`.
- **Config changes.** `PATCH /score-configs/{id}` takes `data_type`, `min_value`, `max_value`, `categories` and
  `description` (not `name`), and the result is validated as a whole config. Changing `data_type`, or deleting the
  config, is `409 SCORE_CONFIG_IN_USE` while any score carries the name. A new range or list applies to new scores
  only. Review queues keep config ids without a foreign key; deleting a config that a queue lists is also
  `409 SCORE_CONFIG_IN_USE`, since its items could never be completed.
- **At most 500 score names per project.** A score whose new name would create the project's 501st config is rejected on
  its own (`name: too many score names in this project (at most 500)`), and so is `POST /score-configs`
  (`422 VALIDATION_ERROR`). `GET /score-configs` stays unpaginated and returns at most 500 configs; concurrent writers
  can pass the cap by a few rows, which the list then leaves out.
- **NUL and lone surrogates.** NUL is removed from `string_value`, `comment` and `span_id` before validation, and a lone
  UTF-16 surrogate is replaced by `?`, because PostgreSQL refuses both and one bad score would otherwise fail its batch's
  insert. A `string_value` that is empty afterwards is rejected on its own. Judge reasoning gets the same treatment.
- **Primary key and client ids.** A score's key is `(project_id, id)`, not `id` alone. With a global key, two tenants
  who happened to choose the same `id` would collide invisibly (row-level security hides the other tenant's row, so
  `ON CONFLICT DO NOTHING` would silently drop the second score). A client-supplied `id` (a UUID) makes a retry
  idempotent: a repeat counts as `accepted` and stores nothing. On `POST /traces/{trace_id}/scores` a repeated `id`
  returns the stored score as it is, even if it belongs to another trace or author.
- **Values.** Score values are JSON numbers within ±1e9, rounded to four decimals (half to even, so `1.23456` is
  stored as `1.2346`), and are serialised as JSON numbers (not strings) in every response. A JSON boolean is
  accepted in `value` and stored as `1` or `0`; it makes an implicit config boolean, and a boolean config also
  accepts the numbers `0` and `1`. Exactly one of `value` and `string_value` is allowed. A name is 1 to 64
  characters `[a-z0-9][a-z0-9_.-]*`.
- **Batch results.** `POST /v1/scores` takes 1 to 1000 scores. An empty, oversize or misshapen body is `422`. A
  score that fails validation is listed in `rejected` as `{index, reason}` with `reason` written
  `<field>: <message>`, and never fails the others. The body is read after the key is checked, bounded like span
  ingestion and may be gzip or deflate encoded. The `trace_id` need not exist yet (a score may arrive first), but
  `POST /traces/{trace_id}/scores` on the dashboard is `404` for a trace the project does not have.
  `GET /traces/{trace_id}/scores` is `200` for such a trace, on purpose: it lists the scores that already name it,
  which is `[]` when there are none, so scores sent ahead of their trace stay readable.
  A score sent with an `id` the project already stores is counted in `accepted` and ignored: the first write wins,
  also when `value`, `string_value` or `comment` differ, so a retry can never overwrite. To change a score, delete it
  (`DELETE /api/v1/projects/{project_id}/scores/{score_id}`, see Deleting a score) and send the corrected one.
  Only a signed-in person can delete: a score a person wrote on the dashboard by its author or a project admin, any
  other score (one sent through `/v1/scores` included) by a project admin. A project API key cannot delete
  (`403 KEY_SCOPE`), so a client that only holds an API key cannot correct a score.
- **Traces flag.** `traces.has_scores` is set when a score is written and never cleared, so after the last score of a
  trace is deleted `has_scores=true` still keeps the trace. It is a filter hint. A trace upsert keeps the flag when
  it is already set, and a small sweep inside the rollup job (every 5 minutes, scores of the last 15 minutes) sets it on
  traces whose first score raced the trace's own ingestion, so the flag can lag by a few minutes.
- **Retention.** Scores, online evaluator runs and review-queue items follow the project's `retention_days`, deleted by
  the hourly retention job on the traces' cutoff (by `created_at`, or `started_at` for runs), since a comment or a judge's
  reasoning can quote the trace. Online runs are kept until their UTC month ends because the evaluator's budget sums
  them, and queued or running ones are left to the reaper. Datasets, experiments and their items are kept.
- **Trace filters.** `score_min`, `score_max` and `score_value` apply to the **latest** score of `score_name` (highest
  `created_at`, ties by the higher id) and are `422 SCORE_FILTER_NEEDS_NAME` without `score_name`. `has_scores` is
  true or false. A trace in the list carries `has_scores` and up to 10 `scores` (`name`, `value`, `string_value`).
- **Deleting a score.** Your own `human` score, or any score as a project admin; others are `403 FORBIDDEN`. Deleting
  a score is logged but has no audit action.

### Datasets and review queues

- **Names.** Prompt, score-config, dataset, annotation-queue, evaluator and experiment names are each unique per
  project (`409 NAME_TAKEN`). Dataset names are trimmed and 1 to 100 characters; `GET /datasets?name=` is an exact
  match, the handle the CLI and the Action use.
- **Dataset limits.** 10 000 items per dataset (`422 DATASET_FULL`, nothing stored); `input` and `expected_output`
  at most 64 KB each and `metadata` at most 8 KB as compact JSON; NUL is removed from strings. `input` may be any JSON
  except `null`.
- **Upload.** `.jsonl` or `.csv` (`415 UNSUPPORTED_FILE`), UTF-8 with an optional byte order mark. The file is at most 5 MB:
  **`413 PAYLOAD_TOO_LARGE`** past that (the request body limit of this one route is 5 MB plus 64 KB). A bad line is not an
  error of the request: it is reported in `rejected` as `{line, reason}` (at most 100), and the rest is accepted. A reason
  never repeats the line. CSV needs a header with `input`; an unreadable record ends the file there. Parsing runs in a
  thread pool and stops once a dataset would be full.
- **From traces.** `POST …/items/from-traces` takes 1 to 200 trace ids (32 hex digits, upper case accepted and lowered;
  a malformed id is `422` for the request) and lists each trace that gave no item in `rejected`
  (`trace not found`, `no llm span`, `span not found`, `no payload stored`) instead of failing the request. Adding
  traces to a **review queue** differs: if any trace id is not a trace of the project, the **whole batch is refused**
  (`422 VALIDATION_ERROR` naming each unknown trace) and nothing is queued.
- **In use.** `DELETE /datasets/{id}` is `409 DATASET_IN_USE` while an experiment names the dataset.
- **Queues.** A queue lists 1 to 20 score configs (`422 UNKNOWN_SCORE_CONFIG` for one the project lacks) and all of them are
  required when an item is completed (`422 SCORE_REQUIRED`; a name outside them is `422 SCORE_NOT_IN_QUEUE`). A trace (or
  a trace and span) already in the queue is skipped and counted in `skipped_duplicates`.
- **Claim.** `POST …/claim` gives the lowest-id `pending` item that is unassigned, already the caller's, or claimed over
  30 minutes ago, or `204` when there is none. Completing, skipping and releasing need the item to be the caller's
  (`409 ITEM_NOT_ASSIGNED_TO_YOU`) and still `pending` (**`409 ITEM_NOT_PENDING`**). A completion that fails writes no
  score.
- **Row-level security through the parent.** Tables without a `project_id` (prompt versions and labels, dataset items,
  queue items, evaluator runs, experiment runs and items) have no `project_id` column, so their policies are `EXISTS`
  subqueries through the parent that does (prompts, datasets, queues, evaluators, experiments), plus the usual worker
  bypass. Like every project table they have row-level security both enabled and forced, so a forgotten filter returns
  nothing instead of another tenant's rows.

### Evaluators

- **Shape.** `config` is a discriminated union on `kind`: `heuristic` (with a `check` holding one `rule`), `llm_judge`
  (`prompt_version_id`, `credential_id`, `model`, `max_tokens` 1 to 4096 defaulting to 1024, `temperature` unset by default)
  or `webhook` (`channel_id`). A name follows the score-name rule, because the scores it writes carry it.
  `PATCH` takes `name`, `enabled`, `sampling_rate`, `filters`, `monthly_budget_usd` and a partial `config` that merges
  into the stored one and cannot change `kind`.
- **`judge_template` alternative.** When creating or patching a judge, `judge_template` (`relevance`, `faithfulness`,
  `toxicity` or `format_compliance`) may be sent **instead of** `prompt_version_id` (exactly one of them). The server saves
  the built-in template as the chat prompt `judges/<name>` version 1 on first use and stores that version's id, so a
  stored judge always names a prompt version.
- **Checks.** A judge needs a positive `monthly_budget_usd` (`422 BUDGET_REQUIRED`), a chat prompt version of the project
  using only the variables `input`, `output` and `expected_output` (`422 JUDGE_TEMPLATE_VARIABLES`), an Anthropic,
  OpenAI or Gemini credential of the organization, and a model with a supported positive cost bound
  (`422 EVALUATOR_MODEL_UNPRICED`).
  `exact_match` and `levenshtein` with `sampling_rate > 0` are `422 RULE_NEEDS_EXPECTED_OUTPUT`. Yes/no rules (`regex`,
  `json_valid`, `contains`, `exact_match`) write boolean scores; `length` and `levenshtein` numeric ones.
  **`levenshtein` compares at most 2 000 characters of each side** (the spec said 10 000): the pure-Python distance
  takes about 9 seconds at 10 000, and it runs in a thread so it never blocks the worker's event loop. A webhook evaluator on a
  channel that is not a webhook channel of the organization is `422 CHANNEL_KIND`. A prompt version, credential or
  channel the caller cannot see is `404`, never a hint that it exists elsewhere.
- **`evaluator_runs.source` and uniqueness.** A run's `source` is `online`, `test` or `experiment`. A partial unique
  index on `(evaluator_id, trace_id, coalesce(span_id, ''))` **where `source = 'online'`** makes a rescan of the
  sampler's overlapping windows queue nothing twice, while tests and experiment items may repeat a trace. All three
  sources write real run rows, so every judge call counts against the evaluator's monthly budget.
- **Budget.** The month is the UTC calendar month by `started_at`. Before a judge call the run reserves an estimate
  under an advisory lock per evaluator. Anthropic and OpenAI use the prompt and output-token estimate. Gemini
  uses a conservative ceiling including thinking tokens. Admitted when settled spend + reservations of running runs + the estimate
  ≤ the budget; otherwise the run is `failed` with `budget_exceeded` and no request is sent. A `running` run with no heartbeat
  for 10 minutes becomes `failed`, `abandoned`, charged its reservation. `GET …/budget` returns `monthly_budget_usd`,
  `spent_usd`, `reserved_usd`, `remaining_usd` (null without a budget) and `month_start`.
- **Thinking models (2026-10-19).** Claude models that think by default (generation 5 on, Fable, Mythos) spend
  thinking tokens out of `max_tokens`; at the old 256 default a Haiku 5.5 judge ran out before answering on every call.
  The judge now sends `output_config: {"effort": "low"}` to those models only (Haiku 4.5 and Sonnet 4.5 reject
  `effort`, and older Opus models do not think unasked), and the default `max_tokens` is 1024. Stored judges keep the
  `max_tokens` they were saved with. A call that stopped on its token limit (`max_tokens` from Anthropic, `length` from
  OpenAI) without a readable verdict fails with **`judge_truncated`** instead of `judge_no_answer` or
  `verdict_unparseable`, and is charged like them.
- **Test.** `POST …/{id}/test` with `{trace_id}` evaluates the trace's last LLM span now and returns `{scores, cost_usd,
  reasoning}` without storing scores. A judge's test reserves like a sampled run. Over budget it is
  **`402 EVALUATOR_BUDGET_EXCEEDED`**; any other failure is **`502 EVALUATOR_FAILED`** with the run's error code in `error`.
  `404` for a trace not in the project; `422` for one with no LLM span or no stored input or output.
- **Sampling volume.** `EVAL_SAMPLER_MAX_RUNS_PER_CYCLE` defaults to 50 runs per evaluator per minute (evaluation jobs
  share the worker's short-job lane with alerts and rollups), and a judge whose committed spend already reaches its
  monthly budget is not sampled at all. A queued online run whose job died is failed `abandoned` by the reaper instead of
  staying queued for ever (the trace is not sampled again for that evaluator).
- **A run that outlives its row.** A judge call that comes back after its run was failed `abandoned` by the reaper
  changes nothing and is counted once, where the reaper counted it. A call that comes back after its evaluator or
  project was deleted has no run row to settle: it is counted once as `failed` with the error `run_deleted`, and
  the cost it would have been charged is added to `spanlight_evaluator_cost_usd_total`.
- **Never sampled.** The sampler skips traces in the environments `evals`, `playground`, `experiments` and `doctor` and
  traces tagged `spanlight:judge`, and traces that ran longer than an hour. Online runs have no expected output.
- **Webhook evaluators.** The request carries `X-Spanlight-Timestamp` and `X-Spanlight-Signature` (the alert webhook
  signature, same secret) but no event or delivery header: there is one attempt and no retry.

### Experiments and the playground

- **Targets.** `config.target` is `{kind: "prompt_version", prompt_version_id, credential_id, model, params?}` or
  `{kind: "messages", credential_id, model, messages, params?}`. `max_cost_usd` is above 0 and at most 1000 (default 5);
  `max_items` defaults to 1000 and may not exceed `EXPERIMENT_MAX_ITEMS` (`422`). A model without a positive supported cost bound returns
  `422 EXPERIMENT_MODEL_UNPRICED`. An experiment cannot be edited or deleted.
- **One run at a time.** `POST …/{id}/runs` answers `202` with a `queued` run and supports `Idempotency-Key`. A second
  run while one is queued or running is **`409 RUN_IN_PROGRESS`**, enforced by a partial unique index. A run whose worker died is
  failed (`abandoned`) first, so it does not block new runs forever.
- **`target_override`.** The optional body `{"target_override": {"prompt_version_id"}}` runs a prompt-version experiment with
  another version of the **same prompt**, keeping its credential, model and parameters; anything else is
  **`422 TARGET_OVERRIDE_INVALID`**. Every run stores its effective target (`experiment_runs.target`) and returns it as `target`.
- **Run `number`.** Runs have a stored `number`: 1, 2, 3 in the order they started, unique per experiment and never reused.
  The experiment list carries `run_count` and `last_run`.
- **Cost limit.** The limit covers the target's calls only and is reserved: before each item, the cost so far plus the
  estimates of the calls in flight plus this item's estimate must stay within `max_cost_usd`, else the run ends `failed`
  with `cost_cap_reached` and its stored items stay. Attached evaluators spend under their own monthly budgets; an
  evaluator over budget leaves that item's score out and does not fail the item or the run.
- **Totals.** `cost_usd` is the sum of the known item costs, `null` when none is known, and `has_unpriced` says it is a lower bound.
  Latency percentiles are nearest-rank over answered items. A numeric score reports `mean` and `count`; a categorical one
  reports `categories` counts and a `null` mean. Run lists carry the totals stored when each run ended (`null` before); one
  run's read computes them live.
- **Compare.** `GET …/runs/{a}/compare/{b}` returns deltas `b − a` at four decimals; for a boolean score the values count as 1
  and 0. Higher is better for every score, so a positive delta is an improvement. A categorical score has no delta (equal is
  `unchanged`). An item present in one run has a `null` side and no deltas and is listed after matched items.
  `cost_delta_usd` and `latency_p95_delta_ms` are `null` when either side is unknown. Either run unfinished is
  **`409 RUN_IN_PROGRESS`**; a run that is not a run of this experiment is `404`.
- **Playground.** `POST …/playground/runs` (`experiments:run`, supports `Idempotency-Key`) takes 1 to 3 configs and
  answers `200` with one result per config. One failing config yields `error` on its own result only (`BUDGET_EXCEEDED`,
  `missing_variables: a, b`, or the failure); `ttft_ms` is always `null`. A credential outside the organization or a version outside
  the project is `404` for the request. It is limited to 30 runs a minute per user (`429 RATE_LIMITED`) and has no spend cap
  beyond the project's blocking budgets.

## Full test pass 2026-10-13

- **A body not fully sent.** A client that disconnects before its request body is complete is answered `400 BAD_REQUEST` ("The request body was not fully sent.") on `POST /v1/traces`, `/v1/otlp/traces` and `/v1/scores`, and `400 INVALID_REQUEST` with `param: null` ("Request body was not fully sent.") under `/gw/`. Nobody reads the answer; it keeps a dropped upload from being logged as a server error.
- **Cut or empty compressed bodies.** A `gzip` or `deflate` body whose stream ends before its end marker is `400 BAD_REQUEST` ("The request body could not be decompressed.") on the ingestion routes and `400 INVALID_REQUEST` under `/gw/`, even when the part that arrived would parse. An empty body sent with `Content-Encoding: gzip` or `deflate` has no end marker either, so it gets the same answer (it was `400 INVALID_JSON` on ingestion).
- **Card numbers in payloads.** Redaction searches card-shaped runs: digit groups separated by single spaces or dashes, every group of four or more digits but the last, which has two or more. Any 13-19 digit stretch of whole groups that passes the Luhn check is replaced, so a card next to a CVV, an expiry or a quantity is caught and the neighbouring digits are kept. Lists of small numbers, dates and phone numbers are left alone; a card typed in groups of one to three digits, or glued to a word, is not detected.

## Owner decisions 2026-10-13

Calls made after the full test pass on behaviour the spec left open.

- **Model names: whitespace stripped, case kept, pricing case-sensitive.** Every span (`POST /v1/traces`,
  `POST /v1/otlp/traces` and the gateway's own spans) has the whitespace around its `model` stripped once, at
  ingest, and the stripped name is what is stored; a model that is only whitespace is stored as `null`. Case is
  kept, and the price lookup now compares the name as stored, case included, as alert rules, rollup filters and
  budgets already did. So `" gpt-4o "` is stored as `gpt-4o` and priced, while `GPT-4o` is stored as sent, costs
  `null` ("—"), sets the trace's `has_unpriced` and appears among the project's unpriced models. Before this,
  pricing lower-cased the name and so priced `GPT-4o` while a budget or alert on `gpt-4o` did not count it. Price
  overrides are still stored lower-case, so an override cannot price an upper-case model name; send the
  provider's own (lower-case) model id.
- **OTLP values that do not fit.** On `POST /v1/otlp/traces` a resource's `deployment.environment(.name)` longer
  than 64 characters or `service.version` longer than 128 is dropped (the trace field stays `null` or keeps an
  earlier value) and the span is kept. A token count sent as a whole double (`12.0`) is stored as the integer
  (`12`); one with a fraction, or NaN or an infinity, is dropped, so the span is kept with that count unknown and
  its cost `null`. A count sent as the string `"NaN"`, `"Infinity"` or `"-Infinity"` cannot be told apart from
  such a double once decoded and is dropped the same way. One warning, `otlp_values_dropped`, is logged per batch with the number of values of each kind
  dropped, never the values. Everything else that does not fit (an over-long `user.id` or `session.id`, a
  negative or too-large count, any other count sent as a string) still rejects the span with a per-span reason, as on
  `POST /v1/traces`, which stays strict: there an over-long `trace.environment` or `trace.release`, or a
  `usage` count that is not a JSON integer, rejects the span.
- **`POST /v1/traces` reads any content type.** The body is parsed as JSON whatever `Content-Type` says
  (`text/plain`, a form type, or none), so loosely labelled clients keep working. The route needs a bearer API key,
  so a cross-site form cannot reach it. `POST /v1/otlp/traces` still answers `415 UNSUPPORTED_MEDIA_TYPE` for a
  type other than `application/json` or `application/x-protobuf`, because it must know which encoding it was sent.
- **Card numbers sent as JSON numbers are not redacted.** Redaction reads strings only. A Luhn-valid 13-19 digit
  JSON integer (`{"card": 4242424242424242}`) is stored as sent: about one in ten numeric ids of that length
  (snowflake ids, order numbers) passes the Luhn check, and replacing them would corrupt ordinary data. Send card
  numbers as strings, or keep them out of traced payloads. A card number glued to a word or an underscore
  (`card4242424242424242`) is not detected either (see "Card numbers in payloads" above).
- **Constraint validation in migrations sees every row.** Migrations run as the table owner, which row-level
  security also applies to (`FORCE ROW LEVEL SECURITY`), and Postgres validates a foreign key with a query that
  the policies filter. Each `VALIDATE CONSTRAINT` (migrations 0013, 0400, 0401 and 0505) now runs with the worker
  bypass set for its own transaction, so a dangling reference fails the upgrade instead of being marked valid. A
  CHECK constraint is validated by scanning the table, which the policies never filtered; those migrations take
  the same path so every validation follows one rule.

## Enterprise edition (added 2026-10-15)

- Code under `ee/` directories is under the Spanlight Enterprise License and runs only with a license key in
  `EE_LICENSE_KEY` ([ADR 16](decisions/0016-open-core-ee-directories.md)). No route uses it yet.
- A route of an enterprise feature is mounted whether or not the instance is licensed. Unlicensed, or once the
  license has expired, it answers `403 EE_LICENSE_REQUIRED` with a `feature` member naming the feature, for
  example `{"code": "EE_LICENSE_REQUIRED", "feature": "scim", ...}`. The usual authentication and tenancy checks
  run first, so a non-member still gets `404 NOT_FOUND` for another organization's resources.

## Auditable cost: tiers, fees, cut streams, explanation, billing sources, reconciliation (added 2026-10-16)

- **Usage fields.** `usage.service_tier` is one of `standard`, `batch`, `priority`, `flex` or absent; on `POST /v1/traces`
  any other value rejects the span with a per-span reason (the native schema is strict, like the other usage fields).
  `usage.server_tool_use.web_search_requests` is a JSON integer from 0 to 100,000 (a negative, larger or non-integer
  value rejects the span); other keys under `server_tool_use` are ignored. `cost_usd` includes the web search fee, and
  the fee alone is reported again as `fee_usd`, so every existing sum of `cost_usd` includes fees. Spans stored before
  2026-10-16 have neither field and were priced at the standard rate without a fee.
- **Tier spellings are normalized everywhere but the native route.** OTLP, the gateway and the Python SDK map the
  provider's own spelling before building the native shape: the value is trimmed and lower-cased (a decision the
  design left open), the four canonical names are accepted from any provider (the batch recorders send `batch`
  whatever the provider), then the provider's spellings are read against the provider after its aliases: Anthropic
  `priority_on_demand` is `priority` and `flex_discount` is `flex`; OpenAI `default`, `auto` and `scale` are `standard`
  and `fast` is `priority`. A spelling that maps to nothing leaves the tier `null` (priced as standard) and is kept,
  trimmed, in `attributes["usage.service_tier_raw"]`; the span is not rejected. A blank spelling is no spelling. The
  kept spelling is cut to its first 64 characters on every path (the gateway, OTLP and the Python SDK), so an upstream
  behind a custom base URL cannot push a span past the attribute limit with it.
- **Span read model.** Spans of `GET /traces/{trace_id}` carry `service_tier`, `web_search_requests` and `fee_usd`, each
  `null` when not reported or not priced. `fee_usd` is the non-token part of `cost_usd`.
- **Provider trimmed at ingest.** Like the model since 2026-10-13, the span's `provider` is stored without surrounding
  whitespace on every path, and an empty or whitespace-only provider is stored as `null` (an empty string was a `422`).
  A span without a provider gets no fee.
- **Fees.** The fee is `web_search_requests × rate / 1,000`, the rate being the latest row of the snapshot's fee table
  for the span's canonical provider and the tool `web_search` in force at the span's start (USD 10.00 per 1,000 for
  `anthropic` and `openai`; Google has no row). The token cost times the tier factor and the unrounded fee are added
  and rounded once, half up to 8 decimals, into `cost_usd`; `fee_usd` is the fee rounded the same way. The tier factor
  never applies to the fee. `web_search_requests: 0` is a known zero fee. A count without a provider or without a rate
  leaves `fee_usd` `null`. A fee is priced even when the token cost is not: the span then has `fee_usd` set and
  `cost_usd` and `pricing_version` `null`, the trace's totals leave the span out, and the trace's `has_unpriced` is set.
  A wrapper or the gateway reads the count from the provider's answer: Anthropic `usage.server_tool_use`, OpenAI
  Responses `web_search_call` items with status `completed` (a Responses answer with no such item sends no count). An
  OpenAI Chat Completions answer does not count searches, so the SDK sets `attributes["usage.fee_unknown"] =
  "openai_chat_web_search"` when the request had `web_search_options`, and no fee is priced.
- **Tier factors and fees are part of the price snapshot**, not of a price row. A span priced by a seed row uses the
  factors of that row's snapshot; one priced by an override uses the snapshot in force at its start. An override cannot
  change a factor or a fee. Snapshot `2026-10-16`: Anthropic batch 0.5 and priority 1.0, flagged `commitment_billed`
  (Anthropic bills Priority Tier as a commitment); OpenAI batch 0.5 and flex 0.5; Google batch 0.5. The 2026-10-01 and
  2026-10-15 snapshots were released before tiers were modelled and carry no table of their own; a span priced under
  them takes the factors of the oldest snapshot that carries a table (2026-10-16), because batch and flex were half
  price on those dates too. Released rates are never edited. Fees are not back-dated: a web search on a span dated
  before 2026-10-16 has `fee_usd` null and its explanation names the missing rate.
- **OpenAI priority (Fast) is priced at the standard rate and counted as an unmodelled modifier**; the page publishes
  per-model rates, not a multiplier (the ratio to standard runs from 1.67 to 2.0, and none of the OpenAI models the
  snapshot prices is 2.0). Generally, a non-standard tier with no factor in the snapshot that is not commitment-billed
  is priced at the standard rate and its cost explanation carries `tier_note: "unmodelled"`.
- **Pricing modifiers (data residency, fast mode)** (changed 2026-10-25). The provider's answer is the source of
  truth: the `usage.inference_geo` and `usage.speed` span attributes (recorded by the gateway and the Python SDK
  from Anthropic's response `usage`) are priced by the snapshot's modifier factors, from `2026-10-25`: (anthropic,
  `inference_geo_us`) 1.1 and (anthropic, `fast`) 2.0. They multiply the tier factor and apply to every token class;
  `cost_explanation` lines carry the combined `multiplier` and the `ok` message names the modifiers, while
  `tier_multiplier` stays the tier's own factor. Eligibility (Claude 4.6 and later for geo; Opus 5.5, 5 and 4.8 for
  fast) is not encoded: the provider refuses an ineligible request with a 400. At ingestion a reported option
  replaces the request-side `usage.pricing_modifier_unknown` guess (`inference_geo_<value>` or `fast_mode`, set as
  before by the SDK and the gateway); the guess stays only when the answer lacks the field. A reported modifier
  without a factor (an unknown geo, or a span priced by a snapshot before `2026-10-25`) is priced at the standard
  rate and flagged `usage.pricing_modifier_unknown` (`inference_geo_<value>`, `fast_mode` or `speed_<value>`). The flag
  is set only on spans with usage, and the daily cost rollup counts it (`unmodelled_modifier_calls`) only on spans
  with an input token count.
- **OpenAI regional endpoints** (added 2026-10-25). A call whose host is `<prefix>.api.openai.com` (the Python SDK
  client's `base_url`, or an OpenAI-compatible gateway credential) is flagged `usage.pricing_modifier_unknown:
  regional_endpoint` and priced at the standard rate: the 10 % uplift depends on the model's release date, and the
  answer does not report the region. OTLP spans are never flagged (no host is known).
- **Unknown service tiers** (added 2026-10-25). A span whose tier did not normalize (`usage.service_tier_raw` set,
  for example OpenAI `ultrafast`) is counted in `unmodelled_modifier_calls`; no stored tier is added (the
  `service_tier` CHECK keeps four values).
- **Session-hour fees** (Anthropic Managed Agents) are not priced: Spanlight records no span for session runtime,
  and the provider's line stays in `other`.
- **Provider aliases for pricing only.** For the price and fee lookup, the provider is trimmed, lower-cased and folded:
  `gemini`, `google_genai`, `google-genai`, `google_ai`, `vertex_ai`, `vertexai`, `gcp.gemini`, `gcp.vertex_ai` and
  `gcp.gen_ai` to `google`; `claude` to `anthropic`. Any other name is compared lower-cased as it is. `azure` and
  `azure_openai` are deliberately not folded onto `openai`: Azure bills its own rates and no Azure price is seeded, so
  an Azure span stays unpriced (`null`) unless an override for `azure` or `azure_openai` prices it. The stored
  `provider` never changes, and filters, alert rules, budgets and rollups compare what was stored. Both sides are
  folded: the span's provider and each price row's or override's, so an override saved as `gemini` or `vertex_ai`
  matches a span sent as `google` and the other way round. Overrides saved under two spellings of the same provider
  compete by the usual tie-break (tier, then pattern length, then `effective_from`); with all three equal, the greater
  `version` (`override:<id>`, compared as text) wins, so the result does not depend on load order and a replay prices
  the same. The fee lookup folds both sides the same way. The Python SDK's `wrap_openai` records an `AzureOpenAI` or
  `AsyncAzureOpenAI` client as `azure_openai` unless `provider=` is passed.
- **Gemini output tokens include thinking.** By convention `output_tokens` of a Gemini span is the sum of its answer and
  thinking tokens (`candidates_token_count + thoughts_token_count`), both billed at the output rate; an integration
  that sends only the answer's tokens under-prices. Gemini prices have no cache-write rates (Gemini bills cache
  storage per hour, which is not modelled).
- **OTLP.** The tier is read from `openai.response.service_tier`, then `gen_ai.openai.response.service_tier`, then
  `spanlight.usage.service_tier`; the web search count from `spanlight.usage.web_search_requests` (OpenTelemetry has no
  convention). The count is fitted like a token count: a whole double is stored as an integer, a fraction, NaN or
  infinity is dropped (the fee is then unknown), and any other invalid value rejects the span.
- **Streams cut before the final usage.** A stream that ends without the provider's final usage event stores the input
  counts the stream's first event reported, `output_tokens: null` and `cost_usd: null`, never a placeholder count, with
  `attributes["usage.unreported_reason"]` one of `client_disconnected`, `stream_error`, `stream_cut_by_fault` (a gateway
  Lab fault), `include_usage_not_set`, `no_final_usage` or `not_exported`. The gateway also uses `no_final_usage` for an
  OpenAI Chat Completions stream whose `stream_options` leaves out `include_usage` (with no `stream_options` it asks for
  usage itself). A native client may send the attribute with `output_tokens` absent or `null`; another string is stored
  as sent, read as no reason by the cost explanation and not counted by the daily cost rollup. **Renamed:** the Python
  SDK's former `usage.missing_reason = "stream_options.include_usage not set"` is now `usage.unreported_reason =
  "include_usage_not_set"`. Such a span sets the trace's `has_unpriced`; the trace's `output_tokens` stays the sum of
  the known counts (0 when none is known). The `unpriced_spend` detector needs both counts, so it ignores these spans.
  The playground's run `usage.output_tokens` is nullable for the same reason, with the run's cost then `null`.
- **Cost explanation.** `GET /projects/{project_id}/traces/{trace_id}/spans/{span_id}/cost-explanation` needs
  `project:read`, or an API key with `traces:read` for its own project; a span that is not visible is `404`. It rebuilds
  the stored figure from the row named by the span's `pricing_version` (the snapshot's factors and fee rate in force
  then) and never re-prices with the current snapshot. `status`, in order of precedence: `usage_rollup` (in the enum;
  no span has it today), `cache_hit` (cost 0; `original_usage` holds the usage of the call that filled the gateway
  cache, the only status that carries it), `no_usage` (input or output count missing; the web search line is kept when
  searches were counted and a rate exists), `no_price`, `price_version_missing` and `override_deleted` (both show the
  stored figure as priced, with `price` `null` when the row cannot be produced), then `ok` or `mismatch`. `message` is
  set for every status but `ok`, where it is set only when searches were counted without a rate. Lines are
  `uncached_input`, `cache_read`, `cache_write_5m`, `cache_write_1h`, `output` and `web_search`; reasoning tokens are a
  split of `output` (`output_breakdown`), never a line. A rate keeps the scale it is stored with (`"3.000000"`); a line's
  `usd` is unrounded, written with at least 8 decimals and as many more as it has, and `"0"` for a zero line;
  `recomputed_usd` is the sum rounded once, as `cost_usd` is. `usage.unreported_reason` outside the six values is
  `null`. Each read counts `spanlight_feature_used_total{feature="cost_explanation"}`; a `mismatch` also counts
  `spanlight_cost_explanation_mismatch_total` (per read, so one span read three times counts three) and logs
  `cost_explanation_mismatch` with the project, the span and both figures.
- **Billing sources.** `/orgs/{org_id}/billing-sources`: `GET /` (unpaginated, by name) and `GET /{id}` need `org:read`;
  `POST /` (`201`), `PATCH /{id}`, `POST /{id}/rotate` and `DELETE /{id}` (`204`) need `billing_sources:manage`, a write
  permission of admins and owners. A non-member gets `404`. Every response that describes a source carries
  `Cache-Control: no-store`, and no route takes an `Idempotency-Key` (a kept request could only be matched by keeping
  something derived from the key). `kind` is `anthropic_admin_api`, `openai_costs_api` or `csv_upload`; `provider` is
  derived for the API kinds (`422` on `provider` when sent and different) and required for `csv_upload`. CSV providers
  are `anthropic`, `openai`, `google`, `azure_openai`, `mistral`, `groq`, `deepseek`, `xai` and `together`.
  The CSV row's provider must match the source. Recorded cost may be `null` even when a provider billed a line. `admin_key` is required for the API kinds and refused for `csv_upload` (`422` on `admin_key`);
  it is trimmed and must be at most 512 characters of visible ASCII starting with `sk-ant-admin` (Anthropic) or
  `sk-admin` (OpenAI), else `422` on `admin_key` with "does not look like an Admin API key" (the value is never
  echoed). The key is write-only: no response, audit event or log line carries it; a source shows `key_set` and
  `key_id`. `name` is trimmed, 1 to 128 characters and unique in the organization (`409 BILLING_SOURCE_NAME_TAKEN`);
  `provider_scope` 1 to 128 characters. `project_ids` (at most 500, may be empty) must be projects of the organization
  (`422` on `project_ids`), and a project is compared with one source per provider: a project another source of the
  same provider covers is `409 BILLING_SOURCE_PROJECT_TAKEN` with `errors[].field` `project_ids` and a `detail` naming
  that source. `PATCH` changes only the fields sent; `project_ids` replaces the whole mapping, `provider_scope: null`
  clears it, and `null` for `name`, `enabled` or `project_ids` is a `422`. `POST /{id}/rotate` (`{admin_key}`) is for the
  API kinds only: a CSV source is `422` on `kind`. An API kind needs `CREDENTIALS_KEYS`, which seals the key:
  without it, create and rotate answer `409 NOT_CONFIGURED` with "Billing sources that fetch from a provider are
  encrypted with a server key that isn't set. Ask your administrator to set CREDENTIALS_KEYS, or add a CSV source."
  Create and rotate of an API kind run one check of the key (one request for yesterday's costs to the provider's fixed
  host, 10 s at most); the source is stored whatever the outcome, which sets `status` (`ok` or `failing`) and
  `last_error` (an HTTP status line such as `401 Unauthorized`, or a fixed phrase such as `timeout`, never a response
  body). With `BILLING_SOURCES_ENABLED=false` no provider is called: the check is skipped and `status` is
  `never_fetched`. The key checks are throttled per organization (Postgres token bucket `billing_key_check:{org_id}`,
  one a minute, burst 5, creates and rotations together): past it, create and rotate of an API kind answer `429
  RATE_LIMITED` with `Retry-After` before anything is checked or stored. A CSV source is neither checked nor
  throttled, and nothing is throttled while `BILLING_SOURCES_ENABLED` is off. The request's database transaction is
  ended before the check, so no connection waits on the provider. `DELETE` removes the source with its project
  mappings, fetch runs and provider cost lines.
- **Billing source tenancy.** `billing_sources` and its tables are organization-scoped without row-level security, like
  `provider_credentials`: every query filters `org_id`. `billing_source_projects` is the documented exception to the
  rule that a table with `project_id` gets a policy: it maps a source to projects, is read only through its source's
  `org_id` and holds no telemetry; composite foreign keys make a mapping to another organization's project, or one that
  disagrees with its source's provider, impossible to store.
- **Billing source audit events.** `billing_source.create`, `billing_source.update`, `billing_source.rotate`,
  `billing_source.delete`, `billing_source.refresh` and `billing_source.upload`, target type `billing_source`, metadata
  `{kind, provider, project_ids}`, never the key or a file's content. A refresh adds `run_id`; an upload adds `run_id`,
  `lines` (the lines written) and `days` (how many distinct days the file holds, a count rather than the list of days
  the spec's response carries).
- **Billing source runs.** Three more routes under `/orgs/{org_id}/billing-sources/{id}`: `POST /refresh` (`202
  {run_id}`) and `POST /upload` (`200 {run_id, lines_upserted, days}`, `days` the distinct days of the file, ascending)
  need `billing_sources:manage`; `GET /runs` needs `org:read`. Their schemas are named `RefreshAccepted`,
  `CsvUploadOut` and `BillingRunOut`. A run has `trigger` (`scheduled`, `manual` or `csv_upload`), `day_from` and
  `day_to` (both included), `status` (`running`, `ok` or `failed`), `error`, `lines_upserted`, `pages` (0 for an
  upload, which reads no provider page), `requested_by` (a user object, `null` for a scheduled fetch), `started_at` and
  `finished_at`. `GET /runs` is keyset-paginated by `(started_at desc, id)`, `limit` 1 to 100 (default 20) with
  `cursor`, and carries `Cache-Control: no-store`. A failed run's `error` is an HTTP status line or one of the fixed
  phrases of `last_error`, plus `source disabled`: a manual refresh whose source was turned off before the worker
  picked it up is closed failed with that phrase, so the source does not look busy. A fetch job that finds the source
  deleted, or `BILLING_SOURCES_ENABLED` off, ends done with the metric outcome `skipped`; a refresh queued just before
  `BILLING_SOURCES_ENABLED` was turned off leaves its run `running` until it goes stale (15 minutes). The daily fetch
  job closes every run still `running` after 15 minutes as failed with `timeout`, whatever its source (a disabled one
  included), and a run closed that way is never turned `ok` by the fetch that was working under it: that fetch stores
  nothing. A provider bucket of a day outside the fetch's window is dropped, and a provider count no `bigint` holds
  (reported, or summed across rows) fails the fetch with `invalid response`.
- **Refresh.** `POST /refresh` is for the API kinds only (`422` on `kind` for a CSV source). The checks come in this
  order: the source is turned off, `409 BILLING_SOURCE_DISABLED`; `BILLING_SOURCES_ENABLED` is off, `409
  NOT_CONFIGURED` with "BILLING_SOURCES_ENABLED is off, so this server calls no provider's cost API. Ask your
  administrator to turn it on, or add a CSV source."; `CREDENTIALS_KEYS` is unset, `409 NOT_CONFIGURED` with the create
  detail; the rate limit (Postgres token bucket `billing_refresh:{source_id}`, one every 300 seconds, burst 2), `429
  RATE_LIMITED` with `Retry-After`; then a run of the source still `running` and younger than 15 minutes, `409
  BILLING_FETCH_IN_PROGRESS`. The token is taken before the last check, so a refresh refused as in progress still
  spends it. Two concurrent refreshes create one run. The fetch covers the last 7 whole UTC days, or 31 while the source
  has never had a successful fetch; the daily scheduled fetch (from 03:30 UTC) uses the same window. Each accepted
  refresh counts `spanlight_feature_used_total{feature="billing_source_refresh"}`.
- **CSV upload.** `POST /upload` takes `multipart/form-data` with one field `file` (another body is `415
  UNSUPPORTED_MEDIA_TYPE`; a form without the field, or one that cannot be read, `422` on `file`). The file may be 5 MB:
  the upload path is exempt from the 1 MiB API body limit and has its own of 5 MB plus 64 KB of framing, checked while
  the body streams, and the file itself over 5 MB is `413 PAYLOAD_TOO_LARGE`. Only a CSV source takes uploads (`422` on
  `kind` otherwise); a source that is turned off still accepts them, and an upload is refused with `409
  BILLING_FETCH_IN_PROGRESS` like a refresh. The format is the spec's ten columns; the header must name all ten (in any
  order, none twice, no other), and "optional" means the cell may be blank. Rows are numbered as a spreadsheet shows
  them (the header is row 1, row 0 is the file as a whole). A refused file is `422 VALIDATION_ERROR` with up to 20
  `errors[]` of `{field: "file", row, column, message}`, `column` `null` when no single column is at fault; messages
  name a column or a row, never a cell's content, and nothing is stored. A `day` must lie within the 400 days up to
  the upload's UTC date, that date included (the 400 days provider lines are kept): an older or a later day is refused
  on `day` ("day must be within the 400 days up to today (UTC)"). Without the bound one row dated `9999-12-31` or
  `0001-01-01` opened a run window across centuries and queued a backfill per month of it. The same day and line twice
  in one file (the line identified by scope, description, token type, tier, model and kind) is refused naming the
  earlier row. An upload's run covers every day from the file's first day to its last, and the report reads, for each
  day, only the lines of the latest successful run that covers it: a file that skips a day inside its range hides the
  lines earlier runs stored for that day. The file's bytes are never stored or logged. After the upload Spanlight recomputes the cost
  rollups of the source's projects for those days at once when the file spans at most 31 days, and otherwise queues
  them as backfill jobs. Each upload counts `spanlight_feature_used_total{feature="billing_csv_upload"}`.
- **Reconciliation report.** `GET /{id}/reconciliation` and `GET /{id}/reconciliation.csv` need `org:read` and are
  marked `Cache-Control: no-store`. `from` and `to` are date-times (a value without an offset is UTC), widened to whole
  UTC days; without `to` the window ends at the start of today (UTC), and without `from` it starts 14 days before `to`.
  `422 VALIDATION_ERROR` on `to` for a window of more than 31 days, one ending after today, or a `from` after the start
  of today with no `to`; on `from` when `from` is not earlier than `to`. Reading the report does not depend on
  `BILLING_SOURCES_ENABLED`. Arithmetic: per UTC day and group, `residual_usd = provider_usd − spanlight_usd −
  explained_usd`, signed and never folded into a line; `variance_ratio` is the residual over `provider_usd` with four
  decimals, `null` when the provider billed 0. A day is `provisional` until 48 hours after it ends and until a
  successful run covering it finished after that point (`fetched_at` is when the latest such run finished). Credits
  (`credit` lines) and charges Spanlight cannot see (`code_execution`, `other`) are listed in `credits` and `other` and
  never enter `provider_usd`, the residual or the variance. Groups are the seed or override pattern each side's model
  matches (`unmapped:<name>` per side otherwise), matched when the report is read against the organization's patterns
  of that moment; the pattern stored on a line or a rollup row is only a cache, so an override created or deleted after
  the lines were stored never splits one model into two groups. Beyond the spec's example a day carries `note` (`"rollup pending"` or
  `null`) and `unattributed_calls` (calls whose span named no provider), and a group carries `note` ("no provider line:
  wrong source scope, or usage billed under another account" when Spanlight has calls and the provider no line, only on
  a day the provider's side was read). Unknown is `null`: a day no successful run covers has `fetched_at`,
  `provider_usd`, `credits_usd`, `other_usd`, `explained_usd`, `residual_usd` and `variance_ratio` `null`, keeps only
  the explained lines computed from Spanlight's side, without USD, and its groups have `provider_tokens` all `null`. A
  day whose rollups are pending has the Spanlight figures, `explained_usd`, the residual and the variance `null` and
  `incomplete: true`; the report builds missing rollups inline up to 31 project-days per request and queues the rest
  (one `rollup_cost_daily_backfill` job per project, deduplicated per project, window and UTC date of the request, so
  a backfill that failed is queued again the next day). A day past a mapped project's retention is `incomplete`, gets the
  `beyond_retention` line, and its `batch_spend` and `server_tool_fees` lines carry no USD. `untraced_traffic` (the
  provider billed a model no mapped project called) never carries USD (2026-11-02, RD17): that spend is in the
  residual, so a bill with no traced call reads as unexplained, not as a match.
  `priority_commitment` carries minus the token cost Spanlight recorded for commitment-billed (Anthropic priority)
  calls, `null` when the provider bills a priority `tokens` line. In a rollup, `fee_usd` sums the fees of spans whose
  cost is known while `web_search_requests` counts every span's searches, so the `server_tool_fees` amount compares
  known-cost fees and its note counts all recorded searches. `summary.days_within_2pct` and
  `summary.max_abs_variance_ratio` read only settled days that are not `incomplete`, and the ratio only groups the
  provider billed at least $0.01. Each read counts `spanlight_feature_used_total{feature="reconciliation_report"}`
  (`"reconciliation_csv"` for the file).
- **Reconciliation CSV.** One row per day and group: `day`, `provisional`, `incomplete`, `group`, `model_pattern`,
  `provider_usd`, `spanlight_usd`, `explained_usd`, `residual_usd`, `variance_ratio`, `explained_kinds` (`;`-separated,
  in the report's order). An unknown value is an empty cell; booleans are `true` and `false`. A money or ratio cell that
  is a strict decimal (`-0.005`) is written as a plain number, so a spreadsheet reads a negative figure as a number;
  every text cell, and a number cell that is not a strict decimal, goes through the export's formula escaping. The file
  is named `reconciliation-<source id>-<first day>-<last day>.csv`, both days included.
- **Bypass alert (added 2026-11-02).** Each report day carries `bypass_suspected`: `true` when `residual_usd` is
  known and above both 10 % of `provider_usd` and $1; `false` when either side is unknown. The residual holds every
  dollar of a model no mapped project called (`untraced_traffic` carries no USD), so spend entirely outside Spanlight
  is suspected too; only fees, batch spend beyond traced batch calls and commitment-billed priority calls are
  explained. After a successful fetch,
  every closed day that is suspected emails the organization's owners and admins with a verified address once per
  source and day (transactional mail, `summary.event = "billing_bypass"`); a refetch of the same days sends nothing
  again. The check gets what is left of the fetch job's 45 s rollup budget and never fails the fetch; a check skipped
  or cut short is counted in `spanlight_billing_bypass_checks_total{outcome}` and its days are notified by the next
  fetch. The notice goes by email only: alert rule channels are project-scoped, so Slack and PagerDuty receive
  nothing, and the in-app view is the flag on the report. The "Hard admission for gateway calls" entry (Hardening
  wave 2) covers the gateway side.
- **Users: `computed_at`.** `GET /projects/{id}/users` and `…/users/{external_user_id}` return `computed_at`, the latest
  time a day of the window (or of the user, in the window) was recomputed, `null` when none has been; see "Users" for the
  refresh schedule.
- **Batch spans from the Python SDK.** `wrap_anthropic` records the results read through `messages.batches.results`, and
  `record_openai_batch_output(lines, *, batch_id, provider="openai", spanlight=None) -> int` the lines of an OpenAI Batch
  output or error file. Each request is one `llm` span named `batch <model>` in a trace named `batch <batch_id>` tagged
  `spanlight:batch`. Ids are deterministic, so reading the same results again updates the same spans: trace id
  `sha256("spanlight:batch:" + batch_id)[:32]`, span id `sha256(batch_id + ":" + custom_id)[:16]`. The span starts and
  ends at the moment the result is read (duration 0, `timing.synthetic: true`), has no input
  (`batch.request_available: false`), carries `batch.id`, `batch.custom_id` and `batch.result_type`, and records its
  usage with `service_tier` forced to `batch` (the Batches APIs bill every request at the batch rate); the provider's
  value is kept in `usage.service_tier_raw`. A failed request is an error span without usage, except an OpenAI
  Responses body with `status: "failed"`, which keeps the usage it reports.

## Payload cap of 1 MiB (added 2026-10-19)

- **The cap is 1 MiB per `input` and per `output`** (was 32 KB), as JSON text after redaction; over it, the rule above
  is unchanged (a string holding the first 1 MiB of the JSON text, `truncated: true`). It is a constant, not a
  setting. The 5 MB request body, 1,000 spans per batch and 64 KB of attributes per span are unchanged; a span with
  both payloads full is 2 MiB.
- **Trace detail has an 8 MiB content budget.** `GET …/traces/{trace_id}` returns spans in start order while the
  stored content returned so far stays within 8 MiB; past it, spans come back with their content withheld and
  flagged. A trace under the budget, nearly every trace, is returned as before. One span always fits. Since
  2026-11-02 the budget covers attributes as well as payloads, and a read that would have to withhold attributes
  needs `span_content=bounded`: see "Bounded span content (S9)" below.
- **`GET /api/v1/projects/{project_id}/traces/{trace_id}/spans/{span_id}`** (`project:read`, API keys too) returns one
  span with its payloads, the same shape as a trace-detail span; `404` for an unknown span. The dashboard calls it for
  a span returned with `payload_omitted`.
- **`spans.payload_bytes`** (migration `1008`) holds the stored JSON bytes of a span's input and output together,
  written at ingestion, so the budgets above are planned without reading a payload. Spans stored before it have none
  and count as 64 KB, the most the old cap allowed. It is not part of any response.
- **JSONL exports** cut a batch at 64 MiB of stored payloads as well as at 2,000 spans, and read a trace past either
  bound in chunks of 32 spans (was 500). The file's content and order are unchanged.
- **Gateway backlog.** `GATEWAY_RECORD_BACKLOG_MB` (default 128) bounds the stored payload bytes of the spans waiting
  to be written, next to the `GATEWAY_RECORD_BACKLOG` count; a span past either is dropped as
  `{reason="overflow"}`, except when no other span is waiting.
- **Python SDK.** Input and output strings are cut at 1,000,000 characters (was 32,000); attribute strings stay at
  32,000, since a span whose attributes pass 64 KB is refused. A cut attribute now sets the span's `truncated` flag,
  as a cut input or output already did. The OpenAI and Anthropic wrappers report cuts of the request they record.
- **Datasets keep their 64 KB item limit.** Adding a span whose input or output is larger to a dataset is refused per
  trace, as before ("larger than 64 KB").

## OpenAI price coverage and cache writes (added 2026-10-19)

- **Price table `2026-10-19`** adds the OpenAI text models published on 2026-10-19: GPT-6 (`gpt-6-astra`,
  `gpt-6.1-sol`, `gpt-6-sol`, `gpt-6-luna`), GPT-5.6 (`sol`, `terra`, `luna`, `cyber`), GPT-5.5 down to GPT-5 with
  their mini, nano and pro models, `gpt-5.3-codex`, `chat-latest`, the GPT-Rosalind models, `gpt-4.1-nano`, `o3`,
  `o3-pro`, `o1`, `o1-pro` and the legacy models. Anthropic and Google rows, tier factors and fees carry over
  unchanged; `2026-10-16` is kept as a historical snapshot. Realtime, audio, image, transcription and embedding models
  are not priced.
- **Dated rows win.** `gpt-4o-2024-05-13` is billed at twice the `gpt-4o` rate; under the longest-pattern rule its own
  row now prices it. Spans stored under earlier snapshots keep the `gpt-4o` cost they were given.
- **OpenAI cache writes** (GPT-5.6 and later, 1.25 times the input rate, one 30-minute lifetime) are stored in
  `cache_write_5m_per_mtok`, the column for the provider's default cache-write lifetime; `cache_write_1h_per_mtok` stays
  null for OpenAI. The SDK and the gateway read `prompt_tokens_details.cache_write_tokens` (Chat Completions) or
  `input_tokens_details.cache_write_tokens` (Responses) into `usage.cache_write_tokens`; OpenAI counts the writes
  inside the input count, as Spanlight does. The cost-explanation line `cache_write_5m` is labelled "Cache write" in
  the dashboard, since its lifetime depends on the provider.
- **Long prompts.** OpenAI models with a 1.05M context window bill prompts over 272,000 input tokens at 2 times the
  input and cache rates and 1.5 times output for the whole request: a second row with `min_prompt_tokens` 272001.
- **Not modelled yet:** OpenAI Fast and Ultrafast modes (the model pages now give Fast as 2 times the applicable
  rates; `openai`/`priority` stays unmodelled until checked per model), the GPT-5.6 Sol promotional rate after
  2026-11-21, and the 10 % regional and FedRAMP uplift.

## Provider path (added 2026-10-15)

- **Span fields.** `SpanOut` gains `provider_error_type` and `provider_error_code` (each at most 64 characters) and
  `rate_limit_kind`, all `null` when unknown. Ingestion computes them on every path (native, OTLP, the gateway's
  recorder) from the span's `provider.*` attributes. Type and code are an error envelope's, so a span that did not fail
  keeps both `null` even when its attributes carry them, and its kind is `null`. Spans stored before migration `0700`
  keep `null` in all three, and a span sent again is classified again, like its cost.
- **Error class `gateway`.** `error_class` gains `gateway`: Spanlight's gateway answered without a provider verdict and
  without a caller mistake. A span whose `spanlight.gateway.error_code` is one of the gateway's own codes takes its
  class from the code and no other rule runs: `INVALID_REQUEST`, `NO_COMPATIBLE_TARGET`, `MODEL_NOT_ALLOWED`,
  `PAYLOAD_TOO_LARGE`, `NOT_FOUND`, `METHOD_NOT_ALLOWED` are `client`; `UNAUTHORIZED` is `auth`; `RATE_LIMITED` is
  `rate_limit` (kind `gateway`); `BUDGET_EXCEEDED`, `UPSTREAM_BLOCKED`, `INTERNAL_ERROR`, `SERVICE_UNAVAILABLE` are
  `gateway`; `UPSTREAM_TIMEOUT` is `timeout`; `UPSTREAM_UNREACHABLE` is `network`. Any other value (a Lab fault's
  `FAULT_<SCENARIO>`) falls through to the status rules. `spanlight.gateway.status` is the last of the status
  attributes, after `error.status`, so it never hides an upstream status. So the `provider_5xx` share no longer
  includes Spanlight's own 500 and 503, and a gateway body that cannot be forwarded as strict JSON (`NaN`) is a
  `400 INVALID_REQUEST` of class `client` with a status on its span (it used to be `unknown`).
- **Two class refinements.** A `400` whose message contains `You have reached your specified API usage limits` or
  `You have reached your specified workspace API usage limits` (Anthropic's self-set spend limit), and either starts
  with it or has `provider.error.type` `invalid_request_error`, is `rate_limit`, not `client`, and its kind is
  `spend_cap`. The second case covers the messages the gateway and the SDKs write, which put the status and the error
  type in front (`400 invalid_request_error: You have reached …`). A `529` stays `provider_5xx`; its kind is `overloaded`.
- **Rate-limit kind.** One of `requests`, `tokens`, `spend_cap`, `acceleration`, `overloaded`, `gateway`, `unknown`, or
  `null` when the span is not a capacity refusal. A refusal is a span of class `rate_limit`, a `provider_5xx` span the
  provider's table calls overloaded (status 529, `overloaded_error`, `server_is_overloaded`,
  `service_unavailable_error`, or "overloaded" in the message), or a span with `spanlight.gateway.error_code`
  `RATE_LIMITED`. The rules, first match wins: the gateway's own limiter is `gateway`; a Lab fault
  (`FAULT_<SCENARIO>`) is `unknown`; an admitted `provider_5xx` is always `overloaded`, whatever its message says
  (a provider outage is never charged to the caller's quota); then, for `rate_limit` spans, the provider's table, by
  the provider lowercased: `anthropic`, `openai` (also used for `openai_compatible`) or a generic one. Each table tries
  money first (Anthropic `enforced_spend_limit_reached` or a usage/spend limit message; OpenAI `insufficient_quota`,
  `credit_balance_exhausted`, `organization_spend_limit_exceeded`, `project_spend_limit_exceeded`,
  `organization_usage_limit_exceeded`, `billing_hard_limit_reached`, or a quota/billing/credit message), then
  acceleration (`acceleration`; OpenAI `slow_down`), tokens, requests (OpenAI also by `error.type` `tokens` /
  `requests`), overloaded, and last the `*-remaining` headers at `"0"`; every table ends in `unknown`. The generic
  table reads the message only (`quota|billing|spend|credit|usage limit`, `acceleration|slow down`, `token`,
  `request`, `overloaded` or status 529). Headers never make a refusal: a successful span is never classified.
- **`provider.*` attributes.** `provider.error.type` and `provider.error.code` (strings, at most 64 characters),
  `provider.request_id` (at most 128), `provider.retry_after_s` (a non-negative finite number; booleans and numeric
  strings do not count) and `provider.ratelimit` (a flat object of header name to string value). Ingestion filters
  them whoever sent them, the native route, an OTLP client that sets them itself, or the gateway: a value of the wrong
  shape is dropped from the stored attributes, never a reason to reject the span. The OTLP mapper itself never makes
  them from `gen_ai.*` attributes, so an OTLP span gets its kind from the message rules unless its client sets them.
- **Rate-limit header allowlist.** `provider.ratelimit` keeps at most 29 lowercase names: `retry-after`,
  `retry-after-ms`, OpenAI's `x-ratelimit-{limit,remaining,reset}-{requests,tokens,project-tokens}`, and Anthropic's `anthropic-ratelimit-{requests,tokens,input-tokens,output-tokens}-{limit,remaining,
  reset}` and `anthropic-priority-{input-tokens,output-tokens}-{limit,remaining,reset}`. A value that is not printable
  ASCII of at most 64 characters is dropped, and so is a name that is not ASCII. Nothing else survives, so
  `authorization`, `x-api-key`, cookies and Anthropic's organization and workspace ids never reach a span. The gateway
  and the Python SDK keep the whole set on a failed call and only the headroom headers on a success (names ending in
  `-limit` or `-remaining`, and OpenAI's `x-ratelimit-limit-*` and `x-ratelimit-remaining-*`). Ingestion applies the
  allowlist again but not that trim, so a native span that reports a success keeps any allowlisted header it sent.
- **Gateway span attributes.** `spanlight.gateway.status` (the status the gateway answered with) is always set.
  `spanlight.gateway.error_code` holds the `spanlight_code` of an error the gateway made, and is absent for a success
  and for a provider error passed through (`UPSTREAM_ERROR`), which sets `provider.error.type` and
  `provider.error.code` from the provider's envelope instead (OpenAI `error.code`, Anthropic
  `error.details.error_code`). `provider.request_id` comes from `x-upstream-request-id`. `provider.request_id` and
  `provider.ratelimit` are set only when the provider answered: never for a cache hit, and never from a gateway-made
  error's own headers. A stream that fails after a `200` keeps that answer's headroom snapshot.
- **Attempt log.** `spanlight.gateway.attempt_log` is an array of at most 10 objects, one per attempt in order:
  `target` (the index in the route's targets), `name` (the credential's name, `null` when unknown), `status`
  (`null` without a response), `error` (`timeout`, `connection_error`, `blocked`, `cancelled`, `response_too_large`
  or `null`), `duration_ms`, `retry_after_s`. Past 10 attempts it keeps the first 9 and the last;
  `spanlight.gateway.attempts` keeps the true count. It holds no headers, bodies or key material.
- **Provider headers passed to the client.** The gateway now also passes the provider's `anthropic-priority-*`
  response headers back to the client, matched by prefix like `x-ratelimit-*` and `anthropic-ratelimit-*`.
- **Key-limit refusals are spans.** A call the `/gw/v1` router refuses with `429 RATE_LIMITED` (the organization
  ceiling, the key's requests or tokens per minute) is recorded as a span under the key's project, with the key as
  its source: name = the surface (`chat_completions`, `responses`, `messages`, `models`), `model`, `input`,
  `request_hash` and the target `null` (the body was never read), class `rate_limit`, kind `gateway`, and
  `spanlight.gateway.retry_after_s` the `Retry-After` the client was told. Such spans are queued at low priority: once
  half of the recorder's backlog is taken they are dropped and counted as `gateway` / `overflow` losses. They do not
  count in the key's per-minute usage. The Gateway overview's overhead percentiles include them.
- **Refusal spans are sampled.** Each gateway process records at most one refusal span per gateway key per second.
  Every refusal span carries `spanlight.gateway.refusals_suppressed`: the refusals of that key since its previous
  span that got no span of their own (`0` when none). Each refusal span starts a trace of its own: a trace id or
  parent span id the client pinned with `x-spanlight-trace-id` is ignored for a refusal, so a flood never grows one
  trace. So refusal counts in charts and in the rate-limit kind table are a lower bound; add
  `refusals_suppressed` for the true number. The client's `429` answer is unchanged.
- **Refusals and the Doctor, costs and alerts.** Refusal spans (`rate_limit_kind = 'gateway'`) are left out of the
  spans the Doctor's detectors read, before the per-run span cap, so no detector judges the gateway's own limiter as
  a provider problem and a flood cannot push real calls out of the cap. They are also left out of a trace's
  `has_unpriced` flag: a refusal never reached a provider, so its cost is a known zero, not an unknown one. They stay
  in the unfiltered alert metrics (`error_rate`, `error_calls`, `llm_calls`, `p95_ms`), because the client did get a
  `429`; a rule filtered with a `rate_limit_kind` other than `gateway` leaves them out.
- **Credential names in the attempt log.** The attempt log stores the name of every credential tried, not only the
  last target's, and anyone who can read the project's traces (viewers included) can read it. Names are never key
  material, but do not put anything sensitive in a credential's name.
- **A busy database is a 503 inside a call too.** A pool timeout or a statement timeout while the gateway serves a
  call (for example during the budget check) now answers `503 SERVICE_UNAVAILABLE` with `Retry-After`, like the same
  failure while checking the key, instead of `500 INTERNAL_ERROR`. It is logged as `gateway.db_busy` at warning level
  without a traceback; its span is class `gateway`.
- **`auth_error` fallback.** `fallback.on` accepts `auth_error` (a provider `401` or `403`). It is off unless listed:
  the default of `fallback.on` is the other four conditions, for new and stored routes alike. A route that lists it
  needs at least two targets on different credentials, else `422` with
  `fallback.on: auth_error needs two targets on different credentials`. The check does not look at surfaces: a route
  with one OpenAI and one Anthropic credential passes, but a call has only one compatible target, so it never falls
  back. `401` and `403` are still not in the default `retry.on_statuses`.
- **Retry cost.** `traces.retry_calls` and `traces.retry_cost_usd` (`TraceSummary` and trace detail). Among a trace's
  `llm` spans with a request hash, gateway cache hits and Lab-faulted spans left out, every span of a hash but the last
  by `(started_at, span_id)` is superseded; `retry_calls` counts them and `retry_cost_usd` sums their cost. Retries are
  counted within a trace only. The cost is `null` when any superseded span has no cost, or when the sum is too large
  for `numeric(14, 8)`; a superseded call that failed before generating (a `429`, an early `5xx`) reports no usage, so
  its cost, and the trace's retry cost, is `null`. A trace with no superseded span has a known `0` for both. Traces
  last recomputed before migration `0700` have both `null` until a span of theirs is sent again. An SDK span that is
  the parent of a gateway span for the same call has the same request hash and counts as one retry; this happens only
  when the client passes `x-spanlight-trace-id` and `x-spanlight-parent-span-id` itself.
- **Trace list.** `has_retries=true` keeps traces with `retry_calls > 0` and `has_retries=false` those with
  `retry_calls = 0`; a trace whose count is unknown is in neither. `sort=retry_cost_usd` orders by retry cost
  descending with unknown costs last, then `started_at` and `trace_id` descending, with keyset pagination on those
  three. No index backs this sort. UX Phase 3 adds `order=asc` and more value sorts (see below).
- **`client` object on `POST /v1/traces`.** A spans batch may carry
  `{"sdk", "version", "exporter_id", "dropped_total", "failed_total"}` beside `spans`. `exporter_id` is 32 hex
  characters; the totals are cumulative for the exporter's lifetime, each in `[0, 2^63)`. Anything else makes the
  server ignore the whole object; the batch is still accepted. The server stores the increase since the last totals of
  that `(project, exporter_id)` as `sdk` losses (`dropped`, `failed`) in the current hour: a first sighting counts its
  whole totals once, equal totals write nothing, a smaller total writes nothing. Exporters not heard from for 7 days
  are forgotten, so one that reports again counts its whole totals once more. The Python SDK sends it from 0.2.0
  (a forked child gets a new id and counters starting at 0); a server older than this ignores it.
- **Telemetry losses.** `telemetry_losses_hourly` counts lost spans per project, hour, source and reason: `gateway`
  (`overflow`, `error`, `rejected`), `ingest` (`validation`, `usage`, `too_old`, `in_future`, `self_parent`,
  `attributes_too_large`, `cost_too_large`, `duplicate_in_batch`, `unprocessable`, `other`; the stored value is the
  bucket, never the rejection text) and `sdk` (`dropped`, `failed`). The hour is the wall-clock hour of the loss, not
  of the span. Ingest rejections of native and OTLP batches are written in the batch's transaction. Gateway losses are
  counted in process memory (at most 10,000 keys, beyond which new reasons count as `other`) and written every 60
  seconds per project, and once more at shutdown for at most 5 seconds; a killed process loses up to a minute of
  counts, and a flush cut short may count a project twice. A count stops at the largest `bigint` instead of
  overflowing.
- **`GET /projects/{id}/telemetry-completeness`.** `stored_spans` (every kind, read like the metrics: rollups for
  whole hours, raw spans for the rest), `losses` by source and reason over every hour that overlaps the window (a
  partly covered hour counts whole), `completeness` and `lower_bound`. `completeness` is
  `stored / (stored + losses)` to four places **rounded down**, so any loss keeps it below `"1.0000"`; `null` when
  nothing was stored and nothing lost, `"0"` when nothing was stored and something was lost. `lower_bound` is true
  when SDK `failed` and an ingest rejection are both counted (one span may be in both). Counts above `2^53 - 1` are
  sent as `2^53 - 1`; the ratio uses the true totals.
- **`GET /projects/{id}/providers/health`.** Providers seen in the window (calls, failures or retry figures), busiest
  first (by calls, then failures; on a tie the unknown provider, `provider: null`, comes last). `llm_calls` counts every llm span, Lab-faulted ones
  included, while `errors`, `by_class` and `rate_limit_kinds` leave faults out, as the error rollup does. `error_rate`
  is a decimal string of at most six places, rounded half to even, `null` without calls. `with_retry_after` counts refusals that carried a
  `retry-after` (the provider's, or the one the gateway told the client). Whole hours older than the previous hour come
  from the hourly error rollup and the rest from raw spans, for the kind table too, at any window length (exact as of the
  rollup's last run); `approximate` is true when a rollup hour was read. Retry figures cover the traces that started
  in the window, each under the provider with most of its llm spans (ties by name), so providers add up;
  `retry_calls` and `retry_cost_usd` are `null` when any such trace is unknown, `retry_cost_unknown` says so for the
  cost, and `retry_cost_note` explains it. A trace whose retry figures are unknown (stored before the retry columns
  existed) makes every provider's `retry_calls` and `retry_cost_usd` `null`, not only its own provider's: such a trace
  is not split by provider, so no provider's figure can be known complete. Each provider lists up to 20 API-affected incidents that overlap the window,
  with no grace period; an open incident counts as ending now.
- **`GET /projects/{id}/providers/errors/timeseries`** and **`…/errors/samples`.** The timeseries answers one bucket
  per hour or day with `by_class` (classes without failures absent) and `approximate`. Samples are the newest failed
  llm calls with their provider fields, `attempts` (gateway calls only) and `request_id`; a window longer than 24 hours
  is cut to its last 24 hours with `"clamped": true`, `limit` is 1 to 50 (default 20), and an unknown `error_class`
  or `rate_limit_kind` is `422`. The cursor is opaque.
- **Provider incidents.** Stored globally (no tenant data) from three fixed feeds: Anthropic
  `https://status.claude.com/api/v2/incidents.json`, OpenAI `https://status.openai.com/api/v2/incidents.json` (with
  `https://status.openai.com/history.rss` when the JSON is not a valid `200`) and Google
  `https://status.cloud.google.com/incidents.json`, filtered to incidents naming a Vertex AI or Gemini product. Polled
  every 5 minutes by the worker. `api_affected`: Anthropic when a component name contains `API`; OpenAI when the
  title or newest update names an API product (`API`, Chat Completions, Responses API, Embeddings, Batch, Realtime,
  Agents, Fine-tuning, Moderations, Files), or for an RSS row its affected components; Google always. `impact` is
  `none`, `minor`, `major`, `critical` (Google: outage `critical`, disruption `major`, information `minor`) or
  `unknown`; `status` is `investigating`, `identified`, `monitoring`, `resolved`, `postmortem` or `unknown` (Google:
  `investigating` until it ends, then `resolved`). `url` is the provider's own status page: `https://status.claude.com/incidents/<id>` and
  `https://status.openai.com/incidents/<id>` built from the feed's id (an id that is not a safe path segment skips the
  incident), and Google's `uri` on `https://status.cloud.google.com/`; any other link skips the incident. An RSS
  row has impact `unknown` and, once resolved, `resolved_at` = its newest update's time; a later JSON poll upgrades it,
  and an RSS poll never downgrades a row a JSON poll wrote. A row follows the feed while the feed lists it, and keeps
  its last state after. A `304` counts as a successful poll (it resets `consecutive_failures`). Incidents are deleted
  730 days after they started.
- **`GET /projects/{id}/provider-incidents`.** An incident overlaps `[from, to)` when it started before `to` and was
  not resolved by `from`; `api_only` defaults to `true`. The `provider` filter accepts `anthropic`, `openai`,
  `google`, `mistral` and `groq` (else `422`). Mistral and Groq use their verified public
  `/api/v2/incidents.json` feeds. Azure OpenAI, DeepSeek, xAI and Together AI have no automatic feed.
  The `limit` is 1 to 100 (default 50), newest first by `(started_at, id)`. `sources` gives each feed's `last_success_at`,
  `last_polled_at`, `last_outcome` and `consecutive_failures`. With `PROVIDER_STATUS_POLLING_ENABLED=false` the answer
  says `"polling": "disabled"` and still lists what was stored.
- **`provider_incident` citation.** The finding cites the newest incident of its provider that touched the API and
  overlaps the detector's 30-minute window, allowing 15 minutes after `resolved_at` (an open incident counts as ending
  now): `evidence.metrics` gains `incident_id`, `incident_title`, `incident_url` and `incident_impact` (all `null`
  without one), and the summary ends with `Matches the provider's status page incident “<title>” (<impact>).` or
  `No matching incident on the provider's status page.` The citation only explains: thresholds, severity and the
  fingerprint ignore it. The provider is matched by exact string, so a span whose provider is `OpenAI` is not matched
  to the `openai` feed.
- **Feedback.** `PUT /projects/{id}/insights/{insight_id}/feedback` with `{"verdict": "right"|"wrong", "note"?}` (note
  at most 500 characters) answers `{verdict, note, updated_at}` and replaces the caller's earlier vote, note included (a vote sent without a
  note clears the earlier one): one vote per person per insight. It needs the new permission `insights:feedback` (member and above, class `write`, so a read-only
  token gets `403 TOKEN_SCOPE`); a resolved or muted insight can be voted on; `404` when the insight is not in the
  project. `DELETE` withdraws the vote (`204`, `404` when there is none). A deleted user's votes are deleted with them.
  `GET /projects/{id}/insights/{insight_id}` gains `feedback: {mine: {verdict, note} | null, right, wrong}`.
- **Precision.** `GET /projects/{id}/insights/precision` lists every detector kind the project has an insight of:
  `right`, `wrong`, `n`, `precision` (right / n) and its Wilson 95 % interval (`wilson_low`, `wilson_high`, z = 1.96),
  decimal strings rounded half up to four places, `null` when `n` is 0. `meets_target` is precision ≥ 0.8 with
  `wilson_low` ≥ 0.6 and n ≥ 20, compared on the unrounded values, so `0.79996` shows as `"0.8000"` and does not meet
  it, and 17 of 21 shows `wilson_low` `"0.6000"` and does not meet it. `from` and `to` filter on the votes'
  `updated_at` (default: all time; `from` must be earlier than `to`). Across projects, the same table is the operator
  CLI `spanlight doctor precision [--org <id>]`; no API reads across projects.
- **Alert rules.** A new metric `error_calls` counts the failed llm calls of the window (`0` when none; migration
  `0705` adds it to the metric enum). `filters` accept `error_class` and `rate_limit_kind`, one known value each, on
  `error_rate` and `error_calls` only. They narrow the failed calls, never the calls a rate is divided by:
  `error_rate` with `error_class` is the failed calls of that class divided by all llm calls. A filtered metric counts
  classified, non-fault failures, so a Lab drill fires unfiltered rules only, and some class and kind pairs can never
  count (`rate_limit_kind` only exists on `rate_limit` and `provider_5xx` spans). On another metric the filter is
  `422 VALIDATION_ERROR` naming the filter sent: `filters.error_class: applies to error_rate and error_calls`, or
  `filters.rate_limit_kind: …` when only the kind is sent.
- **Feature counters.** `spanlight_feature_used_total{feature}` counts `provider_health`, `provider_errors_samples`,
  `provider_incidents`, `telemetry_completeness`, `insight_feedback` (each put and delete) and `insight_precision`.
  The errors timeseries is part of the health page and counts nothing. `spanlight_provider_status_polls_total
  {provider, outcome}` counts every feed request, a failed primary and its fallback separately.
- **Migrations `0700`–`0705`.** `0700` adds the span and trace columns and replaces the `error_class` check;
  `0701`–`0704` add the error rollup, the provider incident tables, the telemetry loss tables and the feedback table,
  each project-scoped one under row-level security; `0705` adds `error_calls`. Downgrading below `0700` deletes the
  spans of class `gateway`, whose class the older check does not allow.

## Trace metadata and attribution (added 2026-10-15)

- **`TraceIn.metadata`.** A trace carries a map of up to 32 string keys to string values, sent as
  `spans[].trace.metadata` on any span of the trace. A key matches `^[a-z0-9_.-]{1,64}$` (lower case only, no
  folding); a value is 1 to 256 characters, counted in code points as received. A JSON number or boolean is stored as
  its JSON text (`42` is `"42"`, `true` is `"true"`, `1e3` is `"1000.0"`); a `null` value drops its key and never
  deletes one; an object or an array is invalid. An empty object is allowed and means nothing to merge. The native
  route is strict: the first violation rejects the span alone, reported in `rejected[]` as
  `trace.metadata: must be an object` (the field is not a JSON object), `trace.metadata: at most 32 keys` (counted
  after `null` values are dropped), or `trace.metadata.<key>: <rule>` with the rule `key must match
  ^[a-z0-9_.-]{1,64}$`, `value must be 1 to 256 characters`, `value must be a finite number` or `value must be a
  string, number or boolean`. Entries are checked in code-point key order, so the reported key is the first invalid
  one in that order. The message names the key as sent; it is returned to the caller and never logged. The schema
  types the field as any JSON value (so the OpenAPI document shows it untyped): every rule, the object check
  included, is applied by the server after parsing, so the messages are the ones above rather than a schema
  validator's.
- **Merge rules.** Within a batch the spans of a trace merge in order, and across batches the trace upsert applies
  the same rule: per key the incoming value wins; a key the trace already has is always updatable, whatever the
  count; a new key is added only while the trace has fewer than 32, the new keys in Unicode code-point order, so the
  result does not depend on which batch arrived first; nothing is ever deleted through ingestion. "Lexical order" is
  code-point order everywhere (`ORDER BY key COLLATE "C"` in the database, Python's `sorted()` in the server and the
  SDK), so two databases created with different collations keep the same keys. Sources are not ranked: the SDK,
  native JSON, OTLP and the gateway header merge by arrival order, and a gateway call that joins a trace adds its
  header keys to it. Replaying a batch leaves `metadata` unchanged. A new key that the cross-batch merge leaves out
  because the stored trace already has 32 keys is dropped without a count: the design counted it as
  `reason="count"`, but only the cap within one batch (OTLP and gateway) is counted in
  `spanlight_trace_metadata_dropped_total`.
- **Redaction.** Metadata values go through the same secret redaction as payloads, after the length check, so the
  256-character limit applies to the value as received; a value redaction replaces is kept under its key as
  `[REDACTED]`. Keys are not redacted (the key pattern admits no secret shape). Since 2026-10-19 (owner decision) the
  trace `name` and every span `name` go through the same redaction, on every path. `tags`, `user_id`, `session_id`,
  `environment` and `release` are stored as sent, unredacted: they are identifiers, and redacting them would merge
  distinct values into one `[REDACTED]` and break session, user and release lookups. Redaction is pattern-based only:
  a labelled secret without a known shape (`password: "hunter2"`) is not redacted anywhere.
  Email addresses are not redacted unless the project turns on `redact_contact_info`. JWTs are redacted since
  2026-11-01, in metadata as in payloads. Metadata is stored whether or not the
  project captures payloads.
- **No index on `metadata`.** The design planned a partial GIN index on `traces.metadata`. It was not built:
  `traces` forces row-level security, and Postgres uses a condition as an index condition only when its operator is
  leakproof, which the jsonb operators `@>`, `?` and `->>` are not, so under the app role the index could never
  narrow a read. Every metadata read is bounded instead: the trace list and the trace export scan the traces of
  their `started_at` window through `traces_project_started_idx`, as tag filters do; the attribution view reads the
  window's traces (24 hours or less) or the daily rollups; budget spend starts from the period's spans. A metadata
  filter over a long window on a very large project therefore scans that window's traces. The storage cost is the
  column alone (about 130 bytes for three short pairs, at most about 10.5 KB for 32 maximum-length pairs).
- **OTLP.** Span and resource attributes named `spanlight.metadata.<key>` are trace metadata, read on any span, not
  only the root. The key is the rest of the name, lower-cased; when several spellings fold to one key, the one that
  sorts last wins and each other counts as a dropped entry. The span's entries win over the resource's per key, and
  the 32-key cap applies after that merge, in code-point order. The attributes are removed from the span's stored
  `attributes`. Like the rest of the mapping, invalid entries are dropped one by one and never reject the span. A
  batch that dropped any answers with `partialSuccess` carrying `rejectedSpans: 0` (or the number of spans rejected
  for other reasons) and the note `trace metadata: <n> entries dropped (invalid spanlight.metadata.* key or value, or
  over 32 keys)`. Only metadata drops are named there: the environment, release and token-count drops of the OTLP
  mapping are still logged only, as before. The count is an upper bound: an invalid resource entry is counted once
  per span of the resource, and a key cut by the cap on both the span and the resource counts twice. A metadata
  value sent as a non-finite `doubleValue` arrives as the string `"NaN"`, `"Infinity"` or `"-Infinity"` and is kept
  as that text. Drops are counted in `spanlight_trace_metadata_dropped_total{path, reason}` (`path` `otlp` or
  `gateway`; `reason` `key`, `value`, `type`, `count` or `header`), never with the key or value.
- **Gateway headers.** `x-spanlight-metadata` is one JSON object of at most 8,192 bytes. Send it as ASCII, with
  non-ASCII characters as `\uXXXX` escapes (what `json.dumps` writes by default): header bytes outside ASCII are read
  as Latin-1, so raw UTF-8 arrives garbled. A header that is too large, is not valid JSON, is nested too deeply or is
  not an object is dropped whole (`reason="header"`) and the call proceeds without metadata; inside a valid object,
  invalid entries are dropped one by one and the first 32 valid keys in code-point order are kept. An 8 KiB header
  holds fewer than 32 maximum-length pairs. `x-spanlight-trace-name` names the trace: trimmed, 1 to 256 characters,
  else dropped. It sets the name even on a call that joins a trace you started (sending it is asking for that name).
  Neither header is forwarded upstream. A header sent more than once is read by its last value, for these two as for
  every other `x-spanlight-*` header (the design said the first value; one rule for all the headers was kept).
- **Gateway traces are named by the requested model.** A gateway call that starts a new trace names it
  `"<surface> <model>"` with the model of the request body as the client sent it, before any route alias and before
  the provider's echo, cut to 256 characters; a body without a model names it by the surface alone. The span's own
  name and its `model` keep the model the provider answered with. Before this release the trace took the span's name,
  so for a provider that echoes a snapshot (`gpt-4.1-mini` answered as `gpt-4.1-mini-2025-04-14`) the trace name now
  carries the requested name; traces stored earlier keep their names. The name is known before the call, so the
  budget guard, the stored trace and the spend measurement agree on it. A call that joins a trace and sends no
  `x-spanlight-trace-name` sends no name, so the name the SDK gave the trace is kept.
- **`GET /api/v1/projects/{id}/traces`** gains `name` (exact match on the trace name; `q` stays a substring search),
  `metadata_key` (the key pattern) and `metadata_value` (at most 256 characters). Key and value keep the traces
  whose metadata contains the pair; the key alone keeps the traces without that key (the attribution view's "none"
  drill-down); a value alone is `422 VALIDATION_ERROR` on `metadata_value` (`metadata_value needs metadata_key.`).
  Both are bound as parameters. `TraceSummaryOut`, and so the trace detail, gains `metadata` (an object of strings,
  `{}` when none). `GET .../filters` gains `metadata_keys` and `trace_names`: the distinct metadata keys and trace
  names of the traces started in the last 7 days (not 30 like the other lists, which would scan 30 days of
  metadata), at most 100 each, sorted.
- **`GET /api/v1/projects/{id}/attribution`.** Readable by every role and by an API key with `traces:read`.
  Parameters: `group_by` (`metadata`, `trace_name`, `user` or `release`; required), `key` (a metadata key, required
  with `metadata` and refused with any other kind: `422 VALIDATION_ERROR` on `key`), the shared `from`/`to` window
  (default the last 24 hours, at most 90 days), `environment` (at most 64 characters), `sort` (`cost`, `calls`,
  `errors` or `retry_cost`; default `cost`), `limit` (1 to 200, default 50) and `cursor`. `user` groups by the
  trace's end-user id, `trace_name` by its name, `release` by its release. A window of 24 hours or less is read live
  from the traces (`source: "raw"`, `updated_within_minutes: 0`, the window as requested, any metadata key). A
  longer window is read from the daily rollups (`source: "rollup"`, `updated_within_minutes: 15`) over the UTC days
  it touches, `from` floored and `to` ceiled to midnight, and `window` echoes those days; only promoted keys have
  rollups, so another key is `422 KEY_NOT_PROMOTED` (``Promote `<key>` in project settings to group over more than
  24 hours``). Omitting `environment` sums every environment; `environment=` with an empty value selects the traces
  whose environment is the empty string, as on `/traces`, not "any".
- **Attribution envelope.** `items` holds the values, sorted by `sort` descending with unknowns last, then by value
  ascending; `next_cursor` is opaque (it holds the last sort value and value) and a forged one is `422`. `none` is
  the traces without the dimension and `other`, on the rollup path only, the values folded past the daily cap; both
  are envelope members on every page, never items, and `null` when they hold no traces. `totals` covers every trace
  started in the window, whatever its group. The ledger property holds: `cost_usd`, `traces`, `llm_calls`,
  `errors`, `unpriced_calls` and the token sums of the items, `none` and `other` add up to `totals`, which equal the
  window's traces' own figures. Token and cost sums take every span of the trace; the counts take its `llm` spans.
  `cost_usd` is a decimal string, `null` when nothing in the group was priced (and from USD 1,000,000 up, as
  everywhere). `share_of_cost` is the item's cost over `totals.cost_usd` as a number rounded to 4 places, `null`
  when either is unknown or the total is zero. `retries` and `retry_cost_usd` are `null` when they were not
  computed (traces stored before retry tracking was added), never 0; `retry_cost_usd` is also `null` when a retried
  call has no price. A known 0 is 0.
- **Daily cap and `folded_values`.** The rollup keeps at most 1,000 values per project, UTC day, environment, kind
  and key, ranked by cost (unknown last), then LLM calls, then value; the rest of the day are summed into one
  `other` row. The window total stays exact, since every trace is in exactly one row per day. `folded_values` is the
  sum of the per-day, per-environment folds, so a value folded on two days counts twice: it is an upper bound on
  the distinct values in `other`, and the dashboard reads it as "Up to N more values, daily cap of 1,000" (the
  design said "N more values"). The raw path has no cap and never returns `other`.
- **Promoted keys.** `PATCH /api/v1/projects/{id}` takes `promoted_metadata_keys`: at most 5 keys after repeats are
  dropped, in the order sent, each matching the key pattern (`422 VALIDATION_ERROR` otherwise); `[]` promotes none.
  It needs `project:write` (admins and owners), and `ProjectOut` returns the list. A newly promoted key is backfilled
  over the last 7 UTC days (today included) by the next refresh; a key removed from the list has its rollup rows
  deleted by the same pass, so re-promoting it brings back 7 days, not more. The `project.update` audit event keeps
  `changes` (the fields sent, as everywhere) and, when the promoted list changes, `previous:
  {"promoted_metadata_keys": [...]}` with the list it replaced (the design said `changed`). Keys are identifiers,
  never values, so they may be audited.
- **Refresh.** The attribution refresh runs every 15 minutes over yesterday and today (UTC); the first pass of each
  UTC day also recomputes the 6 days before them, for late spans and price replays. Spans later than that need
  `spanlight attribution backfill --project <id> --from <day> --to <day> [--key <key>]`, bounded by retention.
  Rollup rows follow the project's retention. `ATTRIBUTION_ENABLED=false` stops the refresh: windows over 24 hours
  stop updating, shorter ones stay live.
- **Exports.** `POST /api/v1/projects/{id}/exports` takes `kind`, `traces` by default, so every earlier body is
  unchanged. `exports.kind` is the existing `export_kind` enum, which gains the value `attribution` (the design
  described a text column with a CHECK). An attribution export is `{"kind": "attribution", "format": "csv",
  "group_by", "key", "filters": {"from", "to", "environment"}}`, CSV only, checked like the attribution read before
  anything is queued (the key rule, `422 KEY_NOT_PROMOTED` over 24 hours), with the window at most 90 days. Its
  columns are `group_by, key, value, bucket, traces, llm_calls, errors, unpriced_calls, input_tokens, output_tokens,
  cost_usd, retries, retry_cost_usd, folded_values`: values first by cost descending with unknowns last, then the
  `none` row, then `other`; `bucket` is `value`, `none` or `other`; an unknown is an empty cell; every cell gets the
  formula protection. More than 100,000 rows ends it `failed` with `EXPORT_TOO_LARGE`. `ExportOut` gains `kind`,
  `group_by` and `key`; an attribution export's `filters` echoes its window and environment. Trace exports accept
  `metadata_key` and `metadata_value` with the trace list's meaning (but not `name`); the trace CSV gains a last
  column `metadata`, the JSON object with sorted keys and non-ASCII characters as they are, and JSONL a `metadata`
  object.
- **Export validation paths.** Trace-export `422 VALIDATION_ERROR` fields keep their paths (`format`, `filters.to`,
  and so on). An attribution body's errors are named under its kind: `format: "jsonl"` with `kind: "attribution"` is
  reported on `attribution.format`. A trace export's `metadata_value` without `metadata_key`, and a window whose
  `from` is not earlier than `to`, are reported on `filters`, not on the field itself.
- **Budget scopes.** `scope` gains `metadata` and `trace_name`. A `metadata` scope's `scope_id` is `<key>=<value>`,
  split at the first `=` (a key has no `=`): the key matches the key pattern and the value is 1 to 256 characters,
  stored as sent (a leading space makes a different value). A `trace_name` scope is the trace's name, trimmed and
  stored trimmed, 1 to 256 characters. `scope_id` may now be 400 characters (it was 200; a metadata scope reaches
  321). The key need not be promoted. A `scope_id` its scope cannot use is `422 UNKNOWN_SCOPE`, now with the detail
  `The budget's scope_id does not name anything its scope can measure.` for every scope, and a `scope_id` field
  error that says why: `Not a gateway key of this project`, ``A metadata budget's scope is `key=value` with a valid
  key`` or `A trace name budget's scope is the trace's name`. The `budget.exceeded` and `alert.resolved` webhook
  payloads carry the new `budget.scope` values, with the pair or the name in `budget.scope_id`; `scope_id` is still
  kept out of the audit metadata.
- **Budget spend and matching.** A metadata or trace-name budget measures the priced spans of the period whose trace
  carries the pair or has the name, read from the spans and their traces rather than the hourly rollups, like a
  `user` budget. Metadata belongs to the trace, so a key added to a trace later puts that trace's earlier spans of
  the period under the budget. The gateway's guard matches a keyed call by its headers first. A call that joins a
  trace by id and lacks either header adds the stored trace's name and metadata (one primary-key read; the header
  wins per key); a trace no span of which is stored yet gives nothing, so matching is best effort for joining calls
  (send the headers to be sure). A call that starts a new trace matches by the name it will get (see above).
  In-process callers (judges, the playground, experiments, the demo job) keep the project, model and user checks.
- **Blocking is a soft limit.** The `402 BUDGET_EXCEEDED` message, and the demo job's skip reason, end with
  `(soft limit, measured every 60 s)`, for example `Blocked by a Spanlight budget: Budget "Acme daily" is exhausted:
  $201.10 of $200.00 spent today (soft limit, measured every 60 s).` The `action` values are unchanged: `block`
  still reads evaluated state, which the alert worker writes every 60 seconds. On 2026-10-14 a $0.002 budget started
  blocking 85.5 s after its limit was crossed and spend reached $0.0122, six times the limit.
- **Attribution page.** The `other` row reads "Up to N more values, daily cap of 1,000" (see above) and is not a
  link. A row links to the trace list with the same window and environment: a metadata value with `metadata_key`
  and `metadata_value`, the metadata `none` row with `metadata_key` alone, a trace name with `name`, a release with
  `release`, and a user with the trace list's own `user` address parameter (the design said `user_id`). The `none`
  rows of the trace name, user and release kinds ("No trace name", "No user", "No release") are not links, since
  the trace list cannot filter on a missing name, user or release. A `null` retries cell has the tooltip "Retries
  are not computed for traces stored before retry tracking was added".
- **Feature counters.** `spanlight_feature_used_total{feature}` counts `metadata_set` (an ingest batch that stored
  spans carrying metadata, even if the merge added nothing), `attribution_view`, `attribution_export`,
  `budget_metadata_scope` and `budget_trace_name_scope` (a budget created with the scope).
  `spanlight_attribution_refresh_duration_seconds` times each project's refresh, and
  `spanlight_attribution_folded_values_total` counts values folded into `other` on every refresh that folds them.
- **Migrations `0800`–`0804`.** `0800` adds `traces.metadata` (`NOT NULL DEFAULT '{}'`, no backfill, a CHECK that it
  is an object) and the `merge_trace_metadata` function. The function keeps Postgres's default `EXECUTE` for
  `PUBLIC`: it is pure (`IMMUTABLE`) and runs on every trace upsert, so a deploy that skips `spanlight
  ensure-app-role` still ingests; no extra grant step is needed for it. `0801` adds `projects.promoted_metadata_keys`, `0802` the `attribution_rollups_daily` table under row-level
  security, `0803` the `attribution` export kind and `0804` the two budget scopes with the 400-character
  `scope_id`. Downgrades are lossy: below `0804` the budgets of the two scopes and every budget whose `scope_id` is
  longer than 200 characters are deleted; below `0803` the attribution exports are deleted and their files are left
  in the bucket; below `0800` every trace's metadata is lost.

## OTLP (`POST /v1/otlp/traces`) conventions, usage rollups and usage state (added 2026-10-15)

This section supersedes, for OTLP spans, the "Kind" bullet and the content-attribute sentence of the "OTLP" section
above, and the status attribute list of "Span error class, request hash and finish reason". The public mapping
reference is `docs-site/src/content/docs/reference/otlp-mapping.mdx`.

- **Conventions and detection.** Each span is mapped on its own, never from its parent, so a trace may mix
  conventions and a batch may arrive in any order. The first matching rule wins: `openinference.span.kind` present is
  `openinference`; `ai.operationId` present, or any `ai.*` key together with `ai.model.id`, is `vercel_ai`;
  `traceloop.span.kind` present is `traceloop`; any `gen_ai.*` key is `gen_ai`; otherwise `none` (the earlier kind
  rules: `http` for a client span with `http.*`/`url.*`, `retrieval` with `db.*`, else `other`; no provider, model,
  usage or content). When the detected convention is not `gen_ai` and the span has `gen_ai.*` keys, the `gen_ai`
  reading fills every field the detected mapper left `null`, usage field by field; the detected mapper's metadata keys
  win, the consumed keys are united, and the kind is always the detected mapper's.
- **`spanlight.convention` and `spanlight.operation`.** Every OTLP span stores `spanlight.convention` (`gen_ai`,
  `openinference`, `vercel_ai`, `traceloop`, `none`), overwriting a client value. `spanlight.operation` is the
  convention's finer kind, stored only when non-empty: `gen_ai.operation.name` as sent, the OpenInference span kind
  trimmed and lower-cased, `ai.operationId` as sent (lower-casing it would lose the camel case of the Vercel ids) and
  `traceloop.span.kind` as sent (Traceloop emits only its lower-case enum, so a padded value is stored as sent). A
  client-sent `spanlight.operation` is removed when the mapper gives none.
- **Convention counter.** `spanlight_otlp_convention_spans_total{convention}` counts accepted OTLP spans. It is
  incremented in the router after the batch is stored, from the spans that were not rejected, rather than in the
  mapper as the design placed it, so a span that validation rejects is never counted.
- **Field tables.** The attributes read for each field, per convention, are listed in the mapping reference. Calls
  the design left open: OpenInference reads `llm.system` before `llm.provider` (the vendor prices are keyed on);
  `input.value` / `output.value` are parsed as JSON only when the mime type is exactly `application/json`; the Vercel
  provider drops a `.chat`, `.messages`, `.responses`, `.completion` or `.embedding` ending; the Vercel output is an
  object `{text, tool_calls, object}` with absent members left out, `ai.toolCall.result` on tool spans, and `null` when
  empty; a root span's trace name comes from `ai.telemetry.functionId`, or `traceloop.workflow.name` then
  `traceloop.entity.name`, before the span name. Mapper output carries three fields the design did not list:
  `trace_name`, `output_tokens_implied` and `dropped_messages` (and the usage carries the unknown tier spelling for
  `usage.service_tier_raw`); convention metadata is passed as `dict[str, object]`, raw.
- **One "first value" rule.** Every mapper reads with the rule the usage reader already had: the first key present
  whose value is not an empty string. The mappers' read helper wraps that function rather than copying it. The
  `gen_ai` usage still goes through the existing usage reader, so tier spellings, `usage.service_tier_raw` and
  `spanlight.usage.web_search_requests` behave as before; the other conventions fill only the four token counts, and
  the tier and web searches reach their spans only through the `gen_ai` fallback.
- **Content attributes are consumed by presence.** Every content attribute a convention defines is removed from the
  stored `attributes` when it is present, whether or not it was the one read, so prompt text is stored only as
  `input`/`output`, under the payload capture setting, the redaction and the 1 MiB cap, and a large unread copy cannot
  trip the 64 KB attributes limit and reject the span. `gen_ai`: `gen_ai.input.messages`, `gen_ai.prompt`,
  `gen_ai.output.messages`, `gen_ai.completion`, `gen_ai.system_instructions` (also when it is not prepended), and the
  flattened `gen_ai.prompt.*` / `gen_ai.completion.*` keys when they are read. OpenInference: `input.value` and
  `output.value` even when flattened messages win (the design kept `input.value` in `attributes`), and the flattened
  `llm.input_messages.*` / `llm.output_messages.*` keys; the mime types stay. Vercel: `ai.prompt.messages`,
  `ai.prompt`, `ai.toolCall.args`, `ai.value`, `ai.values`, `ai.response.text`, `ai.response.toolCalls`,
  `ai.response.object`, `ai.toolCall.result`. Traceloop: `traceloop.entity.input`, `traceloop.entity.output`. Usage,
  mime types, finish reasons, ids, `ai.usage.reasoningTokens` and `ai.usage.totalTokens` stay. A span carrying two
  different texts in one slot keeps only the one read.
- **Flattened messages.** `prefix.<index>.<rest>` keys are grouped by index in numeric order. An index is
  `0*[0-9]{1,4}`: leading zeros are free and four significant digits remain (`00012` is 12; `012345` is not an index
  and its key stays in `attributes`). At most 256 indices per prefix (the lowest kept) and four levels of lists, the
  message index included; a key past a limit, or one that would overwrite a value already set, is dropped and
  counted. Dropped keys are still removed from `attributes`. The count is logged as `messages` in
  `otlp_values_dropped` and is not named in `partialSuccess`.
- **Kinds.** `gen_ai.operation.name`: `chat`, `text_completion`, `generate_content`, `embeddings` are `llm`;
  `execute_tool` is `tool`; `invoke_agent`, `create_agent`, `invoke_workflow` are `chain`; `retrieval` is
  `retrieval`; any other value, a whitespace-only one included, is `other`; absent or empty is `llm` (the old rule).
  **Changed:** a `gen_ai` span with `execute_tool` or `invoke_agent` was `llm` and is now `tool` or `chain`, so it no
  longer counts as an LLM call. OpenInference `LLM`/`EMBEDDING` `llm`, `TOOL` `tool`, `CHAIN`/`AGENT` `chain`,
  `RETRIEVER`/`RERANKER` `retrieval`, anything else `other`. Vercel `…doGenerate`/`…doStream`/`…doEmbed` `llm`,
  `ai.toolCall` `tool`, any other `ai.*` operation `chain`. Traceloop `workflow`/`task`/`agent` `chain`, `tool`
  `tool`, anything else `other`. Values are compared trimmed and lower-cased. No new `SpanKind` value. **Changed
  2026-10-19:** agent spans are `agent`, not `chain` (see "Agent span kind and trace compare").
- **Error classification.** `STATUS_ATTRIBUTES` is `spanlight.gateway.upstream_status`, `http.response.status_code`,
  `http.status_code`, `error.status`, `spanlight.gateway.status`. `error.type` holding 1 to 3 ASCII digits is a numeric
  status read after those five (`503` is `provider_5xx`). Otherwise its text is matched against the message patterns
  before the status message, as the more precise text, with one floor: when `error.type` classifies as `client`
  (`BadRequestError`, which OpenAI raises for context-length and content-filter 400s too), the status message is tried
  and `client` is only the fallback, so adding an attribute never makes the class worse. A span whose status is not
  `error` has no class whatever `error.type` says. Patterns added: `ratelimiterror` (rate limit), `permissiondenied`
  (auth), `contextwindowexceeded` (context length) and `badrequesterror` (a new `client` group, matched last so it
  never shadows a more specific phrase). `authenticationerror`, `apitimeouterror` and `apiconnectionerror`, which the
  design listed, are not added: `authentication`, `timeout` and `connection` already match them as substrings.
- **Finish reasons.** New attribute sources after the existing four: `ai.response.finishReason`,
  `llm.response.finish_reason`, `gen_ai.response.finish_reason`, `gen_ai.completion.0.finish_reason`,
  `llm.finish_reason`. New canonical values: Vercel `content-filter` `content_filter`, `tool-calls` `tool_calls`,
  `error` and `unknown` `other`; Gemini `safety`, `recitation`, `blocklist` `content_filter`,
  `malformed_function_call` `other`. On OTLP the mapper passes its convention's raw value as the span's own finish
  reason (the first source, at most 64 characters): `gen_ai.completion.0.finish_reason` for `gen_ai`, which must be
  read before the flattened completions are consumed, `llm.finish_reason` for OpenInference and
  `ai.response.finishReason` for Vercel. The `gen_ai.completion.0.finish_reason` entry in the attribute source list
  therefore only serves spans sent to the native endpoint.
- **Time to first token.** `ai.response.msToFirstChunk` in milliseconds; `gen_ai.client.operation.time_to_first_chunk`,
  else `gen_ai.response.time_to_first_chunk`, in seconds times 1000. Numeric text (`"0.42"`) is read as the number. A
  value that is negative, not finite or not numeric is dropped and counted as `ttft`; the span is kept.
- **Embeddings.** An embeddings span (`gen_ai.operation.name = embeddings`, `llm.request.type = embedding`,
  OpenInference `EMBEDDING`, a Vercel operation ending `.doEmbed`) with an input count and no output count stores
  `output_tokens = 0` and the attribute `usage.output_tokens_implied = true`. Without an input count nothing is
  implied.
- **`usage.unreported_reason = "not_exported"`.** Set on an OTLP span mapped as `llm` with a model and none of the
  four token counts (input, output, cached, cache write).
- **Usage rollups.** A span is a usage rollup when it has an input or output token count and a descendant in the same
  `(project_id, trace_id)`, reached through `parent_span_id`, has one too. Stored as `spans.usage_rollup` (migration
  `0900`: `boolean NOT NULL DEFAULT false`, catalog-only, `lock_timeout = '5s'`; the downgrade drops it). The upsert
  column list does not include it, so a replay never resets it. Every batch recomputes the flags of its traces in its
  own transaction, after the span upsert and before the trace totals, under the same trace locks; the recursion stops
  at depth 64, so a parent-id loop of usage spans flags both. The flag ignores the gateway-ownership guard of the
  upsert (it is derived, not client data). Rows are kept as sent: tokens, cost, model and pricing version.
- **Who leaves rollups out.** Every sum of tokens or cost, and every count of unpriced calls; counts of spans, calls
  and errors are unchanged. Trace totals (`input_tokens`, `output_tokens`, `cost_usd`, `has_unpriced`) now exclude
  rollups, so a trace's cost can be lower than the sum of its spans' costs; the hourly rollups (tokens, cached tokens,
  cost, unpriced calls), the raw path of the metrics endpoints for windows up to 24 hours (KPIs, timeseries, models),
  alert metrics and budget spend, the Doctor's LLM-span context, Users (`tokens`, `cost_usd` and also
  `unpriced_calls`, which the design listed among the unchanged counts), prompt usage, the daily cost rollups behind
  reconciliation (sums only), attribution, and the unpriced-models list. Retry grouping skips rollups, so an SDK span
  that is the rollup parent of a gateway span for the same call is not a retry. The Doctor's context filter also hides
  a failed rollup span from its error detectors; the failure still counts in the trace and the error metrics. The
  gateway overview's per-key spend and the demo job's month-to-date spend are not filtered: they read gateway and demo
  spans, which are not parents of other usage spans.
- **Rollups elsewhere.** The cost explanation of a rollup has the status `usage_rollup` and the message "Usage rollup:
  this span repeats the usage of its child spans and is excluded from totals.", ahead of every other status. Each span
  of a JSONL trace export carries `usage_rollup` after `cost_usd`; there is no CSV column, because span rows exist
  only in JSONL (a trace CSV row has the trace totals, which already exclude rollups). The hourly rollups recompute the
  last 48 hours (the last three every run, the rest about once an hour); a flag that flips on an older hour is corrected by `spanlight rollups backfill`.
- **No backfill in the migration.** Rows stored before `0900` keep `false` until a batch touches their trace. The
  admin command `spanlight recompute-usage-rollups --since <Nd|Nh> [--batch-size 500]` recomputes the flags and the
  trace totals of the traces started in that window, one transaction per batch of traces of one project, through the
  worker's row-level-security bypass; `--since` is required, and a value that is not `Nd` or `Nh` is a usage error.
- **Span read model.** `SpanOut` gains `usage_rollup: bool` and `usage_state`, an enum computed on read from `kind`,
  `model`, the two token counts, `cost_usd` and `usage_rollup` (in the OpenAPI schema), never stored. Precedence:
  `rollup`, `priced`, `not_applicable`, `model_unknown`, `usage_not_reported`, `partial_usage`, `no_price`. `rollup`
  comes before `priced` (the design listed `priced` first): a rollup's usage is counted on its children even when it
  has a cost of its own. The trace page shows a rollup with the badge "Counted on child spans" (the design's tooltip
  read "Counted on its child spans"), and a `partial_usage` cost with the tooltip "Usage is incomplete, so no cost was
  computed" (the design was silent).
- **Metadata from conventions.** Trace metadata has one owner on OTLP: the `spanlight.metadata.*` reader. The mappers
  collect `ai.telemetry.metadata.*`, `ai.settings.context.*` (the first wins per key), `traceloop.association.properties.*`
  and the OpenInference `metadata` JSON object, keys lower-cased and values raw, and the reader cleans them leniently
  and puts them under the resource's and then the span's `spanlight.metadata.*`, before the 32-key cap. Numbers and
  booleans become their JSON text; arrays and objects are dropped and counted (the design JSON-encoded non-string
  OpenInference values; the trace metadata contract treats objects and arrays as invalid). A key is never rewritten.
  The OpenInference `metadata` attribute is removed from the span only when it is an object. The `partialSuccess`
  note still reads "invalid spanlight.metadata.* key or value, or over 32 keys", and its count includes the entries
  dropped from the conventions' attributes.
- **Support promise.** A library and version is supported when it has a green fixture: a recording of what its
  exporter sends, under `sdks/fixtures/otlp/<library>/<version>.json`, replayed through the mapper by the test suite.
  A weekly workflow (`otlp-matrix-weekly.yml`) records the latest versions against the committed fixtures and keeps
  one labelled issue up to date when they differ. The recipes pin the library and every package they import beside it,
  the model clients, LangChain, `@ai-sdk/openai` (one major per `ai` major) and `zod` included; dependencies those
  packages pull in resolve at record time. The weekly job installs the `ai-v5`, `ai-v6` and `latest` dist-tags. A
  fixture is recorded with `record.py --library <library> --version <version>` (Python) or
  `node record.mjs --version <version> --mode genai|legacy` (Node); `--check` re-records and diffs `expected` field
  by field against the committed file. Both recorders run with `TMPDIR=/tmp`, so no per-user temporary path reaches a
  committed fixture. The Node recorder seeds `Math.random` and steps `performance.now` by one millisecond per call, so
  span ids and the time to first token in the Vercel fixtures are stable harness values, not measured latencies. The
  published Vercel AI SDK recipe is the file the `vercel-ai-genai` recorder imports; there is no separate recipe test
  or CI job for it. Not recorded yet: the `openinference-anthropic` library, the LiteLLM Anthropic cache read and write
  scenarios and the Traceloop embeddings scenario (they need captured Anthropic and embeddings response bodies), and a
  successful `generateObject` (the fake provider has no JSON-object body, so that scenario records the failure path). The recording harness's fake provider picks its default scenario per route
  (`chat` for Chat Completions, `responses`, `embeddings`, `messages`), not `chat` for every route as first designed;
  the `x-fixture-scenario` header still overrides it.
- **What the recorded exporters send, where it differs from the design (recorded 2026-10-17).**
  - Traceloop 0.62.4 (`opentelemetry-instrumentation-openai` and `traceloop-sdk`) sends a provider span's messages as
    `gen_ai.input.messages` and `gen_ai.output.messages`, not the flattened `gen_ai.prompt.<N>.*` /
    `gen_ai.completion.<N>.*` keys the design expected; its only other mode (`use_attributes=False`) moves content to
    log events. The flattened keys are still read for older releases.
  - Traceloop sends the finish reason `tool_call` (the OpenTelemetry GenAI singular). It is now canonical `tool_calls`.
  - LiteLLM 1.105.1 writes `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` and `gen_ai.input.messages` /
    `gen_ai.output.messages` in its default (legacy) mode too, not `gen_ai.usage.prompt_tokens` and flattened
    messages; the modes differ in the provider key (`gen_ai.system` or `gen_ai.provider.name`), the span name
    (`litellm_request` or `chat <model>`) and the `raw_gen_ai_request` child, which only the default mode opens.
    LiteLLM sends `gen_ai.response.finish_reasons` as text holding a JSON array (`'["stop"]'`); the finish reason
    reader now parses such text in `response.finish_reasons` and `gen_ai.response.finish_reasons` as the list (text
    that is not a JSON array is still not read). On the OpenAI route LiteLLM reports cached prompt tokens only inside
    the `metadata.usage_object` text, so those spans have no cached count.
  - OpenInference sends the time to first token of a stream as a span event (`First Token Stream Event`), not as a
    metric as the design assumed. Span events are not read, so the field stays `null`; the compatibility page marks it
    "not read". On a failed call `openinference-instrumentation-openai` 0.1.65 sets no `llm.model_name`; the request
    model is only inside the `llm.invocation_parameters` JSON, which is not a model key, so the span is
    `model_unknown`.
  - The OpenInference LangChain instrumentation puts LangChain's run metadata (`ls_provider`, `ls_model_name`,
    `ls_model_type`, `ls_integration`, `ls_retriever_name`) in the `metadata` attribute, so those keys land in trace
    metadata and count towards its 32 keys; object values such as `lc_versions` are dropped and counted.
  - The GenAI mode of the AI SDK 7 (`OpenTelemetry` from `@ai-sdk/otel` 1.0.142) sends no runtime-context metadata, and
    sends `functionId` as `gen_ai.agent.name`, which is not read as the trace name, so its traces have no metadata
    and are named after the root span (`invoke_agent <model>`). The legacy mode (`LegacyOpenTelemetry`) sends the
    metadata as `ai.settings.context.<key>` and the trace name as `ai.telemetry.functionId`.

## Review loop (added 2026-10-15)

- **Queue items carry a `reason`.** `annotation_queue_items.reason` is one of `manual`, `doctor_finding`, `error`,
  `cost_outlier` and `random`, default `manual`, so every item that existed before reads `manual` and an item added
  with `POST …/annotation-queues/{queue_id}/items` is `manual` with no detail. `reason_detail` is a JSON object or
  `null` and holds numbers, ids and the trace name only, never payload text: `doctor_finding` `{insight_id, kind}`,
  `error` `{error_count, first_error_span_id, error_class}` (`error_class` is `null` when the span has none),
  `cost_outlier` `{cost_usd, p99_usd, trace_name, sample}` (money as 4-place strings) and `random` `{rate}` (a
  4-place string), each with `also`, the list of lower-priority reasons the same trace matched. `QueueItemOut` gains
  `reason` and `reason_detail`; `QueueOut.progress` gains `by_reason`, `{reason: {pending, done, skipped}}` with every
  reason present, zeros included; `GET …/items?reason=` keeps one reason.
- **One review policy per project.** `GET`, `PUT`, `DELETE /api/v1/projects/{project_id}/review-policy`,
  `POST …/review-policy/runs` and `GET …/review-policy/selections`. Reads need `project:read`; set, delete and run
  need `annotations:write`. These routes take a session or a personal access token, never a project API key. `PUT`
  creates or replaces the policy and omitted fields take their defaults (`enabled` true, `random_rate` `0.0100`,
  every include true, `daily_cap` 50, `environments` empty). `random_rate` is 0 to 0.05 at 4 places; `daily_cap` is
  1 to 500; `environments` holds at most 20 names of 1 to 64 characters, and naming an internal environment
  (`evals`, `playground`, `experiments`, `doctor`) is `422 VALIDATION_ERROR`. A policy whose includes are all off with
  a random rate of 0 is `422 NOTHING_SELECTED`. A queue of another project is `404`.
- **`next_run_at`** is the next 01:00 UTC strictly after the moment of the read (at exactly 01:00 it is the next
  day's), and `null` while the policy is disabled. Re-enabling a policy resumes from the next night; missed days are
  not caught up (run them by hand).
- **The selection window.** Every UTC day from 01:00 the worker selects the traces that **ended** during the previous
  UTC day: `ended_at` in `[00:00, 24:00)`, half-open, so a trace ending exactly at midnight belongs to the next day.
  The scan is bounded on `started_at` (no earlier than one hour before the day starts), so a trace that ran longer
  than an hour is never selected. A candidate has at least one `llm` span, is not in an internal environment (even
  when the policy lists one, for a row written before the check), carries none of the tags `spanlight:judge`,
  `spanlight:playground`, `spanlight:replay` or `spanlight:experiment:*`, and, when the policy names environments, is
  in one of them. `REVIEW_SELECTION_ENABLED=false` stops the nightly run; manual runs still work.
- **Priority and the random floor.** Reasons rank `doctor_finding` (the trace is in `evidence.trace_ids` of an
  `open` insight; acknowledged, resolved and muted insights do not select) > `error` (`error_count > 0`) >
  `cost_outlier` > `random`. A trace becomes one item under its highest reason, the others listed in
  `reason_detail.also`. The last `ceil(daily_cap / 4)` slots are held for random picks and released to the higher
  reasons only when there are fewer random candidates. Inside a reason the order is the sampling hash
  (`sha256("<policy_id>:<trace_id>")`, the evaluator sampler's function salted with the policy id), never time, so a
  re-run picks the same traces and a higher rate only adds traces. Each reason's read stops at `daily_cap` rows.
- **The cost outlier** is a trace whose `cost_usd` is strictly above `percentile_disc(0.99)` of the known costs of
  the traces with the same `name` that ended in the 7 UTC days ending with the selected day, when that group has at
  least 30 known costs. A trace with no name or no known cost is never an outlier. The 7-day group is every named,
  priced trace of the project in those days: it is not narrowed by the policy's environments or by the candidate
  rules (internal traces carry their own names, so they do not mix with an application's).
- **Dedupe.** The candidate reads skip any trace that already has an item in the policy's queue, whatever its
  `span_id` (a span queued by hand keeps the policy from queueing its trace), and the insert is
  `ON CONFLICT DO NOTHING` on `(queue_id, trace_id, span_id)`. A trace is selected only for the day it ended in; a
  late span that moves `ended_at` into the next day can make it a candidate again, and the conflict skips it unless
  the policy points at another queue by then (the trace then appears in both). `skipped_duplicates` counts the
  conflicts plus the traces of the day the queue already held, so it is not only "picked and then refused".
  `cap_hit` is true when the cap was full and a candidate was left out (counted in distinct traces).
- **One selection per project and day.** The per-project job claims the `review_selections (project_id, day)` row
  first, then reads, inserts the items and completes the row in one transaction, so a crash leaves nothing and a
  second run for the same day (two workers, a retry, a manual run) ends `done` with outcome `already_selected` and
  queues nothing. Migration `1003` adds `already_selected` to the allowed values of `jobs.outcome`. A policy deleted
  or disabled after its job was queued releases the claim and selects nothing. `candidates` and `queued` hold the
  four reasons as keys, zeros included; a reason the policy leaves out reads 0.
- **Manual runs.** `POST …/review-policy/runs {day}` covers a **completed** UTC day from yesterday back to 7 days:
  today or later is `422 DAY_NOT_COMPLETE`, older is `422 DAY_TOO_OLD`, a day that already has a selection row is
  `409 ALREADY_SELECTED`, no policy is `404`. It answers `202 {day, job_id}`, where `job_id` is the job's id as an
  integer (jobs ids are 64-bit integers, not UUIDs). The run enqueues the same job and dedupe key as the nightly run,
  so a run already queued for the day is returned, not duplicated. Known limit: a day whose job failed all three
  attempts cannot be requested again (the dedupe key stays taken).
- **Selection history.** `GET …/review-policy/selections` lists `SelectionOut` rows newest day first, at most 30 a
  page, keyset by `day`. The history outlives the policy and the queue: deleting the queue sets `queue_id` to `null`.
- **`QUEUE_IN_USE`.** `DELETE …/annotation-queues/{queue_id}` is `409 QUEUE_IN_USE` while a review policy fills the
  queue (the foreign key refuses it too). Delete the policy or point it at another queue first. Chosen over a
  cascade so that a policy never stops silently.
- **The failure category is a convention.** A failure category is an ordinary categorical score named
  `failure_category`. `POST …/score-configs/failure-category {categories}` (`scores:write`) creates the explicit
  categorical config with 2 to 30 distinct categories that must include `none`, and answers `201`; a config of that
  name already existing is `409 NAME_TAKEN` (edit it with `PATCH /score-configs/{config_id}`). `none` is checked only
  at creation: a later `PATCH` may remove it. A review policy's queue must list that config in its
  `score_config_ids`, else `PUT /review-policy` is `422 QUEUE_LACKS_FAILURE_CATEGORY`. A `failure_category` config
  that is not categorical (an implicit numeric one created by a stray score) counts as missing: the policy is
  `422 QUEUE_LACKS_FAILURE_CATEGORY` and the rates read below is `404`.
- **Failure-category rates.** `GET …/releases/failure-categories?from&to&environment` (`project:read`, and a
  project API key with `traces:read` for its own project) uses the window rules of `GET /releases` (default last
  24 hours, at most 30 days, the same releases in the same order, traces without a release as `release: null`). A
  trace counts once, under its **latest** `failure_category` score (highest `created_at`, ties by the higher id,
  whatever its `span_id`). `reviewed` is the number of such traces of the release; each category has `count`,
  `rate = count / reviewed` and the Wilson 95 % bounds `ci_low`, `ci_high`, all 4-place strings. A category no trace
  of the release carries is `count 0` with the interval of 0 of n. A release with `reviewed = 0` has `rates: {}`,
  never 0 %. Categories come in the config's order; a label no longer in the config is still counted, under its own
  name, after the configured ones (alphabetically). `404 NOT_FOUND` until the project has a categorical
  `failure_category` config.
- **Replay classification.** `GET …/traces/{trace_id}/spans/{span_id}/replay-source` (`project:read`) classifies a
  span without calling a provider; `POST …/playground/replays` applies the same rules. The first match wins:
  1. not an `llm` span: `REPLAY_NOT_LLM`;
  2. no stored input: `REPLAY_NO_PAYLOAD`;
  3. `truncated` with a string input: `REPLAY_PAYLOAD_TRUNCATED` (ingest stores a cut payload as a string; a
     truncated span with an object or list input had its output cut, and replays);
  4. `[REDACTED]` or `[MAX_DEPTH]` in any key or string of the input, at any depth: `REPLAY_PAYLOAD_REDACTED` (a
     prompt that contains the literal text `[REDACTED]` is refused too; edit it out);
  5. an object with a string `model` and either a `messages` list or an `input` field: `exact`. The surface is the
     gateway's recorded `spanlight.gateway.surface` when it names a request surface (`chat_completions`,
     `responses`, `messages`), else `messages` for an Anthropic span, `responses` for a body with `input` and no
     `messages`, else `chat_completions`;
  6. a non-empty list of `{role, content}` objects (what OTLP ingest stores): `messages_only`, sent as
     `{model: <span model>, messages}`;
  7. anything else (a bare string, an object without a model): `REPLAY_UNSUPPORTED_INPUT`.

  SDK and gateway spans store the provider-native request, so they replay exactly; OTLP spans store only the
  messages, never the tools or parameters, so they replay as `messages_only` (not exact). Anthropic spans need an
  Anthropic credential; every other provider (`openai`, `azure`, `groq`, `ollama`, unknown) speaks the OpenAI API and
  needs an OpenAI or OpenAI-compatible credential.
- **What a replay changes.** Every key of the stored body is passed through untouched (`messages`, `input`, `system`,
  `tools`, `tool_choice`, `response_format`, `text`, `stop`, `temperature`, `seed`, `metadata`, `reasoning`,
  `thinking`, and any other) except: `stream` and `stream_options` are removed (a replay is never streamed;
  `ttft_ms` is `null`); `n` above 1 becomes 1; every output cap present, `max_tokens`, `max_completion_tokens` and the
  Responses API's `max_output_tokens`, is clamped to `min(stored, max_tokens override, 4096)` (the design named only the
  first two; without the third a Responses body could bypass the cap); a `messages` body with no cap gets
  `min(1024, override)`, and a `chat_completions` or `responses` body with no cap gets `max_completion_tokens` or
  `max_output_tokens` of `min(override, 4096)` (added 2026-10-18: without it the provider's own default, often far
  above 4096, could bill past the reserved worst case); `model` is replaced by an override only when it differs from the body's. Each change is
  listed in `changed`, plus `body` when `edited_body` was sent. `fidelity` is `exact` only when the source was exact
  and `changed` holds nothing but `stream` and `stream_options`; otherwise `modified`, and a `messages_only` source
  stays `messages_only`. An output cap that is not an integer is `REPLAY_UNSUPPORTED_INPUT`.
- **Options billed beyond tokens are refused (added 2026-10-18).** `service_tier: "auto"` may route to a priority
  tier, so it is sent as the surface's standard tier (`standard_only` on `messages`, else `default`) and listed in
  `changed`. Any other `service_tier` but absent, `default` or `standard_only` (priority, flex and scale bill at other
  rates), a chat `web_search_options`, or a `tools` entry that is not billed by tokens alone is
  `422 REPLAY_UNPRICED_OPTION`, naming the option. Tools are an allowlist: no `type`, `function`, `custom`, and the
  tools the caller's own code runs (types starting `bash_`, `text_editor_`, `computer`, `memory_`, `browser_`,
  `local_shell`, `apply_patch`, and OpenAI's `shell` only with `environment.type` `local`, since its hosted
  container is billed); any other type, a provider-run server tool known or new, is refused, so a new paid tool cannot slip
  past the budget. The replay estimate and its settled `cost_usd` price tokens at the standard rate only, so such a
  call would spend past the budget and record the wrong cost. Pricing the tier was the alternative; it still left
  server-tool fees with no worst case to reserve, so refusing is the smaller complete rule. The check runs on
  `POST …/playground/replays` (and on an edited body), not in `replay-source` classification, so the button stays
  enabled and the refusal arrives with the run.
- **Edited bodies.** `edited_body` replaces the stored request as a whole: a JSON object of at most 256 KB
  (`REPLAY_BODY_TOO_LARGE`), no NUL characters, re-checked by rules 4, 5 and 7, so markers cannot be sent and the
  body stays a request. An edit keeps the stored span's surface.
- **A replay needs a model.** A `messages_only` source whose span recorded no model, with no `model` in the request,
  is `REPLAY_UNSUPPORTED_INPUT`; the dashboard asks for a model.
- **Provider mismatch is refused, not converted.** A credential of the other family is
  `422 REPLAY_PROVIDER_MISMATCH`. Converting Chat Completions to Messages would rewrite tools, system handling, stop
  sequences and response formats, and the result would no longer be the stored request. The playground's typed
  messages are the cross-provider route, and are not a replay.
- **The replay call.** One attempt through one credential of the caller's organization (another organization's
  credential is `404`), no fallbacks, `experiments:run`, `Idempotency-Key` accepted, 30 a minute per person shared
  with playground runs (`429 RATE_LIMITED`). The call is a trace in environment `playground`, named `replay`, tagged
  `spanlight:replay`, with the caller's user id and the source trace's release; the span carries
  `spanlight.replay.source_trace_id`, `spanlight.replay.source_span_id`, `spanlight.replay.fidelity`,
  `spanlight.replay.changed` and `spanlight.replay.id`. The project's `block` budgets apply: the result's `error` is
  `BUDGET_EXCEEDED` and the ledger row is `failed` with `gateway_budget_blocked`. A provider failure is the result's
  `error`, not an HTTP error. `same_request_hash` is `true` when the replayed span's request hash equals the
  source's, `false` when it differs, and `null` when the replayed span was not stored (nothing to compare).
- **The per-project monthly replay budget.** Replays spend at most `REPLAY_MONTHLY_BUDGET_USD` (default 5.00) per
  project per UTC month; `0` turns replay off with `409 NOT_CONFIGURED`, as do a missing gateway runtime and missing
  `CREDENTIALS_KEYS`. Each replay reserves its worst case (the body's text as input tokens, every allowed output
  token) under a per-project lock before the call, so concurrent replays cannot pass the limit together. A replay
  that does not fit sends nothing and is `409 REPLAY_BUDGET_EXCEEDED` with `spent_usd`, `reserved_usd`, `budget_usd`
  and `month_start` as extension members; the ledger keeps a `failed` / `budget_exceeded` row for it. A model with no
  price, or a price of zero (an override), is `422 REPLAY_MODEL_UNPRICED`: the budget could not count it. A call that
  breaks after it was sent is charged its estimate; a replay that stops sending its heartbeat for 10 minutes is failed
  by the reaper (`abandoned`) and charged its reservation. `GET …/playground/replays/budget` (`project:read`) answers
  `{monthly_budget_usd, spent_usd, reserved_usd, remaining_usd, month_start}`;
  `GET …/playground/replays?trace_id&span_id` lists the ledger newest first.
- **Statistics.** A boolean score (its config says boolean, or every value is a JSON boolean; 0 / 1 numbers under a
  boolean config count as boolean) gains `passed`, `ci_low` and `ci_high` in a run's totals: the Wilson 95 % score
  interval (z = 1.959964, no continuity correction), 4 places, half-even, clamped to `[0, 1]`. `n = 0` gives `null`,
  never `[0, 1]`; numeric and categorical scores carry `null`; totals stored before this change lack the keys and
  read as `null`. A comparison's `ScoreDeltaOut` gains `ci_a`, `ci_b` (boolean only) and `test`: the exact McNemar
  test on the items scored in both runs for a boolean score (`improved` = fail in A and pass in B, `regressed` = the
  reverse, concordant pairs `unchanged`), the paired sign test (ties dropped) for a numeric score, both an exact
  two-sided binomial capped at 1, `p_value` at 4 places, `significant` when `p < 0.05` decided on the exact value.
  `n = 0` (no item changed) is `p = 1.0000`, not significant. `test` is `null` for a categorical score and when fewer
  than 2 matched items carry the score. Alpha is not a setting. The eval gate still compares the mean with its
  threshold; the interval is reported beside it.
- **Usage counters.** `spanlight_feature_used_total{feature}` counts `review_selection` once per completed
  project-day selection, `review_item_completed` per completed item whose reason is not `manual`,
  `failure_category` per failure-category config created, `replay` per replay answered,
  `dataset_item_from_review` per dataset item `PATCH` whose `metadata` sets a `review` object (the dashboard sends it
  after copying a reviewed trace into a dataset), and `experiment_interval` per run read or comparison whose answer
  carries an interval or a test. `spanlight_review_selected_total{reason}` counts items queued by the policy;
  `spanlight_replay_runs_total{outcome}` (`done`, `failed`, `budget_exceeded`, `gateway_budget_blocked`, `abandoned`)
  and `spanlight_replay_cost_usd_total` count replays and their charge.
- **Annotate shortcuts.** On the annotate screen `R` opens the replay of the item's failing span and `D` saves the
  trace as a dataset item. The design said `S` for save; `S` was already Skip, so it stays Skip.
- **Audit.** `review_policy.create`, `review_policy.update`, `review_policy.delete`, `review_policy.run` (metadata
  `{day}`) and `replay.run` (metadata
  `{source_trace_id, source_span_id, credential_id, model, fidelity, cost_usd}`, never content). A replay the reaper settled first is still audited when its call returns.
- **New problem codes.** `409`: `QUEUE_IN_USE`, `ALREADY_SELECTED`, `REPLAY_BUDGET_EXCEEDED`. `422`:
  `QUEUE_LACKS_FAILURE_CATEGORY`, `NOTHING_SELECTED`, `DAY_NOT_COMPLETE`, `DAY_TOO_OLD`, `REPLAY_NOT_LLM`,
  `REPLAY_NO_PAYLOAD`, `REPLAY_PAYLOAD_TRUNCATED`, `REPLAY_PAYLOAD_REDACTED`, `REPLAY_UNSUPPORTED_INPUT`,
  `REPLAY_PROVIDER_MISMATCH`, `REPLAY_MODEL_UNPRICED`, `REPLAY_BODY_TOO_LARGE`. Run-level strings (not HTTP): a
  replay row's `error` `budget_exceeded`, `abandoned`, `gateway_budget_blocked` or the call's own error
  (`replay_failed`, or the provider's message); a result's `error` `BUDGET_EXCEEDED`; the job outcome
  `already_selected`.
- **Migrations.** `1000` adds `reason` and `reason_detail` to `annotation_queue_items` with the index
  `(queue_id, reason, status)`; `1001` adds `review_policies` and `review_selections` and the new audit actions;
  `1002` adds `replay_runs`; `1003` widens `jobs.outcome`. The three new tables are project-scoped with forced
  row-level security; the nightly listing of enabled policies is the only new read that bypasses it.
- **`POST …/datasets/{id}/items/from-traces` returns `item_ids`.** The answer gains `item_ids` (the ids of the items
  it created, in insertion order) next to the existing counts, so "Save as dataset item" from a review queue can write
  `metadata.review` on the new item with `PATCH …/items/{item_id}`. The change is additive.
- **Edit and replay.** A span refused as `REPLAY_PAYLOAD_REDACTED` or `REPLAY_PAYLOAD_TRUNCATED` can be replayed
  when the request carries `edited_body`: the edited body is checked again (size, markers, request shape, provider
  family) and the replay is always `modified`, never `exact`. Every other refusal stays a refusal with or without
  an edit.

## Agent span kind and trace compare (added 2026-10-19)

- **New `SpanKind` value `agent`.** OTLP `gen_ai.operation.name` `invoke_agent` and `create_agent`, OpenInference
  `AGENT` and Traceloop `agent` are `agent` (they were `chain`). `invoke_workflow`, `CHAIN`, `workflow` and `task`
  stay `chain`; Vercel AI SDK legacy `ai.*` operations stay `chain` (AI SDK 7 agents arrive through the GenAI
  convention). Native ingestion accepts `"kind": "agent"`. Spans stored earlier keep `chain`; there is no backfill.
  `agent` spans are not LLM calls: every metric that counts `llm` spans is unchanged. The recorded OTLP fixtures'
  expected kinds changed accordingly. The Python SDK's `SpanKind` does not list `agent` yet: older servers reject an
  unknown native kind, so the SDK adds it in a release that requires this server.
- **Migration `1006`** adds the enum value outside the migration's transaction (`ALTER TYPE span_kind ADD VALUE IF
  NOT EXISTS 'agent'`); no row is read or rewritten. Postgres cannot drop an enum value, so the downgrade sets
  `agent` spans back to `chain` and deletes the `agent` rows of `span_rollups_hourly` (the rollup job rewrites them),
  with the worker bypass; the value stays in the type. During a rolling deploy an older app instance fails to read an
  `agent` span until it is replaced.
- **`GET /api/v1/projects/{project_id}/traces/compare?a=&b=`** compares two traces of the project. Access is trace
  detail's (`project:read`; API keys with `traces:read`). If either trace is not in the project the answer is the
  same `404 NOT_FOUND` as trace detail, without saying which. The answer has both trace summaries, `totals` (B minus
  A: duration, tokens, span and error counts; `cost_usd` null when either trace has an unpriced call), `steps` and
  `truncated`.
- **Steps.** Spans pair by name and occurrence (the first span of a name in start order is occurrence 1), in trace
  A's order; a step only in B follows the last step before it that A also has. Each step has both sides (`a`, `b`,
  null when missing), the deltas B minus A (null unless both sides have the value) and `input_changed` /
  `output_changed`. Payloads are compared by an md5 of their JSONB text in the database and are not returned; the
  flags are null when a side is missing, a payload was not captured, or the payloads match but a span was truncated
  at ingest. Parallel spans of one name that start at the same instant are ordered by span id and may pair
  crosswise. At most 2,000 spans of each trace are compared (`truncated: true` when one has more); `totals` always
  cover the whole traces.

## Dataset reproducibility: run copies, locked datasets, repeated traces (added 2026-10-20)

- **Runs keep a copy of each item.** Every `experiment_items` row stores the `input`, `expected_output` and `metadata`
  of the dataset item exactly as the run read it (migration `1010`, columns `input`, `expected_output`,
  `item_metadata`), on error rows as well (`missing_variables`, `BUDGET_EXCEEDED`, `cancelled`, `internal_error`). A
  CHECK (`experiment_items_copy_check`) keeps the copy whole: `input` and `item_metadata` are both set, or all three
  are `NULL`; `expected_output` alone may be `NULL`. A JSON `null` input is stored as the JSONB value `null`, so a
  `NULL` input always means "no copy".
- **Run items.** `GET …/runs/{run_id}/items` (`ExperimentItemOut`) gains `input`, `expected_output` and
  `item_metadata`, all `null` on a row stored before this release; such rows are not filled from the live dataset,
  whose items may have changed since. It also gains `position`, the item's 1-based rank by dataset item id within
  that run, so deleting or adding dataset items never renumbers an old run.
- **A run scores a fixed item set.** When a run starts it takes the ids of the dataset's first `max_items` items in
  id order, in the same transaction that moves it to `running`, and then reads their content page by page by those
  ids. An item added during the run is not scored; an item deleted during the run is skipped; an item edited during
  the run is scored on the content its page read returned, and the copy records exactly that.
- **Locked datasets.** `POST /api/v1/projects/{project_id}/datasets/{dataset_id}/lock` and `…/unlock` answer
  `200` with `DatasetOut`, which gains `locked_at` (`null` when unlocked). Both need the new permission
  **`datasets:lock`** (class `write`: admins and owners; members and viewers get `403`, non-members `404`, and
  an admin's or owner's read-scoped personal access token gets `403 TOKEN_SCOPE`). Both are idempotent: locking a locked dataset keeps its first `locked_at` and
  writes no audit event, and unlocking an unlocked one changes nothing. A change is audited as `dataset.lock` or
  `dataset.unlock` with the dataset's name (migration `1011` adds the actions).
- **`409 DATASET_LOCKED`.** On a locked dataset, adding items (`POST …/items`), uploading a file
  (`POST …/items/upload`; the file is checked first, so a wrong type or an oversized file still gets its `415` or `413`), adding from traces
  (`POST …/items/from-traces`), editing an item (`PATCH …/items/{item_id}`), deleting an item and deleting the
  dataset answer `409 DATASET_LOCKED`, "This dataset is locked. An admin can unlock it." The check runs under the
  dataset's row lock, so a write either commits before the lock or is refused. Reading the dataset and its items,
  changing its description (`PATCH /datasets/{dataset_id}`), locking, unlocking and running experiments on it still
  work.
- **Repeated traces.** In `POST …/items/from-traces`, a trace whose chosen span is already an item of this dataset
  (the same `source_trace_id` and `source_span_id`) is not added and is listed in `rejected` with the reason
  `already in this dataset`. The same trace with another span is a different case and is added. `TraceAddedOut`
  gains `also_in: [{trace_id, datasets: [{id, name}]}]`, one entry per added trace that already has an item (from
  any span) in another dataset of the project; it is `[]` when there is none. Row-level security keeps the lookup
  inside the project. Items added as JSON or by upload carry no source trace and are not checked. Migration `1012`
  adds the partial index `dataset_items_source_trace_idx` that serves both lookups.
- **Compare.** `ItemDeltaOut` gains `input` and `expected_output` (run A's copy, else run B's, else `null`),
  `position` (run A's rank, else run B's) and `changed`: `true` when both rows have a copy and their `input` or
  `expected_output` differ (JSON equality), `false` when both match, `null` when the item is in one run only or either row was stored before this
  release. Item metadata is not compared, because evaluators never see it. A changed pair has `null` deltas and is
  left out of `improved`, `regressed`, `unchanged` and the paired test, since its two scores were measured against
  different references; `ComparisonOut.changed_items` counts such pairs. Each run's means, intervals, cost and
  latency still cover all of its items.

## Audit log hardening (added 2026-10-20)

- **Event fields.** `AuditEventOut` (list and CSV) gains `actor_type` (`user`, `token` for a personal access
  token, `system` for the app itself, `cli` for an admin command; `null` on events written before migration
  `1013`, not known), `actor_email` (the actor's email when the event was written, so it survives the user's
  deletion; for older events the API falls back to the live user's email), `credential_id` (the token used, when
  `actor_type` is `token`), `project_id` (set on events written by a project route), `outcome` (`success` or
  `failure`; every earlier event is a success), `reason` (a failure's code), `user_agent` and `request_id` (the
  request's `X-Request-ID`). The IP and user agent are recorded only when the actor is the one making the request;
  an event with no actor carries neither. The demo account's requests record no IP or user agent.
- **Filters.** `GET /orgs/{org_id}/audit` and its exports take `project_id`, `outcome` (`success`, `failure`)
  and `actor_type` (`user`, `token`, `system`, `cli`) too; any other value is `422`. The CSV
  columns are `id, created_at, action, actor_id, actor_email, actor_type, credential_id, project_id, target_type,
  target_id, outcome, reason, ip, user_agent, request_id, metadata`.
- **New actions.** `user.login` (`metadata.method`: `password`, `totp` or `oauth`; a wrong password for a known
  account or a wrong two-factor code is `outcome: failure` with `reason` `invalid_password` or `invalid_totp`; an
  unknown address belongs to no org and is only counted in `login_attempts`; the two-factor challenge step writes
  nothing), `user.logout`, `user.session_revoke` (one session: target `session`; every other session:
  `metadata.count`), `token.create` and `token.revoke` (target `token`, `metadata` name and scope; a repeated
  revoke writes nothing), `export.create` (target `export`, `metadata` the request body), `audit.export` (written
  before the file streams, `metadata` `{format, filters}` with the filters that were set) and `access.denied` (a
  member refused on POST, PUT, PATCH or DELETE, never in a demo org; `reason` is `forbidden` for a role without
  the permission, `two_factor_required` in an org that requires two-factor authentication, `token_scope` for a
  read-only personal access token; `metadata` permission, method and path; written in its own transaction, as the
  refused request's rolls back).
- **Hash chain (migration 1014).** Every event gets `seq` (1, 2, 3 … per org), `prev_hash` and `hash` (hex
  SHA-256 over the event's canonical JSON, `prev_hash` included), filled by a database trigger under a per-org
  advisory lock, so `seq` follows commit order. Events written before 1014 were chained by the migration as
  stored then. `actor_user_id` no longer has a foreign key (a cascade would rewrite a hashed column); the id and
  `actor_email` stay after the user is deleted. `GET /orgs/{org_id}/audit/integrity` (`audit:read`) →
  `{ok, checked, first_seq, head_seq, head_hash, first_broken_seq}`; the oldest stored event is trusted as the
  start, since retention removes older ones. CLI: `spanlight audit-verify [--org <slug>]`, exit `1` on a break.
- **Audit streaming (MIT, no license gate).** One HTTPS endpoint per org. `GET /orgs/{org_id}/audit/stream`
  (`audit:read`) → the stream or `null`; `PUT` `{url, enabled, password?, code?}` (`org:security`, owners) creates it, with
  `secret` returned once, or changes it; `POST …/stream/rotate-secret` returns a new `secret` once; `DELETE`
  removes it. PUT, rotate and DELETE are session-only and require account-owner proof; rotate and
  DELETE take a required JSON body `{password?, code?}`. Unknown fields are refused. Password/code
  values never reach the stream service, audit metadata or logs. PUT checks crypto configuration,
  then the webhook URL (including DNS), then proof; a bad URL spends no code. Rotate and DELETE
  check that a stream exists before proof. Any failure after proof keeps the second-factor code
  spent while rolling back the stream write. With email configured, each gated write queues a
  notice to the organization's verified owners except the actor in the same transaction. The
  notice names the actor, change and receiver host only, has no link, and explains how to respond
  to an unexpected change. A sole owner has no recipient. Change wording uses the state observed
  by the locked save: set up, URL changed, paused, resumed, secret rotated or removed.
  `POST …/stream/test` sends one `audit.test` event now → `{ok, error}` (10 an hour, `429`). Without a
  stream, rotate, delete and test answer `409 AUDIT_STREAM_NOT_SET_UP`; a URL the webhook rules refuse is
  `422 UNSAFE_URL`; no CREDENTIALS_KEYS is `409 NOT_CONFIGURED`. The worker job `deliver_audit_streams` (every
  minute) POSTs `{"events": [AuditEventOut…]}` in `seq` order, up to 500 per request and 20 requests per stream
  per run, signed like alert webhooks, `X-Spanlight-Event: audit.events`, `X-Spanlight-Delivery:
  <org id>:<first seq>-<last seq>`. `delivered_seq` moves only on a 2xx; a failure backs off 1, 2, 4 … minutes
  (at most an hour). A new stream starts after the newest event. The audit trail records the URL's host only,
  never its path or query. New actions: `audit_stream.create`, `.update`, `.delete`, `.rotate_secret`, `.test`.
- **JSON Lines export.** `GET /orgs/{org_id}/audit/export.jsonl` takes the same filters and limit as the CSV
  (`audit:read`, `422 EXPORT_TOO_LARGE` past 50 000) and streams `application/x-ndjson`, one `AuditEventOut`
  object per line, newest first, for log tools. Account-level events (sign-in,
  sign-out, sessions, tokens) are written to each non-demo org of the user, like `user.password_reset`.
- **Append-only.** A trigger refuses `UPDATE` and `DELETE` on `audit_events`, except a foreign-key cascade (an
  org's deletion deletes its log; a user's deletion nulls `actor_user_id`) and the retention purge.
  `ensure-app-role` revokes `UPDATE` on the table from the app role.
- **Retention.** `AUDIT_RETENTION_DAYS` (default 365, `0` keeps everything); the hourly retention job deletes
  older events in batches of 5,000.
- **Redaction.** Metadata keys naming a secret (`secret`, `password`, `token`, `api_key`, `authorization`,
  `cookie`, `hash`, `private_key`, as a whole word of the key) are stored as `[REDACTED]`, and string values go
  through the span payload redactor.
- Who may read the log is unchanged: `audit:read`, admins and owners.

## Security review fixes (added 2026-10-20)

- **Ingestion bounds.** `POST /v1/traces`, `/v1/otlp/traces` and `/v1/scores` count spans (or scores) before
  decoding any of them: over 1000 is `413 PAYLOAD_TOO_LARGE` straight after the JSON parse or the protobuf parse,
  before the depth check and the cleaning walk. A gzip or deflate body that inflates past 1 MiB and by more than
  100 times its compressed size is `413 PAYLOAD_TOO_LARGE` ("may inflate at most 100-fold"); real batches stay well
  under it (one long prompt repeated in every span is about 45:1). Parsing, validation, redaction and truncation
  run in a worker thread, off the event loop.
- **OTLP protobuf is counted from the wire.** `/v1/otlp/traces` walks a protobuf body's wire format before parsing
  it, so a body of millions of empty messages is refused before any is built. More than 1000 `ResourceSpans`,
  `ScopeSpans` or spans is `413 PAYLOAD_TOO_LARGE`. More than 300,000 messages in all (1000 spans with the OTel
  SDKs' default limit of 128 attributes, two messages each, is 256,000) or messages nested more than 100 deep
  (upb's own limit) is `400 INVALID_OTLP`. **Deviation:** a body with group-encoded fields (wire types 3 and 4,
  deprecated and never sent by OTLP exporters) is `400 INVALID_OTLP`; the protobuf runtime alone would keep them
  as unknown fields.
- **Demo account.** `POST /api/v1/orgs` and `POST /api/v1/invites/accept` answer `403 FORBIDDEN` for the shared
  demo user, like tokens and two-factor already did.
- **Two-factor setup needs the owner.** `POST /api/v1/auth/totp/setup` takes an optional body `{password}`. An
  account with a password must send its current one: missing or wrong is `422 INVALID_PASSWORD`; five failed proofs
  per 15 minutes per user, then `429 RATE_LIMITED`. An account without a password (GitHub or Google only) must
  have signed in within the last 10 minutes, else `403 REAUTH_REQUIRED`. `enable` needs a pending setup, so it is
  covered too. **Deviation:** the body was empty before.
- **Password reset revokes personal access tokens.** Completing a reset by email and the CLI `reset-password`
  revoke every personal access token of the user's that still works, and the `user.password_reset` event's
  `metadata.tokens_revoked` says how many.
- **API reference.** `/api/docs` (Swagger UI, whose script comes from jsDelivr) is served only when `API_DOCS`
  allows it; unset, it is on when `APP_BASE_URL` is http and off (404) when it is https. `/api/openapi.json` is
  always served. The Caddy policy for `/api/docs` allows scripts from `cdn.jsdelivr.net/npm/swagger-ui-dist@5/`
  only, no longer all of jsDelivr.
- **Gateway deadlines.** A streamed answer may run at most 600 seconds after its first chunk (the official OpenAI
  client's own default); past that the stream is cut and the span records `stream_error: the stream ran past 600
  s`. The request body must arrive within 30 seconds, else the provider envelope's `400` "Request body was not
  sent in time."
- **Exports.** A project may have at most 5 exports `queued` or `running`; another request is `409
  TOO_MANY_EXPORTS` until one finishes.
- **Audit streaming.** Each POST to a receiver, including `…/stream/test`, has a 15-second deadline for the whole
  exchange; a timeout counts as a failed delivery and backs off. Streams are served least recently delivered
  first, so one slow receiver cannot starve the others.

## UX Phase 1 trust fixes (added 2026-10-21)

- **Server capabilities on `/auth/me`.** `GET /api/v1/auth/me` adds `capabilities: {gateway_mode, credentials_configured,
  exports_configured}`, so the dashboard can say up front why a feature is off instead of waiting for a `409`.
  `gateway_mode` is `embedded`, `standalone` or `disabled` (already public on `/health/ready`);
  `credentials_configured` is true when `CREDENTIALS_KEYS` is set; `exports_configured` is true when the bucket and
  both object-storage keys are set. Booleans and the mode only, never a key, key id or bucket name. Personal access
  tokens see it too, since `/auth/me` is the one `/auth` route they may call.
- **Session turns.** `GET /api/v1/projects/{p}/sessions/{session_id}/turns` returns `Page[SessionTurnOut]`, one item
  per trace of the session: `trace` (the `GET /traces` item) and `spans`, at most 4 distinct spans in start order
  (the root, meaning no parent or a parent not stored; the first `llm` span with an input; the last `llm` span with
  an output; the earliest failed span, the one `error_message` comes from). Same read permission (API keys
  included), order (`started_at`, `trace_id` descending), cursor and `limit` (default 50, at most 200) as
  `GET /traces?session_id=`, plus `environment` (at most 64 characters, as on users and attribution). It takes no `from`/`to`: a session's traces are listed for as long
  as they are retained. Stored content shares one 8 MiB budget per page, spent in page order then start order; a span
  past it has its content withheld and flagged (`payload_omitted`, `attributes_omitted`; see "Bounded span content
  (S9)" below) and is read whole with `GET .../traces/{trace_id}/spans/{span_id}`. A
  session id the project does not have is an empty page, not a 404. The session id is a `:path` segment: a slash
  travels percent-encoded, and `.`, `..` or an id starting with `~` travels with one leading `~`, as on the users
  routes. The server picks the first `llm` span with any input, while the dashboard used to walk every `llm` span
  until one had user text, so a first call with no user message (system prompt only) now falls back to the last
  call's span or the root.
- **Judge reasoning on evaluator runs and experiment items.** Each item of `EvaluatorRunOut.scores` adds `comment`
  (the judge's reasoning as stored on the score; null when it gave none). `ExperimentItemOut` adds `score_comments:
  {score name: comment}`, read from the scores that the run's experiment evaluator runs wrote on the item's trace
  (newest per name; scores from online or test runs on the same trace are ignored). It is null when the item has
  no trace or no such comment. No new column: the comment was already stored on `scores`.
- **Evaluator errors in experiment run totals.** `TotalsOut` adds `evaluator_errors`: answered items whose scoring
  broke (`ExperimentItemOut.evaluator_error` set). `errors` still counts only failed calls, so the two never
  overlap. For totals stored before this field existed, every read (run, runs list, experiment `last_run`) counts
  it from the run's items.
- **Attribution freshness.** `AttributionOut` adds `computed_at` and `pending_traces`; `updated_within_minutes`
  stays. On the rollup source, `computed_at` is the latest recompute among the rollup rows read (the last refresh
  pass; null when no row was read, so the refresh has not run for the window yet). `pending_traces` counts the
  window's traces (and `environment`'s) that started after the latest recompute of their own UTC day's rows, every
  trace of a day without rows, capped at 10,000 for the whole window (the read stops there). Old days the refresh no longer recomputes were recomputed after
  they ended, so their traces are never pending. Both are null on the raw source, where nothing is pending. Traces
  carry no ingest time, so "after" is by trace start, the time the refresh assigns traces to days by: a trace that
  arrives late with an old start time is not counted as pending.
- **Attribution `unpriced_calls` leaves usage rollups out.** An unpriced `llm` span flagged `usage_rollup` (it
  repeats a descendant's usage) is no longer counted, as in the metrics and the Users list, so attribution and
  Overview agree. Rollup rows written before the change keep the old count until the refresh recomputes their day
  (yesterday and today every pass, the seven days before once a day); older days keep it, since the refresh never
  recomputes them.
- **Users by environment.** `GET /projects/{id}/users` and `…/users/{external_user_id}` take `environment` (at most
  64 characters, as on attribution). Given, every figure (the list, the detail's totals, its day series and its
  recent sessions) counts only that environment's traces; `environment=` names the empty environment, as on
  `/traces`. Without it every environment is summed, traces without an environment included, each counted once.
  `user_stats_daily` is kept per environment for this (migration 1015, which re-derives every stored day that still
  has traces). `computed_at` stays the latest recompute of the window, of any environment.
- **Users `pending_traces`.** `UserListOut` adds `pending_traces`, with the attribution rule: the window's user
  traces (and `environment`'s) that started after the latest recompute of their own UTC day's rows, every trace of
  a day without rows, capped at 10,000 for the whole window. 0 when nothing is pending; null only when the window has neither stats rows
  nor user traces. By trace start, like attribution: a trace that arrives late with an old start is not pending.

## UX Phase 3 (added 2026-10-21)

- **Trace list sorts and direction.** `GET /traces` takes `sort` = `started_at` (default), `duration`, `cost`,
  `tokens` or `retry_cost_usd`, and `order` = `desc` (default) or `asc`; any other value is `422`. `duration` is
  `ended_at - started_at`, `cost` is `cost_usd`, `tokens` is `input_tokens + output_tokens`. A value sort orders by
  its value in `order` with unknown (null) values last in both directions, then `started_at` and `trace_id` in the
  same direction; `started_at` with `order=asc` is oldest first. Keyset pagination as before: the value sorts use
  the three-part cursor (value, `started_at`, `trace_id`; the duration value in milliseconds), `started_at` the
  two-part one. `order` is not in the cursor, so the next request repeats it; a cursor from another value sort or
  direction is not rejected but pages meaninglessly. No index backs the value sorts: they read the window's traces
  and keep the top page, measured in [Performance](performance.md#trace-list-sorts-previews-and-histogram-ux-phase-3).
- **Trace list previews.** `GET /traces` takes `preview` (boolean, default `false`). With `preview=true` each item's
  `input_preview` and `output_preview` hold at most 200 characters of readable text (cut at a word boundary with
  "…"); otherwise both are `null`, as they are on trace detail, compare and session turns. Per field the source is
  the root span's own payload (no parent, or a parent not stored; the earliest such span), else the first llm span
  with an input or the last llm span with an output. Only the first 4000 characters of the payload's JSON text are
  read; for an input with `messages` (or a list of messages) that is the last message with `role: "user"`, when
  there is one. Complete JSON gives the last user message of `messages` (input) or the assistant text (OpenAI
  `choices[0].message.content`, Anthropic text blocks); else the first string among `text`, `content`, `output`,
  `answer`, `report`, `query`, `prompt`, `input`; else `key: value` pairs. A cut prefix has its JSON punctuation
  removed. Runs of 64+ base64 characters become `[binary]`. `null` when no payload was captured or nothing in it is
  readable; error traces still show their payload preview (the error line is `error_message`).
- **`request_hash` on spans.** `SpanOut` (trace detail, one span, session turns) carries the span's stored
  `request_hash`: 32 hex characters of the model and input, the key `retry_calls` groups calls by; `null` when the
  span had no input.
- **Export by trace ids.** `POST /exports` trace `filters` take `trace_ids`: 1 to 200 ids, each 1 to 64
  characters, matched lower-cased (`trace_id IN (...)`). `trace_ids` narrows the filtered set; the window still
  applies, as do the other filters, so a selected trace outside `from`/`to` is not exported. The ids are stored with
  the export's filters and returned in `filters`.
- **Trace histogram.** `GET /projects/{p}/traces/histogram` (`project:read`, API keys with `traces:read`) takes the
  window and exactly the filters of `GET /traces` (one shared definition, `q` included, with the same `422`s:
  `SEARCH_TOO_BROAD`, a score bound without `score_name`, `metadata_value` without `metadata_key`) and returns
  `{bucket, buckets: [{bucket_start, traces, errors}]}`. `bucket` is `hour` for a window of 48 hours or less, else
  `day`; `bucket_start` is the start of the UTC hour or day the trace started in, so the first bucket can start
  before `from`. Buckets without a trace are left out (an empty window is `buckets: []`), oldest first. `traces`
  counts what the list pages through for the same parameters; `errors` counts those with `error_count > 0`, as
  `status=error` does. In `openapi.json` the list's filter parameters now follow `sort`, `order`, `preview`,
  `limit`, `cursor`, `from` and `to`; the set of parameters and their meaning are unchanged.
- **Sessions list fields.** `GET /projects/{p}/sessions` items (`SessionListItemOut`) add `external_user_id` (the
  one user id the session's traces name; traces without a user id do not count against it; `null` with none or with
  two or more), `user_count` (distinct user ids), `input_tokens`, `output_tokens`, `duration_ms` (latest trace end
  minus earliest trace start), `last_trace_id` (the newest trace by start, ties by the larger `trace_id`: the first
  turn `GET /sessions/{id}/turns` returns; `null` only if the session's traces were deleted between the page's two
  statements) and `last_input_preview` (that trace's `input_preview` under the trace
  list's rules, only with `preview=true`, else `null`). Every figure covers the session's traces started in the
  window (and environment), as before. A user's `recent_sessions` keep the shorter `SessionSummaryOut`. The page adds
  `cost_p99_usd`: `percentile_cont(0.99)` of the window's (and environment's) session costs, sessions with an unknown
  cost left out, at 8 decimal places; `null` while fewer than 20 sessions have a cost. It ignores `q` and is
  computed on the first page only (no `cursor`); later pages return `null`, so a client keeps the first page's.
- **Sessions search and sorts.** `GET /sessions` takes `q` (1 to 256 characters, no NUL; else `422`): sessions
  whose id starts with it, ignoring case, with `%`, `_` and `\` matching themselves, or that have a trace of
  exactly that `external_user_id`. A matching session still sums all its traces in the window. `sort` = `last`
  (default; latest trace end), `cost`, `turns` (trace count), `errors` (error count sum) or `tokens` (input plus
  output), and `order` = `desc` (default) or `asc`. Ties go by `session_id` in the same direction; unknown costs
  come last in both directions. `last` keeps its `(last_at, session_id)` cursor; the value sorts use a
  `(value, session_id)` cursor, so a cursor of the other kind is `422`. `sort`, `order` and `q` are not in the
  cursor: the next request repeats them. No index backs the value sorts or the search; both group the window's
  session traces, as the list already did.
- **Tool calls per turn.** `GET /sessions/{id}/turns` items add `tool_calls`: the trace's spans of kind `tool`,
  every one of them (not only the ones in `spans`), read for the page in one grouped query.
- **Users search and direction.** `GET /projects/{p}/users` takes `q` (1 to 256 characters, no NUL; else `422`):
  the users whose `external_user_id` contains it, case-insensitively, with `%`, `_` and `\` matching themselves.
  It also takes `order` = `desc` (default) or `asc`, which flips the `sort` value's direction only: unknown values
  (a cost with no priced call) stay last and ties go by `external_user_id` ascending in both directions. `order`
  and `q` are not in the cursor, so the next request repeats them. No index backs the search; it filters the
  window's `user_stats_daily` rows the list already reads. `computed_at` and `pending_traces` ignore `q`: they
  describe the whole window.

## UX Phase 5 (added 2026-10-21)

- **Usage per version on the versions list.** `GET /projects/{p}/prompts/{name}/versions` takes `usage` (boolean,
  default `false`). With `usage=true` each item's `usage_7d` is the `VersionUsageOut` that
  `GET …/versions/{version}/usage` returns for it (same 7-day window, same rules: `cost_usd` and `p95_ms` null when
  unknown, usage rollups left out of cost, `has_unpriced` marks a lower bound), read for the whole page in one
  grouped query on the `(project_id, prompt_version_id, started_at)` index. A version with no calls in the window
  reads `traces: 0, llm_calls: 0, cost_usd: null, p95_ms: null, has_unpriced: false`. Without the flag nothing extra
  runs and `usage_7d` is null; it is also null on every other endpoint that returns a `VersionOut` (`GET /prompts/{name}`
  `latest`, `GET …/versions/{version}`, `GET /prompt-versions/{id}`, create), so null means "not requested", never
  "no usage".

## UX Phase 4 (added 2026-10-21)

- **Token mix.** `GET /projects/{p}/metrics/token-mix?from&to` (`project:read`, API keys with `traces:read`, the
  same ≤ 90-day window as `/metrics/timeseries`) returns `first_day`, `last_day`, `uncached_input_tokens`,
  `output_tokens`, `cache_read_tokens`, `cache_write_tokens` (5-minute plus 1-hour writes), `fee_usd` and `cost_usd`,
  summed from `cost_rollups_daily`. The window widens to every UTC day it touches: `first_day` is the date of `from`,
  `last_day` the date of the instant before `to`, so a window ending at midnight leaves that day out. Every figure
  is null when no rollup row falls in those days, never 0. There is no cost per token class (reasoning tokens are
  output tokens, priced at the output rate), and `cost_usd` and `fee_usd` sum the priced rows only.
- **Token mix ignores environment.** `cost_rollups_daily` has no environment column, so the route takes no
  `environment` and the mix is always for all environments; the dashboard's caption says so.
- **Unpriced models take `environment`.** `GET /projects/{p}/unpriced-models` accepts `environment` (at most 64
  characters; `environment=` names the empty environment), matched against the trace each span belongs to, as on
  the metrics routes.
- **Attribution series.** `GET /projects/{p}/attribution/series` takes the list's `from`, `to`, `group_by`, `key` and
  `environment` with the same rules (`project:read`, API keys with `traces:read`, ≤ 90 days, `key` only with
  `metadata`, `422 KEY_NOT_PROMOTED` over 24 hours on a key that is not promoted; the spec's table says 409, the list
  has always answered 422 and the series follows it), plus `value` (at most 512 characters). It returns `bucket`,
  `source`, `window` and `points` of `{bucket_start, cost_usd, unpriced_calls}`, from the list's own source: a
  window of 24 hours or less is read raw and bucketed by UTC hour of trace start (`bucket: "hour"`, the first point
  is the hour holding `from`), a longer one reads the daily rollup rows widened to whole UTC days (`bucket: "day"`).
  Every bucket of the window is present; one without traces reads `cost_usd: "0"`, one whose traces made calls and
  none was priced reads `null`. Without `value` the points are every trace of the window and add up to the list's
  `totals`; with `value` they are that group's (the `none` bucket cannot be asked for, and on the rollup path a
  value folded into `other` on a day is missing from that day, as from the list). At the $1,000,000 money cap the
  two can differ: each point is capped on its own bucket, so points under $1M each may add up to a figure while the
  list's group or `totals` cost for the whole window reads `null`.
- **Budget burn.** `GET /projects/{p}/budgets/{budget_id}/burn` (`project:read` like the budget itself, no API keys;
  another project's budget is 404) returns `period_start` and `resets_at` (as on the budget's `state`), `amount_usd`
  and `points` of `{day, spend_usd, cumulative_usd}`: one point per UTC day from `period_start` to now (at most 31;
  the first and the current day can be partial), each read as the budget's evaluation reads its spend (the budget's
  scope as the only filter, rollups before the split and raw spans after; a metadata, trace-name, user or gateway-key
  scope reads raw spans for the whole period). A day without spans reads `"0"`; one whose spans were all unpriced
  reads `spend_usd: null`. `cumulative_usd` is the running sum of the known days, null until the first known day.
  The spec's table lists only `cumulative_usd`; `spend_usd` is added so the table view can show each day.
- **Evidence spans.** `GET /projects/{p}/insights/{id}` adds `evidence_spans`: `{trace_id, span_id, name, status,
  model}` for each trace of `evidence.trace_ids`, in that order, read at request time (stored evidence is
  unchanged). Each is the span "Explain with Claude" quotes: the trace's first failed span, preferring llm spans,
  else its first llm span, else its first span (ties by `started_at`, then `span_id`). No payloads are returned. A
  trace with no stored span (retention deleted it, or it never arrived) is left out rather than returned with nulls,
  so the client compares against `evidence.trace_ids` to show it as no longer stored.
- **Gateway overview deltas and series.** `GET /projects/{p}/gateway/overview` adds `previous` (`requests`, `errors`,
  `error_rate`, `p95_overhead_ms`, `cache_hit_rate`, `fallbacks`, `rate_limited`: the totals statement re-run on the
  window of equal length right before, same environment), `rate_limited` (calls whose `rate_limit_kind` is set, the
  gateway's own refusals included) and `series` (`bucket: "5m"` for a window of 1 hour or less, else `"hour"`; points
  `{bucket_start, requests, errors}` aligned to the UTC clock (whole hours, or :00, :05, ...), so the first bucket may
  start before `from` and the last may run past `to`, and both can be partial; every bucket present, 0 when empty; at
  most 169). `p95_upstream_ms` is the p95 of `duration_ms` less the
  `spanlight.gateway.overhead_ms` attribute. The overhead is the gateway's own time only (elapsed less the provider
  attempts and deliberate waits), so the difference is the provider's time over every attempt plus retry backoff and
  Lab fault holds, and for a stream the whole body. The spec counts every span with an overhead attribute; calls
  without a provider attempt (`spanlight.gateway.attempts` 0: cache hits and rate-limit refusals) are left out too,
  since their difference is 0 and is not upstream time. `null` when no call qualifies.

## Unknown trace token totals (added 2026-10-24)

- **A trace's `input_tokens` and `output_tokens` are nullable.** Each is the sum of what the trace's calls reported
  (usage rollups left out), and `null` when none of them reported it (a failed call, say), never 0. This covers trace
  summaries and details, `GET /sessions` rows (`null` when no trace of the session reported it), the trace-compare
  `totals` delta (`null` when either trace's total is unknown) and trace exports (an empty CSV cell, a JSON `null`).
  Migration 1016 turns the stored zeros that stood for "no usage reported" into `null`. The `tokens` sort of the
  trace and session lists adds the two counts, takes the reported one alone when the other is unknown, and puts a
  trace with neither among the unknown values, last in both directions.
- **Aggregated token totals are nullable too (2026-11-04).** The same rule now holds wherever tokens are summed
  for display: a total is the sum of what the contributing calls reported (usage rollups left out), `null` when none
  of them reported it, never 0. A partial sum stays the partial sum; a call without usage is always counted in
  `unpriced_calls` already. Fields that became `null`-able: `models` items' `input_tokens` and `output_tokens`;
  `overview` `current`/`previous` `input_tokens` and `output_tokens` (before, `null` only when the source history was
  unavailable); `timeseries` `tokens` (an empty bucket is `null`, like its cost); release stats `input_tokens` and
  `output_tokens` (and so their compare deltas, `null` when either side is unknown); attribution rows, buckets and
  totals `input_tokens` and `output_tokens` (an empty cell in the attribution CSV export); the Users list `tokens`.
  A user-detail day or total with no LLM call keeps `tokens` 0, as its cost is 0. Migration 1043 makes the stored
  token columns of `span_rollups_hourly`, `attribution_rollups_daily` and `user_stats_daily` nullable and turns
  the stored zeros of hourly and per-user rows whose spans prove nothing was reported into `null`. Rows whose
  spans retention removed keep their stored value, and attribution days older than yesterday keep theirs until
  `spanlight attribution backfill` recomputes them. Not changed: alert rules and budgets keep reading an unknown
  token total as `0` (threshold math; the `tokens` metric was always `0` on an empty window), and the cost
  rollups behind the token mix keep their per-class sums.

## UX Phase 6 (added 2026-10-25)

### Agreement

- **Routes.** `GET /projects/{p}/evaluators/{e}/agreement` returns `AgreementOut` for one evaluator, and
  `GET /projects/{p}/evaluator-agreement` returns `{items}` of `AgreementSummaryOut` (`evaluator_id`, `score_name`,
  `status`, `pairs`, `kappa`, `flagged`) for every `llm_judge` evaluator of the project, ordered by name. Both need
  `project:read`; a non-member gets 404 and API keys are refused (`403 KEY_SCOPE`), like the other evaluator reads.
  An evaluator that is not in the path's project is 404 `NOT_FOUND`. The single-evaluator route answers for any
  evaluator kind (a heuristic's score is compared the same way); only the summary is limited to judges. Both are
  computed on read; nothing is stored.
- **Pairing.** A pair is one trace with a judge score and a human score under the evaluator's name. The judge side
  is the newest score (by `created_at`, then id) with `source = 'eval'` whose `evaluator_run_id` is a run of this
  evaluator, of any run source (`online`, `test` or `experiment`); the human side is the newest `source = 'human'`
  score with that name on the same trace. Span ids are ignored. API-key scores (`source = 'api'`) never count.
  Only runs started at or after the evaluator's `config_changed_at` count on the judge side (see "Hardening
  wave 1" below).
  Scores without a numeric `value` (categorical ones) are skipped before "newest" is chosen.
- **Cap.** The newest 2,000 pairs by human score time are used; `capped` is `true` when older pairs were left out.
- **Scales and bins.** Numeric scores are clamped to the score config's `[min_value, max_value]` and put in 5
  equal-width bins (`labels` such as `"0–0.2"`); κ is quadratic-weighted (`kappa_kind: "quadratic_weighted"`) and
  `pass_threshold` is the scale midpoint used for F1. Boolean scores use a 2×2 table (`labels` `["No", "Yes"]`),
  Cohen's κ (`kappa_kind: "cohen"`) and `pass_threshold: null`. Categorical scores, and a numeric config whose
  `min_value` equals its `max_value`, are `status: "unsupported"`.
- **A missing score config** (`data_type: null`) is scored as numeric over `[0, 1]`, since a judge's verdict is a
  number from 0 to 1.
- **`kappa_kind` is set even when `kappa` is `null`** (`not_enough_pairs`, `undefined`), so the dashboard can name the
  statistic it would show.
- **`flagged` is decided on κ rounded to 4 places** (`κ < 0.60`), so the value shown and the flag always agree.
- **Numbers.** `kappa`, `f1` and `pass_threshold` are JSON numbers with at most 4 decimals, like score values, and
  `null` when they cannot be computed, never 0. `matrix` is `int[][]`, rows the reviewer and columns the judge; it is
  `[]` when there are no pairs.

### Doctor sensitivity

- **Routes.** `GET /projects/{p}/detector-sensitivity` returns `{items}` for every registered check in catalogue order:
  `detector`, `tunable`, `level` (`high_recall`, `balanced` or `high_precision`; a check with no saved row is
  `high_recall`), `metric_label`, `gates` (`{balanced, high_precision}` as decimal strings, such as `"0.10"` or
  `"50000"`), `findings_30d` and `updated_at`. A fixed check (`provider_incident`, `unpriced_spend`,
  `truncated_stream_accepted`, `unsupported_parameter_retried`, `model_retiring`) has `tunable: false`, `metric_label: null` and
  `gates: null`; `updated_at` is `null` until the setting is first changed. `GET …/{detector}/preview` returns
  `{detector, windows: [{days: 7, high_recall, balanced, high_precision}, {days: 30, …}]}`. Both need `project:read`;
  API keys are refused (`403 KEY_SCOPE`). `PUT …/{detector}` with `{level}` (no other field: `422`) needs
  `insights:manage`, so owners and admins; members and viewers get `403`, a non-member `404`. It returns the item.
  A fixed or unknown check on the preview or the PUT is `404 DETECTOR_NOT_TUNABLE`.
- **Gates.** The values are the spec's §4.1 table (`app.insights.sensitivity.GATES`). The gate compares the metric
  the detector stored, which the detector has already rounded: a cost ratio of 9.95× stored as `10.0` passes High
  precision's `≥ 10`. A finding whose metric is missing or `null` passes at every level.
- **Counting.** `findings_30d` and the preview count this project's insights of the check with `last_seen_at` in
  the window, any status, one per insight row (not per detection). A row counts at a level when its strongest
  reading meets the gate: the larger of `peak_strength` and the strength of its stored evidence (rows from before
  `peak_strength` have only the evidence); a row with neither counts at every level. `peak_strength` is the
  strongest reading over the row's whole life, including before a resolve and reopen, so a finding that reopened
  weak still counts at a stricter level if it was once strong. `findings_30d` counts at the check's current level.
- **Changing a setting** applies from the next detector run. Open findings of the check that fall below the new
  setting are no longer detected and resolve through the existing quiet rule (24 hours without a detection), not at
  the next run. The change writes the audit event `insight.sensitivity_change` (target `detector_sensitivity`, the
  check's name) with metadata `{"from": <old level>, "to": <new level>}`, `from` being `high_recall` when there was no
  saved row, in the same transaction. Setting the level a check already has writes nothing, audits nothing and
  leaves `updated_at` as it was, so a repeated PUT is one event.

### Activation

- **Steps.** `GET /projects/{p}/activation` returns `ActivationOut` `{first_trace, session, budget, evaluation}`,
  four booleans, each an `EXISTS` over the project's rows read on request; nothing is stored. `first_trace` is a
  trace without the `spanlight:setup-test` tag (the setup page's test trace proves the pipeline, not the app);
  `session` is a trace with a `session_id`, tagged or not; `budget` is a budget of any scope, enabled or not;
  `evaluation` is a score with `source` `eval` or `human`. Scores sent with an API key (`source = 'api'`) do not
  count. It needs `project:read`; a non-member gets 404 and API keys are refused (`403 KEY_SCOPE`).
- **Dismissal.** `PUT /auth/me/activation-checklist` with `{dismissed: bool}` (an unknown field is ignored; a
  missing or non-boolean `dismissed` is `422`) answers `204` and writes only the caller's own
  `users.activation_checklist_dismissed_at`; there is no user id to send. It is per user, across every project.
  `MeOut.activation_checklist_dismissed` reads it back. `true` stamps the time once: dismissing again keeps the first
  time. `false` clears it. Nothing is audited: it is a display preference, not a change to any organization.
- **Who may call it.** A browser session (CSRF token and an allowed `Origin`, like every state-changing `/api`
  request) or a personal access token with the `write` scope. A `read` token is `403 TOKEN_SCOPE`, as on every
  write; API keys are `403 KEY_SCOPE`. The shared demo account is `403 FORBIDDEN` "The demo account can't hide the
  setup checklist.", since one visitor would hide it for every visitor. `GET /auth/me` and this PUT are the only
  `/auth` routes a token may call.

## Hardening wave 1 (added 2026-10-25)

### Gateway

- **Provider errors inside a stream.** A provider error event after a `200` (`event: error` on Messages, a chunk
  with an `error` object or `finish_reason: "error"` on chat completions, an `error` or `response.failed` event on
  Responses) makes the span an error with `status_message` `"<status> stream_error: the provider sent an error
  event (<type>: <message>)"`. A transport error or timeout that ended the same stream wins. The client still
  receives the provider's bytes unchanged. The error class comes from the existing message rules (Anthropic's
  `overloaded_error` is `provider_5xx`); `usage.unreported_reason` is `stream_error` when no final usage arrived.

### OTLP

- **`gen_ai` tool calls.** On `execute_tool` spans, `gen_ai.tool.call.arguments` becomes `input` and
  `gen_ai.tool.call.result` becomes `output`, parsed like `gen_ai.*.messages`, and only for a side the messages
  left empty. Both keys are consumed whenever present, on any span, so tool content never stays in `attributes`
  (ruling C-1) and goes through the payload rules (size cap, truncation, payload capture setting). Spans stored
  before this change are not rewritten.

### Insights

- **`model_retiring`.** A new insight kind. The retirement dates are a bundled, hand-maintained, current-only table
  (`app/pricing/retirements.py`), kept out of the immutable price snapshots. They are the providers' announced
  dates (Anthropic "Deprecated" rows, OpenAI shutdown dates), never Anthropic's "Not sooner than" dates. Matching:
  the span's provider is folded with `canonical_provider` and only the first-party `anthropic` and `openai` rows
  match (Bedrock and Google Cloud set their own schedules); the model matches with `matches_model` (exact, or a
  `-YYYYMMDD` / `-YYYY-MM-DD` suffix) and the longest pattern wins; a model ending in `-latest` matches only a row
  published under that exact name. Fault-injected spans and gateway cache hits are excluded, `min_samples` is 1,
  and the finding opens when `days_left <= 60`: `warning`, `critical` when `days_left <= 14` or the date has
  passed. Key `{provider}:{model_pattern}`; metrics `calls` and `days_left`. It is a fixed check for sensitivity
  (no gate).

### Agreement

- **Judge changes reset agreement.** Only runs started at or after the evaluator's `config_changed_at` count on the
  judge side. A change here means a change of the judge config's `model`, `prompt_version_id` or `temperature`,
  compared by value; a credential, `max_tokens`, `sampling_rate`, name, filter or `enabled` change does not count.
  `since` on `GET .../evaluators/{evaluator_id}/agreement` is that time, `null` when the config never changed.
  The project-wide summary applies the same rule but does not return `since`.

## Hardening wave 2 (added 2026-10-25)

### Budgets

- **Hard admission for gateway calls.** Before a gateway call is forwarded, every enabled `block` budget that matches
  it must hold the call's estimated cost E. The call is admitted when the budget's committed spend this period (the
  period's priced history, settled gateway charges and reservations in flight, each counted once; see "Admission
  history (2026-10-29)" under Budgets) plus E is at most `amount_usd` for every matching budget, else refused with
  `402 BUDGET_EXCEEDED` and no upstream call. The alert evaluator's measured spend is not part of this sum. E is the
  request's text (`messages`, `input`, `system`, `instructions`, `tools`; image, file and audio parts are not
  counted) at one token per three ASCII characters, plus the largest of `max_tokens`, `max_completion_tokens` and
  `max_output_tokens` times `n` as output (16,384 output tokens when none is set), priced for the requested
  `service_tier` at the dearest of the model asked for and the route's targets (each with its provider's tier
  factor), without data-residency or fast-mode factors; token counts are clamped to the largest count the price book
  prices. A model the price book cannot price gives no estimate, and a zero estimate (a $0 price override) reserves
  nothing: such a call is admitted, as before. A reservation is settled by the call's span write at the stored span's
  cost (nothing for a call never sent or refused with an HTTP error status; the estimate when the cost is otherwise
  unknown); it expires after 12 minutes (the 10-minute stream cap plus slack) and is then counted at its estimate
  until a late settle corrects it. A span the recorder cannot write is settled at once in its own transaction (at the
  estimate when the provider may have billed); a span dropped because the write backlog is full is counted by the
  reaper. The budget's period for a call is taken from the call's clock, so a call admitted at 23:59:59 settles into
  its own day. Changing a budget's scope or period discards its counted gateway spend; changing the amount keeps it.
  The `BUDGET_EXCEEDED` message of a refusal by the counter reads `Budget "<name>" would be exceeded: $X spent or in
  flight plus $Y for this call is over the $Z limit today|this month; a lower max_tokens lowers the reservation.`; a
  refusal by a firing state keeps the soft-limit wording, since spend sent from the SDK or over OTLP is measured once
  a minute and never stopped. In-process callers keep the project, model and user scopes only.

## Hardening wave 3 (added 2026-10-26)

### Contact-info redaction

- **`projects.redact_contact_info`** (boolean, default `false`) is returned by `GET` and `PATCH
  /api/v1/projects/{id}`, and `PATCH` accepts it with the same permission as `capture_payloads` (`project:write`,
  admins and owners); the change is recorded in the `project.update` audit event.
- **What it redacts.** When true, ingestion (native, OTLP and gateway-recorded spans) also replaces with
  `[REDACTED]`, in the span name, status message, attributes (keys included) and input and output: email addresses
  (a local part of 1 to 64 characters, `@`, then a dotted domain ending in a 2 to 24 letter TLD) and phone numbers
  (`+`, a non-zero digit, then digits and the separators space, `-`, `.`, `(` and `)`, with 10 to 15 digits in all).
  It applies to spans ingested after the change; stored spans are not rewritten. The trace name, trace metadata,
  `user_id`, `session_id` and tags are not covered. `request_hash` is still computed from the raw input. Redacted
  payloads are refused by replay (`REPLAY_PAYLOAD_REDACTED`), as for secrets.
- **Known misses and false positives.** National phone formats without `+` and digit runs longer than 15 are kept;
  SSH remotes such as `git@github.com` and other `+`-prefixed numbers of 10 to 15 digits are redacted.

### End-user erasure

- **Route.** `POST /api/v1/projects/{project_id}/users/erasures` takes `{"external_user_id": <1 to 256 characters, no
  NUL>}` in the body (ids may contain `/`) and answers `202 {"status": "queued", "requested_at": <timestamp>}`. `202`
  means queued, not done. Permission `project:delete` (admins and owners; a write permission, so read-only tokens
  cannot). Non-members get `404`; the demo project answers `403`; `Idempotency-Key` is honoured as on other POSTs (the
  idempotency store keeps an unsalted SHA-256 of the request body, raw id included, for 24 hours for
  completed outcomes; pending or ambiguous operation fingerprints remain until resolved).
- **The job.** `erase_end_user` runs in the worker's long-job slot (3 hour timeout, heartbeat every 20 seconds) and
  deletes in batches bounded by stored span count (about 5,000 spans, at most 1,000 traces), each batch one
  transaction bound to the project (row-level security applies, and every statement also names the project; no
  bypass), looping until a batch is empty. Spans go with their traces through the foreign key, in ingest's lock order.
- **Deleted**, in that project only: `traces` (spans cascade), `scores`, `annotation_queue_items`, `dataset_items`
  with `source_trace_id` in the user's traces (locked datasets included), the `experiment_items` over those items and
  the traces in their `trace_id`, `replay_runs` with the user's `source_trace_id` and their `result_trace_id` traces,
  `user_stats_daily`, `attribution_rollups_daily` rows with `group_kind = 'user'`, `alert_events` whose
  `payload.budget.scope` is `user` and `scope_id` the id, and the `user_id` key of `exports.filters`. **Set to NULL:**
  `evaluator_runs.error` for the user's traces and `insight_explanations.text` where the insight's
  `evidence.trace_ids` cites one.
- **Kept:** hourly and daily cost rollups (no user dimension; the last 48 hours are recomputed by the rollup jobs),
  user-scoped `budgets` (their count is reported as `user_budgets_remaining`), experiment run `totals`, traces of the
  user's sessions that carry no user id, the gateway cache (at most 24 hours), the job payload until finished jobs are
  cleaned up (7 days), backups until pruned. A user-stats or attribution refresh, or an evaluator run, that started
  before the erasure may write a row after it; a second request removes it.
- **Audit.** `end_user.erase_request` on every request, and `end_user.erase` when the job finishes (`outcome:
  success`, `metadata` = row counts per table plus `user_budgets_remaining`; counts accumulate across retries on the
  job row) or gives up after its last attempt (`outcome: failure`, `reason` = the error type, counts so far). Both have
  `target_type: end_user` and `target_id = hex(HMAC-SHA256(SECRET_KEY, "spanlight:end-user-erasure:v1\n<project_id>:
  <external_user_id>"))`; the raw id is never written to the audit log. Rotating `SECRET_KEY` changes the hash.
- **Duplicates.** The job's dedupe key is `erase:{project_id}:{hash}`, so a request while a job for the same user is
  queued or running creates no second job (the request is still audited). A request after the job finished or failed
  removes that job row and queues a new one. There is no status endpoint and no suppression list: send no new data
  for the id before requesting.

### Scheduled experiment runs

- **Route.** `PUT /api/v1/projects/{project_id}/experiments/{experiment_id}/schedule` takes `{"schedule": "weekly" |
  null}` and answers `200` with the experiment. It needs `experiments:run`, because a schedule spends money as a run
  does, and is audited as `experiment.schedule_change` even when the value did not change. The schedule is saved on
  any server; runs start only where `EXPERIMENT_SCHEDULES_ENABLED` is set. `ExperimentOut.schedule`;
  `ExperimentRunOut.trigger` is `manual` or `schedule`.
- **Jobs.** The daily `schedule_experiments` job enqueues one `run_scheduled_experiment` per scheduled experiment with
  the dedupe key `scheduled_experiment:{experiment_id}:{iso_year}-W{iso_week:02}` and one attempt, so an experiment
  gets at most one scheduled run per ISO week however many workers or passes there are. The child calls the same
  `start_run` a person does, with no user (`started_by` null, audit actor `system`). A manual run already queued or
  running makes the child end `done` / `skipped_run_in_progress`; the next week tries again. A run that cannot start
  fails with the same error codes as a manual run and opens no finding.
- **Comparison.** The baseline is the previous `done` run of the same experiment whose `target` is identical; without
  one nothing is compared. A score regressed when `regressed > improved` and its exact two-sided p-value is below
  0.05 / m, m being the number of scores with a test (Bonferroni), decided on the exact value, not the rounded one.
- **Finding.** A regression upserts one insight of kind `experiment_regression`, fingerprinted on the experiment id,
  severity `critical`, layer `provider`, certainty `measured`; `evidence.metrics` holds `experiment_id`, `run_a`,
  `run_b`, `scores_regressed` and per regressed score `<name>.test`, `<name>.improved`, `<name>.regressed`,
  `<name>.p_value`; `evidence.window` spans the baseline's start to the run's end. Opening it notifies the project's
  insight channels. A later scheduled run with no regression resolves an open or acknowledged one; a muted one keeps
  its mute. The detector engine never resolves this kind. It has no catalogue entry, so its `label` is the kind
  string, and it is not in the sensitivity settings.

## Hardening wave 4 (added 2026-10-26)

### Clustered intervals and tests (`cluster_key`)

- **Grouping.** `ExperimentConfig.cluster_key` (optional, 1 to 100 characters, set at create) names a dataset item
  metadata key. Items are grouped by that key's value (compared as JSON text) in the run's frozen copy; an item whose
  copy lacks the key, or a legacy row without a copy, is a cluster of its own. An unset key is not stored in the
  experiment's config. The standard error is CR0, `SE = sqrt(Σ_c (Σ_{i∈c}(s_i − s̄))²) / n` (Miller 2024, Eq. 4 and
  Eq. 8, with the CLT term over n, so all-singleton clusters give exactly `sqrt(p(1−p)/n)`).
- **Run totals.** Boolean scores gain `ci_clustered_low`, `ci_clustered_high` (`s̄ ± 1.959964·SE`, clamped to [0, 1],
  4 places) and `clusters`. They are null without a key, on totals stored before this change, and (the interval only)
  with fewer than two clusters. There is no other minimum cluster count; the count is shown.
- **Compare.** Each score with a `test` gains `clustered_test` when the experiment has a key: `kind: "clustered_z"`,
  `n`, `clusters`, `mean_difference`, `standard_error`, `z`, `p_value` and `significant`, on `d_i = b_i − a_i` over
  the unchanged matched pairs, clustered by run a's copy, two-sided p = `erfc(|z|/√2)`, alpha 0.05. `SE_d = 0` gives
  `z` and `p_value` null, never 0. With a key, `clustered_test` is the test of record; `test` (McNemar or sign) stays
  for reference.
- **Weekly regression.** With a key, a score regressed when its clustered `z < 0` and its p is below 0.05 / m.
  Without a key the exact rule is unchanged.

### `root_received` on trace summaries

- `TraceSummaryOut` (and so `TraceDetailOut`, `TraceCompareOut.a` / `.b` and `SessionTurnOut.trace`) has
  `root_received: bool | null`, read at query time: `true` when the trace has a stored span with `parent_span_id`
  null, `false` when every stored span has a parent. Spanlight never says a trace is "in progress": a `false` trace
  may still be running, or its root was sent to another backend, sampled out or lost, and Spanlight cannot tell
  which. Duration, tokens and cost cover the spans received. `null` only when the summary details could not be read
  for the trace (never `false` in that case). The trace list has no filter on it.

### First failing span

- **Completion `span_id`.** `POST .../annotation-queues/{queue_id}/items/{item_id}/complete` accepts an optional
  `span_id` on each score. On a trace-level item it must be a stored span of the item's trace; on a span-scoped item
  it may only be that item's span. Anything else is `422 SPAN_NOT_IN_TRACE` (errors name `scores.<score name>`) and
  nothing is written. A score without `span_id`, or with the item's own span, keeps the item's span as before.
- **`GET /review/failing-spans`.** Takes `from` / `to` (the shared window, default the last 24 hours), at most 30
  days (`422 WINDOW_TOO_LARGE`). Sessions and personal access tokens with `project:read`; not an API key, like the
  other review routes. Each trace that started in the window counts once, under its latest `failure_category` score
  with a string value (by `created_at`, then id, the release read's rule). `reviewed` counts those traces whether or
  not the label names a span. Groups keep labels that name a span and are not `none`, keyed by (span name, span kind,
  category); a label whose span is not stored groups under `span_name` / `span_kind` null rather than being dropped.
  `rate` is `count / reviewed` at 4 places with Wilson 95 % bounds. The largest 200 groups are returned, ordered by
  count, then name (nulls last), kind and category; `truncated` is true when more exist. Without any labels in the
  window the answer is `reviewed: 0` and an empty list (no 404).

### Budget burn forecast

- `BudgetBurnOut` gains `forecast_usd` (decimal string or `null`), `forecast_basis_days` (int) and
  `forecast_crosses_on` (UTC date or `null`). Method: the running total of known days plus the mean spend of the last 7
  complete UTC days before today (read in the same `metric_series` call; they may fall in the previous period) times
  `resets_at − now` in days, the rest of today included, rounded to 8 decimals. Days that ended before the project's
  `created_at` are no history and are left out; every later day counts, a $0 day included; `forecast_basis_days` is
  that count. `forecast_usd` is `null` for daily budgets, with fewer than 3 basis days, when any basis day is unknown,
  or while the period's total is unknown. It forecasts traced spend (what the budget measures), not reconciled spend,
  and is display only (no alert). `forecast_crosses_on` is the first UTC day the spend passes the amount (strictly
  greater, like the budget rule): the measured day if it already has, else the day the projection reaches it before
  `resets_at`, else `null`. The list endpoint is unchanged (no per-row metric read).
- UI (2026-11-04, G-024): the budget's "Show burn" panel shows the forecast under the legend
  ("Forecast $465 by Oct 31 · average of the last 7 days") and a dashed segment from today's spend to
  the forecast on the period's last day; the table view adds a "Forecast, <day>" row. When
  `forecast_crosses_on` is set the line reads "Passes $500 on <day>", or "Passed" when that day's
  measured spend to date is already over the amount, in the warning colour. A `null` forecast is "—"
  with the reason, never $0; a daily budget shows no forecast. This replaces "no projection" in spec
  ruling 11.

### Onboarding application identity (2026-10-29 readiness)

`GET /api/v1/projects/{project_id}/activation` adds nullable `first_trace_id` and
`first_trace_at`. They identify the earliest application trace, ordered by start
time and then trace ID, using the same project/RLS scope and exclusion of the
`spanlight:setup-test` tag as `first_trace`. No matching application trace yields
`false`, `null`, `null`. The existing onboarding endpoint still reports any
received trace, including setup traffic; it proves ingestion, not application
activation. The onboarding UI polls until `Activation.first_trace` is true and
uses that response's identity rather than selecting a trace by timestamp.

## Aggregate source coverage

Aggregate responses add `aggregate_status` (`complete`, `pending`, `unavailable`) and nullable
`oldest_pending_at`. There is no pending-correction consumer in the preservation release.
Unavailable means source history cannot be proven complete: retained numbers are snapshots;
missing numbers are null. The metrics/models, metrics/timeseries and provider error-timeseries
endpoints retain bare arrays and expose `Aggregate-Status` even on empty arrays. The optional
`Aggregate-Oldest-Pending-At` response header is absent when null. Clients must consume the
header instead of interpreting an empty array as a complete zero. OpenAPI documents both.

An absent named user detail still returns 404, preserving identity/erasure behavior; an unknown
project history must not create a new user identity. User lists expose unavailable metadata even
when empty. Existing-user details expose coverage and preserve null gaps in daily values.

### Dirty-hour shard reader semantics (2026-11-03)

Correction pending reads consider both `aggregate_dirty_hours` and `aggregate_dirty_shards`.
The correction contribution to `oldest_pending_at` is the minimum `first_marked_at` among rows
in the requested range whose current mask intersects the reader's consumers. Scheduled pending
work still contributes its own due time. Pending/complete status and source-loss precedence
are unchanged.

A row retained since Monday only for a disabled consumer does not age Wednesday's hourly work
unless the new mark lands on that same row. A different shard reports Wednesday; a same-shard
mark retains Monday. Both timestamps conservatively precede or equal the true pending start.
Discovery offers each project/hour pair once per pass, at its oldest runnable row's age. Backlog counts distinct pairs and uses the oldest retained row's age, including disabled-only and zero-mask rows.
Both ages may advance when older rows settle.
Release 1 still writes the old table; the sharded writer is disabled by a module constant.

## Terms acceptance, account deletion and profile editing (2026-11-01)

New routes under `/api/v1/auth`. Every write below needs a browser session: a personal access token gets
`403 SESSION_REQUIRED`, and the shared demo account gets `403 FORBIDDEN`. The one exception is confirming an
email change, which is anonymous like a password reset. Logs carry user ids, never addresses. Every change is
audited (`user.terms_accept`, `user.update`, `user.email_change`, `user.delete`) in each non-demo org the user
belongs to, with the user as actor and target; a user in no org leaves no event.

- **Terms are optional.** With `TERMS_VERSION` unset the server asks for no terms: signup needs nothing,
  `terms_current_version` is `null` and there is no gate.
- **`POST /signup`** takes `accept_terms`, a strict boolean: only JSON `true` counts as consent; `"true"`, `1`
  or `"yes"` are `422 VALIDATION_ERROR`. With `TERMS_VERSION` set and `accept_terms` not `true`, the answer is
  `422 TERMS_NOT_ACCEPTED`, checked after the signup IP throttle and before the account exists. The server stores
  its own `TERMS_VERSION` and the time; a version sent by the client is ignored.
- **`GET /me`** adds `terms_accepted_version` and `terms_current_version` (the setting), both nullable.
- **`GET /terms`** (anonymous) answers `{"version": str | null}` for the signed-out signup page.
- **`POST /terms/accept`** `{version}` answers `204`. `404 TERMS_NOT_CONFIGURED` when `TERMS_VERSION` is unset,
  `409 TERMS_VERSION_MISMATCH` unless `version` is the current one. Idempotent: accepting the same version again
  keeps the first timestamp and writes no second audit event. The demo check comes first.
- **`PATCH /me`** `{name}` (the signup `Name` rules) answers the `UserOut`. It audits only a real change.
- **Owner re-proof** for an email change and for deletion: the current `password`, or, for an account without
  one, a session signed in within the last 10 minutes. A wrong or missing password is `422 INVALID_PASSWORD`; a
  password-less account with an older session gets `403 REAUTH_REQUIRED`. When the account has two-factor
  authentication on, the request must also carry `code`: a TOTP code (spent, so it cannot be replayed) or an
  unused recovery code (spent). A missing code is `422 TOTP_CODE_REQUIRED`, a wrong one `422 INVALID_TOTP_CODE`;
  both are checked after the password. So a right password with a wrong code answers `INVALID_TOTP_CODE`,
  not `INVALID_PASSWORD`, which tells the caller the password was right. This is accepted: it is throttled,
  and sign-in and two-factor setup answer the same way. Each action keeps its own throttle of 5 failed proofs per user per 15 minutes
  (`429` with `Retry-After`); a refused password or code stays counted, while successful proofs do not count. A
  password-less account with two-factor authentication on is throttled the same way.
- **`POST /email/change`** `{new_email, password?, code?}` answers `202 {"status": "accepted"}`. Checks, in order:
  `503 EMAIL_NOT_CONFIGURED` without an email provider (the operator's state comes first), the demo refusal, the
  re-proof, a limit of 3 requests per user per hour (`429`), then `409 EMAIL_TAKEN` when any account has the
  address, the caller's own included. The limit runs before the taken check, so probing for addresses counts.
  It retires earlier unused change links, mails the new address a link (`/confirm-email-change#token=…`, valid
  1 hour) and the current address a notice without a link. Nothing changes until the link is opened.
- **`POST /email/change/confirm`** `{token}` (anonymous; Origin check, no CSRF) answers `204`. Unknown, used,
  expired and wrong-kind tokens get the same `404 NOT_FOUND` as a reset link. `409 EMAIL_TAKEN` if the address
  was taken meanwhile; the token stays unspent. On success it sets the address and `email_verified_at`, retires
  every unused emailed link of the user, ends all their sessions, revokes their personal access tokens and keeps
  their sign-in providers linked. The audit metadata says only that the email changed and how many tokens were
  revoked, never either address.
- **A password reset cancels a pending email change.** Resetting a password (the emailed reset or the CLI
  `reset-password`) retires the user's unused email-change links, so a change requested with a stolen password
  dies when the owner resets it. The notice to the old address says so.
- **Personal access tokens end with an email change (changed 2026-11-01).** Confirming the change also revokes
  every personal access token of the user, as a password reset does. The `user.email_change` audit metadata gains
  `tokens_revoked` (a count).
- **`DELETE /me`** `{password?, code?, confirm}` answers `204` and clears the session and CSRF cookies. `confirm` must be
  exactly `delete` (`422 CONFIRMATION_MISMATCH` otherwise, checked before the re-proof so a typo costs no
  password attempt). Then the re-proof. Then `409 SOLE_OWNER` while the caller is the only `owner` membership of
  any org; the body adds `orgs: [{id, slug, name}]`, ordered by name, and nothing is deleted. The owner rows of
  those orgs are locked, so two co-owners deleting at once cannot leave an org without an owner. Otherwise, in
  one transaction, it writes `user.delete` to each org (before the row goes, so `actor_email` is kept) and
  deletes the user. Sessions, personal access tokens, sign-in providers, recovery codes, memberships, emailed
  links and insight feedback go with the row; what the user made in a project (datasets, prompts, annotations
  and the like) stays, with its author set to `NULL`. Audit rows keep `actor_user_id` and `actor_email`, and the
  org's audit chain still verifies. Irreversible.

## Deleted spend counts against block budgets (2026-11-01)

Deleting a priced span of the current UTC month (retention, an end-user erasure, a trace deletion)
no longer makes every matching `block` budget refuse with `history is missing` for the rest of the
period. The deleted span's cost stays in `budget_deleted_spans` (ids, start time, cost, model and
gateway key only) and admission counts it with the stored spans, so a `402 BUDGET_EXCEEDED` after a
deletion carries the ordinary `would be exceeded` reason with the deleted spend included. A span
stored again, or one a reservation already charges, is counted once. User-, trace-name- and
metadata-scoped budgets count all deleted spend of the period, since the trace is gone; project
and gateway-key budgets count it by key, model budgets by model name. The ledger is pruned with
the budget counters after 62 days. `history is missing` is now answered only by projects migration
1031 marked for evidence of a deletion this month (short retention, an erasure or a retention change
in the audit log), until the next UTC period.

## Gateway admission by bytes and per-key share (2026-11-01)

The gateway's HTTP admission (`app.gateway.admission`) refuses a call before reading its body or
checking its key when any of three per-process limits is full, checked in this order:

- **Count:** `GATEWAY_MAX_IN_FLIGHT` calls in flight (default 512, was 8).
- **Bytes:** `GATEWAY_MAX_IN_FLIGHT_BYTES` of reserved request bodies (default 83,886,080, 80 MiB; at
  least `MAX_REQUEST_BYTES`, 10 MiB). A call with a `Transfer-Encoding` header reserves the full
  10 MiB whatever its `Content-Length` says. Otherwise a `GET`, `HEAD` or `OPTIONS` call reserves
  nothing, and any other call reserves its `Content-Length` when that is a plain number of at most
  10 MiB (`0` reserves nothing), else the full 10 MiB: a missing or malformed header, and a declared
  length over the cap (the handler still answers that one `413`).
- **Key:** `GATEWAY_MAX_IN_FLIGHT_PER_KEY` calls in flight with the same key (default 256). The key
  is read as authentication reads it (`Authorization: Bearer` with any case of `Bearer` and any
  surrounding whitespace, or `x-api-key`; the two headers carrying one key are one key) and kept only
  as its SHA-256. It is not checked here: a missing, blank or conflicting key falls back to the
  stripped raw header value, so every request sending the same invalid value shares one set of
  slots. A key's entry is dropped when its last call ends.

All three are held until the complete call ends, stream finalization included, and released once.
Finalization outlasts the client's last byte by tens of milliseconds, so the defaults leave room for
more calls in flight than there are clients: 200 looping streaming clients reached 256 in flight.
The refusal is unchanged: provider-shaped `503 SERVICE_UNAVAILABLE` with `Retry-After: 1` and the
request id (OpenAI type `server_error`, Anthropic type `overloaded_error`).
`spanlight_gateway_admission_rejections_total` gains a `reason` label: `count`, `bytes` or `key`.


## Security and legal hardening (2026-11-01)

The inline changes above (cookie names, login limits, the invite preview and link, email change revoking
tokens) are dated 2026-11-01 where they stand. The rest of this change:

- **Outbound address checks.** Link-local and cloud metadata addresses (`169.254.0.0/16`, `fe80::/10`,
  `fd00:ec2::254`, `100.100.100.200`, in IPv4, IPv6 and IPv4-embedded-in-IPv6 spellings) are refused for
  webhook URLs and gateway credential base URLs even when `WEBHOOK_ALLOW_PRIVATE_TARGETS` or
  `GATEWAY_ALLOW_INSECURE_BASE_URLS` opens private networks. The refusal is the existing `422 UNSAFE_URL` (or
  the base URL error) for that field.
- **Refused writes are audited at most ten times** per member per organization per 15 minutes
  (`access.denied`). The refusal itself is unchanged; only the audit rows past ten are skipped.
- **Judge verdicts come from a tool call.** Judge runs read the verdict only from the `record_verdict` tool
  call's arguments. OpenAI judges are forced to call it (`tool_choice` names the function). Anthropic judges send
  `tool_choice: auto` with a system sentence that asks for the tool, because Claude Opus 5.5, Sonnet 5.5 and
  Fable 5.1 reject a forced tool with a 400. A judge that answers without calling the tool fails the run with
  `verdict_unparseable`; there is no free-text fallback, so judged content cannot supply a score. An empty
  successful answer is `verdict_unparseable` too; `judge_no_answer` now means only a call that ended without a
  response. Text inside the judged `input`, `output` and `expected_output` has every `</` escaped as `<\/`, so it
  cannot close its data block; the judge sees `</div>` in judged text as `<\/div>`.
- **Dataset items are redacted on write.** `POST …/items`, `…/items/upload`, `…/items/from-traces` and
  `PATCH …/items/{id}` redact `input`, `expected_output` and `metadata` (values and object keys) with the ingest
  redactor and the project's `redact_contact_info`. The stored and returned values are the redacted ones;
  responses carry no count of redacted values. Values nested deeper than 64 levels are stored as `[MAX_DEPTH]`,
  as for spans. Items stored earlier are unchanged.
- **Weekly digest opt-out.**
  - `GET /api/v1/auth/me` adds `weekly_digest` (bool, self-only, on `MeOut` rather than `UserOut`): true unless
    the caller turned the digest off. A project's `weekly_digest_enabled` still applies on top.
  - `PATCH /api/v1/auth/me`: `name` is now optional and `weekly_digest` (bool) is accepted; a field left out is
    unchanged. `weekly_digest: false` turns the digest off for the caller in every project.
  - `POST /api/v1/email/unsubscribe` (new, anonymous) turns the weekly digest off for the user the token names.
    The token comes in the query (`?token=`, for RFC 8058 one-click; the form-encoded body
    `List-Unsubscribe=One-Click` is ignored) or in a JSON body `{"token": "…"}` (the `/unsubscribe` page). The
    query parameter is declared in the OpenAPI document (optional, unconstrained); the JSON body is read by the
    handler and does not appear there. Every token, valid, forged, malformed or missing, answers
    `200 {"status": "accepted"}`, and repeating a call changes nothing, so the route cannot tell anyone which
    tokens are real. Tokens are HMACs over the user id and never expire. The route is exempt from the Origin
    check (mail clients send none) and from CSRF (no session is read), and rate limited per client address (60 at
    once, then 1 per second; `429 RATE_LIMITED`).
  - Each digest carries `List-Unsubscribe` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click` headers and
    an unsubscribe link in its footer (token in the URL fragment).
- **Reserved organization slug.** `accessibility` joins the reserved slugs, so an organization named
  "Accessibility" gets `accessibility-<suffix>`.

## Readiness Stage C (2026-11-02)

### Bounded span content (S9)

Effective from the release that carries this entry.

- **Budget.** `GET /api/v1/projects/{project_id}/traces/{trace_id}` and
  `GET /api/v1/projects/{project_id}/sessions/{session_id}/turns` spend one 8 MiB budget of stored content per
  response: per span, `coalesce(payload_bytes, 64 KiB) + octet_length(attributes::text)`, summed in start order
  (session turns: page order, then start order, one budget per page). A span at the exact boundary is inline; one
  span always fits. From the first span past the budget on, `attributes` is `{}` with `attributes_omitted: true`, and
  `input` and `output` are null with `payload_omitted: true` only when a stored non-null value was withheld (a span
  whose input and output are both stored null keeps `payload_omitted: false`: they are known to be absent).
- **Selector.** `span_content=bounded` (optional, on both routes) says the caller handles both flags. Without it, a
  response that would set `attributes_omitted` on any span is refused with `422 SPAN_CONTENT_TOO_LARGE` ("This
  response requires bounded span content. Reload the dashboard, or update the API request to include
  span_content=bounded and handle payload_omitted and attributes_omitted."), with no `Retry-After`. Any other value
  is `422 VALIDATION_ERROR`. Unqualified reads whose content fits keep complete attributes and every existing field
  meaning. This is a narrow resource-limit exception to ADR 0005, recorded there: a payload-heavy read without the
  selector that used to succeed with omitted payloads can now be refused.
- **One span whole.** `GET …/traces/{trace_id}/spans/{span_id}` returns complete attributes and payloads, with both
  flags false.
- **`retry_eligible`.** Every `SpanOut` (the three span routes) carries `retry_eligible: bool`: an `llm` span with a
  request hash, whose `spanlight.cache` is not the exact string `"hit"`, without a `spanlight.fault.scenario` key
  (any value), and not a usage rollup. It is the `traces.retry_calls` predicate, read from the stored attributes even
  when they are omitted from the response. The dashboard groups retries by it, so a new dashboard against an older
  api during a deploy shows no retry groups until the api is upgraded.
- **OpenAPI.** The `span_content` query parameter (enum `bounded`) with its `422` description on both routes;
  `SpanOut` adds `attributes_omitted` (default false) and the required `retry_eligible`.

### Retention

Retention is eventually complete, not complete per run. Each hourly run serves a bounded number of (cleanup class,
project) batches chosen by a durable per-class cursor (`retention_progress`, migration 1035), so a project's expired
data goes one batch per visit; `retention_applied` logs `incomplete: true` while more remains. The worker extends its
job lease once per round of 14 opportunities, not before every opportunity.

### Restore reconciliation

- `POST …/alert-channels/{channel_id}/deliveries/{delivery_id}/retry` answers the existing `409 NOT_RETRYABLE` for a
  `failed` row whose `last_error` starts with `recovery:` (a delivery quarantined by `spanlight restore-reconcile`).
  The public route never clears that marker.
- Jobs reconciled after a restore are `done` with `outcome` null and `last_error = recovery:<id>:<disposition>`,
  because the outcome CHECK lists only worker outcomes.

### Aggregate coverage

- `spanlight activate-aggregate-coverage --fresh-install --skip-if-projects-exist` exits 0 without changes when any
  project exists; without the new flag the refusal on a nonempty inventory is unchanged. With `--fresh-install` it
  checks for projects before taking any lock.
- The dashboard renders `aggregate_status: unavailable` as "Retained snapshot" when the response carries stored
  figures and "Source history unavailable" when it carries none, with unknown counts as "—"; `complete` and
  `pending` responses keep their freshness line.

### Ingestion

Since a batch's identity advisory locks are taken in one statement, one `statement_timeout` bounds the waits for all
of a batch's identity locks together, not each lock's wait separately.

## Per-project ingest caps (2026-11-02)

Effective from the release that carries this entry (migration 1039).

- **`429 INGEST_QUOTA_EXCEEDED`** on `POST /v1/traces` and `POST /v1/otlp/traces`: a daily quota of the project
  (spans, or decompressed request body bytes, per UTC day) is used up. `Retry-After` is the whole seconds to the next
  UTC midnight (at least 1). Extension members: `quota` (`spans_per_day` | `bytes_per_day`), `limit`, `used` and
  `resets_at` (RFC 3339, UTC). The request is refused whole. The batch that crosses a quota is admitted: refusal is
  on `used >= limit`, never on `used + n > limit`. A request whose every `(trace_id, span_id)` is already stored is
  admitted only if the pipeline inserts no spans and changes no stored span or trace content (a retry after a lost acknowledgement).
- **Rewrites and usage.** A batch that inserts spans or changes span or trace content counts its whole decompressed body toward daily bytes, but only inserted spans toward daily spans; a replay that inserts spans or changes span or trace content at the cap is refused whole and rolled back, counted once as refused, with its rate tokens still spent.
- **`429 RATE_LIMITED`** on the two routes now has two details: `Ingestion rate limit exceeded for this key.`
  (requests per key, unchanged) and `Ingestion rate limit exceeded for this project.` (spans per second per
  project; `Retry-After` is whole seconds, rounded up).
- **OTLP.** Both refusals are the same `application/problem+json` body for JSON and protobuf clients; there is no
  `partialSuccess`.
- **Empty batches** (`spans: []`) are not subject to the project span-rate or daily-quota caps. Spans the gateway records are never capped or
  counted.
- **`GET /api/v1/projects/{project_id}/ingest-quota?from&to`** (project read: a session, or an API key with
  `traces:read`, which gets `404` for another project): `limits.{spans_per_second,spans_per_day,bytes_per_day}`,
  each `{value: int | null, source: "project" | "default"}` (`null` is no cap); `today {day, spans, bytes,
  resets_at}`; `rejected_days [{day, spans, rate_spans}]`, ascending over the window (hours that overlap the window
  count whole, as on the completeness route). Counts are clamped to 2^53 − 1.
- **Refused, not lost.** Refused spans are counted per hour in `telemetry_losses_hourly` with the reasons
  `quota_rate`, `quota_spans` and `quota_bytes`. A client that retried is counted once per refusal and may have
  stored the spans later, so the count can overstate what is missing and the completeness ratio stays a lower bound.
  The dashboard says "refused", never "lost".

## Per-project ingest concurrency (2026-11-03)

- **`429 RATE_LIMITED`** on `POST /v1/traces` and `POST /v1/otlp/traces` also has the detail
  `Too many concurrent ingest requests for this project.` with `Retry-After: 1`. Both routes and all
  keys belonging to the project share `INGEST_MAX_IN_FLIGHT_PER_PROJECT` slots per process (default 8,
  minimum 1). Replicas multiply the limit. JSON and protobuf clients receive `application/problem+json`.
- **Order:** global admission → key authentication, scope and per-key request bucket → project concurrency
  slot → body read and parse → daily quota and replay probe → project span bucket → pipeline and commit.
  The slot is released exactly once on completion, error or disconnect. Empty batches and replays also
  require a slot because the body has not yet been read.
- **Counting:** each concurrency refusal increments
  `spanlight_rate_limit_rejections_total{scope="ingest_project_concurrency"}`. It adds no
  `telemetry_losses_hourly` row: the span count is unknown before the body is read. Gateway-recorded spans,
  scores and prompt reads do not take these slots. The global `API_MAX_IN_FLIGHT` cap retains its `503`.

## Stage E speed (2026-11-02)

No new route or field; two new refusals (the `413` compression-ratio refusal and `503 BUDGET_BUSY`, below). These
are the behaviours a caller or operator can observe.

- **Gateway key context is cached.** A gateway call reuses its key's context (project, route, provider credential,
  Integration Lab profile, and the project's `capture_payloads` and `redact_contact_info`) for `API_KEY_CACHE_TTL_SECONDS` (10 s by default),
  like project API keys. A gateway key revoked or edited, or a route, credential, profile, capture or redaction
  setting changed, applies from the next call on the api process that made the change, and within that TTL on other api
  processes and on a standalone gateway. In particular, after `capture_payloads` is turned off another api process
  may still store payloads for up to the TTL, and after `redact_contact_info` is turned on it may still store
  unredacted email addresses and phone numbers in gateway spans for up to the TTL. `0` reads them on every call. The built-in price book is reused for up
  to 60 s per process; an organization's price overrides are read on every batch and call.
- **A cache hit is answered before the budget guard.** A firing or fully reserved `block` budget still serves cache
  hits for stored answers and refuses misses (the budgets spec is silent on the cache; a hit costs no provider
  spend). A hit holds no reservation and settles nothing; its span keeps `cost_usd = 0`, zero usage,
  `spanlight.cache = hit` and `spanlight.cache.original_usage`. `gateway_cache.hit_count` is no longer written and
  stays 0.
- **Compressed gateway bodies.** A `Content-Encoding: gzip` or `deflate` body is limited to 10 MB decompressed and,
  past 1 MiB, to a 100:1 inflation ratio (ingestion's limit). A body over the ratio is `413` with
  `spanlight_code: PAYLOAD_TOO_LARGE` and the message "A compressed request body may inflate at most 100-fold.", in
  the provider's error envelope.
- **Budget admissions share the budget row; busy edits answer `503 BUDGET_BUSY`.** The gateway's budget guard holds the
  budget `FOR SHARE` (it held `FOR NO KEY UPDATE`), so admissions against one budget no longer wait for each other on
  the budget row; they queue only on the period's counter row. An edit's `FOR NO KEY UPDATE` still excludes admissions,
  waits for those in flight, and new admissions do not queue behind it. `PATCH` and
  `DELETE /api/v1/projects/{project_id}/budgets/{budget_id}` run with a 2 s `lock_timeout` and up to three tries; only a
  lock timeout is retried (a statement timeout answers the usual `503 SERVICE_UNAVAILABLE`). When the last try times
  out the answer is `503` with `code: BUDGET_BUSY` and `Retry-After: 5`, and the old budget stays in force.
  `spanlight_budget_busy_total{outcome="retried"|"refused"}` counts the tries and the log event is `budget_busy`.
- **Detector runs.** `detector_runs.truncated` means the newest 50,000 spans of a kind were read: llm spans over 24
  hours, tool spans over the last hour. Each project runs in its own `run_detectors_project` job; a job from a pass
  older than 15 minutes is skipped and writes no run rows.
- **Experiment compare.** An item counts as edited between two runs when the stored JSON of its two copies differs
  (compared by SHA-256 in Postgres), so numbers that differ only in formatting (`1.0` and `1.00`) count as an edit.
  Copies written by Spanlight itself always use one form, so this arises only for rows written outside the API.

## Provider-aware Playground, Replay, Judge and Doctor (2026-11-18)

- Playground sends Gemini configurations to Generate Content and xAI configurations to Responses.
  Their results expose visible answer text and report cost only when the usage can be priced.
- Replay derives the recorded surface before checking the selected credential. Native Gemini
  reports `surface: generate_content` and `provider_kind: gemini`, with the span's model supplied
  when absent from the stored body. The budget caps output and candidates. A surface mismatch,
  unbounded request option or unpriced model returns its `REPLAY_*` refusal before reserving spend.
- Judge creation and execution accept Anthropic, OpenAI and bounded Gemini models. Gemini verdicts
  require the exact `record_verdict` function call, with a numeric score from 0 to 1 and string
  reasoning. Gemini `MAX_TOKENS` fails with `judge_truncated`.
- Experiments send Gemini targets to native Generate Content and xAI targets to Responses.
  Gemini and expanded-provider experiments reserve using the provider's verified spend ceiling before
  dispatch. The run accounts for the reservation when a call's actual cost is unknown.
- Doctor uses the organization's oldest matching credential for `EXPLAIN_PROVIDER` (default
  `anthropic`) and prices `EXPLAIN_MODEL` under that provider. A missing cost bound returns
  `409 EXPLAIN_MODEL_UNPRICED` before any provider call.

## Live dashboard stream (2026-11-04)

`GET /api/v1/projects/{project_id}/live` is new: a `text/event-stream` that tells an open dashboard
tab when its project has new data, so the tab refetches instead of polling.

- **Session cookie only.** It is guarded by `require(project:read)`, so a non-member gets `404
  NOT_FOUND` as on every project route. Any bearer, an API key or a personal access token, gets
  `403 LIVE_SESSION_ONLY` whatever the project: the stream is for the dashboard, not for
  integrations. Not `KEY_SCOPE` or `SESSION_REQUIRED`, so a script sees one code for the route.
- **Events.** `retry: 3000` first; then `event: changed` with `data: {"seq": n}`, a counter of
  this stream starting at 1. The data never carries the change marker: its generation is a
  platform-wide sequence and would leak ingest volume. `event: heartbeat` with `data: {}` every 20 s
  keeps proxies from closing an idle stream; it is an event, not a comment, because `EventSource`
  hides comments and the dashboard treats two missed heartbeats as a stalled stream. Events are coalesced to at most one per project per
  second. Responses carry `Cache-Control: no-store` and `X-Accel-Buffering: no`.
- **Limits.** A session holds at most 3 streams; a fourth closes the oldest, which ends with a
  terminal `event: evicted` and `data: {}` (2026-11-07) so the client closes its `EventSource`
  and polls instead of reconnecting, which would evict the next tab in turn. A process holds at
  most `LIVE_MAX_STREAMS` (default 2000); past it the request is `503 LIVE_BUSY` with
  `Retry-After: 30`. Open streams do not count against `API_MAX_IN_FLIGHT`.
- **Ending.** Every 60 s the stream re-runs the session lookup and the membership check; sign-out,
  an expired session or a removed membership ends it, and the reconnect gets `401` or `404`. A
  failed re-check ends it too. Streams end at the shutdown signal.
- **Off.** With `LIVE_UPDATES_ENABLED=false` the route answers `404 NOT_FOUND` after the
  authorization check.

- **Users list reads the raw tail; `live`.** `GET /projects/{id}/users` merges, in the same
  statement, the stored per-user days with the window's user traces that started after their own
  UTC day's latest recompute (any time for a day without rows) and less than 24 hours ago
  (`RAW_TAIL_MAX`). The tail is aggregated exactly as `refresh_user_stats` does (same columns,
  unpriced calls and unknown tokens), so the sort, the keyset and the totals equal a recompute:
  a user whose only calls are unpriced reads `cost_usd: null`, and one with priced and unpriced
  calls keeps the lower bound, as after a recompute. `pending_traces` now counts only the
  traces older than the cap. The tail is left out when aggregate coverage is unavailable
  (`pending_traces` is then null, as before). `UserListOut.live` is true when the tail was merged
  and nothing is pending. The user detail merges the same tail for that user, so a user the list
  shows always opens, and carries the same `live`. Known limit of both: a late span of a trace
  that started before the recompute is in neither the stored day nor the tail until the next pass
  (`aggregate_status: pending`). `live` ignores that status, because every new trace after a
  recompute also sets it, and an active project would then never read live.
  A trace whose `started_at` lies after the recompute time (stamped up to 10 minutes in the
  future, or ingested while a refresh waited on a lock) can be in both the stored day and the
  tail, so it counts twice until the next recompute.
- **Cached answers may be up to 2 s old.** While a project is watched live, the answers of the five
  routes a live tab refetches (overview, timeseries, models, health, users) are cached per api
  process for 2 s, keyed on the request and the project's change marker. A cached answer never
  survives new data seen by that process, but with several api replicas a refetch can reach
  another replica and get its earlier entry, up to 2 s old.
- **`GET /projects/{id}/onboarding` may enqueue jobs.** Within one hour of the project's first
  trace, the read queues the first-traces page fill (the hourly and daily cost rollups, and the
  user stats and attribution refreshes when enabled) once, deduplicated per project and job kind.
  Later reads, and projects whose first trace is older, enqueue nothing.
