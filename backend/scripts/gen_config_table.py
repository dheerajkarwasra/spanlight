"""Render the `Settings` fields as the configuration reference of the documentation site.

Run from `backend/` after adding, removing or changing a setting:

    uv run python scripts/gen_config_table.py            # rewrite the table
    uv run python scripts/gen_config_table.py --check    # exit 1 if the page is out of date

The tables are written into `docs-site/src/content/docs/configuration.md` between the
`BEGIN GENERATED SETTINGS` and `END GENERATED SETTINGS` markers; everything outside them is
written by hand. Names, types and defaults come from `app.config.Settings`. The prose cannot, so
`DESCRIPTIONS` holds one sentence per setting, and the script refuses to run while a setting has
none (or a description names a setting that no longer exists): a new setting cannot ship
undocumented. Defaults of secrets are never printed.
"""

import argparse
import re
import sys
import types
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin
from urllib.parse import urlsplit, urlunsplit

from pydantic import SecretStr
from pydantic.fields import FieldInfo

from app.config import Settings

PAGE_PATH = (
    Path(__file__).resolve().parents[2]
    / "docs-site"
    / "src"
    / "content"
    / "docs"
    / "configuration.md"
)
BEGIN_MARKER = "<!-- BEGIN GENERATED SETTINGS: written by backend/scripts/gen_config_table.py -->"
END_MARKER = "<!-- END GENERATED SETTINGS -->"
UPDATE_COMMAND = "cd backend && uv run python scripts/gen_config_table.py"

