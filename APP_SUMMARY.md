# MASIMPLE CICD — Application Summary

Written to hand to a separate AI conversation (that has no access to this
codebase) as context for planning a new feature. It's self-contained: tech
stack, architecture, full feature list, data model, and the conventions a
plan should respect. It does not cover implementation history — that lives
in this repo's own `AI_CONTEXT.md`/`SESSION_START.md`, not needed here.

## What it is

MASIMPLE CICD is an internal Flask web app with four halves:

1. A general-purpose **admin/RBAC foundation** — users, roles, granular
   permissions, a database-driven sidebar/navbar menu, activity logging, and
   error logging. Login is protected by a configurable failed-attempt
   lockout (only clearable by a `user.unlock` permission holder or a
   completed password reset), and a Telegram integration sends
   wrong-password/lockout/login security alerts for *every* account to one
   designated security-contact user, plus lets any user request a
   forgot-password reset link and self-service-edit their own Full
   Name/Telegram Chat ID/password from a "My Account" page. The same
   Telegram bot also accepts commands (long-polled, no webhook needed) from
   any linked+permitted user: `/run` and `/status` to trigger and check a
   Workflow (see module 4 below), `/review` to approve/reject a paused
   auto-generated build step, `/build` to trigger a manual (non-Workflow)
   image build — a single Builder or a whole Builder group in one tap
   (AI-prefills Bump Type/Object(s)/Change Type the same way the web
   "Preview from Git" button does, only offering a one-tap Confirm when
   every field resolved confidently — otherwise it points back to the web
   UI), `/deploy`/`/update`/`/stop`/`/restart` to trigger a manual Deployment
   Manifest action (single manifest or a whole group in one tap, the same
   permission/`is_active`/accessibility rules the web routes enforce), plus
   automatic push notifications when a Workflow run, or a manually-triggered
   build/deploy (Telegram- or web-triggered alike), starts and finishes. A
   **Discord integration** covers the exact same notifications and the same
   9 commands (`/help` instead of `/start`, otherwise identical) — connected
   via a persistent Gateway WebSocket rather than long-polling (no public
   HTTPS needed either way), using native slash commands + Button/Select
   Menu components instead of a bot-menu + inline keyboard. The two
   providers share their group-resolution/action-table logic
   (`app/services/bot_shared.py`) and are otherwise fully independent —
   either, both, or neither can be configured per-user (`User.discord_
   user_id` alongside `telegram_chat_id`) and per-installation (their own
   `SystemConfig` enable toggles/tokens). Forgot-password reset links remain
   Telegram-only. Discord's replies favor real buttons over typed follow-up
   commands (e.g. a "Check Status" Button on the `/run` confirmation and on
   the run-finished push, both reusing `/status`'s own handler) and, where
   there's somewhere useful to send someone (a deploy/build finished, or a
   review that needs the web UI's editable dropdowns), a Link button built
   from the optional `SystemConfig.app_base_url` — omitted gracefully if
   that isn't set.
2. A **Docker Image Builder module** built on top of it — register Git repos
   and container registries, define reusable "Builder" configs, trigger
   versioned builds (single or batched), push images, and auto-generate
   changelog-style documentation for each successful build (with an AI
   assist). The build-trigger form's Bump Type/Object(s)/Change Type/
   Additional Description can be auto-filled from git commit history since
   the last build ("Preview from Git") — a deterministic Conventional
   Commits guess for Bump Type plus an AI-assisted draft for the rest,
   always editable before the build actually runs.
3. A **Deployment module** — register Kubernetes (or custom-agent) target
   servers, define YAML manifests with placeholders that resolve against an
   Image Builder Builder's latest (or a pinned) successful build, then
   deploy/update/stop/restart them (individually or as an ordered group),
   detect apps that were deployed outside MASIMPLE CICD and adopt them
   (read-only check, then marked as deployed with their running versions),
   view deploy history, and browse/manage live cluster state for any
   registered Kubernetes server: full add/edit/delete for Namespaces,
   Secrets, ConfigMaps, Ingress, and Network Policies (the last two via a
   Form-or-raw-YAML dual-mode editor), read-only list+describe for Nodes,
   Services, PVs, and PVCs; a namespace dropdown above the tabs filters
   every namespaced tab and is kept when switching tabs. Pod logs stream live over Server-Sent Events
   (`kubectl logs -f` under the hood); everything else "live" in this app is
   still plain interval polling. A standalone **YAML Generator**
   (`/yaml-generator`) builds Deployment/Service/ConfigMap/Secret/Ingress/
   NetworkPolicy YAML from form fields with a live preview, independent of
   any manifest — its "Save as Manifest" action hands the result into this
   module's own manifest-creation flow rather than persisting anything
   itself.
4. A **Workflow module** on top of both of the above — chain existing
   Builders and DeploymentManifests into an ordered, reusable sequence (e.g.
   build → deploy to staging → deploy to prod) without re-entering any
   config, run it with one click, and watch it advance step by step. Never
   duplicates the Image Builder/Deployment modules' own execution — a
   workflow step just enqueues into their existing queues and watches for
   completion. Workflows sit in free-text groups (one card each on the
   page), and several can be ticked in order and run with one click: each
   starts when the one before it finishes ("Run in order").

It's a single-tenant internal tool (one deployment, multiple named users with
different roles) — not a SaaS product with per-customer isolation.

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Flask (application factory pattern), Python 3.12 |
| ORM / Migrations | Flask-SQLAlchemy + Flask-Migrate (Alembic) |
| Database | PostgreSQL, UUID primary keys everywhere |
| Auth | Flask-Login (session-based) + Flask-WTF (CSRF) + Werkzeug password hashing |
| Frontend | Jinja2 + Tailwind CSS 3 + daisyUI 4 — **no JS framework**; vanilla JS per page, vendored SortableJS for drag-and-drop. Vendored htmx (`hx-boost` on `<body>`) loads every link/form in the background and swaps `<body>`, so the app navigates like an SPA while every page stays server-rendered; page scripts follow the lifecycle helpers in `app/static/js/page.js` (`onPageReady`, `pageInterval`, `pageSignal`, `onPageLeave`, `refreshPage`). `app/static/js/loading.js` gives every submit button a spinner (and disables it) while its request runs, shows a top progress bar for any request over 300ms, and offers `setBusy`/`showLoading` to fetch-driven buttons |
| Background work | Python `threading`/`queue`: independent worker threads (one for builds, one for deploys, one deploy live-status poller, one workflow orchestrator, one Telegram bot long-poller, one Discord Gateway WebSocket connection), no Celery/Redis. In Docker/k8s they run in their own process (`worker.py`, web has `RUN_WORKERS=0`); `flask run` still runs them in-process |
| Deployment (of MASIMPLE CICD itself) | Docker (multi-stage: Node build for CSS, then Python/gunicorn `--worker-class gthread --threads 8`), Docker Compose (`web` + `worker` + `db`); Kubernetes via the Helm chart `helm/masimple-cicd/` or the plain manifests in `k8s/` (`web` + `worker` containers in one pod) |
| Git integration | GitPython, provider-abstracted (`GitProvider` → `GitHubProvider`) |
| Registry integration | docker-py, provider-abstracted (`RegistryProvider` → `DockerHubProvider`/`GHCRProvider`/`HarborProvider`/`ECRProvider`, all implemented) |
| Image builds | provider-abstracted (`BuildEngine`): `"docker"` shells out to `docker buildx build` against a Docker/Podman-API daemon: a mounted socket, or a remote one set via `SystemConfig.docker_host` on `/config` (`tcp://`/`ssh://`/`unix://`; blank falls back to the `DOCKER_HOST` env var; "Test Connection" button pings it; a collapsible full-width guide below the form (linked from the field; field and guide only shown while Docker is the selected engine) generates the openssl/`daemon.json`/firewall/`kubectl` commands to set a remote host up for TLS on 2376, filled from the typed host); `"kaniko"` (re-enabled this session — see SESSION_START.md) launches `kaniko-executor` as its own short-lived Kubernetes Job in the app's own namespace instead, for clusters (e.g. CRI-O-backed) with no Docker-compatible socket to mount at all |
| Kubernetes integration | shells out to the `kubectl` CLI (no `kubernetes` client library), provider-abstracted (`DeploymentProvider` → `KubernetesProvider`/`CustomAPIProvider`) — `kubectl` must be installed wherever MASIMPLE CICD itself runs; pod logs stream via `kubectl logs -f` over Server-Sent Events. Helm chart manifests shell out to the `helm` CLI (Helm 4 pinned in the Dockerfile; Helm 3 also works, `--atomic` vs `--rollback-on-failure` is picked by version) from `app/services/deployment/helm.py`, each call in its own temporary HELM_*_HOME |
| AI description generation | provider-abstracted (`AIProvider` → `QwenProvider`/`ClaudeProvider`/`GeminiProvider`/`CustomAPIProvider`, all implemented) |
| Credential encryption | `cryptography` Fernet, key from `SECRET_ENCRYPTION_KEY` env var (Image Builder) / `CREDENTIAL_ENCRYPTION_KEY` env var (Deployment module) |
| AWS SDK | `boto3` — ECR `RegistryProvider` only (SigV4-signed calls, doesn't fit the generic Docker Registry v2 bearer-token flow the other registry providers share) |
| YAML generation | `PyYAML` — YAML Generator page only; everywhere else in this app deliberately avoids it in favor of dict→`json.dumps()` (JSON is valid YAML) since that output only ever feeds `kubectl apply -f -`, never a human — see `app/services/yaml_generator/render.py` |
| Tests | pytest against a **real** Postgres test DB (not sqlite/mocked), 1292 tests |
| Lint / types | ruff (pyflakes, bugbear, import order) on everything but `migrations/`; mypy on `app/services` + `app/utils` (models treated as `Any`). Config in `pyproject.toml` |
| Telegram integration | `requests` against the Bot API (`app/services/telegram/`) — both directions now: outbound `sendMessage` (security notifications, forgot-password links, workflow/build/deploy start-finish pushes) **and** inbound, via a long-polling `getUpdates` background thread (no webhook/public HTTPS needed) handling `/run`, `/status`, `/review`, `/build`, `/deploy`, `/update`, `/stop`, `/restart` bot commands and their inline-keyboard callbacks |
| Discord integration | `requests` (REST) + `websocket-client` (Gateway) against the Discord API (`app/services/discord/`) — same notifications/commands as Telegram above (`/help` instead of `/start`), reached via a persistent Gateway WebSocket + native slash commands/Button/Select Menu components instead of long-polling + inline keyboards; group-resolution/action-table logic shared with Telegram via `app/services/bot_shared.py` |

## Architecture conventions

- App factory in `app/__init__.py` (`create_app`); extensions (`db`,
  `migrate`, `login_manager`, `csrf`) instantiated in `app/extensions.py`.
- **One blueprint per feature**, package name `<name>_bp`, each with its own
  `routes.py` + `forms.py` (Flask-WTF): `auth`, `main`, `users`, `roles`,
  `permissions`, `menus`, `logs`, `ai_settings`, `git_sources`, `registries`,
  `versions`, `dockerfiles` (reusable, app-managed Dockerfiles a Builder can
  build from instead of a path inside its repo — see below), `builders`,
  `images`, `documentation`, `system_config`,
  `deployment_servers`, `deployment_manifests`, `deployment_runs`,
  `deployment_pods` (this last one now has a `forms.py` too — Namespace/
  Secret/ConfigMap create-edit-delete forms, on top of its original
  read-only Pods/Nodes/Services/Ingress/PVs/PVCs/Workloads browsing),
  `workflows` (chains existing Builders/DeploymentManifests into an ordered,
  reusable sequence — see the Workflow module below), `yaml_generator`
  (builds Kubernetes resource YAML from form fields — see below).
- **One model file per table** under `app/models/`.
- All model PKs are `UUID` (`sqlalchemy.dialects.postgresql.UUID`,
  `default=uuid.uuid4`) — never integer autoincrement.
- Routes are protected by **permission code**, not role name, via
  `@permission_required("resource.action")` (`app/utils/decorators.py`) —
  unauthenticated requests redirect to login, authenticated-but-lacking-permission
  gets a 403, shown as a readable reason inside the app layout (or JSON for
  `fetch()` calls) by an app-wide handler, never Flask's bare page. Templates
  hide each action button and its modal from users without that action's
  permission (Deployment Manifests shows a read-only View instead of Edit).
- `log_activity(action=..., target_type=..., target_id=..., description=...)`
  (`app/utils/logger.py`) is called after every create/update/delete/login/logout.
- Sidebar/navbar menus are fully **database-driven** (`Menu` model,
  `app/utils/menu_builder.py`), not hardcoded in templates — max nesting
  depth of 1 (a top-level item can have children; a child cannot).
- Provider-agnostic abstractions with a factory/strategy pattern for
  everything pluggable: Git hosting, container registry, build engine, AI
  provider — new implementations are a new class + a new config row, no
  changes to calling code.
- Only one build runs system-wide at a time (`app/services/build/worker.py`,
  a background thread pulling from a queue) — a "batch" just means several
  jobs queued back-to-back under one shared version string, not parallel.
  The Deployment module has its own **independent** single-flight worker
  (`app/services/deployment/worker.py`) with its own DB-level partial
  unique index — a build and a deploy can run concurrently, but only one
  deploy runs system-wide at a time, same as builds. A third, separate
  background thread (`start_status_poller`) periodically re-checks whether
  each deployed manifest is still actually live on its target server(s), at
  an admin-configurable interval (`SystemConfig.
  deployment_status_check_interval_seconds`). A **fourth** background thread
  (`app/services/workflow/worker.py`) orchestrates Workflow runs — it never
  executes a build or deploy itself, it only enqueues into the two queues
  above (via the exact same `enqueue_build_batch()`/`enqueue_deployment_run()`
  the manual trigger routes call) and watches for terminal status before
  advancing to the next step, so a workflow step is subject to the same
  single-flight locks as any manually triggered batch/run. The build and
  deploy workers each also run a **heartbeat** thread: the single
  `status='running'` row's `heartbeat_at` is ticked every 15s while a job
  runs, and a separate reap check (folded into each worker's existing 2s
  poll loop) fails out a stale/missing heartbeat (>60s) as a crashed job,
  freeing the single-flight slot automatically instead of leaving it wedged
  forever after an ungraceful process death mid-build/mid-deploy — a
  downstream `WorkflowRun` watching that batch/run resumes on its own once
  it reaches that terminal status, no workflow-side handling needed.
- Templates: Tailwind/daisyUI utility classes; a handful of pages have their
  own small vanilla-JS file (`app/static/js/<page>.js`) for
  cascading dropdowns, searchable-history comboboxes, live-status polling,
  or client-built markup. One deliberate exception to "one JS file per
  page": `app/static/js/yaml_editor.js` is a small shared module (exposed
  as `window.YamlEditor`, no bundler) for the CodeMirror YAML-editor init
  used by `deployment_manifests.js`, `deployment_servers.js`, and
  `yaml_generator.js` — extracted specifically to fix a cursor-position bug
  that existed in two independently duplicated copies, not a general
  code-sharing precedent for future pages.