# Each group is a heading on the page; its settings appear in this order.
GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "Core",
        "The settings every deployment needs to look at.",
        (
            "database_url",
            "app_base_url",
            "allowed_origins",
            "secret_key",
            "credentials_keys",
            "terms_version",
        ),
    ),
    (
        "Email",
        "Email is optional. It is on when `EMAIL_PROVIDER` is `resend` or `smtp` (with what it "
        "needs), or `console` with `EMAIL_CONSOLE_FILE` set. Features that depend on email, such "
        "as address verification and password reset, stay off without it.",
        (
            "email_provider",
            "email_from",
            "resend_api_key",
            "smtp_host",
            "smtp_port",
            "smtp_username",
            "smtp_password",
            "smtp_starttls",
            "email_console_file",
        ),
    ),
    (
        "Sign in with GitHub and Google",
        "A provider is on exactly when both of its values are set. Setting only one of a pair "
        "stops the application at startup.",
        (
            "oauth_github_client_id",
            "oauth_github_client_secret",
            "oauth_google_client_id",
            "oauth_google_client_secret",
        ),
    ),
    (
        "Object storage",
        "Trace exports need an S3-compatible store. It is on when the bucket and "
        "both keys are set; setting only some of them stops the application at startup. A "
        "request that needs storage while it is off answers `409 NOT_CONFIGURED`.",
        (
            "s3_bucket",
            "s3_access_key",
            "s3_secret_key",
            "s3_region",
            "s3_endpoint",
            "s3_public_endpoint",
            "s3_force_path_style",
        ),
    ),
    (
        "Backups",
        "The nightly backup job runs when `BACKUPS_ENABLED` is true, explicit backup storage "
        "is configured and "
        "`BACKUP_DATABASE_URL` is set. Otherwise it ends as `skipped_not_configured`.",
        (
            "backups_enabled",
            "backup_database_url",
            "backup_s3_bucket",
            "backup_s3_access_key",
            "backup_s3_secret_key",
            "backup_s3_endpoint",
            "backup_s3_region",
            "backup_s3_force_path_style",
            "backup_s3_sse",
        ),
    ),
    (
        "Worker and health",
        "",
        (
            "worker_required",
            "worker_metrics_port",
            "shutdown_timeout_seconds",
            "shutdown_work_seconds",
            "shutdown_flush_seconds",
            "shutdown_close_seconds",
        ),
    ),
    (
        "Demo workspace",
        "The live demo is fed by real model calls under a monthly budget. It is on by default "
        "exactly when `ANTHROPIC_API_KEY` is set.",
        ("anthropic_api_key", "demo_enabled", "demo_monthly_budget_usd"),
    ),
    (
        "LLM gateway",
        "The gateway serves `/gw/v1/*` for OpenAI- and Anthropic-compatible clients. Provider "
        "credentials are sealed with `CREDENTIALS_KEYS`; without it, saving a credential answers "
        "`409 NOT_CONFIGURED`.",
        (
            "gateway_mode",
            "gateway_max_in_flight",
            "gateway_max_in_flight_bytes",
            "gateway_max_in_flight_per_key",
            "gateway_preauth_rps_per_key",
            "gateway_preauth_burst_per_key",
            "gateway_allow_insecure_base_urls",
            "gateway_org_rpm_ceiling",
            "gateway_stream_case_capture_enabled",
            "gateway_record_concurrency",
            "gateway_record_backlog",
            "gateway_record_backlog_mb",
            "recorder_pool_size",
            "recorder_pool_timeout_seconds",
        ),
    ),
    (
        "Alerts",
        "Alert rules notify channels: email recipients, a Slack incoming webhook, a signed HTTP "
        "webhook or a PagerDuty service. Slack, webhook and PagerDuty channels keep their secret "
        "sealed with `CREDENTIALS_KEYS`; without it, saving one answers `409 NOT_CONFIGURED`. "
        "Email channels send through the email provider above.",
        (
            "alerts_evaluation_enabled",
            "weekly_digest_enabled",
            "webhook_allow_private_targets",
            "alert_email_any_recipient",
            "pagerduty_events_url",
        ),
    ),
    (
        "Doctor",
        "Detectors read each project's recent spans every 15 minutes and turn what they find "
        'into insights with a cause and a fix. "Explain with AI" sends an insight\'s '
        "evidence to the configured provider through the organization's own gateway credential. "
        "The organization's monthly budget caps this spend.",
        (
            "detectors_enabled",
            "provider_status_polling_enabled",
            "explain_provider",
            "explain_model",
            "explain_monthly_budget_usd",
            "aggregate_repair_enabled",
            "user_stats_enabled",
        ),
    ),
    (
        "Evaluations",
        "Evaluators score traces: heuristics run locally, LLM judges call a model through one "
        "of the organization's provider credentials under each evaluator's monthly budget, and "
        "webhooks ask your own service. Online evaluation samples recent spans every minute; "
        "experiments run a dataset through a prompt and score every item.",
        (
            "evals_enabled",
            "eval_sampler_max_runs_per_cycle",
            "experiment_max_items",
            "experiment_schedules_enabled",
        ),
    ),
    (
        "Review loop",
        "Every UTC day a project's review policy fills its review queue with the traces worth "
        "reading, each with its reason. A replay sends a stored LLM request again through one of "
        "the organization's provider credentials, sealed with `CREDENTIALS_KEYS`; without it "
        "replay answers `409 NOT_CONFIGURED`.",
        ("review_selection_enabled", "replay_monthly_budget_usd"),
    ),
    (
        "Billing sources",
        "A billing source connects a provider's cost report (an Anthropic or OpenAI admin key, "
        "or a CSV upload) so the reconciliation page can compare what the provider billed with "
        "what Spanlight priced. Admin keys are sealed with `CREDENTIALS_KEYS`; without it an "
        "API-kind source cannot be created or rotated (`409 NOT_CONFIGURED`). CSV sources work "
        "without it.",
        ("billing_sources_enabled",),
    ),
    (
        "Audit log",
        "Every organization keeps an append-only log of who changed what, sign-ins and refused "
        "changes included. Admins and owners read it under Settings, Audit log.",
        ("audit_retention_days",),
    ),
    (
        "Attribution",
        "The attribution view groups spend and usage by trace metadata, trace name, end user or "
        "release. Windows of 24 hours or less read the traces live; longer windows read daily "
        "rollups that the refresh job rebuilds every 15 minutes.",
        ("attribution_enabled",),
    ),
    (
        "Live dashboards",
        "Open dashboard tabs hold a server-sent event stream and refetch when their project gets "
        "new data. Each api process checks the change markers of watched projects once a second, "
        "in one query, and runs no query while no tab is open. Tabs fall back to polling when "
        "the stream is off or refused.",
        ("live_updates_enabled", "live_max_streams", "live_cache_entries"),
    ),
    (
        "API request limits",
        "A request that would otherwise wait on a busy database fails fast with `503` and "
        "`Retry-After` instead of queueing behind slow work. The worker, exports and deleting an "
        "organization or project are not subject to the statement limit.",
        (
            "api_pool_timeout_seconds",
            "api_statement_timeout_seconds",
            "api_max_in_flight",
            "api_key_cache_ttl_seconds",
        ),
    ),
    (
        "Ingest caps",
        "What one project may send through `POST /v1/traces` and `POST /v1/otlp/traces`, on top "
        "of the per-key request limit. Over a cap the request is `429` with `Retry-After`. "
        "Concurrency refusals happen before the body is read, so their span count is unknown "
        "and they are not counted as telemetry losses. Span-rate and daily-quota refusals are "
        "counted and shown to the project (the completeness card and the notices on Overview "
        "and Traces). `0` disables only the span-rate and daily-quota caps. One project's own "
        "span-rate and daily-quota caps: "
        "`spanlight set-ingest-caps <project-id> --spans-per-day N` (and `--bytes-per-day`, "
        "`--spans-per-second`; `default` clears one). The gateway's own spans are governed by "
        "the gateway key limits instead. See the "
        "[ingestion spike runbook](/docs/runbooks/ingestion-spike/#per-project-caps).",
        (
            "ingest_max_in_flight_per_project",
            "ingest_spans_per_second",
            "ingest_spans_per_day",
            "ingest_bytes_per_day",
        ),
    ),
    (
        "Connection pools",
        "Idempotency keys and rate limiting each use a small pool of their own, so they cannot "
        "starve the main one. Change these only after reading the "
        "[scaling runbook](/docs/runbooks/scale/).",
        (
            "idempotency_pool_size",
            "idempotency_pool_timeout_seconds",
            "rate_limit_pool_size",
            "rate_limit_pool_timeout_seconds",
            "rate_limit_lock_timeout_ms",
            "rate_limit_statement_timeout_ms",
        ),
    ),
    (
        "Monitoring and logging",
        "",
        (
            "metrics_token",
            "api_docs",
            "sentry_dsn",
            "otel_exporter_otlp_endpoint",
            "otel_service_name",
            "log_level",
            "log_json",
        ),
    ),
    (
        "Enterprise edition",
        "Code under `ee/` directories is licensed separately from the MIT core and runs only "
        "with a license key. Without one the application runs as the community edition, which "
        "is complete on its own. `spanlight license-status` shows what a key grants.",
        ("ee_license_key",),
    ),
)

DESCRIPTIONS: dict[str, str] = {
    "database_url": (
        "SQLAlchemy URL the application connects to. The role must not be a superuser and must "
        "not have `BYPASSRLS`, or row-level security is silently skipped. The Compose file "
        "builds it from `APP_DB_PASSWORD`."
    ),
    "app_base_url": (
        "The public URL the dashboard is served from. It is the allowed `Origin` for "
        "state-changing requests and the base of the links in emails and OAuth callbacks. An "
        "`https` URL turns on `Secure` cookies with `__Host-` names. An `https` URL, or any host "
        "other than `localhost`, `127.0.0.1` or `[::1]`, requires a real `SECRET_KEY`."
    ),
    "allowed_origins": (
        "Extra origins allowed to make state-changing requests, comma-separated. Leave empty "
        "unless another site must call the API from a browser."
    ),
    "secret_key": (
        "HMAC key for CSRF tokens and for the short-lived signed state of two-factor and "
        "GitHub or Google sign-in. Required when `APP_BASE_URL` uses `https` or is not local: "
        "the application refuses to start with the built-in development value. It must be at "
        "least 32 characters unless `APP_BASE_URL` is `localhost`, `127.0.0.1` or `[::1]`. "
        "Generate a long random string. Rotating it does not sign anyone out."
    ),
    "credentials_keys": (
        "Master keys that encrypt stored secrets such as two-factor seeds and gateway provider "
        "credentials, as `<key_id>:<base64 of 32 bytes>`, comma-separated. The first entry "
        "encrypts new data; keep older entries so existing data stays readable. Unset leaves "
        "two-factor authentication and the gateway's provider credentials unavailable. The worker "
        "needs the same value as the API. Without it the worker cannot open any stored secret: "
        "experiment runs and LLM judge evaluators fail with `credentials_not_configured`, webhook "
        "evaluators fail with `webhook_secret_unreadable`, Slack, webhook and PagerDuty alerts are "
        "not delivered, and demo traffic is skipped. The worker logs a "
        "`worker_credentials_keys_missing` warning at start-up. Back the value up: a lost key "
        "cannot be recovered."
    ),
    "terms_version": (
        "The version of the hosted terms of service that users must accept, for example "
        "`2026-11-01`. Set, signup asks for acceptance and signed-in users are asked to accept "
        "when the version changes. Leave it unset on a self-hosted instance: no terms are asked "
        "for anywhere."
    ),
    "ee_license_key": (
        "An enterprise license key, `spl_lic_...`. Unset runs the community edition. A key that "
        "does not verify stops the application at startup; an expired key turns the features it "
        "granted off, and requests for them answer `403 EE_LICENSE_REQUIRED`. Set the same value "
        "on the API and the worker. Verified offline: nothing is sent anywhere."
    ),
    "email_provider": (
        "How email is sent. `resend` needs `RESEND_API_KEY` and `EMAIL_FROM`; `smtp` needs "
        "`SMTP_HOST` and `EMAIL_FROM`. `console` only logs the recipient and subject."
    ),
    "email_from": (
        "Sender address, for example `Spanlight <noreply@example.com>`. Required for `resend` "
        "and `smtp`."
    ),
    "resend_api_key": "API key of the Resend account. Required for `resend`.",
    "smtp_host": "SMTP server host name. Required for `smtp`.",
    "smtp_port": "SMTP server port. `465` uses implicit TLS (SMTPS); any other port uses STARTTLS.",
    "smtp_username": "SMTP user name. Optional.",
    "smtp_password": "SMTP password. Optional.",
    "smtp_starttls": (
        "Upgrade the SMTP connection with STARTTLS. Turn it off only for a trusted local relay: "
        "mail and password then travel in clear text."
    ),
    "email_console_file": (
        "With the `console` provider, also append each message to this file as one JSON line. "
        "For development and tests: it counts as email being configured."
    ),
    "oauth_github_client_id": (
        "Client ID of a GitHub OAuth app. Callback URL: "
        "`<APP_BASE_URL>/api/v1/auth/oauth/github/callback`."
    ),
    "oauth_github_client_secret": "Client secret of the GitHub OAuth app.",
    "oauth_google_client_id": (
        "Client ID of a Google OAuth client. Callback URL: "
        "`<APP_BASE_URL>/api/v1/auth/oauth/google/callback`."
    ),
    "oauth_google_client_secret": "Client secret of the Google OAuth client.",
    "s3_bucket": "Bucket for trace exports. Keep it private and encrypted at rest.",
    "s3_access_key": "Access key ID for the bucket.",
    "s3_secret_key": "Secret access key for the bucket.",
    "s3_region": "Region of the bucket. AWS buckets need it, for example `eu-west-1`.",
    "s3_endpoint": "Endpoint URL of a non-AWS service such as MinIO or Cloudflare R2.",
    "s3_public_endpoint": (
        "The address browsers reach the store at, when that differs from `S3_ENDPOINT` (for "
        "example `http://minio:9000` inside Docker and `http://localhost:9000` outside). "
        "Download links are signed against it."
    ),
    "s3_force_path_style": (
        "Address buckets as `<endpoint>/<bucket>` instead of `<bucket>.<endpoint>`. MinIO and "
        "most self-hosted services need this."
    ),
    "backup_s3_bucket": "Independent private backup bucket; never falls back to S3_BUCKET.",
    "backup_s3_access_key": "Backup principal access key; routine workers need Put/Abort only.",
    "backup_s3_secret_key": (
        "Backup principal secret; supply independent recovery or retention keys only to operators."
    ),
    "backup_s3_endpoint": "Independent S3-compatible backup endpoint; unset uses AWS.",
    "backup_s3_region": "Independent backup signing region; defaults to us-east-1.",
    "backup_s3_force_path_style": "Use path-style addressing for backup storage (MinIO).",
    "backup_s3_sse": (
        "Server-side encryption requested on backup uploads; blank sends none (MinIO without KMS)."
    ),
    "backups_enabled": "Set to `false` to turn the nightly backup off.",
    "backup_database_url": (
        "Connection URL `pg_dump` uses. It must use a superuser or a role with `BYPASSRLS`, "
        "never the application role: the tenant tables force row-level security and a dump "
        "fails without bypassing it."
    ),
    "shutdown_timeout_seconds": (
        "Total first-signal shutdown envelope; later signals never reset it. External stop "
        "grace must exceed it (75s requested by default). Unjoined database users retain "
        "their pools past expiry until external hard stop; accounting remains incomplete."
    ),
    "shutdown_work_seconds": (
        "Work allowance before cancellation. With defaults, producer joins end at 52.5s, "
        "writes at 53.75s and cancellation joins at 55s. Must leave room for joins and both "
        "reserves."
    ),
    "shutdown_flush_seconds": (
        "Final loss-flush reserve before resource close (default 55-58s). Failed or "
        "uncertain writes remain incomplete."
    ),
    "shutdown_close_seconds": (
        "Resource-close reserve at the end of the original deadline (default 58-60s); "
        "tracing uses only remaining time."
    ),
    "worker_required": (
        "`/health/ready` answers `503` when no worker has reported in the last 120 seconds. "
        "Set to `false` only for a deployment that deliberately runs the API without a worker; "
        "notifications and exports only move while a worker runs."
    ),
    "worker_metrics_port": (
        "Port on which the worker serves `/metrics`, with the same `METRICS_TOKEN` rule as the "
        "API. Unset leaves the listener off, and then the worker's job, outbox, notification "
        "and rollup metrics are not exposed."
    ),
    "anthropic_api_key": "Anthropic API key for the demo workspace's live model calls.",
    "demo_enabled": (
        "Force the demo workspace on or off. Unset means on exactly when `ANTHROPIC_API_KEY` is "
        "set."
    ),
    "demo_monthly_budget_usd": (
        "Month-to-date spending limit for the demo's model calls, in US dollars. The demo job "
        "checks it before every run (two provider calls)."
    ),
    "gateway_mode": (
        "Where the gateway runs. `embedded` serves it from the API process, `standalone` leaves "
        "it to a separate `python -m app.gateway` process (point `GATEWAY_UPSTREAM` at it) and "
        "`disabled` turns it off. In the last two the API answers `/gw/*` with `404`."
    ),
    "gateway_max_in_flight": (
        "Most concurrent HTTP gateway requests per process in embedded or standalone mode. "
        "Excess requests get provider-shaped 503 with Retry-After before body/authentication. "
        "A slot lasts through stream cleanup. Dashboard/health capacity is independent; internal "
        "playground and worker calls are outside this cap. Replicas/processes multiply capacity "
        "and memory; `GATEWAY_MAX_IN_FLIGHT_BYTES` is what bounds memory."
    ),
    "gateway_max_in_flight_bytes": (
        "Most declared request-body bytes of in-flight gateway requests per process (80 MiB, at "
        "least 10 MiB). A request reserves its `Content-Length`, or the full 10 MiB request cap "
        "when the body is chunked or undeclared; `GET`, `HEAD` and `OPTIONS` reserve nothing. One "
        "that does not fit gets the same 503."
    ),
    "gateway_max_in_flight_per_key": (
        "Most in-flight gateway requests per process with the same gateway key, read as "
        "authentication reads it from `Authorization` or `x-api-key`, so one caller cannot take "
        "every slot. Excess requests get the same 503."
    ),
    "gateway_preauth_rps_per_key": (
        "Pre-auth per-key or per-IP token bucket refill rate (requests per second) applied before "
        "database authentication to shed flood traffic with `429 RATE_LIMITED`. `0` disables it."
    ),
    "gateway_preauth_burst_per_key": (
        "Maximum burst size allowed by the pre-auth per-key or per-IP flood-shedding token bucket."
    ),
    "gateway_allow_insecure_base_urls": (
        "Allow provider credentials to use `http://` base URLs and private, loopback or "
        "link-local addresses, for a local model server. Off, a base URL must be `https://` and "
        "resolve only to public addresses. Keep it off on a shared deployment."
    ),
    "gateway_org_rpm_ceiling": (
        "Requests per minute one organization may send through the gateway, across all its "
        "keys, checked before each key's own limits. Unset means no ceiling. Set it on a shared "
        "deployment so one organization cannot crowd out the others."
    ),
    "gateway_stream_case_capture_enabled": (
        "Observe outgoing single-choice Chat Completions streams for a clean HTTP end before "
        "a finish reason or `[DONE]`. Eligible gateway spans get a versioned list of frame "
        "shapes. The case contains no customer text. Limits per stream are 64 frames and 64 KiB."
    ),
    "gateway_record_concurrency": (
        "Most gateway spans written to the database at once. Spans are written after the answer "
        "has been sent, and each write holds a connection of the pool requests use (10, with 10 "
        "more on overflow), so keep it at or below 10: more writers than that let a burst of span "
        "writes take the connections gateway calls need."
    ),
    "gateway_record_backlog": (
        "Most gateway spans waiting or being written, a failed write waiting to be retried "
        "included. Each holds its input and output already cut to 1 MiB; the memory a waiting "
        "span takes in the process is larger than its stored JSON, so size the backlog by what "
        "the api can spare. Past it a span is dropped and counted in "
        "`spanlight_gateway_record_failures_total` and in `gateway_spans_lost` on "
        "`/health/ready`; the call itself is never affected."
    ),
    "gateway_record_backlog_mb": (
        "Most megabytes (MiB) of payloads the waiting gateway spans may hold together, counted "
        "as their input and output stored JSON. A span that would pass it is dropped and counted "
        "like one past `GATEWAY_RECORD_BACKLOG`, unless it is the only one waiting. With "
        "ordinary payloads the span count binds first; this bounds a backlog of large ones."
    ),
    "recorder_pool_size": (
        "Dedicated PostgreSQL connection pool size used by the gateway's background span recorder "
        "so telemetry write bursts cannot starve foreground API or gateway calls."
    ),
    "recorder_pool_timeout_seconds": (
        "Seconds a background gateway span write waits for a connection from the dedicated "
        "recorder pool before failing and retrying."
    ),
    "alerts_evaluation_enabled": (
        "Schedule the alert evaluation job, which checks every enabled rule once a minute. Off, "
        "no alert fires."
    ),
    "weekly_digest_enabled": "Schedule the weekly digest email sent on Monday mornings.",
    "webhook_allow_private_targets": (
        "Allow webhook channels to use `http://` URLs and private, loopback or link-local "
        "addresses, for a receiver inside your network. Off, a webhook URL must be `https://` and "
        "resolve only to public addresses. Keep it off on a shared deployment."
    ),
    "alert_email_any_recipient": (
        "Allow email channels to send to any address. Off, every recipient must be a member of "
        "the organization with a verified email. Keep it off on a shared deployment."
    ),
    "pagerduty_events_url": "Where PagerDuty channels send events (Events API v2).",
    "detectors_enabled": (
        "Schedule the detector job, which looks for problems in every project with traffic "
        "every 15 minutes. Off, no new insights appear."
    ),
    "provider_status_polling_enabled": (
        "Poll the public status feeds for Anthropic, OpenAI, Google, Mistral and Groq every "
        "5 minutes. Provider Health and the Doctor use these incidents. The feed URLs are "
        "fixed. Set to false to turn off polling on an air-gapped instance."
    ),
    "explain_provider": (
        "Gateway credential kind for explanations. Uses the oldest matching credential."
    ),
    "explain_model": (
        "Model used by the configured provider. Its cost must be bounded under that provider, "
        "or explanations answer `409 EXPLAIN_MODEL_UNPRICED`."
    ),
    "explain_monthly_budget_usd": (
        "Most an organization may spend on explanations per UTC month, in US dollars. `0` turns "
        "explanations off (`409 NOT_CONFIGURED`)."
    ),
    "user_stats_enabled": (
        "Schedule the refresh of per-user daily statistics behind the Users page. Off, the page "
        "stops updating."
    ),
    "aggregate_repair_enabled": (
        "Consume durable correction markers every five minutes. Capture and pending metadata "
        "remain active when off; affected materialized observations and alerts remain pending. "
        "Enable after the aggregate repair cutover procedure and verify relevant backlog "
        "convergence."
    ),
    "evals_enabled": (
        "Schedule online evaluation, which samples recent spans for every enabled evaluator "
        "once a minute. Off, evaluators run only inside experiments and test runs."
    ),
    "eval_sampler_max_runs_per_cycle": (
        "Most evaluation runs one evaluator gets per one-minute sampling cycle. Spans past it "
        "are not sampled in that cycle. An LLM judge whose monthly budget is used up is not "
        "sampled at all."
    ),
    "experiment_max_items": (
        "Ceiling for an experiment's `max_items`: the most dataset items one experiment run "
        "processes."
    ),
    "experiment_schedules_enabled": (
        "Schedule the daily job that reruns every experiment marked `weekly` once per ISO week, "
        "unattended, each run under its own cost limit. Off, a saved schedule starts nothing. See "
        "[weekly reruns](/docs/experiments/#weekly-reruns)."
    ),
    "review_selection_enabled": (
        "Schedule the nightly selection of traces into each project's review queue. Off, a "
        "review policy can still be run by hand."
    ),
    "replay_monthly_budget_usd": (
        "Most a project may spend on replays per UTC month, in US dollars. `0` turns replay off "
        "(`409 NOT_CONFIGURED`)."
    ),
    "billing_sources_enabled": (
        "Schedules the daily fetch of connected provider cost reports; `false` stops every "
        "provider cost-API call, the routes stay and a manual refresh answers "
        "`409 NOT_CONFIGURED`."
    ),
    "audit_retention_days": (
        "Days an audit event is kept; the hourly retention job deletes older ones. `0` keeps "
        "every event."
    ),
    "attribution_enabled": (
        "Schedule the attribution refresh, which rebuilds the daily rollups behind windows "
        "longer than 24 hours every 15 minutes. Off, those windows stop updating; windows of 24 "
        "hours or less stay live."
    ),
    "live_updates_enabled": (
        "Run the live dashboard stream and its once-a-second change check in each api process. "
        "Off, the stream answers `404` and no change marker is read; tabs poll instead."
    ),
    "live_max_streams": (
        "Most live streams one api process holds open. Past it a new stream answers "
        "`503 LIVE_BUSY` with `Retry-After: 30`. A session holds at most 3; a fourth closes its "
        "oldest."
    ),
    "live_cache_entries": (
        "Most dashboard answers each api process keeps in its short shared cache, so identical "
        "requests from several tabs share one database read."
    ),
    "api_pool_timeout_seconds": (
        "Seconds an API request waits for a connection from the main pool. Past it the request "
        "answers `503 SERVICE_UNAVAILABLE` with `Retry-After: 5`. Blank keeps the default."
    ),
    "api_statement_timeout_seconds": (
        "Longest one database statement of an API request may run. The database cancels it and "
        "the request answers `503 SERVICE_UNAVAILABLE` with `Retry-After: 5`. Blank keeps the "
        "default."
    ),
    "api_max_in_flight": (
        "Most `/api` and `/v1` requests one api process serves at once. Past it a request "
        "answers `503 SERVICE_UNAVAILABLE` with `Retry-After: 1` at once instead of queueing. "
        "`/gw` and `/health` are not counted. Blank keeps the default."
    ),
    "api_key_cache_ttl_seconds": (
        "Seconds one api process reuses a project API key's row, and a gateway key's context "
        "(project, route, provider credential, Integration Lab profile and the project's payload "
        "capture and contact redaction settings), before reading it again. A key revoked or "
        "edited, or a route, credential, profile, capture or redaction setting changed, through "
        "another api process keeps its old value on this one for up to this long; a change on "
        "the same process takes effect at once. `0` reads them on every request. Blank keeps the "
        "default."
    ),
    "ingest_max_in_flight_per_project": (
        "Concurrent span-ingest requests one project may hold per process, shared across its "
        "keys and both ingest routes. Minimum 1; blank keeps the default. Checked after key "
        "authentication, scope and the per-key bucket, before reading the body; held until "
        "the request finishes. Over it the request is `429 RATE_LIMITED` with `Retry-After: 1`. "
        "The default leaves most of a process's database connections (20) to other projects; "
        "replicas multiply this limit. "
        "Refusals increment `spanlight_rate_limit_rejections_total` with "
        '`scope="ingest_project_concurrency"`.'
    ),
    "ingest_spans_per_second": (
        "Sustained spans a second one project may ingest, with bursts of at least a full "
        "1,000-span batch. Over it the request is `429 RATE_LIMITED` with `Retry-After` in "
        "seconds. `0` is no rate cap."
    ),
    "ingest_spans_per_day": (
        "Spans one project may store per UTC day (replays of stored spans count nothing). Once "
        "used up, a request with new spans is `429 INGEST_QUOTA_EXCEEDED` with `Retry-After` "
        "until midnight UTC. `0` is no daily span cap."
    ),
    "ingest_bytes_per_day": (
        "Decompressed request body bytes one project may ingest per UTC day; the same `429` as "
        "the span quota once used up. `0` is no daily byte cap."
    ),
    "idempotency_pool_size": "Connections in the idempotency-key pool.",
    "idempotency_pool_timeout_seconds": (
        "Seconds a request waits for an idempotency connection before it fails."
    ),
    "rate_limit_pool_size": "Connections in the rate-limit pool.",
    "rate_limit_pool_timeout_seconds": (
        "Seconds a rate-limit check waits for a connection. A check that cannot get one is "
        "skipped and the request goes through, so keep this short."
    ),
    "rate_limit_lock_timeout_ms": (
        "Milliseconds each token-bucket SQL lock wait may take. Must be positive and less than "
        "RATE_LIMIT_STATEMENT_TIMEOUT_MS. SQL errors skip the check and increment unavailable "
        "metrics. Separate from connection checkout and request/cancellation cleanup time."
    ),
    "rate_limit_statement_timeout_ms": (
        "Milliseconds a token-bucket SQL statement may take. Must exceed "
        "RATE_LIMIT_LOCK_TIMEOUT_MS. "
        "Applies only to the dedicated limiter pool; authentication throttles and budgets retain "
        "their existing failure policies. This is not a full request deadline."
    ),
    "metrics_token": (
        "Bearer token that protects `/metrics`. Unset makes `/metrics` answer `404`. The "
        "endpoint is served by the API directly, not through the web port."
    ),
    "api_docs": (
        "Serve the Swagger UI at `/api/docs`, whose script comes from jsDelivr. Unset means on "
        "when `APP_BASE_URL` is http and off (`404`) when it is https. `/api/openapi.json` is "
        "served either way."
    ),
    "sentry_dsn": (
        "Sentry DSN for error reporting. Request bodies, cookies and query strings are never sent."
    ),
    "otel_exporter_otlp_endpoint": (
        "Base URL of an OTLP HTTP collector for Spanlight's own traces (spans go to "
        "`<endpoint>/v1/traces`; a value ending in `/traces` is used as it is, and a "
        "`/v1/otlp` base gets `/traces`). Unset turns self-tracing off. Request bodies, headers "
        "and query parameters are never recorded."
    ),
    "otel_service_name": "Service name on Spanlight's own spans.",
    "log_level": "Log level: `DEBUG`, `INFO`, `WARNING` or `ERROR`.",
    "log_json": "Write logs as JSON lines. Turn off for human-readable development output.",
}