## Data model (by area)

**RBAC / core:**
`User` → `Role` → many-to-many `Permission` (`role_permissions`); `Menu`
(self-referential parent/child, `permission_code`, `show_in_navbar`/`show_in_sidebar`);
`ActivityLog`; `ErrorLog` (source, message, traceback, request context — fed
by a global `got_request_exception` handler plus explicit `log_error()` calls
in exception-swallowing code paths). `User` also carries `failed_login_attempts`/
`locked_at` (login lockout — locked once the counter reaches
`SystemConfig.max_login_attempts`, cleared only by a `user.unlock` permission
holder or a completed password reset) and `telegram_chat_id` (used both for a
forgot-password reset link addressed to that user, and — if that user is
`SystemConfig.security_notification_user_id` — as the destination for
security alerts about every account). `PasswordResetToken` (user_id,
`token_hash` — only a sha256 hash is ever stored, `expires_at`, `used_at`)
backs the forgot-password flow: single-use, 15-minute expiry.

**Image Builder module:**
- `GitSource` (a saved token connection, e.g. one GitHub PAT) → `Repository`
  (a *registered*, locally-cloned repo under that source — repos must be
  registered/cloned before they're usable, not typed in ad hoc).
- `RegistryTarget` (a container registry credential, e.g. Docker Hub).
- `VersionType` (lookup: DEV/STAGING/PROD/…, extensible) → `Version` (a
  named, persistent major.minor.patch counter the user creates ahead of
  time, e.g. "backend-service"). `Version.linked_versions` is a
  **one-directional** many-to-many self-link (`version_version_links` table,
  distinct from the batch-to-batch `VersionLink` table below) — edited via a
  checkbox picker on the Version's own edit form, it controls which *other*
  Versions' batches show up in that Version's own "Linked Batches" picker on
  the Documentation page, beyond batches that already share the same
  Version (always offered). Linking A → B does not grant B → A; that only
  exists if B's own picker is separately edited to include A.
- `Dockerfile` — a reusable, app-managed Dockerfile (name + content), an
  alternative to a Builder pointing at a path inside its own repo. Same
  "shared, independently managed config referenced by Builder" shape as
  `RegistryTarget`/`GitSource`; deleting one unlinks the Builders that use
  it (see "Deleting anything" below).
- `Builder` — a reusable build config: one `Repository` + one `Version` +
  branch + one `RegistryTarget` + build args + optional `group_name`
  (purely organizational grouping for the UI) + optional custom `image_name`
  + `allowed_roles` (many-to-many `Role` — see access control below).
  `dockerfile_source` picks which of two mutually-exclusive Dockerfile
  fields actually applies: `"repo"` (default) uses `dockerfile_path`, a path
  inside the cloned repository, unchanged from before; `"managed"` uses
  `managed_dockerfile_id` → `Dockerfile` instead, and the worker writes that
  Dockerfile's content out to a fixed filename inside the repo clone
  (`.masimple_cicd_managed.Dockerfile`, rewritten fresh before every build,
  never committed to git) right before handing the build context to the
  build engine.
- `BuildBatch` — one build-trigger action, covering one or more `Builder`s
  that share the same `Version`. Bumps that Version's number **exactly
  once** and produces one shared version string
  (`{TYPE}.{MAJOR}.{MINOR}.{PATCH}.{DATETIME}`) all its images share. Has
  `bump_type` (major/minor/patch), aggregate `status`
  (queued/running/success/partial_failure/failed), staged `objects`
  (many-to-many `Object`, see below) /`change_type_id`/
  `additional_description` fields captured at trigger time.
- `ImageBuild` — one `Builder`'s execution inside a `BuildBatch`: branch
  used, status, image tag/size, build log, timestamps, `commit_sha` (the
  commit this build ran against), `changed_files` (JSON `[status, path]`
  list since the previous successful build, shown in the Documentation
  page's "Changes" card), `error_log_id` (nullable FK →
  `ErrorLog`, set on failure so `/images` can link straight to the full
  error/traceback instead of making someone search Error Logs for it) →
  `ImageBuildCommit` (one row per commit since this `(builder, branch)`
  pair's previous successful build — sha, author, message, committed-at —
  captured at build time, powers the "since last build" AI context, the
  inline "Changes" card on Documentation, the commit-range modal on `/images`, and the
  "Changes since last build" block (commits + files changed) written into
  the build log right after the repo sync).
- `ChangeType` (lookup: New Program/Update/Bug Fix/…, extensible).
- `Object` (lookup: what a build/documentation entry is about, e.g.
  "checkout-flow", extensible — same get-or-create-on-unseen-name shape as
  `ChangeType`/`VersionType`) — many-to-many with both `BuildBatch` and
  `VersionDocumentation`, so either can reference several Objects at once.
  Picked via a search-and-add-new multi-picker (pills) on the Builder
  trigger modal and the Documentation page, resolved server-side by
  `Object.resolve(object_ids, new_names)`.
- `VersionDocumentation` — one-to-one with a **successfully completed**
  `BuildBatch` only (created automatically the moment a batch's last image
  succeeds, never up front and never for a failed batch): built-by,
  `objects` (many-to-many `Object`), change type, an AI-generated draft
  description (`ai_description` + `ai_provider_used`, kept separately from
  the final editable `description`), `is_complete` = whether a change type
  has been set.
- `VersionLink` — many-to-many batch-to-batch, for a documentation record to
  say "this batch bundles/incorporates these other prior batches."
- `AIProviderConfig` (provider type, model name, API key, is_default,
  is_active) and `PromptTemplate` (editable prompt text with
  `{{branch_names}}`/`{{object}}`/`{{commit_messages}}`/`{{additional_description}}`
  placeholders, plain regex substitution not Jinja) — this is the template
  behind the post-build `ai_description` draft specifically; the
  build-trigger "Preview from Git" pre-fill (Object(s)/Change Type/
  Description) uses its own separate, code-defined structured-JSON prompt
  (`app/services/ai/build_prefill.py`), not `PromptTemplate`, since it needs
  several distinct fields back reliably rather than one free-text blob.
- `SystemConfig` — a **singleton** row of app-wide settings: timezone
  (applied to every displayed timestamp via a `localtime` Jinja filter),
  session timeout minutes, build engine choice (`docker` or `kaniko`,
  see "Image builds" above), a UI
  toggle (`hide_navbar_title_when_sidebar_open`), the Deployment module's
  live-status poll interval, and `commit_log_limit` (max commits
  `GitProvider.get_commits()`/`get_commit_messages()` reads when there's no
  prior build to diff against — first build on a branch, or the prior
  build's commit no longer reachable after a force-push/rebase — read fresh
  on every call via `app.utils.system_config.get_system_config()`, no
  restart needed, same pattern as the poll interval). Also: `max_login_attempts`
  (login lockout threshold), `telegram_notifications_enabled` +
  `encrypted_telegram_bot_token` (Fernet-encrypted, same convention as every
  other stored credential), `security_notification_user_id` (the one
  `User` who receives Telegram security alerts for every account — see the
  RBAC/core section above), and `telegram_bot_commands_enabled` (a
  **separate** toggle from `telegram_notifications_enabled` — gates the
  Telegram bot's inbound `/run`/`/status`/`/review`/`/build`/`/deploy`/
  `/update`/`/stop`/`/restart` command handling, reusing the same bot token)
  + `telegram_last_update_id` (persists the Bot API's `getUpdates` offset
  across restarts so a redeploy doesn't replay already-handled commands).
  Discord mirrors 4 of these 5 fields — `discord_notifications_enabled`,
  `encrypted_discord_bot_token`, `discord_bot_commands_enabled` — plus
  `discord_application_id` (not secret, needed for slash-command
  registration/interaction-followup REST calls) in place of
  `telegram_last_update_id` (no equivalent needed — a Gateway WebSocket's
  Resume state is in-memory/per-connection, so a fresh reconnect on restart
  is a valid, cheap fallback). `security_notification_user_id` is shared
  across both providers unchanged. `app_base_url` (String, nullable — no
  provider prefix, though only Discord consumes it today) is this app's
  own public address, used by `app/services/discord/helpers.py`'s
  `_external_url()` to build clickable Link buttons in notifications from
  inside a background worker thread (no active HTTP request to hang a
  `url_for(_external=True)` call off of otherwise) via Flask's
  `test_request_context(base_url=...)` rather than a global
  `app.config["SERVER_NAME"]` — deliberately avoided, since that would make
  Flask reject any real request whose Host header doesn't match it exactly.
  `None` means "no links" everywhere it's consumed, never an error.

**Deployment module:**
- `DeploymentServer` — a registered target: `connection_type` (`kube` or
  `api`), encrypted credentials (a kubeconfig blob, or `{api_url, token}`
  JSON for a custom agent), health `status` from a manual "Test Connection"
  check, `allowed_roles` (many-to-many `Role` — empty means locked to
  `deployment_server.manage` users only).
- `DeploymentManifest` has a `source_type`: `"yaml"` (below) or `"helm"` — a
  Helm release (`helm_chart_repo` https:// or oci://, `helm_chart_name`,
  required `helm_chart_version`, `helm_release_name`, `helm_namespace`,
  optional Fernet-encrypted repo login). For Helm, `yaml_content` is the
  values file, so placeholders/version bindings/pinning work unchanged.
  Deploy/Update = `helm upgrade --install` (wait + roll back on failure),
  Stop = `helm uninstall` of the release recorded on the source execution,
  Restart = rolling restart of the release's workloads (no downtime, no
  re-install), live status = `helm status`. Kubernetes servers only; the
  release name/namespace/type can't change while deployed. The chart
  version is part of the resolved version string ("helm chart" key), so a
  chart bump shows as an available update. The form's "Load chart defaults"
  runs `helm show values`. `helm_chart_source` is `"repo"` or `"upload"`:
  an uploaded `.tgz`, or a `.zip` repackaged into one on upload. Uploaded
  charts are one shared library (`HelmChartUpload`: chart name/version read
  from its Chart.yaml, filename, sha256 (unique: the same file is stored
  once), size, bytes in Postgres, max 10 MB; a name+version can't come back
  with different contents). The manifest points at the one it deploys
  (`helm_chart_upload_id`), picked from every uploaded chart or uploaded
  right in its form; rolling back is picking an older version and pressing
  Update. Deleting a chart empties that link ("Needs a new chart"); deleting
  a manifest leaves its chart for the others. Dependencies must be
  packaged inside the archive.
- `DeploymentManifest` — a YAML template with `{{SYS:VERSION[:key]}}`
  (full image ref) / `{{SYS:TAG[:key]}}` (tag only) placeholders, one or more `target_servers`
  (many-to-many `DeploymentServer`), an optional `group_name` (manifests
  sharing one deploy/stop/restart together, ordered via drag-and-drop —
  `order` int, ascending for deploy/update, descending for stop/restart),
  and `allowed_users` (many-to-many `User` — **empty means unrestricted**,
  the opposite default from `DeploymentServer.allowed_roles`, chosen
  deliberately so shipping this didn't silently lock every
  already-existing manifest).
- `DeploymentManifestVersionBinding` — one row per placeholder key: which
  `Builder` it resolves against, optionally pinned to one specific past
  `ImageBuild` instead of "latest successful" (the rollback mechanism —
  there's no separate rollback action, just re-deploying with a pin set).
- `DeploymentRun` — one Deploy/Update/Stop/Restart click, `action`
  (`deploy`/`stop`/`restart` — Update reuses `"deploy"`, it's the same
  operation under a different permission/button), aggregate `status`.
- `DeploymentExecution` (also `helm_release_name`/`helm_namespace` for Helm runs: what was actually installed; `rendered_yaml` then holds the resolved values) — one manifest × one server inside a
  `DeploymentRun`: resolved version string, rendered YAML (audit snapshot,
  never mutated after the fact), status, log, live-status poll result
  (`live_status`/`live_checked_at`), and `source_execution_id`
  (self-referential — a stop/restart execution points at the deploy
  execution it's acting on, so it acts on exactly what was applied rather
  than re-resolving). `manifest_id` is **nullable**: deleting a manifest
  nulls it out on historical executions rather than blocking the delete or
  cascading, so `/deployment-runs` history survives.
  Indexed on `(manifest_id, server_id, status, created_at)`
  (`ix_deployment_executions_lookup`) for the "current deployment of this
  pair" lookup `/deployment-manifests` runs per manifest x server.

**Workflow module:**
- `WorkflowRun` run in order: one click on several workflows makes one run
  each, sharing `sequence_id` (`sequence_position`, `after_run_id`,
  `sequence_on_failure` stop/continue); all but the first start as
  `waiting`, and the orchestrator queues each when the run before it
  finishes (or marks it `skipped` with `skipped_reason`). "Cancel the
  waiting ones" skips the rest.
- `Workflow` — name, description, `group_name` (free text, null =
  Ungrouped), `is_active`, `allowed_roles` (same
  access-gate shape as `Builder`/`DeploymentManifest`: empty means locked to
  `workflow.manage` users only).
- `WorkflowStep` — one ordered step (`order`, `step_type` `build`/`deploy`,
  `on_failure` `stop`/`continue`). A `build` step either carries
  `bump_type`/`change_type_id`/`object`/`additional_description` typed in by
  hand at authoring time (unchanged legacy path — `/builders/build` requires
  them at every trigger), **or**, if `auto_generate_build_metadata` is set,
  leaves all three blank and has them computed fresh **at run time** by
  `_start_step()` via the same heuristic (Conventional-Commits Bump Type) +
  AI (`compute_build_prefill()`) engine the authoring-time "Preview from
  Git" modal already used — so a saved step never goes stale even as commit
  history moves. `require_review_before_build` (default `True`) then decides
  whether those generated values apply immediately or pause the run for a
  human to review/edit/approve first (see `WorkflowStepRun` below). What a
  step actually targets is **resolved live at run time**, never stored as a
  frozen list:
  - `WorkflowStepGroup` — one row per selected `group_name`, resolved
    against whichever Builders/Manifests currently share that name **and
    are currently active** (a disabled Builder/Manifest drops out of group
    resolution automatically, on every future run, without needing the step
    re-authored — see `is_active` below).
  - `WorkflowStep.selected_builders`/`selected_manifests` — individually
    picked *ungrouped* Builders/Manifests only (an item belonging to a
    group is only reachable by selecting that group — same rule as the
    "Deploy Group vs. per-manifest Deploy button" split on
    `/deployment-manifests`); a disabled one is likewise skipped at
    resolution time.
  - A step can combine several selected groups **and** individual items at
    once.
- `WorkflowRun` — one "Run" click; `status`
  (`queued`/`running`/`success`/`failed`/`completed_with_failures`),
  `current_step_id`, `has_failed_step` (set on any failure regardless of
  that step's `on_failure`, distinguishing a clean success from a
  continued-through failure).
- `WorkflowStepRun` — one step's execution within one run;
  `batch_id`/`deployment_run_id` point at the real `BuildBatch`/
  `DeploymentRun` the orchestrator enqueued for it (exactly one is set), so
  the run page links straight into the existing build/deploy detail pages
  rather than duplicating any log UI. A step that couldn't even be started
  (nothing resolved, or a build step's builders don't share one Version/are
  missing a default branch) gets a `WorkflowStepRun` with just an `error`
  string and no batch/run at all. A fourth `status`, `awaiting_review`, is
  used only for an auto-generating build step with
  `require_review_before_build=True`: no `batch_id` yet, the AI-suggested
  values are held in `suggested_bump_type`/`suggested_change_type_id`/
  `suggested_object_names` (a raw comma-separated string — deliberately not
  yet resolved into real `Object` rows, same "never save raw AI output
  unseen" rule as `build_prefill.py`)/`suggested_description` until a human
  hits Approve (`workflows.approve_step_run`, which then enqueues the real
  `BuildBatch` with the — possibly edited — values) or Reject
  (`workflows.reject_step_run`, fails the step). The same approve/reject
  decision is also reachable from Telegram: whoever triggered the run gets a
  push notification with the AI-suggested values and inline Approve/Reject
  buttons the moment a step pauses, and any `workflow.run` holder can pull up
  the same thing on demand via the bot's `/review` command — Telegram itself
  has no form to edit a missing suggestion, so it only approves a step whose
  Bump Type and Change Type were both confidently suggested, otherwise
  pointing back to the web review panel. `approve_awaiting_step()`/
  `reject_awaiting_step()` (`app/services/workflow/worker.py`) hold the one
  shared implementation both the web route and the Telegram callback call.
- Every `Workflow` (via its pre-existing `is_active`) plus `Version`,
  `Dockerfile`, `RegistryTarget`, `GitSource`, `DeploymentServer`, `Builder`,
  and `DeploymentManifest` (each with a new `is_active` column) can be
  **archived**: an "Archive" button (`POST /<id>/archive`; "Restore" is `/<id>/restore`) appears next to Delete on each
  one's own page as the soft alternative to deleting, moves the row onto a new `/<blueprint>/archived` page
  (hidden from the main list), and a "Restore" button there flips it back.
  Disabling is functionally enforced, not just cosmetic — a disabled row
  stops being offered in every dropdown that creates a new reference to it
  (with a "keep the current value visible" fallback on an *existing*
  reference's own edit form, so disabling something already in use doesn't
  silently break unrelated edits elsewhere), and the two run-time resolvers
  above (`WorkflowStepGroup`/`selected_builders`/`selected_manifests`
  resolution) drop a disabled Builder/Manifest on every future Workflow run.
  `deployment_manifests.deploy()`/`update()` refuse a disabled manifest
  outright; `stop()`/`restart()` deliberately don't, since something
  archived while still deployed must stay stoppable.

## Feature list (by page)

- **`/setup`** (no login/permission required — it's the gate *before* a
  usable login exists) — first-time/upgrade database setup wizard. Every
  other route redirects here until the DB is confirmed at Alembic head
  *and* seeded (a `User` row exists); shows DB connectivity and
  empty/non-empty status, and a button runs migrations + all seed scripts
  (`entrypoint.sh` no longer does this automatically on boot). Skipped
  entirely under `TestingConfig`.
- **`/` Dashboard** — active users/roles counts; permission-gated Image
  Builder stat cards (Builders/Versions/Images Built/Documentation Pending)
  and Deployment stat cards (Deployment Servers/Manifests/Runs), each only
  shown if the viewer has that resource's view permission and each with its
  own small Feather-style icon; a build-engine and a deploy-engine busy/idle
  indicator; a recent-errors count; a recent-builds table; recent activity
  log. A `workflow.run` holder also sees a warning banner up top listing
  every build step currently awaiting review across every Workflow they can
  see (`awaiting_review_step_runs_for()`, `app/services/workflow/worker.py`
  — the same shared-queue authorization as the web review panel and
  Telegram's `/review`), each linking straight to its own run's review
  panel, plus a "Review" button to the dedicated `/workflows/review` page
  (see below).
- **`/users`, `/roles`, `/permissions`** — standard RBAC CRUD. Same list rows as the rest of the app (state first, ⋯ menu for rare actions); Permissions are grouped by area with a search box. The Roles
  page's permission picker groups the ~48 permissions under friendly
  resource headings (Users, Builders, AI Providers, …) with human
  descriptions, not raw codes. Users support both soft-delete
  (`is_active=False`) and hard delete (your own account included, which
  signs you out; every column referencing the user is nulled first). Each row also
  shows a Telegram Chat ID and a Discord User ID field (both admin-set) and,
  once a user's `failed_login_attempts` reaches the configured max, a
  "Locked" badge plus an Unlock button gated by a separate `user.unlock`
  permission.
- **`/account`** (any logged-in user, no permission gate — linked from the
  navbar's user dropdown as "My Account") — self-service editor for the
  current user's own Full Name, Telegram Chat ID, Discord User ID, and
  password (changing
  the password requires re-entering the current one). Username, role, and
  active status are deliberately not on this form — those stay admin-only
  via `/users`.
- **`/menus`** — sidebar/navbar tree management, drag-and-drop reorder
  (SortableJS), depth-1 enforcement.
- **`/logs`** (Activity) and **`/logs/errors`** (Error) — filterable
  (user/action/date range for Activity; source/date range for Errors), both
  behind the same `logs.view` permission, tab-switcher between the two.
- **`/ai-settings`** (now the AI tab of `/config`; `/ai-settings/` redirects there) — configure AI providers (API key, model, active
  flag) and the editable prompt template used for description generation.
- **`/github`** — GitHub token connections; per-connection repo listing via
  the API; **Register** (mandatory immediate clone into a persistent local
  directory, `Repository.status` cloning→ready/error), **Re-sync**, **Remove
  registration** (its Builders are unlinked and need a new repository).
  Deleting a connection removes its registered repositories the same way.
- **`/registries`** — container registry targets, credentials validated on
  save. Versions, Registries, Dockerfiles, Deployment Servers, GitHub
  connections and Workflows use the same list rows as Builders: name, a
  plain sentence of what it is, its state with time ago, Edit, and a ⋯ menu
  for Archive/Delete.
- **`/versions`** — Version entity CRUD; Version Type field is a
  searchable-history combobox (free text, autocompletes from prior values,
  creates a new `VersionType` row if unseen). A **Linked Versions** checkbox
  picker sets `linked_versions` (one-directional — see the data model
  section above); has no effect on its own beyond widening what the
  Documentation page's "Linked Batches" picker offers for batches under this
  Version.
- **`/dockerfiles`** (`dockerfile.manage`) — CRUD for reusable, app-managed
  Dockerfiles (name + raw content), referenced by a Builder whose
  `dockerfile_source` is set to "Managed Dockerfile" instead of "From
  Repository". Deleting one unlinks the Builders that use it (they show
  "Needs a new Dockerfile" until edited).
- **`/builders`** — Builder CRUD (each row: name, a plain sentence of what it builds and where it pushes, and its last build as "Built 2.4.11, 2 hours ago"/"Failed"/"Building" with a colored bar on the row's edge; Build + Edit visible, Archive/Delete in a ⋯ menu), grouped by `group_name` (grouped builders
  only build as a group; ungrouped builders build individually); per-builder
  **role-based access control** (a Builder with no `allowed_roles` is
  visible/buildable only to users with `builder.manage`; otherwise limited to
  users whose role is in the allow-list); Group is a searchable-history
  combobox, Object(s) a search-and-add-new multi-picker (pills). Dockerfile
  Source toggles between "From Repository" (a path inside the cloned repo,
  the original behavior) and "Managed Dockerfile" (picks a `Dockerfile` row
  from `/dockerfiles` instead — see the data model section above). The
  build-trigger modal requires Bump Type, at least one Object, and Change
  Type (no silent defaults) and does **not** allow a branch override at
  trigger time — branch is always the Builder's own configured default,
  changeable only via Edit Builder. A **"Preview from Git"** button syncs
  the selected Builders' repos, reads commits since each one's last
  successful build, and pre-fills Bump Type (deterministic Conventional
  Commits guess) plus an AI-assisted Object(s)/Change Type/Description
  draft (`app/services/build/prefill.py`) — every field stays editable,
  nothing is submitted until Build is actually clicked. Live build-status
  widget with a spinner + real progress bar while a build runs.
- **`/images`** — build run history grouped by `BuildBatch`, filterable by
  status, with per-image registry links and human-readable sizes; running
  items show a spinner. A failed image also shows a "View error" link
  straight to its `ErrorLog` entry (`ImageBuild.error_log_id`), gated
  behind `logs.view`.
- **`/documentation`** — list of every fully-successful (and thus
  documented) batch, with a full multi-field filter (Version, Version
  String substring, Change Type, Object(s), Built By, Documented/Pending
  status, date range, all AND-combined, preserved across pagination) tucked
  inside a daisyUI `collapse` (starts open only when a filter is already
  applied) so it doesn't permanently eat vertical space above the results.
  Object is a multi-select — pick from *existing* Objects only (no
  add-new, unlike the pickers below), rendered as a hand-rolled search+pills
  widget on its own full-width row (`app/static/js/documentation_filters.js`
  — a third, distinct implementation from `setupMultiObjectPicker`, see
  Conventions below) rather than a native `<select multiple>` or a
  third-party library.
- **`/documentation/<batch_id>`** — per-batch documentation detail/edit:
  change type, Object(s) (same multi-picker as the build-trigger modal),
  description, an AI-assist panel (shows the filled-in prompt, lets you
  regenerate or edit before saving — never saves raw AI output unseen), and
  a linked-batches picker. Each image in "Images in this Batch" shows a
  `from → to` short-SHA commit range (from = the previous successful
  build's commit for that builder/branch as of when this build ran) with a
  commit-count badge, opening a modal with the full per-commit SHA/author/
  message/date list — sourced from `ImageBuildCommit`, nothing is tracked
  for a build that predates commit tracking ("not tracked" shown instead).
- **`/config`** — System Configuration, in tabs (General, Builds &
  deploys, Security, Notifications, Logs, AI; `?tab=` opens one). Settings
  tabs need `system.manage`; the AI tab (`aiprovider.manage`) is the former
  AI Settings page, whose `/ai-settings/...` routes now render here. The
  Logs tab sets how many days Activity and Error Logs are kept (empty =
  forever); `app/services/log_retention.py` deletes older rows hourly.
  Settings: timezone, session
  timeout, build engine, an optional App URL (this app's own public
  address — used only to build clickable Link buttons in Discord
  notifications; omitted from those messages when blank), duplicate-title
  toggle, deploy live-status poll interval, commit log limit (see the data
  model section above), plus two
  newer sections — **Security** (max failed login attempts before
  lockout), **Telegram Integration** (enable-notifications toggle, bot
  token — write-only, blank on submit keeps the current one — the Security
  Notification Recipient dropdown, and a separate **Enable Telegram Bot
  Commands** toggle for the `/run`/`/status`/`/review` inbound command
  handling, see the RBAC/core and Workflow data model sections above), and
  **Discord Integration** (its own enable-notifications toggle, bot token —
  same write-only pattern — Application ID, and Enable Discord Bot Commands
  toggle; the Security Notification Recipient dropdown above is shared
  across both providers, not duplicated here).
- **`/deployment-servers`** — register/edit target servers (kubeconfig or
  custom-agent credentials, never re-shown after save), per-server "Test
  Connection", `allowed_roles` picker, per-row "Kubernetes" link into that
  server's Pods page (kube type only) — this is now the *only* entry point
  into `/deployment-pods`; there's no separate server-picker page there
  anymore (see below).
- **`/deployment-manifests`** — manifest CRUD (each row: name, what it deploys, and a "Running on" light per target server, lit where it's deployed, with version and time on hover; Update/Deploy + Edit visible, Restart/Stop/Archive/Delete in a ⋯ menu; group headers say "N of M running") grouped by `group_name`
  (drag-and-drop reorder within a group via SortableJS); per-manifest
  version-binding picker (scan YAML for placeholders, pick a Builder +
  optional pin per placeholder); `allowed_users` picker. Per-row/group
  action buttons are **conditional, not always all shown**: Deploy hides
  once live everywhere, Stop/Restart show once live anywhere, Update shows
  only when a newer resolvable version exists and it's currently deployed
  — computed server-side from live deploy-run history, not client state.
  Each action (Deploy/Update/Stop/Restart) has its own confirmation modal
  (fetched preview, no page navigation) and its own permission
  (`deployment.deploy`/`update`/`stop`/`restart`). Each manifest also has a
  "Rollout Wait Timeout (seconds)" field (`wait_for_ready_timeout_seconds`,
  default 300, `0` disables the wait): after a successful `kubectl apply`,
  Deploy/Update/Restart poll `kubectl rollout status` for every Deployment/
  StatefulSet/DaemonSet the manifest declares (against one shared deadline
  across all of them, not a fresh timeout per resource) before the action
  counts as a success — closes the gap where a pod that crash-loops right
  after a "successful" apply used to still show green. While a rollout is in
  progress its pods are also polled every 3s for a known-bad container state
  (`CrashLoopBackOff`, `ImagePullBackOff`, `ErrImagePull`, `InvalidImageName`,
  `CreateContainerConfigError`, `CreateContainerError`) — seeing one aborts
  the wait immediately (and, for a manifest bundling several workloads,
  aborts waiting on the rest of them too) instead of blocking out the full
  configured timeout, since a workload already in one of these states is
  never going to recover on its own. This runs synchronously inside the
  deploy worker and so holds the app's global single-flight deploy slot for
  the whole wait — every other queued deploy is blocked until it finishes,
  fails fast, or times out (same tradeoff Kaniko's own single-flight build
  slot already accepts for a slow build). Workflow deploy steps inherit this
  automatically with no orchestrator changes, since a step already just
  watches its `DeploymentRun`'s terminal status.
- **`/helm-charts`** (`deployment_manifest.view` to list and download,
  `.manage` to upload and delete; under Deployment in the sidebar) — the
  shared uploaded Helm charts: one row per chart version (file, size, when
  uploaded), how many manifests use it, View values (the chart's own
  values.yaml, read from the stored archive in memory by
  `read_chart_values()`, loaded when its dialog first opens; a chart
  without one lists the `.Values.x.y` names its templates use instead,
  empty, via `values_from_templates()`), Download
  (the stored `.tgz`),
  Upload (same checks as the manifest form; the same file again adds
  nothing), Delete (fails those manifests' queued deploys and leaves them
  "Needs a new chart").
- **`/yaml-generator`** (`yaml_generator.view`, nested under the Deployment
  sidebar group) — a standalone Kubernetes YAML builder: pick a resource
  kind (Deployment/Service/ConfigMap/Secret/Ingress/NetworkPolicy), fill in form fields
  (key/value rows for labels/env/data, port rows for Services), and get a
  live-updating YAML preview (debounced, re-generated server-side on every
  field change so the preview always matches what a save would actually
  produce) in the same CodeMirror editor `/deployment-manifests` uses.
  Copy-to-clipboard and Download-as-`.yaml` are pure client-side. "Save as
  Manifest" hands the generated YAML off into `/deployment-manifests`'
  own Create-Manifest flow via a one-shot session prefill (`name`/
  `yaml_content` only) rather than persisting anything itself — nothing in
  this blueprint ever touches `DeploymentManifest`/`db.session` directly,
  so the actual save still goes through that flow's own validation/
  permission checks (`deployment_manifest.manage`). Doesn't persist any
  config of its own — no new DB tables. A generated `image` field accepts
  a literal `{{SYS:VERSION}}`/`{{SYS:VERSION:key}}` token, since the
  resolver that reads those (`app/services/deployment/resolver.py`) is a
  plain regex over text, not YAML-structure-aware.
- **`/deployment-runs`** — paginated run history (filter by status/
  manifest/server/date range), live "Deploy Status" widget (polls every
  3s) plus a user-configurable full-page auto-refresh (Off/5s/10s/30s/60s,
  `localStorage`-persisted). A standalone run's title shows the manifest
  name (`"<name> (standalone)"`), not a generic label. Run detail page
  shows per-execution logs.
- **`/deployment-pods`** — a tabbed browser for one Kubernetes server's live
  cluster state, reached via a per-row link on `/deployment-servers` (its
  own former server-picker index page was retired as duplication — the URL
  itself now just redirects to `/deployment-servers`). Tabs:
  - **Pods** — list + Logs/Describe as modals, auto-scrolled to the bottom.
    Logs stream live over Server-Sent Events (`kubectl logs -f`, one
    subprocess per open modal); Describe still polls on an interval (no
    follow/watch mode to stream from).
  - **Namespaces** — full CRUD (create/edit labels/delete,
    `deployment_namespace.manage`); delete warns it cascades every
    resource inside.
  - **Secrets** — full CRUD (`deployment_secret.manage`) for both generic
    Opaque key/value secrets and `kubernetes.io/dockerconfigjson` image-pull
    secrets. Values are write-only (never decoded/re-shown/logged — edit
    pre-fills existing key *names* only, blank value = keep); data entry
    supports manual key/value rows, importing a file (`.env`-style parsed
    into rows, or the whole file as one blob keyed by filename), or pasting
    `KEY=VALUE` text to convert into rows.
  - **ConfigMaps** — full CRUD (`deployment_configmap.manage`); unlike
    Secrets, data isn't sensitive so edit pre-fills real current values
    directly (no blank-to-keep dance) and list rows show real key names.
    Same file-import/paste-as-text data entry as Secrets.
  - **Workloads** — read-only list of raw Kubernetes `Deployment` objects
    (ready/desired replica count, image) plus a per-row Restart button
    (`deployment_workload.restart`) that does a true `kubectl rollout
    restart deployment/<name>` — a zero-downtime rolling recycle, unlike
    `DeploymentManifest`'s own Restart action (see Known Gaps).
  - **Ingress** — full CRUD (`deployment_ingress.manage`), with a
    Form-or-raw-YAML toggle per create/edit dialog. Form mode: host,
    optional ingress class, optional TLS secret name, one-or-more paths
    (path/pathType/backend service+port). An Ingress with more than one
    rule or TLS entry forces YAML-only editing (Form mode only ever
    shows/edits the first rule, so this stops an edit from silently
    dropping the rest). Describe is still available via the same
    generic mechanism the read-only kinds below use. Shares its
    manifest-building logic with `/yaml-generator`'s own Ingress
    generator (`app/services/yaml_generator/ingress.py`).
  - **Network Policies** — full CRUD (`deployment_network_policy.manage`),
    same Form-or-raw-YAML pattern and same multi-rule-forces-YAML guard as
    Ingress. Form mode: pod selector (blank = applies to all pods),
    independent Ingress/Egress checkboxes each revealing their own peer
    list (Pod Selector labels / Namespace Selector labels / IP Block CIDR)
    and port list. Shares logic with `/yaml-generator`'s NetworkPolicy
    generator (`app/services/yaml_generator/network_policy.py`).
  - **Nodes, Services, PersistentVolumes, PersistentVolumeClaims** —
    read-only, list + Describe modal only, deliberate scope choice (unlike
    the sections above).

  `"api"`-type servers aren't supported anywhere in this whole section (no
  pod/namespace/etc. concept for a generic agent endpoint) and 404 if tried.

- **`/workflows`** — list/create/edit Workflows (`workflow.view`/`manage`),
  `allowed_roles` picker, and a "Run" button right on the index row (posts
  to the same `workflow.run` endpoint the detail page's own Run button
  does, disabled the same way — inactive or zero steps — so a workflow can
  be triggered without opening it first). Each row also shows a "Last Run"
  column (date + a status badge — queued/running/success/failed/...,
  linking to that run's detail page) computed from `Workflow.runs`, kept
  distinct from the row's own "Enabled" badge (`Workflow.is_active`, always
  "Active" regardless of any run in progress — this pairing used to be
  mislabeled "Status" and read as a live run indicator). The index page
  polls a small `/workflows/statuses` JSON endpoint every 5s and reloads
  once a workflow's latest-run status actually changes (same "only reload
  on a real state change" pattern as `images-status.js`), so the Last Run
  column stays current without a manual refresh. A `workflow.run` holder
  also sees a "Review" button (badge-counted) to the dedicated
  `/workflows/review` page — every build step awaiting review across every
  Workflow they can see, in one place, each with the same inline
  approve/reject form as the run detail page's own review panel (both
  render via a shared `workflow_review_card` Jinja macro,
  `app/templates/partials/_macros.html`, so they can't drift apart). A
  small warning dot appears on the sidebar's Workflows entry itself
  whenever anything is awaiting review, computed globally via the
  `inject_menus()` context processor (`app/__init__.py`) so it shows on
  every page, not just `/workflows`. Detail page (`/workflows/<id>`)
  is the step builder: "+ Add Build Step"/"+ Add Deploy Step" open a modal
  combining a multi-select of existing `group_name`s with a multi-select of
  individual *ungrouped* Builders/Manifests (an item already in a group is
  never independently selectable — only reachable via its group), plus
  (build steps only) Bump Type/Change Type/Object/Additional Description
  and a per-step "if this step fails: stop the run / continue anyway"
  choice — checking a group/Builder auto-fires the same "Preview from Git"
  pre-fill the Image Builder trigger modal uses (debounced, no separate
  button here, since the target selection happens inside this modal rather
  than beforehand). Those four fields can now be left blank instead: an
  "Auto-generate at run time" checkbox (`auto_generate_build_metadata`)
  hides them and instead computes them fresh via that same heuristic+AI
  engine **every time the step actually runs**, not just once at authoring
  — with a second checkbox (`require_review_before_build`, default on)
  choosing whether the generated values apply immediately or pause the run
  for a human to review first. A step still filled in by hand keeps the old
  "captured once, replayed unchanged" behavior (see Known Gaps). When a
  paused step is awaiting review, the Workflow Run detail page
  (`/workflows/runs/<id>`) shows an editable panel with the AI-suggested
  values and Approve & Build / Reject buttons, and the page's own status
  poller reloads once to reveal it if the pause happens while already
  watching the page. Steps are drag-reordered (SortableJS, same pattern as
  manifest groups). Each step's card shows a **live** preview of what it
  currently resolves to (re-computed on every page load, not frozen at
  step-creation time). "Run" (`workflow.run`) queues a `WorkflowRun`; its
  detail page polls run status and renders a step tracker that links each
  finished step straight into the real `/images` or `/deployment-runs/<id>`
  page for its actual build/deploy log — no duplicate log UI. A Workflow or
  step can be deleted even with run history: runs keep the workflow's name
  ("name (deleted)"), step runs keep their order/type, and a run in
  progress on it stops. "Archive" next to Delete moves the Workflow onto
  `/workflows/archived` instead, restorable from there.

**Deleting anything.** Every item can be deleted by anyone holding its
delete/manage permission; nothing is blocked by being in use. Each delete
confirm shows a server-computed impact line (e.g. "Used by 3 Builder(s),
which will need a new registry before they can build"). A delete (1) fails
the item's still-queued builds/deploys/workflow runs with a reason, (2)
unlinks what used it instead of deleting it: a Builder whose Version,
Repository, Registry or managed Dockerfile is gone shows "Needs a new X" and
refuses to build (web, bots, workflows, worker) until edited; manifests lose
a deleted server target; workflow steps drop a deleted Builder/manifest;
manifest placeholders bound to a deleted Builder stop resolving; manifests
using a deleted Helm chart show "Needs a new chart" and fail to deploy; a deleted
role's users have no role; a deleted permission is removed from roles and
menus needing it are hidden; a deleted menu takes its sub-items. (3) History
keeps the name: build, deploy and workflow run pages show "name (deleted)".
A deleted manifest or server leaves whatever it deployed running on the
cluster. Deleting the Super Admin role or every admin is allowed; restarting
the container re-runs `seeds/seed_admin.py`, which recreates the role and
gives the admin user it back.

## Conventions a new feature should follow

- New protected routes: `@permission_required("resource.action")`, add the
  permission code to `seeds/seed_admin.py`'s `BASE_PERMISSIONS`, call
  `log_activity(...)` after mutations.
- New tables: UUID PK via `sqlalchemy.dialects.postgresql.UUID`, generate
  the migration with `flask db migrate` (never hand-edit existing migration
  files), add a `server_default` if adding a NOT NULL column to a table that
  can already have rows (e.g. a singleton config table).
- New sidebar/navbar entries go in `Menu` rows (via `/menus` or
  `seeds/seed_menu.py`), not hardcoded in templates.
- Forms: Flask-WTF, one `forms.py` per blueprint. A free-text field that
  should suggest prior values (like Group/Version Type — single-value)
  uses the established pattern: a plain `<input>` + a same-page `<ul
  class="...-dropdown">`, suggestions passed via a `<script
  type="application/json">` block (never a `data-*` HTML attribute —
  `tojson`'s escaping targets `<script>` content, not quoted attributes,
  and breaks on any value containing a literal double quote), wired up by a
  small `setupSearchDropdown()` helper duplicated per page's own JS file.
  Object is the multi-value variant of this same idea — pills instead of
  overwriting a single value, "+ Add ... as new" instead of silently
  accepting any typed text — `setupMultiObjectPicker()`, duplicated per
  page's own JS file (`builders.js`'s build-trigger modal,
  `documentation.js`'s per-batch edit page), backed server-side by
  `Object.resolve(object_ids, new_names)`. The Documentation *list* page's
  Object **filter** is a third, deliberately separate implementation
  (`app/static/js/documentation_filters.js`) rather than a third copy of
  `setupMultiObjectPicker` — filtering only ever picks from *existing*
  Objects, so it has no "add new" affordance and posts repeated `object_id`
  query params (`request.args.getlist("object_id")`) instead of the
  `object_ids`/`new_object_names` hidden-input pair the other two use.
  Any dropdown-style popover (search suggestions, this multi-picker, etc.)
  that can end up inside a daisyUI `collapse` (which sets `overflow:
  hidden` on itself for its open/close grid animation) or a `<dialog
  class="modal">` (whose `.modal-box` sets `overflow-y: auto` and the
  `<dialog>` itself `overflow-y: hidden`) needs to escape that ancestor's
  clip — `overflow: hidden`/`auto` clips **all** descendants regardless of
  `position`, so `position: fixed` alone isn't enough; the dropdown element
  itself has to be moved (`appendChild`) out of that ancestor's DOM subtree.
  Inside a `.collapse`, portal it to `document.body`. Inside a `<dialog>`
  shown via `.showModal()`, portal it to the `<dialog>` element itself (a
  sibling of `.modal-box`, not `document.body`) — once a dialog is open it
  renders in the browser's top layer, above everything not also in the top
  layer, so a `document.body` portal would render *behind* it. Either way,
  position with `position: fixed` and coordinates computed from
  `anchorEl.getBoundingClientRect()`, recomputed on `window`
  scroll(`capture: true`)/resize while open. See
  `documentation_filters.js`/`builders.js`'s `setupMultiObjectPicker` for
  both variants, including matching Up/Down-arrow-to-highlight +
  Enter-to-select keyboard support.
- **Jinja gotcha**: never write `{% if %}...{% endif %}` inline inside an
  HTML tag's attribute list — use `{{ 'x' if cond else '' }}` instead.
- CSS changes require `npm run build:css` to actually appear (compiled
  output isn't hand-edited or auto-rebuilt by the dev server).
- Respect `app/static/dist/`, `app/static/vendor/sortablejs/`,
  `migrations/versions/*`, and `migrations/env.py`/`alembic.ini` as
  generated/vendored — don't hand-edit them.
- The app supports light/dark mode (daisyUI themes, toggle in the navbar,
  `localStorage`-persisted) — any new SVG icon markup pasted into `Menu.icon`
  or added in templates should use `fill="currentColor"`/`stroke="currentColor"`
  so it isn't stuck black in dark mode.
- A currently-in-progress item (build running, etc.) should get a small
  `loading loading-spinner loading-xs` next to its status badge — the
  established "in progress" visual language across this app.

## Known gaps / things a new feature might need to account for

- A Workflow's deploy step still resolves "latest successful build for the
  bound Builder" — same as a manual deploy — not "the exact build this
  run's own preceding build step just produced." Fine when a workflow is
  the only thing building against a given Builder; could resolve to the
  wrong image if a manual build or another workflow finishes against the
  same Builder in between the two steps. Would need a new resolver mode
  scoped to a specific `BuildBatch`, not just latest.
- No Workflow step *editing* — only add/delete. Changing a step means
  deleting it and adding a new one (its past step runs stay in run history).
- **Partially resolved**: a Workflow build step's Bump Type/Object(s)/
  Change Type/Description used to always be **captured once when the step
  is added and replayed unchanged on every future run**, whether typed in
  by hand or pre-filled via "Preview from Git." A step can now opt out of
  that by leaving the fields blank and checking "Auto-generate at run
  time," which has the orchestrator call `compute_build_prefill()` itself
  fresh on every run instead of reading frozen columns (optionally pausing
  for human review first — see the Data model/Feature list sections above).
  A step that still has the fields filled in by hand keeps the exact old
  frozen-at-authoring-time behavior — this was a deliberate choice to
  preserve, not something still to fix.
- **New from this arc, unverified in a live browser**: the auto-generate/
  review-approval Workflow build-step flow, the disabled-Delete-button
  tooltips, the Archive/Restore pages across the 8 affected blueprints, and
  the Workflow index page's own Run button — all only exercised via the
  Flask test client so far (same sandbox constraint noted throughout this
  section), not a real browser.
- The Workflow feature's UI (drag-and-drop step reorder, the run page's live
  JS polling) has been verified via Flask's test client (every route and
  template renders correctly, including populated/linked/errored run
  states) but not yet in an actual browser.
- **The YAML-editor cursor-position fix (see `app/static/js/yaml_editor.js`)
  is unverified as of this writing** — see `SESSION_START.md`'s "Current
  state" section for the exact live-debugging history (two prior attempts,
  one of which briefly broke the editor entirely via a `ResizeObserver`
  feedback loop). Confirm with the user before treating this as fixed.
- **The "auto-fill from git commit history" feature is also unverified in a
  live browser** — "Preview from Git" (Builders), the Object multi-picker
  pills (Builders + Documentation), the Workflow build-step modal's
  auto-preview, and the Documentation page's commit-range/commit-list modal
  have all only been exercised via the Flask test client (same sandbox
  constraint as the YAML editor above — no working headless Chromium here).
- **Dockerfile management, Version-to-Version linking, commit log limit,
  the Home page/sidebar redesign, and the Documentation-page Object filter +
  build-trigger modal Object picker rework are all also unverified in a
  live browser** — same sandbox constraint, Flask test client only. The
  Object filter/picker work in particular went through several rounds of
  interaction-bug fixes (a dropdown clipped by a daisyUI `collapse`/modal's
  own `overflow` styling, and a "can't immediately pick a second item"
  focus/re-render bug) based on user-reported behavior rather than something
  caught by the test suite — worth an extra-careful manual pass on
  `/documentation` and the Builders "Build Selected" modal specifically.
- **Ingress/NetworkPolicy CRUD, the login-lockout flow, the Telegram
  integration, and the self-service `/account` page are all also
  unverified in a live browser** — same sandbox constraint, Flask test
  client (and, for Telegram, a mocked `requests.post`) only. Worth an
  especially careful manual pass on the Form↔YAML toggles and their
  several independent add/remove-row widgets (Ingress paths; NetworkPolicy
  peers and ports, ×2 for Ingress/Egress), and on actually receiving a
  Telegram message end-to-end against a real bot. The inbound
  `/run`/`/status`/`/review`/`/build`/`/deploy`/`/update`/`/stop`/`/restart`
  commands and the manual-build/deploy/Workflow-run push notifications are
  in the same boat — every test mocks `TelegramNotifier`'s HTTP methods
  rather than hitting the real Bot API, so none of it has been exercised
  against an actual Telegram chat yet either.
- **A responsive-design pass touched 28 templates app-wide** (header rows
  now wrap via `flex flex-wrap ... gap-2`, modal form-field grids now
  collapse to one column below `sm:` instead of staying fixed at 2-3
  columns) but, same sandbox constraint as everything else in this list,
  **hasn't been visually confirmed in a live mobile browser**. One real bug
  was caught and fixed this way: daisyUI's `.tabs`/`.tabs-boxed` class is
  `display: grid`, not flex, so a naive `flex-wrap` class on it is a silent
  no-op — `/deployment-pods`'s shared tab bar (`_nav.html`, 11 tabs across
  every Kubernetes-management page) now uses `flex flex-nowrap
  overflow-x-auto` instead, making it a horizontally-scrollable single row.
  Worth remembering for any other `.tabs` bar added later.
- **The Telegram integration now also handles inbound commands**, not just
  outbound notifications — a background thread (`app/services/telegram/worker.py`)
  long-polls the Bot API's `getUpdates` (no public HTTPS/webhook needed,
  works even for the Podman trial deploy or bare-metal dev), so a
  `telegram_chat_id`-linked user holding `workflow.run` can `/run` a
  Workflow (inline-keyboard pick from active, accessible ones), `/status`
  their own recent runs, and `/review` any build step paused for approval —
  same authorization rules the web UI already enforces
  (`Workflow.is_accessible_to`, `workflow.run`). Gated by its own
  `telegram_bot_commands_enabled` toggle, independent of
  `telegram_notifications_enabled`. Also new: automatic push notifications
  when a Workflow run finishes, a review step needs a human, or a
  *manually*-triggered (non-Workflow) build/deploy starts or finishes — the
  last two are skipped for a Workflow-driven build/deploy specifically, to
  avoid double-notifying on top of the Workflow-level one. A parallel
  Discord integration covering the same ground was added in a later
  session (see below) — reusing this exact plumbing, as anticipated when
  it was first built.
- **A later addition let the same Telegram bot trigger manual (non-Workflow)
  Builds and Deployment Manifest actions directly**, not just Workflows:
  `/build` (a linked user holding `builder.build`) picks an active,
  accessible Builder and runs the same `compute_build_prefill()` "Preview
  from Git" engine the web trigger modal uses — Telegram has no form to
  collect Bump Type/Object(s)/Change Type, so a one-tap Confirm is only
  offered when every field resolved confidently, otherwise it points back
  to the web UI (same escape hatch `/review` already uses).
  `/deploy`/`/update`/`/stop`/`/restart` (a linked user holding the matching
  `deployment.deploy`/`.update`/`.stop`/`.restart` permission) pick a
  manifest to act on, enforcing the exact same `is_active` (deploy/update
  only — stop/restart deliberately skip it, same as the web routes) and
  manifest/target-server accessibility rules
  `deployment_manifests.routes._trigger_deploy_action`/
  `_trigger_teardown_style_action` enforce; `/stop`/`/restart` only list
  manifests currently deployed somewhere, so a tap is never a guaranteed
  no-op. A manifest belonging to a `group_name` also gets a "whole group"
  button alongside its individual one — since Telegram's `callback_data` is
  capped at 64 bytes and can't embed every member's UUID, the group button
  encodes a short SHA-1 hash of the group name instead, resolved back to
  the real manifest set at callback time (`_group_hash`/`_manifests_in_group`
  in `app/services/telegram/worker.py`). `/build` got the same "whole group"
  treatment for a `Builder.group_name` group, with one extra constraint
  `builders.routes.build()` already enforces: a group button is only
  offered (and re-checked at callback time) when every member still shares
  one Version — a mixed-Version group build always fails outright, so the
  button just isn't shown rather than offering a guaranteed-fail tap; a
  group build's AI-prefill runs across every member's commits together and
  produces one `BuildBatch` covering the whole group, same as the web UI's
  "Build Group" button. The existing `notify_build_started/finished`/
  `notify_deploy_started/finished` push notifications already fired for any
  manually-triggered (Telegram- or web-originated) build/deploy before
  this — no new notification wiring was needed, only the trigger path
  itself.
- **Telegram's `/review` approval, and the newer `/build` confirmation,
  only ever apply the AI/heuristic's suggested values as-is** — there's no
  way to edit a suggested Bump Type/Change Type/Object(s)/Description from
  inside a Telegram chat the way the web review/build-trigger forms allow;
  if any required field wasn't confidently suggested, the Telegram flow
  declines and points back to the web UI instead of guessing.
- Everything runs through a single in-process worker thread per queue (one
  each for builds and deploys, plus the workflow orchestrator, which only
  ever enqueues into those same two queues) — there is no distributed/
  multi-instance deployment story; a feature that needs horizontal scaling
  would need to introduce a real broker first.
- `kubectl` must be installed on whatever host/container MASIMPLE CICD itself
  runs on (not the end user's machine) — deploys/updates/stops/restarts/pod
  browsing all shell out to it. No `kubernetes` client library is used.
- The `"api"` `DeploymentServer` connection type (a custom agent instead of
  raw Kubernetes) has an **assumed** HTTP contract (GET to check
  reachability, POST/DELETE the raw YAML to apply/tear down, a body on the
  DELETE) — `tests/test_custom_api_provider.py` now pins down that the code
  actually behaves exactly as documented (mocked HTTP calls, no real
  agent), but the contract itself has still never been matched against a
  real agent implementation. It also doesn't support restart, live-status
  polling, or any of the `/deployment-pods` browsing (all raise
  `NotImplementedError` / 404, by design, not by omission).
- `DeploymentManifest`'s Restart action is `delete()` + `apply()` of the same
  rendered YAML, not `kubectl rollout restart` — so there's a real gap with
  nothing running between the two steps, not a zero-downtime rolling
  recycle. Chosen over rollout restart specifically because rollout restart
  only understands Deployment/DaemonSet/StatefulSet and left every other
  resource kind in a manifest erroring per-resource; delete+apply work
  uniformly across whatever the manifest declares. For a true
  zero-downtime rolling restart of a single named Kubernetes `Deployment`,
  use the Restart button on `/deployment-pods/<server_id>/workloads`
  instead (`kubectl rollout restart deployment/<name>`) — a separate,
  narrower action that only exists for that one resource kind.
- **The Kaniko build engine now runs as its own Kubernetes Job, not a bare
  subprocess** — see the "Image builds" row in the tech-stack table above
  and `SESSION_START.md`'s "Current state" for the full rewrite and the
  bugs found actually running it against a real CRI-O cluster (a too-short
  status-wait timeout, `kubectl logs -f` not retrying a slow-starting
  pod). Needs `KANIKO_WORKSPACE_HOST_PATH` set and a
  ServiceAccount/Role/RoleBinding applied in-namespace (see
  `k8s/deployment.yaml`) before it'll actually run — `"docker"` still
  needs nothing extra and remains the default.
- **A deploy shipping new migrations now shows `/setup` again on the next
  request, not just on a brand-new install** — removing entrypoint.sh's
  automatic `flask db upgrade` + seed in favor of the `/setup` wizard (see
  the "Feature list" entry above) means routine upgrades are no longer
  silently auto-migrated on boot either; someone has to click through
  `/setup` after every deploy that ships a migration, the same as a
  first-time install. Worth revisiting if that's not the intended
  tradeoff — e.g. keep auto-migration for an already-seeded DB and use
  `/setup` only as a fresh-install fallback.
- **`k8s/deployment.yaml` (Deployment/Service/ServiceAccount/Role/
  RoleBinding) and `k8s/network-policy.yaml` are starting-point manifests
  in this repo** — every per-environment value is still a placeholder here,
  and neither has been applied verbatim by hand from this sandbox
  (`kubectl apply --dry-run` wasn't even usable to sanity-check them here —
  the only configured cluster context had an unrelated TLS cert mismatch).
  That said, this app **is** actually self-hosted on a real cluster
  (<CLUSTER_NAME>, via a `DeploymentManifest` row named "MASIMPLE-CICD" whose
  content derives from this file with real values filled in — see
  SESSION_START.md) — so the *content* is real-world exercised, just not
  this literal file.