# Settings whose default has a credential inside it. The default is shown with it masked.
MASKED_URL_FIELDS = {"database_url"}


def _unwrap_optional(annotation: Any) -> Any:
    """`X | None` -> `X`; anything else unchanged."""
    if get_origin(annotation) in (types.UnionType, Union):
        arms = [arm for arm in get_args(annotation) if arm is not type(None)]
        if len(arms) == 1:
            return arms[0]
    # `Annotated[X, ...]` keeps its payload as the first argument.
    if hasattr(annotation, "__metadata__"):
        return _unwrap_optional(get_args(annotation)[0])
    return annotation


def _is_secret(field: FieldInfo) -> bool:
    return _unwrap_optional(field.annotation) is SecretStr


def _type_label(name: str, field: FieldInfo) -> str:
    inner = _unwrap_optional(field.annotation)
    if inner is SecretStr:
        return "secret"
    if get_origin(inner) is Literal:
        return " \\| ".join(f"`{value}`" for value in get_args(inner))
    if isinstance(inner, type) and issubclass(inner, StrEnum):
        return " \\| ".join(f"`{value}`" for value in inner)
    if get_origin(inner) is list:
        return "comma-separated list"
    labels = {
        "str": "string",
        "int": "integer",
        "float": "number",
        "bool": "boolean",
        "Decimal": "decimal",
        "Path": "path",
    }
    label = labels.get(getattr(inner, "__name__", ""))
    if label is None:
        raise SystemExit(
            f"gen_config_table: no type label for {name}: {inner!r}; extend _type_label"
        )
    limits = []
    for item in field.metadata:
        for attribute, text in (("ge", "min"), ("gt", "greater than"), ("le", "max")):
            if hasattr(item, attribute):
                limits.append(f"{text} {getattr(item, attribute)}")
    return f"{label} ({', '.join(limits)})" if limits else label


def _default_label(name: str, field: FieldInfo) -> str:
    if field.default_factory is not None:
        produced = field.default_factory()  # type: ignore[call-arg]
        return "empty" if not produced else f"`{produced}`"
    default = field.default
    if _is_secret(field):
        # Never print a secret's default. The only secret with one is the development key.
        return "unset" if default is None else "built-in development value (do not use)"
    if default is None:
        return "unset"
    if name in MASKED_URL_FIELDS:
        parts = urlsplit(str(default))
        host = parts.hostname or ""
        netloc = f"{parts.username}:***@{host}" if parts.username else host
        if parts.port:
            netloc = f"{netloc}:{parts.port}"
        masked = urlunsplit((parts.scheme, netloc, parts.path, "", ""))
        return f"`{masked}` (local development)"
    if isinstance(default, bool):
        return f"`{str(default).lower()}`"
    return f"`{default}`"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_tables() -> str:
    fields = Settings.model_fields
    grouped = [name for _, _, names in GROUPS for name in names]

    problems: list[str] = []
    problems += [f"{name} is not in any group" for name in fields if name not in grouped]
    problems += [
        f"{name} is in a group but is not a setting" for name in grouped if name not in fields
    ]
    problems += [
        f"{name} appears in more than one group" for name in set(grouped) if grouped.count(name) > 1
    ]
    problems += [
        f"{name} has no entry in DESCRIPTIONS" for name in fields if name not in DESCRIPTIONS
    ]
    problems += [
        f"DESCRIPTIONS names {name}, which is not a setting"
        for name in DESCRIPTIONS
        if name not in fields
    ]
    if problems:
        raise SystemExit(
            "gen_config_table: keep GROUPS and DESCRIPTIONS in step with Settings:\n  "
            + "\n  ".join(sorted(problems))
        )

    blocks: list[str] = []
    for title, intro, names in GROUPS:
        blocks.append(f"### {title}\n")
        if intro:
            blocks.append(f"{intro}\n")
        blocks.append("| Variable | Type | Default | Description |\n| --- | --- | --- | --- |")
        for name in names:
            field = fields[name]
            blocks.append(
                f"| `{name.upper()}` | {_type_label(name, field)} | {_default_label(name, field)} "
                f"| {_cell(DESCRIPTIONS[name])} |"
            )
        blocks.append("")
    return "\n".join(blocks).rstrip() + "\n"


def render_page(current: str) -> str:
    pattern = re.compile(re.escape(BEGIN_MARKER) + r".*?" + re.escape(END_MARKER), re.DOTALL)
    if not pattern.search(current):
        raise SystemExit(f"gen_config_table: {PAGE_PATH} has no generated-settings markers")
    block = f"{BEGIN_MARKER}\n\n{render_tables()}\n{END_MARKER}"
    return pattern.sub(lambda _: block, current)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the page is out of date")
    arguments = parser.parse_args()

    current = PAGE_PATH.read_text(encoding="utf-8")
    updated = render_page(current)
    if arguments.check:
        if updated != current:
            print(
                f"{PAGE_PATH.name} is out of date with app.config.Settings. Run: {UPDATE_COMMAND}",
                file=sys.stderr,
            )
            return 1
        print(f"{PAGE_PATH.name} is up to date")
        return 0
    if updated != current:
        PAGE_PATH.write_text(updated, encoding="utf-8")
        print(f"wrote {PAGE_PATH}")
    else:
        print(f"{PAGE_PATH.name} already up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
