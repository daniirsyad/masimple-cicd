# Session Start Prompt

Paste the block below into a new chat to pick up this project with full context.

---

I'm continuing work on this Flask app (MASIMPLE CICD) at /home/<user>/work/code/masimple-cicd.

First, read these files in full before doing anything else:

1. **CLAUDE.md** — project conventions (blueprint structure, RBAC/permission
   patterns, UUID PKs, `log_activity`, testing setup, "do not touch" list, etc.).
2. **APP_SUMMARY.md** — current-state application overview (tech stack,
   architecture, full data model, feature-by-page list, conventions, known
   gaps). No change history — just what the app *is*, right now. The fastest
   way to get oriented.
3. **AI_CONTEXT.md** — deep historical spec/progress log, chronological
   Parts 1–9, only if you need the *why* behind something (a past decision,
   a bug that was already found and fixed a certain way, a design tradeoff).
   Not required reading for routine work — `APP_SUMMARY.md` plus this file
   should already be enough context to start. **Note: not yet updated past
   Part 9** — everything in the "Current state" section below (both this
   session's and the prior session's work) postdates it and has no
   narrative write-up there yet.

Then ask me what to work on next rather than assuming.

## Current state

- **1324 tests passing** (as of the last full run).
- **This session's work, part 35**: the "stop it first" error on a
  deployed manifest now sits on the field that changed (asked: "put the
  error on the field that changed"):
  1. `_helm_form_errors()` in deployment_manifests/routes.py puts "Stop
     this manifest before changing its type / release name / namespace." on
     `source_type`, `helm_release_name` or `helm_namespace`, so the Chart
     tab gets the red dot when only the namespace changed (was always under
     Type on the first tab).
  2. `test_deployed_manifest_keeps_its_release` in test_helm_manifests.py
     covers all three fields.
  3. Those fields are locked in the edit form while the manifest is
     deployed anywhere (asked: "make it disabled to edit the input when the
     manifest is still running"): `manifest_form_fields(..., locked=...)`
     from `current_deployments`. Release name/namespace are `readonly` (not
     `disabled`, which wouldn't post them and would trip the check above);
     only the unchosen type radio is disabled. `.input[readonly]` looks
     muted (input.css). The server check stays as the backstop.
     Test: `test_edit_form_locks_release_while_deployed`.
- **Prior session's work, part 34**: Helm charts from a Git repository and a
  step-by-step manifest form (asked: "Is the helm chart possible using
  github repo?", then "make the manifest type and chart source ... like
  setup (use next button)" and "make it one page with helm chart"):
  1. `HelmGitChart` (migration `66907492ad4d`): a registered Repository +
     branch/tag + chart folder, chart name read from Chart.yaml; manifests
     get chart source `git` + `helm_git_chart_id`. Nothing but the location
     is stored.
  2. `app/services/deployment/helm_git.py`: `inspect_git_chart()` fetches
     the repo's existing clone (re-clones a missing one), resolves
     `origin/<ref>`, then a tag, then a commit, lists chart folders
     (subcharts left out) and reads the chart; with `with_archive` it
     `git archive`s the folder into `load_chart_upload()`, so a Git chart
     deploys exactly like an upload. No checkout, so builds sharing the
     clone are untouched (ponytail: no lock around the fetch).
     `HelmChart.for_manifest()` calls `helm_chart_from_git()`.
  3. Helm Charts page lists Git charts above uploads: Add from Git /
     Edit / Delete (unlinks manifests) / View values, with branch/tag and
     folder suggestions and a status line ("Deploys web 1.0.0 from main at
     commit ...") from `GET /helm-charts/git/inspect`, shared JS in
     `js/git-chart.js`. Removing a repository on Git Sources keeps its
     charts ("Needs a new repository", in its delete impact too).
  4. Manifest form: a step wizard for new manifests (What it deploys →
     Chart → Values → Servers; YAML skips Chart; Next checks the step,
     Enter moves on, closing resets) and tabs when editing (Save always,
     a red dot on a tab with an error), built by `setupWizard()` in
     deployment_manifests.js from `.wizard-step` sections. Type is two
     choice cards. The Chart step's single `chart` dropdown (`git:<id>`,
     `upload:<id>`, `repo`) replaced the source radio and upload select;
     the file upload is folded under "Or upload a new chart file".
     `needs_chart` now returns the sentence to show.
  5. A Git chart's version is unknown until deploy, so its branch/tag is
     the chart part of the version string (`chart_version_token`, also
     used by Detect): no false "Update available".
  6. `tests/test_helm_git_chart.py` (real bare repo + clone); upload and
     Helm form tests post `chart` now.
- **Earlier session's work, part 33**: deploys no longer wait for pods
  (asked: "I want to make this feature is on the check step only"):
  1. Deploy/Update/Restart only apply: removed `wait_timeout_seconds` from
     `apply`/`restart`/`helm_upgrade`/`helm_restart`, deleted
     `_wait_for_rollout`/`_run_rollout_status_poll`/`_terminate_process`
     and `helm.rollback_on_failure_flag()` (no `--wait`, so no Helm
     rollback). Migration `427f87ac40a5` drops
     `deployment_manifests.wait_for_ready_timeout_seconds`; the form field
     is gone. Reason: the wait held the one-at-a-time deploy slot.
  2. Readiness is only checked by pod checks. "Check pods" also on a
     deploy/restart run's page (`_checkable_manifest_ids`); the dialog and
     its JS moved to `partials/_pod_check_dialog.html` + `js/pod-check.js`.
  3. Telegram/Discord "deploy/restart finished" pushes end with
     `bot_shared.PODS_NOT_CHECKED_NOTE`.
  4. `test_kubernetes_provider_wait_for_ready.py` became
     `test_kubernetes_provider_pods.py` (fail-fast reason, live-status
     limit, apply/restart don't wait); wait tests removed elsewhere.
  5. Migration `2cd5ac5a3b4b` creates `deployment.check` and grants it to
     `is_system` roles: it was only in `seed_admin.py`, and a hand-run
     `flask db upgrade` skips seeds, so the "Check pods" buttons were
     hidden for everyone on dev.
  6. The "Check pods" dialog now asks how long to wait (check once / up to
     1, 5, 10 min; `pod_check.WAIT_CHOICES`, shared with the workflow step
     and the `POD_CHECK_WAIT_CHOICES` Jinja global) and starts on its Check
     button; the route rejects other values. While a check can still wait,
     a not-ready pair stays "queued" (shown in progress) with its latest
     state, instead of showing failed until the next re-check.
  7. Each server line in the dialog has "Open pods": the cluster Pods page
     (`/deployment-pods/<server>?namespace=`) in the checked workloads'
     namespace (one namespace; Helm with nothing read falls back to the
     manifest's; otherwise all namespaces). `_cluster_pods_url()` in
     deployment_manifests/routes.py adds it only for kube servers the user
     can open (`deployment_pod.view` + server access); the JS runs
     `htmx.process` on the results so the link is boosted.
- **Earlier session's work, part 32**: pod checks (asked: "a feature to check
  if the pods already running or not ... not included in deployment, but
  additional and possible to add to the workflows item"):
  1. `PodCheck`/`PodCheckResult` (migration `4978b6143017`), deliberately
     not a `DeploymentRun`. `app/services/deployment/pod_check.py`:
     `enqueue_pod_check()`, `check_pair()`, `run_pod_check()` (optional
     wait, re-reads every 5 s, a crash-looping pod ends the wait), its own
     worker thread (`start_worker`, up to 4 checks at once, stale running
     checks failed after wait + 10 min).
  2. `KubernetesProvider.check_workloads()` + `workload_readiness()` (pure,
     unit-tested) + `helm_release_manifest()`; `get_live_objects()` takes an
     optional namespace (Helm release YAML has none).
  3. Deployment Manifests: "Check pods" in a deployed row's ⋯ menu and on
     groups with something running; a dialog polls
     `/deployment-manifests/pod-checks/<id>`. New permission
     `deployment.check` (seeded; Super Admin gets it on restart).
  4. Workflows: `step_type="check"` with `check_wait_seconds` (once / 1 /
     5 / 10 min), "+ Add Check Step" (deploy and check share
     `_add_manifest_step` and the `manifest_step_modal` macro); the
     orchestrator follows `WorkflowStepRun.pod_check_id`; the run page lists
     each server's result.
  5. Deletes: manifest/server null `PodCheckResult` links (names kept);
     user delete nulls `PodCheck.triggered_by`.
  6. Not checked in a browser against a real cluster (no credentials/
     cluster here); 21 tests in `tests/test_pod_checks.py`.
- **Earlier session's work, part 31**: removed the YAML Generator (asked:
  "remove yaml generator"):
  1. Deleted the `yaml_generator` blueprint, its template, `yaml_generator.js`,
     the Deployment/Service/ConfigMap/Secret builders and their tests, and
     the Deployment Manifests "Save as Manifest" session prefill.
  2. Kept `app/services/yaml_generator/{ingress,network_policy,render}.py`:
     the cluster pages' Ingress/Network Policy Form mode builds YAML with
     them (tests for those stay in `tests/test_yaml_generator.py`).
  3. Migration `e115e4d7efdb` deletes the `/yaml-generator` menu row and
     the `yaml_generator.view` permission (with its role grants);
     `seed_menu.py`/`seed_admin.py` no longer create them.
- **Earlier session's work, part 30**: log retention, a tabbed configuration
  page, AI Settings folded into it (asked: "add retention period for log and
  make it configurable. make config page is grouping using tab. and make AI
  setting is single page in configuration page"):
  1. Migration `a8c3e2e0448d`: `system_configs.activity_log_retention_days`
     and `error_log_retention_days` (null = keep forever, the default).
     `app/services/log_retention.py`: `purge_old_logs()` deletes older rows
     and writes one `PURGE_OLD_LOGS` activity row when it deleted anything;
     an hourly thread (`start_log_retention`, in the worker process) behind
     advisory lock 917_442_104.
  2. `/config/` has tabs: General, Builds & deploys, Security,
     Notifications, Logs, AI. The settings tabs are one form (edits on
     several tabs save together); `?tab=` picks the open tab, the save
     redirects back to it, a failed save opens the tab with the error
     (`TAB_FIELDS`). The tab list has `hx-boost="false"`: otherwise htmx
     also follows the tab link and re-fetches the page, dropping unsaved
     edits.
  3. AI tab = the old AI Settings page (`ai_settings/_panel.html`). Its
     routes still post to `/ai-settings/...` and render the config page
     with the AI tab open; `/ai-settings/` redirects to `/config/?tab=ai`.
     `permission_required` now takes several codes (any one is enough):
     `/config/` opens with `system.manage` or `aiprovider.manage`, each
     sees only its own tabs, and saving settings still needs
     `system.manage`. Migration `7c1f0e9b2d34` deletes the "AI Settings"
     menu row; `seed_menu.py` no longer creates it. An AI-only user has no
     sidebar link now (the Configuration menu is `system.manage`).
  4. Checked in headless Chromium through the sidebar (htmx navigation):
     tab switching, a save across two tabs, the AI tab.
- **Earlier session's work, part 29**: workflow groups and "run in order"
  (asked: "tick by order then click run these only single time, so user no
  need to wait the workflow to run another workflow" and "workflow
  grouping"; designed first on a canvas):
  1. Migration `d4ad15bd415d`: `workflows.group_name`; on `workflow_runs`
     `sequence_id` (indexed), `sequence_position`, `after_run_id` (FK to
     itself), `sequence_on_failure`, `skipped_reason`. New run statuses
     `waiting` and `skipped` (`status_words` + the JS twin).
  2. `enqueue_workflow_sequence()` makes every run at once (first queued,
     the rest waiting); `_release_waiting_runs()` runs first in `_tick`
     (`FOR UPDATE SKIP LOCKED`): queued after a success, or after anything
     with "keep going"; else skipped ("Skipped because X didn't succeed."),
     which skips the next ones tick by tick. A workflow paused/emptied
     meanwhile is skipped. `fail_active_runs` also skips waiting runs.
  3. Routes: `POST /workflows/run-in-order` (`workflow_ids` in order, all
     checked first: access, active, has steps; nothing starts if one
     fails), `POST /workflows/sequences/<id>/cancel`. Index: group cards,
     round tick buttons (`.wf-pick`, number = run order, kept in
     sessionStorage across status refreshes), "Pick all" per group, a
     sticky run bar, a confirm dialog with drag order + "If one fails",
     a banner per active sequence. Run page shows the sequence and why a
     run waits or was skipped. Group field (datalist) on create/edit.
  4. Index queries no longer grow per workflow (latest run by DISTINCT ON,
     grouped step counts, roles selectinload); `/workflows/` added to
     `LIST_PAGES`. Checked in headless Chromium on a seeded test DB.
  5. Gotcha found: htmx's settle step puts back the server-rendered
     attributes of any element whose id is on both pages, undoing JS class
     changes after `refreshPage()`; the run bar has no id for that reason.
- **Earlier session's work, part 28**: chart upload drop area and the cluster
  pages' namespace picker (asked: "improve upload chart UI, better to use
  dropfile" and "filter by selection namespace"; designed first on a canvas,
  then "make sure the loading is in here when click the tab menu"):
  1. `file_drop` macro (`partials/_macros.html`) + `js/file-drop.js` (head,
     document listeners) + `.file-drop-*` CSS: the real file input sits in a
     `<label>`, drop fills `input.files`, chosen-file card with Replace/✕,
     type and size checked in the browser. Used on Helm Charts' Upload Chart
     and the manifest form's chart file (`.helm-chart-file-input` kept).
  2. Cluster pages: `_nav.html` now holds a namespace `<select>` (pages
     passing `namespace_options`, from `_namespace_choices`; one extra
     `kubectl get ns` on Pods/Workloads/namespaced resource kinds) that
     submits on change, and every tab link carries `?namespace=`
     (cluster-wide tabs grey). The seven free-text filter forms are gone;
     the Namespace column hides when one namespace is picked.
  3. Tab click / namespace change: loading.js swaps `#cluster-panel` for a
     spinner at once; the request sends `X-Spinner-Shown`, which
     `@loading_page_first` treats like `X-Render-Now` (page.js still counts
     it as a click, so the newest click wins).
  4. Checked in headless Chromium against the dev app (drop, wrong type,
     11 MB file, tab spinner, namespace pick). New tests in
     `TestNamespacePicker` and the Helm Charts page test.
- **Earlier session's work, part 27**: Helm chart for MASIMPLE CICD itself
  (asked: "help me to create the helm chart"; picked "chart for MASIMPLE
  CICD" over a chart for another app):
  1. `helm/masimple-cicd/` mirrors `k8s/deployment.yaml` +
     `network-policy.yaml`: one pod with `web` (`RUN_WORKERS=0`, port 8000,
     /login probes) and `worker` (`python worker.py`), `Recreate`, hostPath
     app data (`dataHostPath`, required), Service, Secret made by the chart
     or `existingSecret`, kaniko ServiceAccount/Role/RoleBinding behind
     `kaniko.enabled` (adds NODE_NAME/KANIKO_WORKSPACE_HOST_PATH),
     NetworkPolicy only when `networkPolicy.allowedCidrs` is set. No
     Namespace object (use `--create-namespace`), no Ingress.
  2. Checked with `helm lint` and `kubeconform -strict` (minimal values: 2
     resources, everything on: 7). Not installed on a cluster (the current
     kubectl context is a real one).
  3. Compose setup: the local Compose DB was 21 migrations behind; ran the
     /setup steps in the web container after a pg_dump backup; menus
     unchanged (27 rows). `.env` has no ADMIN_* vars, so the Compose
     admin is the seed default.
- **This session's work, part 26**: production timings and the SSE
  question (asked: "do next until finished", items 4 and 5 of the list):
  1. gunicorn access log on stdout (`entrypoint.sh`): time, request,
     status, bytes, total ms and the `Server-Timing` header (app ms + query
     count) per request. Slowest-requests one-liner in CLAUDE.md
     Performance. Every status poll is a line too (one per 3 s per open
     tab): `grep -v /status` to hide them.
  2. SSE instead of polling: not done, by measurement. The four status
     polls cost 4-4.5 ms, 7 queries, 54-126 bytes each; SSE under `gthread`
     holds a thread per open tab (24 in total). Written into CLAUDE.md and
     `docs/performance-plan.md`.
- **This session's work, part 25**: large columns kept out of list
  queries (asked: "do #3", from a list of improvements):
  1. Measured the dev DB: `error_logs.traceback` 20 MB / 3475 rows (the
     error page shows each, so left as is), `image_builds.build_log` avg
     8 KB, `deployment_executions.rendered_yaml` avg 3 KB. Postgres TOASTs
     them already; the cost was the ORM reading them for every row.
  2. `ImageBuild.build_log`, `DeploymentExecution.log` and `.rendered_yaml`
     are `db.deferred` (no migration). Readers that touch one row (worker,
     a running build's log tail) load it on access; Deployment Runs detail
     reads every execution's log, so it `undefer`s it; the list's own
     `defer()` options are gone (the model does it). `changed_files` not
     deferred: history.py reads it for every image on a list.
  3. New `test_run_detail_loads_execution_logs_in_one_query` (fails with 12
     vs 9 queries without the undefer). Dev DB server time: Manifests 44 ->
     29 ms, Builders 36 -> 32, Images 22 -> 20. 1293 tests pass.
  4. The live-status poller now does one extra query per deployed app for
     `rendered_yaml`; it runs in worker.py, not on page requests.
- **This session's work, part 24**: ruff and mypy added (asked: "add
  ruff and mypy"):
  1. `pyproject.toml` (new): ruff `E4/E7/E9/F/B/I`, line length 120,
     `migrations/` excluded, `B905` ignored; mypy on `app/services` +
     `app/utils`, `check_untyped_defs`, `follow_imports = "silent"`,
     models skipped (Any). Added `ruff`, `mypy`, `types-PyYAML`,
     `types-requests` to `requirements-dev.txt`.
  2. Ruff fixes: import order everywhere, unused imports/variables, two
     `assert False` -> `raise AssertionError`, `HelmChartUpload` added to
     `app.models.__all__`. `ruff format` not adopted (would reformat 187
     files).
  3. mypy started at 126 errors, none a real bug. Fixed with type hints on
     empty containers, `HelmChart.archive: bytes | None`, typed provider
     factories and `DEPLOY_ACTIONS`, `decorators.py` calls the
     `login_manager` extension instead of `current_app.login_manager`, a
     None guard on Discord's `gateway_thread.join`, GitHub `per_page` as
     `"100"`, and `# type: ignore[union-attr]` on Popen/tarfile reads.
  4. Both clean; 1292 tests pass; web app and worker.py start.
- **This session's work, part 23**: the background workers moved out of
  the web process (asked whether to rewrite the app in Go/Rust; the answer
  was no, and splitting off the workers was the improvement picked):
  1. `create_app()` starts the build/deploy/status-poller/workflow/
     Telegram/Discord workers only when `RUN_WORKERS` is unset or `1`, so
     `flask run` in dev is unchanged. New `worker.py` (repo root) runs them
     alone: it sets `runtime.WORKER_PROCESS = True` (otherwise
     `is_werkzeug_reloader_parent` treats a non-gunicorn process with
     `app.debug` as the reloader parent and starts nothing) and exits on
     SIGTERM (as PID 1, Python ignores it without a handler).
  2. `entrypoint.sh` runs a given command (`python worker.py`) after the
     DB wait instead of gunicorn. docker-compose (+ override, podman) has a
     `worker` service; `web` gets `RUN_WORKERS=0` but keeps `docker.sock`
     (the /config Test Connection button pings Docker) and the repo
     clones. k8s/deployment.yaml has a `worker` container in the same pod
     (kaniko needs the same node and hostPath).
  3. Checked: with `RUN_WORKERS=0` no threads start; `worker.py` starts
     all 10 worker threads and exits 0 within 0.2 s of SIGTERM. Not yet
     deployed.
- **This session's work, part 22** — uploaded Helm charts made reusable
  across manifests, plus a page to manage them (asked: "make the uploaded
  chart reusable and add the page to manage the chart"):
  1. `HelmChartUpload` is now a shared library: no `manifest_id`, unique
     `sha256` (same file stored once), `data` deferred. Manifests point at
     the chart they deploy with `helm_chart_upload_id` (FK, nullable);
     `helm_chart_name`/`helm_chart_version` still mirror it, so detect,
     resolved version strings and update checks are unchanged.
  2. Migration `29067489de1e` backfills each upload-source manifest's link
     from its old manifest+version row, merges identical files (same
     sha256) into one row and repoints manifests at it, then drops
     `manifest_id`. Same name+version with *different* contents (possible
     from before) are both kept; each manifest keeps its own. Downgrade
     copies each used chart back per manifest and drops unused ones.
     Applied to the dev DB (tested up/down, and merging a duplicate).
  3. Manifest form: "Chart to deploy" lists every uploaded chart (field
     `helm_chart_upload_id`, JS hook `.helm-chart-upload-id`, default-values
     API takes `upload_id`); a file chosen in the form is added to the
     library and wins. `stored_chart_upload()`/`add_chart_upload()` in
     helm.py are the one way charts are stored (also used by the page).
  4. New `helm_charts` blueprint at `/helm-charts` (menu "Helm Charts"
     under Deployment, order 4, `deployment_manifest.view`; upload/delete
     need `.manage`, no new permission): list with usage count, Upload,
     Download, Delete. Delete fails the users' queued deploys, empties
     their link; `manifest.needs_chart` puts "Needs a new chart" (warning
     rail) on the Manifests row, and `HelmChart.for_manifest` refuses to
     deploy it with that reason. Deleting a manifest no longer deletes
     charts.
  5. Added to `LIST_PAGES` (query count flat with 1 vs 4 charts + Helm
     manifests). Running `seeds/seed_menu.py` on the dev DB again created
     duplicates of the hand-renamed "Servers" and moved "AI Settings"
     (exact-label matching); those two rows were deleted by id right after.
  6. Helm Charts "View values": `GET /helm-charts/<id>/values` returns the
     chart's values.yaml (`read_chart_values()` in helm.py, from the stored
     archive, no `helm` call) as a fragment, fetched by `hx-get` +
     `hx-trigger="click once"` into the row's dialog. The dev DB's only
     chart has no values.yaml; see 7.
  7. No values.yaml: `values_from_templates()` (helm.py) builds an empty
     values.yaml of every `.Values.x.y` in the chart's own templates
     (subcharts skipped; `index .Values "x"` not seen), shown with a note
     that they have no defaults. On the dev chart it matches the keys its
     manifest sets.
- **This session's work, part 21** — the loading bar sometimes stayed on
  (asked: "the loading bar is sometime always showing"). Reproduced on
  production in headless Chromium:
  1. Click away while an htmx request is in flight (GitHub's repo list, a
     cluster page's loading page, or any slow page) and the bar stuck:
     htmx fires `afterRequest` on the requesting element, and once a page
     change has removed it, that event never reaches document. loading.js
     now counts a request done on its xhr's `loadend`.
  2. Same clicks also showed the wrong page: the late response replaced the
     page clicked to (Pods content under `/users`). page.js `beforeSwap`
     drops stale page swaps: only the newest page request may swap; a
     loading page's `X-Render-Now` follow-up isn't a click, so it swaps only
     while its loading page (`requestConfig.elt`) is still in the document.
     Note: in `beforeSwap`, `detail.elt` is the target (body); the requester
     is `detail.requestConfig.elt`.
  3. Checked against production with the fixed JS swapped in: 5 click-away
     and normal cases all end on the right page with the bar off.
- **This session's work, part 20** — production still slow on the
  Deployment menu's pages (asked to check it on the live site as `tester`).
  Measured with curl (`Server-Timing`) and Playwright-driven Chromium (the
  cached npx Playwright under `~/.npm/_npx`); numbers in
  `docs/performance-plan.md` "Production check":
  1. Deployment Manifests took 5.9 s in the browser: 52 CodeMirror editors
     built on load. `YamlEditor.lazyYamlEditor(textarea, options)` returns a
     getter and builds the editor when its `<dialog>` first opens;
     deployment_manifests.js uses it (`editorFor(id)`). 0.7 s with the new
     JS against production data.
  2. `app.url_map.strict_slashes = False` (set before blueprints register):
     menu URLs like `/deployment-servers` no longer 308 to the `/` route.
     `tests/test_proxy_headers.py` now checks https via `url_for(_external)`
     on a fresh app, since the redirect it used is gone.
  3. Deployment Runs (1 s server): executions loaded once
     (`run_progress(executions)` in the deploy worker), `log`/
     `rendered_yaml` deferred, manifest names only. On production after
     deploy: 1000 ms -> 17 ms server, 46 -> 14 queries.
  4. Full suite 1283 passed.
- **This session's work, part 19** — performance plan step 6 (capacity
  and background work; asked: "go ahead with step 6"). The plan is now done:
  1. `pageInterval` in page.js pauses while `document.hidden` and ticks
     once on `visibilitychange` when shown again.
  2. `app/utils/leader.py` `become_leader(app, key)`: the Postgres
     advisory-lock leader pattern, moved out of the Telegram and Discord
     workers (their `_become_poll_leader` copies are gone; keys 917_442_101 and
     917_442_102 unchanged). The live-status poller now takes
     917_442_103 first, so it runs in one gunicorn process instead of 3.
     Build/deploy/workflow workers unchanged (`SKIP LOCKED` claims).
  3. gunicorn `--threads 8` (entrypoint.sh, was 4);
     `SQLALCHEMY_ENGINE_OPTIONS` pool 10 + 10 overflow per process.
  4. Tests: `tests/test_leader.py`. Full suite 1282 passed. The JS change
     wasn't tried in a browser.
- **This session's work, part 18** — performance plan step 5 (pages that
  waited on GitHub/kubectl before sending anything; asked: "go ahead with
  step 5"):
  1. `/github/` no longer calls GitHub: each connection's "Available to
     register" (and its list error) is `git_sources/_available_repos.html`,
     loaded by `hx-get` from the new `GET /github/connections/<id>/available`
     (gitsource.manage).
  2. `@loading_page_first(message)` in `app/utils/decorators.py` +
     `partials/loading_page.html`: an htmx navigation gets the layout with a
     spinner, which re-requests the page with `X-Render-Now` and swaps the
     body. Full loads, `X-Render-Now` and a waiting flash render directly.
     It goes under `@permission_required`. On the 8 cluster GET pages in
     `deployment_pods`.
  3. Tests: `TestLoadingPageFirst` (pods), GitHub listing tests moved to
     the fragment + `test_page_does_not_call_github`. Full suite 1281
     passed. Not checked in a real browser.
- **This session's work, part 17** — performance plan step 4 (N+1 queries
  on list pages; asked: "go ahead with step 4"):
  1. Images: the page's images in one query (`images_by_batch`, since
     `batch.image_builds` is dynamic) and `commit_ranges_for_images()` in
     `history.py` (previous commit via a correlated subquery + one commits
     query; `commit_range_for_image` now calls it). 222 -> 13 queries.
  2. Permissions: roles `selectinload`, menu counts grouped. Menus: form
     choices built once, template uses `children_by_parent`. Documentation:
     eager-loads doc, objects, change type, author.
  3. Builders: dropdown choices built once (`_with_fallback` adds a
     disabled current value), relationships joined, delete-impact counts
     grouped, latest build joins its batch.
  4. Manifests: `current_deployments_for(ids)` in the deploy worker (one
     DISTINCT ON for every manifest/server pair's latest success) feeds the
     status lights and delete impact (`_live_servers` removed); choices,
     chart uploads and bindings (`bindings_by_manifest`) loaded once; recent
     builds per Builder via `row_number()`. 76 -> 28 (the "update available"
     resolve per deployed manifest is left).
  5. Tests: `test_list_page_queries_do_not_grow_with_rows` (6 pages, 1 vs 4
     rows of everything, query counts equal). Full suite 1276 passed.
- **This session's work, part 16** — page-to-page navigation felt slow
  (asked: check performance, plan it, then "go ahead with steps 0-3" of
  `docs/performance-plan.md`, which has the measurements and steps 4–6):
  1. Step 0: every response has a `Server-Timing` header (server ms + SQL
     query count, counted by an engine `before_cursor_execute` listener in
     `create_app()`), visible in DevTools.
  2. Step 1: `SEND_FILE_MAX_AGE_DEFAULT` = 1 year, and a `url_defaults` hook
     adds `?v=<mtime>` to every `url_for('static')`. Before, static files were
     `no-cache`, so hx-boost re-checked each page `<script>` on every page
     change.
  3. Step 2: `_head_revision()` is `functools.cache`d (it parsed all 39
     migration files on each call); `is_setup_complete()` is one query on
     its own engine connection (version + any user), run once per request.
  4. Step 3: `app/utils/request_cache.py` `per_request(key, fn)` (emptied in
     a first-registered `before_request`, since a request inside an
     already-open app context reuses its `g`; computes every time outside a request). It's used for setup
     status, `get_system_config()` and the review badge. One `Menu` query for
     sidebar + navbar. The review badge joins `run`/`workflow`. An almost
     empty page went from 15 to 8 queries, `/images/` from 222 to 129.
  5. Tests: `tests/test_page_performance.py`. Full suite 1270 passed.
- **This session's work, part 15** — list search reset on page change
  (asked: "make the search reset after change the page"):
  1. `page.js`'s `htmx:beforeSwap` clears every `list-search:*`
     sessionStorage key when the response path differs from the request's
     starting path, before the new page's scripts run. A save/deploy that
     redirects back to the same page still keeps the query. JS only, no
     tests touched.
- **This session's work, part 14** — Detect failed on the production server
  with "unknown flag: --all": the image pins Helm 4 (v4.3.2), whose
  `helm list` has no `--all`; dev has Helm 3.22. `helm_release_info` now
  avoids `helm list`: `helm status -o json` (same call the poller already
  makes on the server) for status + chart version, `helm get metadata` as
  a fallback for the version, `helm get values`. Returns `chart_version`
  ("" if unreadable -> recorded as `chart@unknown`, so Update is offered).
  Helm 4 itself wasn't run here (downloading it was blocked). Tests:
  `TestHelmReleaseInfo`. Full suite 1266 passed. Lesson: dev Helm is 3.x,
  prod is 4.x — only use helm flags both have.
- **This session's work, part 13** — live-status check timing out
  (`kubectl get -f - -o name` killed after 10s in `_refresh_live_status`):
  1. The background poller reused the Test connection button's 10s limit.
     New `LIVE_STATUS_TIMEOUT_SECONDS = 30` in kubernetes_provider.py for
     `get_live_status` (also passed as `--request-timeout`, hard kill 5s
     later) and `helm_live_status`. Cause on the user's cluster not
     confirmed (slow API server vs. network); if it still times out, the
     cluster is unreachable from the container, not just slow.
  2. Test: `TestLiveStatusTimeout`. Full suite 1261 passed.
- **This session's work, part 12** — Helm chart upload accepts a .zip
  (asked: "can I upload zip?" then "add zip support"):
  1. `helm.load_chart_upload(data)` (used by the form save and "Load chart
     defaults") passes a .tgz through and runs a .zip through
     `zip_to_chart_tgz()`: keeps the folder of the shallowest Chart.yaml
     (with its charts/ subcharts), drops `__MACOSX/`, `.DS_Store`,
     `Thumbs.db`, renames the top folder to the chart name, refuses unsafe
     paths, several charts, >5000 files or >50 MB unpacked (read is capped,
     not trusting the zip's sizes). Output is deterministic (gzip mtime 0,
     fixed tar times/modes, sorted), so re-uploading the same zip matches the
     stored checksum. `.helmignore` isn't applied.
  2. Form label/hint/`accept` mention .zip. Checked with real Helm 3.22
     (`helm template` renders a converted zip).
  3. Tests: `TestZipUpload` in `tests/test_helm_chart_upload.py`; also fixed
     two flaky comparisons there (a second `make_chart()` call stamps a new
     gzip time). Full suite 1260 passed.
- **This session's work, part 11** — Detect apps deployed outside MASIMPLE
  CICD, and several versions in one Helm values file (asked: detect apps
  deployed to the cluster before being added; "multiple version in the
  value" for Helm):
  1. `{{SYS:TAG[:key]}}` placeholder (tag only), same bindings as
     `{{SYS:VERSION[:key]}}` (full image ref). The old Helm hint
     (`image.tag: {{SYS:VERSION}}`) put a full image ref into `tag`; the
     hint now shows `{{SYS:TAG:api}}`. Several keys in Helm values already
     worked (same resolver); now tested.
  2. `app/services/deployment/detect.py` + routes `/api/detect-preview`,
     `/detect` (deployment.deploy): read-only check per target server
     (found / partial / missing / unhealthy / already / unsupported /
     error), each key's running value (known build / outside / mixed /
     chart default), `kubectl diff` or a Helm values comparison as "What
     Update would change". Confirm re-checks and records a `detect` run.
     Provider: `get_live_objects`, `diff`, `helm_release_info` (all
     read-only; base class raises NotImplementedError for agents).
  3. UI: "Detect on servers" in a manifest's ⋯ menu, "Detect" group
     button, `#detect-trigger-modal`; run pages label Stop / Restart /
     Detected (`DEPLOY_ACTION_WORDS`).
  4. Form: "+ version" menu (name, full image or tag only; adds the binding
     row), "Find images" panel (`image_slots.py`, `/api/find-images`,
     `/api/apply-images`, deployment_manifest.manage) which also sets a
     chart's `image.repository` to the Builder's image.
  5. Tests: `tests/test_deployment_detect.py` (23). Checked in a headless
     browser with a faked cluster. Full suite 1251 passed.
- **This session's work, part 10** — mixed-content block behind an HTTPS
  proxy (htmx request to `http://…/workflows/` blocked on the https site):
  1. Flask saw plain http from the proxy, so absolute redirects (e.g. the
     `/workflows` -> `/workflows/` slash redirect) said `http://`. Added
     Werkzeug `ProxyFix` in `create_app`, hop count from
     `TRUSTED_PROXY_COUNT` (config.py, default 1, documented in
     `.env.example`; 0 = no proxy, so X-Forwarded-For can't be spoofed).
  2. The proxy must send `X-Forwarded-Proto` (nginx:
     `proxy_set_header X-Forwarded-Proto $scheme;`).
  3. Test: `tests/test_proxy_headers.py` (fails with the count at 0).
     Full suite 1228 passed.
- **This session's work, part 9** — Menus page and Deployment Server modal
  redesign (asked via /frontend-design):
  1. Menus (`menus/list.html`): one card that reads like the sidebar. Each
     row shows the real icon, label and a plain sentence ("Opens /builders,
     for people with builder.view"; "Empty group, so the sidebar leaves it
     out"), ghost Edit + ⋯ Delete (`entry_actions`), sub-items on a tree
     line. Empty groups' drop zones only show while a sub-item is dragged
     (`#menu-tree.is-dragging-child`, set by `menu-reorder.js`).
  2. Menu create/edit share `menus/_form.html` (`menu_form` macro): live
     sidebar preview (label + SVG, scripts/on* stripped), "Opens", "Sits
     under", "Who can see it" (choices now "Top level" / "Everyone" /
     "People with x"), Sidebar/Top bar toggles.
  3. Server modal: wider; connection type is two radio cards
     (`.connection-type-radio`, `deployment_servers.js` reads the checked
     one), Agent URL/token side by side, "Who can deploy here" role chips
     with a plain hint, edit-only "leave empty to keep" hints.
  4. Editor fold hint shortened. Checked in a headless browser (preview,
     create, drag reorder, api/kube switch, save). Full suite 1227 passed.
- **This session's work, part 8** — every YAML editor the same, with full
  screen (asked: "make all the yaml text editor same as ... Deployment
  manifest ... possible to full screen"):
  1. `partials/_yaml_editor_scripts.html` loads CodeMirror, all five addons
     and `yaml_editor.js`; Manifests, Servers, Ingresses, Network Policies
     and the YAML Generator include it instead of their own script tags.
  2. `initYamlEditor()` now wraps the textarea in `.yaml-editor-wrapper` if
     the page didn't and adds the status bar (key hints, hidden when
     read-only; fold hint; "Line x, column y"; Full screen). The manifest
     page's hand-written footer and cursor code were removed.
  3. Full screen uses the browser Fullscreen API on the wrapper (works from
     inside a `<dialog>`, Esc leaves it); `:fullscreen` CSS in `input.css`.
     Checked in a headless browser. Full suite 1227 passed.
- **This session's work, part 7** — sidebar group closing on sub-pages
  (asked: "the menu collapse after moving the page" from Builders):
  1. Menu "active" was an exact path match, so `/builders/archived`,
     `/images/<id>` etc. matched no menu and the group rendered closed.
     `menu_builder._active_url()` now picks the longest menu URL the page
     is at or under (`/` only matches itself; `/logs/errors` beats `/logs`).
  2. Test: `TestSidebarActiveMenu` in `tests/test_menus.py`. Full suite 1227 passed.
  3. The actual report: clicking a sub-menu link closed its group after
     the htmx swap (fine after a refresh). The groups are an exclusive
     accordion (`<details name="sidebar-accordion">`); htmx inserts the new
     body before removing the old one, so the browser closes the incoming
     open group while the old copy is still open. `sidebar.html` marks the
     current group `data-sidebar-current`; `sidebar.js` reopens it on every
     page. Checked in a headless browser (closes without the fix, stays
     open with it).
- **This session's work, part 6** — the rest of the app (asked: "do it on
  the other pages").
  1. Same rows on AI settings (providers: "Model x, API key saved here /
     read from the environment variable", "In use"/"Turned off", Default
     tag; prompt templates), the 5 cluster CRUD pages (namespaces with
     Active/Terminating state; secrets, configmaps, ingresses, network
     policies as one sentence each; Describe stays visible on ingresses;
     kubectl's created time kept as text), and all 8 Archived pages via a
     new `archived_row` macro (name, one sentence, Restore).
  2. History/log pages (Images, deploy runs, documentation, dashboard,
     workflow run page) deliberately keep their column tables, since people
     compare across them and several are re-rendered by polling JS; they
     now print statuses through a new `status_word` filter
     (`app/utils/status_words.py`: "Partly failed", "Finished with
     failures", "Waiting for review"...), with a twin map in workflows.js.
     The workflow pages' inline word maps were replaced by the filter.
  3. Not changed: read-only cluster views (pods, nodes, services, PVs,
     PVCs, workloads) and the activity/error logs, which are data grids.
  4. Checked in headless Chromium (AI settings, archived builders and
     workflows, Images, deploy runs; cluster pages need a real cluster, so
     their rendering is covered by the existing stubbed-kubectl tests).
     Test DB cleared afterwards. 2 wording assertions updated, new
     `status_word` test. Full suite 1220 passed.
- **This session's work, part 5** — the same rows on Users, Roles and
  Permissions (asked: "do it on user, role, and permission too").
  1. Users: full name (greyed when deactivated, "You" on your own row),
     "Username x, role Y" or a warning "no role, so no permissions"; state
     "Active / Signed in 2 hours ago", "Deactivated, can't sign in", or
     "Locked after N failed sign-ins" (amber bar, visible Unlock). Edit +
     ⋯ with Activate/Deactivate and Delete.
  2. Roles: name + "Built in" tag, description, permission count (warning
     when none), user count; Edit + ⋯ Delete via `entry_actions`.
  3. Permissions: grouped into cards by area with the role editor's own
     `roles.routes._permission_groups()` (same headings/order), each row
     the human description first and the code under it, "Given to Super
     Admin" (or "N roles"); plus the `list_search` box (description, code,
     role names) since ~48 permissions make a long page.
  4. All three tables now sit in a card like the other list pages.
  5. Checked in headless Chromium (1280/420, search for "secret" leaves one
     card); test DB cleared afterwards. New tests for user row states and
     grouped/searchable permissions. Full suite 1219 passed.
- **This session's work, part 4** — the same row style on the other list
  pages with Edit/Delete/Archive rows (asked: "do it on the other pages
  that have the same entry table"): Versions, Registries, Dockerfiles,
  Deployment Servers, GitHub connections (+ repositories), Workflows list
  and the workflow page (header actions, steps, Recent Runs statuses).
  1. New shared macros `entry_actions`, `status_line`, `rail_class`; the
     order counter generalized to `.ordered-rows`/`.row-order` (manifests
     and workflow steps).
  2. Each row: name, a plain sentence (e.g. "Kubernetes cluster, reached
     with a kubeconfig, targeted by 3 manifests", "Harbor at ..., signs in
     as ...", "Starts with FROM python:3.12-slim", "DEV versions, linked
     with payments"), usage counts ("3 Builders"), state with time ago
     (server reachable / can't reach it / not tested; repo synced / last
     sync failed / cloning; version's last batch; workflow's last run in
     words), warnings in one sentence (no registry token, step resolving to
     nothing, workflow with no steps).
  3. GitHub page: registered repositories now come before "Available to
     register". Registries route passes `builder_counts`.
     `_latest_batch_by_version()` uses `DISTINCT ON`.
  4. Phones: stacked cells get `width: auto` and actions wrap.
  5. Not changed (different table shapes): Users, Roles, Permissions, AI
     settings, the cluster pages (namespaces/secrets/...), archived pages,
     history tables (Images, deploy runs, logs).
  6. Checked in headless Chromium at 1280/420 with the extended seed (test
     DB cleared afterwards). New tests for server and registry rows; 4
     wording assertions updated. Full suite 1217 passed.
- **This session's work, part 3** — friendlier Builders and Deployment
  Manifests lists (asked: "make table entries look easy and friendly";
  plan agreed first, from before/after screenshots of a realistic seed).
  1. Rows rebuilt as "state first" entries: name (semibold) + one plain
     sentence ("Builds acme/x on main, pushes to Harbor prod" / "Uses the
     latest payments-api build" / "Helm chart redis 19.6.2, release ... in
     ..."), then the state, then one primary button + ghost Edit + a ⋯
     menu (`more_menu` macro) holding Archive/Delete (and Restart/Stop on
     manifests). Builders: 8 columns -> 3; manifests: 5 -> 3 (+ order).
  2. State shown once as a bar on the row's left edge (`entry-rail-*`,
     pulses while building, static under reduced motion). Builders' last
     build reads "Built 2.4.11 / 2 hours ago" (`BuildBatch.short_version`,
     full tag on hover; new `timeago` Jinja filter in
     `app/utils/timezone.py`, exact time on hover); failed links to Images.
  3. Manifests got a **"Running on"** column: one `server-lamp` per target
     server, lit when deployed there (tooltip: version + when), marked when
     a newer build is ready. New `_manifest_current_deployments()` replaces
     `_manifest_live_server_ids()`. Group header says "N of M running";
     deploy order numbers come from a CSS counter (renumber on drag); the
     drag hint moved into the handle's tooltip.
  4. Builder group header shows the shared Version once; rows skip it.
     Access only shown when it says something ("Developers can build", lock
     + "Admins only", "Only X can deploy").
  5. `_last_build_by_builder()` now uses `DISTINCT ON` instead of loading
     every ImageBuild ever.
  6. No `overflow-x-auto` around these tables (clipped the ⋯ menu); an open
     group collapse gets `overflow: visible`; below 640px rows stack.
  7. Checked in headless Chromium (1440/1024/420, light + dark): menus open
     unclipped, Restart/Stop/Delete in the menu open their modals, order
     numbers render, no page errors. New tests: last-build state,
     Running-on lights, no-target hint, `time_ago`. Full suite 1215 passed.
     The screenshot server seeds the TEST database; clear it afterwards
     (`db.drop_all()` under FLASK_ENV=testing) or the suite's fixtures
     collide with the leftover rows.
- **This session's work, part 2** — loading feedback (asked: "add loading
  animation when actions take long, sometimes I thought it's not working").
  1. New `app/static/js/loading.js` (head script, after `page.js`): on
     `htmx:beforeSend` the form's submitter (remembered from the `submit`
     event; falls back to the form's first submit button) gets a daisyUI
     spinner + `disabled` + `aria-busy`; restored on `htmx:afterRequest`
     (fires on success, error, abort, timeout). beforeSend, not
     beforeRequest, so values are already serialized. `<input type=submit>`
     (WTForms, ~26 templates) gets the spinner as its previous sibling.
     Opt out: `data-no-busy`.
  2. Top progress bar: `html.page-loading::after` (on `<html>` so body swaps
     can't remove it), shown only after 300ms while any htmx request is in
     flight, static under `prefers-reduced-motion`.
  3. `setBusy(btn, on)` / `showLoading(el, text)` used by the fetch-driven
     actions: Preview from Git (builders.js, workflows.js), AI Generate
     (ai-generate.js, replaced its "Generating..." label swap), Helm default
     values, the deploy/update/stop/restart preview modals
     (deployment_manifests.js), pod/resource describe (deployment_pods.js).
     Dropped the planned `withBusy` wrapper: every site already had a
     disable/finally pair to swap.
  4. Checked in headless Chromium against the app on the test DB (Playwright
     route interception for slow/failed requests): slow delete shows
     spinner + disabled + bar, page swap clears it; a 204 reply and a
     network failure both restore the button and hide the bar; 5 fast
     navigations never flashed the bar; no console errors. Screenshot of a
     WTForms Save button mid-request looked right. New test
     `test_every_page_loads_the_loading_feedback_script`.

  anything + Archive instead of Disable" plan (asked: "make all items
  deletable, except for a user who doesn't have delete access"). Decisions:
  dependents are **unlinked**, Users keep Deactivate, and **no safety
  blocks at all** (the user first chose to keep them, then chose
  "permission only": deleting mid-run, the Super Admin role, your own
  account or the last admin are all allowed). The plan section is removed
  from CLAUDE.md; its rules now live in Business Rules there.
  **Phase 1 (Archive)**, no migration:
  1. On the 8 pages (builders, versions, registries, git_sources, dockerfiles,
     deployment_servers, deployment_manifests, workflows incl. `view.html`)
     the Disable button is now **Archive**; routes `/disable`/`/enable` are
     now `/archive`/`/restore` (view functions renamed `archive_*`/`restore_*`,
     or `archive`/`restore`). `is_active` stays the column.
  2. Flash text says "archived"/"restored"; new activity-log entries use
     `ARCHIVE_*`/`RESTORE_*` actions (old `DISABLE_*`/`ENABLE_*` rows left as is).
  3. "disabled manifest(s)" refusals (web, Telegram, Discord) and the git
     connection "is archived — restore it" message updated; tests adjusted.
  4. Archive now shows next to Delete on every row (before: only when Delete
     was blocked).
  **Phases 2–4 (delete anything)**:
  5. Migration `eaaeda97f5e7` (applied to the dev DB): nullable
     `image_builds.builder_id`, `build_batches.version_id`,
     `builders.version_id`/`repository_id`/`registry_target_id`,
     `deployment_executions.server_id`, `workflow_runs.workflow_id`,
     `workflow_step_runs.workflow_step_id`; new name columns
     `image_builds.builder_name`, `build_batches.version_name`,
     `deployment_executions.manifest_name`/`server_name`,
     `workflow_runs.workflow_name`. Names are written only at delete time
     (no backfill); readers use `*_label` properties ("name (deleted)").
  6. Every delete route (Dockerfile, Registry, Version, Git connection +
     repos, Server, Manifest, Builder, Workflow, step, Role, Permission,
     Menu, User) lost its blocks and follows one pattern: fail queued work
     (`fail_queued_builds`/`fail_queued_executions`/`fail_active_runs`),
     unlink dependents (`app/utils/deletion.py`), null history links + save
     the name. Confirms show a `delete_impacts` line via the
     `delete_impact` macro (replaced `disabled_attrs`, now gone).
  7. **Bug fixed on the way**: `delete_user` only nulled `activity_logs` and
     `created_by`, so deleting anyone who had triggered a build/deploy/
     workflow run, or was the security contact, hit an FK error. It now
     nulls every `users.id` reference and drops reset tokens/manifest grants.
  8. `Builder.missing_links()` + "Needs a new X" badges + a blank first
     option on the edit form's selects; every build path refuses such a
     Builder. Deploy live-status poller skips rows whose manifest/server
     was deleted; deploy/build workers fail cleanly on a missing link.
  9. `seeds/seed_admin.py`: an existing admin user with no role gets Super
     Admin back on startup (the recovery path for deleting that role).
  10. Tests: the ~30 "delete is blocked" tests rewritten as "deletes,
      unlinks, keeps history" tests, plus new ones for user delete (history
      + self-delete), system role delete, images page after a Builder/
      Version delete, and building a Builder with a deleted link. Not
      checked in a real browser.
- **A prior session's work** (on top of everything below) — the YAML editor on
  Deployment Manifests (asked: "the modal must be full, and it scrolls right
  with the modal's bottom scrollbar instead of the editor's"; then "make the
  YAML editor easy to use and edit").
  1. **Root cause of the sideways scroll**: the Edit/View modal wraps its
     fields in a `<fieldset>` (added for the read-only View), and browsers
     give a fieldset `min-width: min-content`. With line wrapping off, one
     long YAML line widened the fieldset past the modal. Fix: `min-w-0` on
     the fieldset and the editor wrapper. Long lines now scroll inside the
     editor.
  2. **Bigger modal and editor**: Create/Edit modals are `w-11/12
     max-w-none`; the editor is `60vh` tall via a new `yaml-editor-tall`
     class (manifests only — Servers and YAML Generator keep 260px).
  3. **Editor behavior** (`yaml_editor.js`, so shared by all three pages):
     Tab over a selection indents the lines (before, it replaced the
     selection with spaces), Shift-Tab dedents, `Ctrl+/`/`Cmd+/` toggles
     `#` comments, pasted/typed tab characters become two spaces (a tab is
     a YAML syntax error), and `{{SYS:VERSION}}`/`{{SYS:VERSION:key}}` are
     highlighted (same pattern as `resolver.PLACEHOLDER_PATTERN`). Active
     line and fold-by-indentation are enabled only where the addons are
     loaded (feature-detected via `CodeMirror.fold`).
  4. **Manifest page only**: new vendored CodeMirror addons in
     `app/static/vendor/codemirror/addon/` (active-line, comment, foldcode,
     foldgutter, indent-fold — copied from `node_modules/codemirror` 5.65.21,
     same version as the core); a "+ {{SYS:VERSION}}" button that inserts at
     the cursor; a status bar under the editor with key hints and
     "Line N, column N". Fold-gutter/placeholder/active-line colors use
     daisyUI theme variables in `input.css`.
  5. **Checked** in headless Chromium against the real rendered page (light
     and dark, 1440px and 900px): modal doesn't scroll sideways, editor
     does; Tab/Shift-Tab, comment toggle, tab-to-spaces, insert button,
     cursor position and folding all driven and asserted. 126 tests for the
     manifest/server/YAML-generator/view-only pages pass; full suite not run.
  6. **SPA-style navigation with htmx** (asked: "make the site like a
     single page application, every action reloads the page"). Chose
     `hx-boost` over a real SPA rewrite: every link/form loads in the
     background and swaps `<body>`, routes/templates/flash/permission checks
     unchanged. Vendored `app/static/vendor/htmx/htmx.min.js` (2.0.11, also
     in `package.json` devDependencies). Config in a `<meta name=
     "htmx-config">` in `base.html`: no history cache (Back does a real
     reload), error responses swapped too (so 403/500 pages show), no
     scroll-to-top on boost.
  7. **New `app/static/js/page.js`** (head): `onPageReady`, `onEveryPage`,
     `pageSignal`/`onPageLeave` (one AbortController per page, aborted on
     the body swap), `pageInterval`, `refreshPage` (htmx GET of the current
     URL). Also: a form posting back to the same page keeps its scroll
     position, other pages start at the top; a response that lands on
     `/login` (expired session) is loaded for real.
  8. **Every page script converted**: `DOMContentLoaded` -> `onPageReady`
     (15 files); sidebar/theme/modal-form moved into `<head>` and run via
     `onEveryPage` (so the collapsed sidebar doesn't flash open);
     status polls in builders/images/deployment_runs/workflows use
     `pageInterval` + `fetch(..., { signal })`; workflow run page's chained
     `setTimeout` stops when aborted; pod Describe polling and Logs
     EventSource stop on leave; window/document listeners in builders and
     documentation_filters take `pageSignal()`; all 8
     `location.reload()` calls -> `refreshPage()`.
  9. **Other fixes the swap needed**: `data-open-modal` moved from `<body>`
     to `<main>` (htmx doesn't update body attributes); CodeMirror CSS moved
     from 5 pages' `extra_head` into `base.html` (head isn't swapped); YAML
     editor saves to its textarea on every change instead of on submit
     (htmx reads the form first); `hx-boost="false"` on Logout and the pod
     logs container form (JS-handled submit); Builders' version filter uses
     `requestSubmit()`; the 403 handler returns the HTML page when
     `HX-Request` is set (htmx requests aren't `navigate` mode, so they'd
     have got JSON). New test `test_htmx_page_load_gets_html_403`.
  10. **Checked** against a real running app (test DB, seeded admin) in
     headless Chromium: 20 pages navigated with no full reload and no
     console errors; manifest save swaps in the flash with no reload;
     validation error reopens the modal with a working editor; deploy-runs
     polling stops after leaving (0 requests in 7s); theme/sidebar toggles
     fire once after several swaps and the collapsed sidebar persists;
     Back works; expired session goes to the real login page. Full suite:
     1142 passed (before the new test; 1143 with it).
     Not checked: a real build/deploy finishing (`refreshPage` after a
     poll sees the status change), Sortable reorder, pod logs against a
     real cluster.
  11. **Flash colors fixed** (pre-existing): flashes build their class as
     `alert-{{ category }}`, which Tailwind's scanner can't see, so
     `alert-success`/`alert-info` were never generated and those flashes
     rendered grey (errors were fine only because `alert-error` appears
     literally elsewhere). Added a `safelist` for the four alert classes in
     `tailwind.config.js`; covers base.html, login, setup, reset/forgot
     password at once.
  12. **Helm chart manifests** (asked: "upload helm chart"; chose real Helm
     releases over render-only after discussing). A manifest now has a
     type: Kubernetes YAML or Helm chart (repo https:// or oci://, chart
     name, required version, release name, namespace, optional encrypted
     login). `yaml_content` is the values file, so placeholders/bindings/
     pinning work unchanged. New `app/services/deployment/helm.py` (temp
     HELM_*_HOME per call, passwords via stdin, `helm show values`, Helm 3
     `--atomic` vs Helm 4 `--rollback-on-failure` picked from `helm
     version`); `KubernetesProvider.helm_upgrade/helm_uninstall/
     helm_live_status/helm_restart`; base provider raises a clear "needs a
     Kubernetes server" for the rest. Worker: deploy = upgrade --install
     (wait + rollback), stop = uninstall of the release recorded on the
     source execution, restart = rolling restart of the release's
     workloads (`_rollout_targets`/`_wait_for_rollout` gained
     `default_namespace`), status poller uses `helm status`. Resolver adds
     a "helm chart" entry so a chart bump is an available update. Form:
     type switch, Helm fields, "Load chart defaults" (`POST
     /deployment-manifests/api/helm-default-values`), Kubernetes-servers-
     only check, can't change type/release/namespace while deployed, blank
     password keeps the stored one. List shows a Helm badge with
     chart@version and release. Migration `320c1d030df0` (applied to the
     dev DB). Dockerfile installs Helm v4.3.2 with its sha256 checked.
     Tests: `tests/test_helm.py` (commands), `tests/test_helm_manifests.py`
     (form, API, worker). Checked against real public charts (ingress-nginx
     https repo, bitnami OCI): defaults load; and the form in a real
     browser. **Not checked: an actual `helm upgrade` against a cluster**
     (only real clusters were configured locally, not touched), nor the
     Docker build's Helm download (running the downloaded binary locally
     was blocked by the permission check).
  13. **Search on Deployment Manifests, Builders and Workflows**: instant,
     client-side (`list_search` macro + `js/list-search.js`). Matches every
     typed word against each row's `data-search` (manifests: name, group,
     servers, chart, release, namespace, "helm"; builders: name, group,
     image name, version, repo, branch, registry; workflows: name,
     description); a matching group name shows its whole group; "No ...
     match" message; Esc clears; the query is kept per page for the
     session so it survives a save/deploy re-render. Tests:
     `tests/test_list_search.py`; checked in a real browser.
     Full suite: 1186 passed.
  14. **Upload a Helm chart** (asked: "make the helm chart upload the
     chart"; chose keeping every version). Helm manifests get a chart
     source: Chart repository or Upload a chart (.tgz). New
     `HelmChartUpload` table (migration `a8694bbd7947`, applied to the dev
     DB) + `DeploymentManifest.helm_chart_source`. `read_chart_archive()`
     checks the file in memory (gzip tar, one `<chart>/Chart.yaml` with
     name+version, declared dependencies present under `charts/`, 10 MB
     cap) and gives a plain reason otherwise. Name/version come from the
     file. A version can't be re-uploaded with different contents (same
     file again is a no-op). Edit form: upload a new version (becomes the
     deployed one) or pick an older one from "Chart version to deploy" to
     roll back, then Update. Deploy writes the bytes into the temp Helm
     home and runs `helm upgrade --install <release> <file>` without
     `--version`; "Load chart defaults" works from a picked-but-unsaved
     file or a stored version (the API now takes multipart). Deleting a
     manifest deletes its uploads. Forms are `multipart/form-data`; checked
     that htmx-boosted submits carry the file. Tests:
     `tests/test_helm_chart_upload.py` (19). Checked with a real `helm
     create` + `helm package` chart (archive check + `helm show values`),
     and the whole create / new version / roll back flow in a real browser
     with no full page loads. Still not checked: a real `helm upgrade`
     against a cluster. Not built: deleting old uploaded versions (they
     accumulate, each up to 10 MB). Full suite: 1205 passed.
- **An earlier session's work** (on top of everything below): a user with only
  `deployment_manifest.view` could open Edit, change the YAML, and on Save got
  Flask's bare unstyled "403 Forbidden" page. Fixed app-wide.
  1. **App-wide 403 handler** (`app/__init__.py`, new
     `templates/errors/403.html`): the reason in an alert inside the normal
     layout with a Back button (status stays 403, so the 77 existing
     `== 403` assertions are unchanged), or `{"ok": false, "error",
     "message"}` JSON for fetch calls (`/api/` path, JSON body, or
     `Sec-Fetch-Mode` != `navigate`). `permission_required` now passes
     "You don't have permission to <Permission.description lowercased>."
     (falls back to the code if the row is missing); a plain `abort(403)`
     (per-item `is_accessible_to` checks) reads "You don't have access to
     this item." `role_required` names the role.
  2. **Action buttons and their modals gated by permission** on every page
     with a view/action split: Deployment Manifests (manage + each
     `deployment.*` trigger), Deployment Servers (manage; Kubernetes link
     needs `deployment_pod.view`), the 6 cluster pages (Namespaces, Secrets,
     ConfigMaps, Ingress, Network Policies: each `.manage`; Workloads:
     `deployment_workload.restart`), Builders (+ archived; Build needs
     `builder.build`), Versions (+ archived), Workflows (index/view/archived;
     Run needs `workflow.run`), Users (create/edit/delete each), Roles,
     Permissions, Menus (`menu.edit`, incl. drag handles and the Sortable
     script). Drag handles and the reorder hint are hidden without manage too.
  3. **Deployment Manifests keeps a read-only "View"** for `.view`-only
     users: same modal, `<fieldset disabled>`, no Save, and
     `deployment_manifests.js` makes the CodeMirror editor read-only when
     its textarea is inside a disabled fieldset.
  4. **JS**: manifest and workflow step reorder now show the server's error
     message (`alert`) on a failed save instead of a fixed string or silence.
  5. **Tests**: new `perm_client(*codes)` fixture (`tests/conftest.py`);
     `tests/test_view_only_pages.py` (9 pages x hidden-for-viewer /
     shown-for-manager), `TestViewOnlyUser` in `test_deployment_manifests.py`
     (index, readable 403 in layout, JSON 403), a namespaces pair in
     `test_deployment_pods.py`. Fixture fixes, not behavior changes:
     `test_roles.py`'s admin gained `role.delete` (its tests check the
     Delete button), and two pod edit-modal tests moved to `manage_client`.
     1133 passing at that point. Checked by screenshot: the View modal and the 403 page.
     Not clicked through in a real browser.
  6. **Builds now show what code changed** (asked: "when building the image,
     show what changed, from git"). The commits were already recorded per
     build (`ImageBuildCommit`) but only shown on the Documentation page.
     Now: (a) the build log gets a block right after "Sync complete." —
     `Changes since last build (<from> -> <to>): N commit(s)`, one line per
     commit (short sha, author, subject, newest first), then `Files changed:
     N` with git `--name-status` letters (capped at 50), or "First build on
     <branch>" when there's no previous build (`worker._format_changes`,
     new `GitProvider.get_changed_files`; `_record_commit_history` now
     returns what it read so there's no second log read). (b) the Build
     modal's "Preview from Git" lists the commits under the button
     (`build_preview` JSON gained `commits`). (c) `/images` has a Changes
     column opening the same commits modal as Documentation — moved to
     `partials/commits_modal.html`, and `_commit_range_for_image` moved to
     `app/services/build/history.py` as `commit_range_for_image`. No
     migration. Not done on purpose: a full line diff (too big for logs;
     the git host shows it). Committed + pushed as e63b8b4.
  7. **Changes list on the Documentation page** (asked: "make changes list
     on the version documentation"). New `ImageBuild.changed_files` JSON
     column (`[[status, path], ...]`, migration `e0944fc45ceb`), filled by
     `worker._format_changes` from the same `get_changed_files` read as the
     log. `documentation/view.html` now has a visible "Changes" card per
     image: commits newest first (subject in a `<details>` summary, full
     message inside), then a collapsible "Files changed (N)" with A/M/D
     badges, or "Files not recorded." for older builds (`files` is None).
     The table's range button is now a `#changes-<id>` anchor; the popup is
     gone from this page (Images still uses `partials/commits_modal.html`).
     The Documentation list shows an "N commits" badge per batch (one
     grouped count query). Not done: writing the changes into the saved
     Description text.
- **A session before that's work** (on top of everything below) — after a real
  "Cannot reach Docker daemon … 10.5.0.38:2376 … Connection refused" from
  Test Connection (diagnosed as dockerd not listening on TCP at all, not an
  app bug), added a TLS setup guide for a remote Docker host to `/config`.
  1. **Collapsible "How to set up a remote Docker host (TLS)"** under the
     Docker Host field (`app/templates/system_config/index.html`, a
     `guide_step` macro + inline script). Two un-named inputs (never
     submitted): host/IP, auto-filled from the Docker Host field, and the
     app's Kubernetes namespace. Five copyable command blocks (openssl
     CA/server/client certs, `daemon.json` + systemd `-H fd://` override,
     firewall, `docker --tlsverify` test, `kubectl create secret` + the
     Deployment env/volume snippet + a pod reachability check) and a step-6
     line, all filled in client-side via `textContent` from
     `__HOST__`/`__SAN__`/`__NS__` placeholders (`IP:` vs `DNS:` SAN picked
     from the host's shape). Copy buttons reuse `copy-to-clipboard.js`.
  2. **Certs are deliberately not generated by the app** — that would put
     the CA private key (root on the Docker host) in this app. No new
     route, form field or DB column. No SSH variant (the image has no ssh
     client).
  3. 1 new test (`test_index_renders_docker_tls_setup_guide`); the host
     parsing regex was checked by hand with node.
  4. **Layout fix after user report ("cut in half")**: daisyUI's `.collapse`
     is a `display: grid; overflow: hidden` box whose implicit column grew to
     the widest `<pre>`, clipping the right half. `grid-cols-1`
     (`minmax(0, 1fr)`) on the `<details>` keeps it at card width so each
     `<pre>` scrolls on its own. Also escaped `deploy/&lt;app-deployment&gt;`
     in step 5. A `{% call %}` body is raw HTML, so the bare
     `<app-deployment>` was parsed as a tag and vanished. Checked with
     headless-Chromium screenshots at 1400px and 420px widths.
  5. **Moved the guide out of the form to full page width** (user asked).
     The form is capped at `max-w-lg`, so the guide only ever got half the
     page. It's now its own collapse after `</form>`. The Docker Host field
     keeps a "Setup guide … ↓" link that opens it and jumps to it.
  6. **Docker Host field and guide only shown for the Docker engine**
     (user asked). Both carry `data-docker-only`. The server adds `hidden`
     when `build_engine != "docker"`, and a `change` listener on the Build
     Engine select toggles it live. The value is still submitted while
     hidden, so a saved Docker Host survives switching to Kaniko and back.
     1 new test (`test_docker_host_and_guide_only_shown_for_docker_engine`).
  7. **Step 4 now includes the copy** (`mkdir ~/docker-tls`, `scp
     root@<host>:/etc/docker/certs/{ca,cert,key}.pem .`). The user ran the
     test command where the files weren't, and docker failed with "open
     ca.pem: no such file or directory".
- **Two sessions before that's work** (on top of everything below) — answered "can the
  Docker build engine use a Docker host while this app runs in a pod?" (yes:
  hostPath-mount the node's socket if the node runs dockerd, or point
  `DOCKER_HOST` at a remote daemon), then made that configurable in the UI.
  1. **New `SystemConfig.docker_host`** (nullable, migration `a372a37b7529`),
     edited on `/config` under Build Engine. Validated to start with
     `unix://`, `tcp://` or `ssh://`. Blank = old behavior (the
     `DOCKER_HOST` env var / local socket).
  2. **`DockerBuildEngine(docker_host=...)`** (`app/services/build/engine.py`)
     builds one env dict (`docker_env()`) and hands it to both
     `docker.from_env(environment=...)` and the `docker buildx` subprocess, so
     the build, the image inspect, the push and the cleanup all hit the same
     daemon. `get_build_engine()` passes the configured value. TLS for a
     `tcp://` host still comes from the pod's `DOCKER_TLS_VERIFY`/
     `DOCKER_CERT_PATH` env vars (certs mounted from a Secret). Storing certs
     in the DB was not done.
  3. **"Test Connection" button** next to the field: `POST
     /config/test-docker` (`system.manage`) runs `check_docker_connection()`
     (ping + version, 10s timeout) against the *typed* (unsaved) value and
     shows the result inline. Checked by hand against a local daemon
     (connected), a closed TCP port, and a missing socket. Not tried in a
     real browser.
  4. 5 new tests (`tests/test_system_config.py`, `tests/test_build_factory.py`).
- **Three sessions before that's work** (on top of everything below) — diagnosed a
  "`/deployment-manifests` is very slow" report (started from a pasted,
  truncated `SELECT deployment_executions.* ...` query).
  1. **Root cause: `deployment_executions` had no index on `(manifest_id,
     server_id)`** — only the partial `status = 'running'` single-flight
     index. `get_current_deployment()` (`app/services/deployment/worker.py`)
     was therefore a full table scan over all deploy history, and
     `_render_index()` runs it ~3x per manifest x target-server pair per
     page load (`_manifest_live_server_ids`, `get_available_update` via
     `_manifest_update_availability`, `_manifest_delete_reasons`) — so the
     page got slower with every deploy ever made. Reproduced with a
     throwaway seeding/timing script against a local `postgres:16`
     container (not the shared 10.5.0.66 server): 40 manifests x 3 servers,
     60k executions → page 4.26s, 3.18s of it in that one query shape.
  2. **Fix**: new `ix_deployment_executions_lookup` on `(manifest_id,
     server_id, status, created_at)` in `DeploymentExecution.__table_args__`,
     migration `521777cba7ae` (autogenerated, index only). Same 60k-row
     scenario → 0.84s, now independent of history size.
  3. **Regression test**:
     `TestCurrentDeployment::test_lookup_is_served_by_an_index_not_a_full_table_scan`
     (`tests/test_deployment_worker.py`) — captures the exact SQL
     `get_current_deployment()` emits and `EXPLAIN`s it with
     `enable_seqscan = off`; confirmed red (`Seq Scan on
     deployment_executions`) without the index, green with it.
  4. **`entrypoint.sh`'s DB wait now prints why it gave up** — prompted by
     a container log of only "Database not reachable after 30 attempts,
     giving up." with no cause (the loop swallowed every exception). The
     exit message now includes host:port/db (never the password) plus the
     driver's last error — which then surfaced the real cause, point 5.
  5. **Pinned `SQLAlchemy>=2.0,<2.1` in `requirements.txt`** — the
     self-hosted pod (cluster `tebetapps3`, ns `masimple-cicd`, image
     `DEV.1.0.29.261026233316`) crash-looped with `No module named
     'psycopg'` even after the Secret's `DATABASE_URL` was a plain
     `postgresql://` (checked read-only: `envFrom` that one Secret only, no
     `env:` override). Cause: `requirements.txt` was fully unpinned, the
     2026-10-26 image build pulled SQLAlchemy 2.1, and 2.1 made psycopg
     (v3) the default driver for `postgresql://` — the image only ships
     `psycopg2-binary`. Confirmed with a fresh `pip install SQLAlchemy`
     (2.1.6 → driver `psycopg`) vs. the pinned requirements (2.0.55 →
     `psycopg2`); the private image itself couldn't be pulled to check
     directly. Needs an image rebuild to take effect; until then,
     `postgresql+psycopg2://` in the Secret works around it. Every other
     dependency is still unpinned — a lock/constraints file would prevent
     the next one of these.
  **Not done** (deliberately, measure first): the page still issues ~1,371
  queries for 40x3 pairs (N+1 — each pair re-queried 3x, plus a lazy
  `.run` load each). Cheap locally (~0.3ms/query) but each costs a network
  round-trip against a remote DB; batching the per-pair lookups into one
  query per request is the next step if the page is still slow in prod
  after this migration. Production's own `EXPLAIN` was not checked from
  this session.
- **Four sessions before that's work** (on top of everything below) — a real production
  bug report plus a cluster of small, directly-requested Workflow UX
  additions, each implemented and pushed as its own commit rather than
  batched into one.
  1. **Fixed `Exception in thread image-builder-worker` crashing the build
     worker thread in production** — reported via a real traceback ending in
     `ValueError: A string literal cannot contain NUL (0x00) characters.`
     Root cause: `app/services/build/worker.py`'s `flush_log()` writes
     `ImageBuild.build_log` straight from Docker/Kaniko subprocess output,
     which can contain a literal NUL byte Postgres text columns reject
     outright — and `_run_build()`'s `finally` block unconditionally calls
     `flush_log()` again with the same tainted buffer, so the crash re-raised
     there too, escaping the try/except meant to confine a bad build to that
     one `ImageBuild` and killing the whole worker thread. Fixed by stripping
     `\x00` in `flush_log()` itself — the one place all log content passes
     through before hitting the DB. New regression test
     `TestRunBuild::test_nul_byte_in_log_output_does_not_crash_commit`
     (`tests/test_worker.py`), confirmed to fail without the fix.
  2. **Investigated a "workflow status doesn't change to running" report** —
     traced the whole orchestrator path
     (`app/services/workflow/worker.py`'s `_tick`/`_start_step`/`_poll_loop`)
     without finding a corroborated backend bug (already extensively tested,
     all passing); did find and fix one real gap along the way, `_poll_loop`
     was missing the `db.session.rollback()`/`db.session.remove()` calls the
     build and deploy workers' own poll loops already have on a tick
     exception, so brought it in line (new
     `TestPollLoopHandlesATickException`, spy-based since
     Flask-SQLAlchemy's own `teardown_appcontext` hook already returns a
     context's connection to the pool even on an exception here — this
     wasn't the actual leak I first suspected, verified experimentally
     before writing the test). The real explanation turned out to be a UI
     mix-up, not a bug: the index page's "Status" column was always
     `Workflow.is_active` (enabled/disabled), never a run's own status — see
     point 3.
  3. **Workflows index page (`/workflows`) got a "Last Run" column, a
     rename, and auto-refresh** — requested directly, then refined once the
     actual mix-up in point 2 was identified. The old "Status" column
     (`Workflow.is_active`) is now labeled "Enabled" to stop it reading as a
     live run-status indicator; a new "Last Run" column shows each
     workflow's most recent run's date **and** its own status badge
     (queued/running/success/failed/..., linking to that run's detail page),
     computed via `Workflow.runs.order_by(...).first()` per workflow in
     `_render_index()`/new `_latest_runs_for()`
     (`app/blueprints/workflows/routes.py`). A new `/workflows/statuses`
     JSON endpoint is polled every 5s by `workflows.js`, which reloads the
     page only once a workflow's latest-run status actually changes — same
     "only reload on a real state change" pattern `images-status.js` already
     uses, rather than a blind interval reload or a full client-side
     re-render of the table's Jinja-templated badges/links/dashes.
  4. **A dashboard notification for builds awaiting review, then a dedicated
     `/workflows/review` page, then a sidebar notification dot** — three
     directly-requested follow-ups in sequence, each building on the last.
     New shared `awaiting_review_step_runs_for(user)`
     (`app/services/workflow/worker.py`) — same shared-queue authorization
     Telegram's `/review` and the web review panel already used
     independently (any `workflow.run` holder who can see the workflow, not
     just whoever triggered the run) — now backs all three: a warning banner
     on `/` (`app/templates/main/index.html`) listing every awaiting-review
     step with a link to its run; the new `/workflows/review` page listing
     the same steps with their real approve/reject forms inline, not just
     links out; and a small warning dot on the sidebar's Workflows entry
     itself (`awaiting_review_count` injected globally by `inject_menus()`
     in `app/__init__.py`, imported lazily inside the function to match this
     app's existing pattern of deferring `app.services` imports out of
     `create_app()`'s module top-level to avoid circular imports) — visible
     from any page, not just `/workflows`. The review-panel markup itself
     (previously inline, once, in `workflows/run.html`) was extracted into a
     shared `workflow_review_card` Jinja macro
     (`app/templates/partials/_macros.html`) so `run.html` and the new
     `review.html` render from one definition instead of two copies that
     could drift apart.
  New/changed tests: `tests/test_workflows_routes.py` (`TestStatuses` for
  `/workflows/statuses`; `TestIndexRendering` for the Last Run
  date+status+"Enabled" rename; new tests on `TestApproveRejectStepRun` for
  `/workflows/review` — rendering, permission gating, empty state — and the
  sidebar dot, which needed a `Menu` row seeded manually since menus aren't
  auto-seeded under `TestingConfig`), `tests/test_main.py`
  (`TestAwaitingReviewNotification`), `tests/test_workflow_worker.py`
  (`TestPollLoopHandlesATickException`). 1086 → 1102 tests; full suite
  re-run clean after each of the four points above, not just at the end —
  each was its own commit and push, per direct request.
- **Five sessions before that's work** (on top of everything below) — a full Discord bot
  integration, feature-parity with the existing Telegram integration (both
  directions: outbound notifications and inbound commands). Scoped up front
  via AskUserQuestion (Discord Gateway WebSocket transport, not an HTTP
  Interactions endpoint — this app is routinely deployed with no public
  HTTPS, the same reason Telegram uses long-polling; native slash commands
  + message components, not privileged-intent plain-text DM commands; full
  command parity, not notifications-only), then planned via plan-mode
  (2 Explore agents surveyed the existing Telegram implementation in full,
  a Plan agent validated/detailed the Gateway protocol design and caught a
  real design bug — see point 2 below — before implementing).
  1. **New shared module `app/services/bot_shared.py`**, extracted out of
     `app/services/telegram/worker.py`/`helpers.py` before adding Discord,
     so neither provider duplicates the provider-agnostic pieces:
     `DEPLOY_ACTIONS`/`GROUP_ACTION_PREFIX`/`GROUP_ACTION_LOOKUP`/
     `BUILD_GROUP_ACTIONS` (the deploy/update/stop/restart action table and
     group-callback-token maps), the group-resolution helpers
     (`_group_hash`, `_manifests_in_group`, `_groups_among`,
     `_builders_in_group`, `_single_version_groups_among`,
     `_target_manifests`, `_accessible_with_servers`, `_currently_live`),
     the build-prefill wrappers (`_build_prefill_for`,
     `_group_build_prefill_for`, `_build_is_ready`), `format_review_summary`,
     and the notification dedup guards (`_is_workflow_driven_batch`,
     `_is_workflow_driven_run`, `_deploy_label`). Telegram's own modules
     were refactored to import (re-export) from here rather than keeping a
     second copy — confirmed safe since `tests/test_telegram_worker.py`
     imports these by path through `telegram.worker`, which still resolves
     identically after the re-export (Python binds imported names into the
     importing module's namespace); all 59 existing Telegram tests pass
     unchanged after the refactor (5 needed their `compute_build_prefill`
     monkeypatch target moved from `telegram.worker` to `bot_shared`, since
     that's where the call now actually happens). One new generalization
     along the way: Telegram's `_resolve_group_build_target` (took a
     notifier and replied inline on failure) became provider-agnostic
     `resolve_group_build_target(user, group_hash) -> (builders,
     group_name, error_or_None)` in the shared module, with each provider's
     own thin wrapper doing the reply — worth the signature change since a
     version-mismatch check drifting between two independently-maintained
     copies would be a real correctness bug, not just style.
  2. **`app/services/discord/` package** (`client.py`, `gateway.py`,
     `worker.py`, `helpers.py`), mirroring `app/services/telegram/`'s
     layout wherever Discord's protocol allows, differing where it
     genuinely can't:
     - **`gateway.py`** — hand-rolled Gateway WebSocket protocol state
       machine on top of the new `websocket-client` dependency (added to
       `requirements.txt` — no async library anywhere in this app, so a
       synchronous WebSocket client was the only fit): fetches the connect
       URL via `GET /gateway/bot` fresh each attempt (not hardcoded, so
       `session_start_limit.remaining` can be checked), Identify
       (`intents: 0` — `INTERACTION_CREATE` isn't gated by any intent, so
       none, privileged or not, is needed at all) vs. Resume decided by
       close-code + held session state, a jittered heartbeat sub-thread
       with missed-ACK zombie detection (closes and lets the outer loop
       reconnect), and real exponential backoff (1s→60s, capped, reset
       after a connection survives 60s) rather than Telegram's flat 5s
       retry, since Discord penalizes reconnect storms. Covered by a
       dedicated `tests/test_discord_gateway.py` (13 tests) driving the
       op-code state machine directly against a fake `ws` object — no real
       socket/thread, the one part of this feature that genuinely can't be
       exercised against live Discord infrastructure in CI.
     - **`worker.py`** — same `_become_poll_leader` Postgres advisory-lock
       pattern as Telegram (new key `917_442_102`, distinct from Telegram's
       `917_442_101`), but a `_supervise` loop instead of a poll loop:
       Discord's Gateway is a persistent connection, not a one-shot
       long-poll, so this loop's job is starting/stopping a background
       `discord-gateway` thread as config changes, actively tearing down a
       live connection the moment `discord_bot_commands_enabled` is turned
       off (not just skipping an iteration, which is all Telegram's
       already-connectionless tick needs to do). Command/interaction
       dispatch structurally mirrors Telegram's three-tier
       `action.partition(":")` scheme (group-deploy, group-build,
       single-UUID — reusing the shared module's tables verbatim), with
       Discord's real protocol differences handled explicitly: Discord's
       5-ActionRow-per-message cap (not "25 buttons" — an early design
       mistake a Plan agent's validation pass caught) meant every "pick one
       of N" list (`/run`, `/status`, `/review`, `/build`, `/deploy` &
       friends) uses a String Select component instead of Telegram's
       one-button-per-row inline keyboard, with confirm/cancel and
       approve/reject pairs staying literal 2-button rows. The 4 AI-backed
       build-prefill interactions (`build`/`bconfirm`/`gbuild`/`gbconfirm`
       — `compute_build_prefill` has real, unbounded latency) can't run
       inline against Discord's 3-second interaction-ack deadline the way
       Telegram's synchronous single-round-trip model allowed: these now
       ack with a deferred response immediately, then hand off to a bounded
       `concurrent.futures.ThreadPoolExecutor(max_workers=8)` which does
       the real prefill work and `PATCH`es the followup — keeping the
       Gateway's own read thread free to keep heartbeating (a slow AI call
       running inline there would starve heartbeats, get the connection
       zombie-killed, and risk blowing the ack deadline on the very
       reconnect it caused). Command registration (`PUT
       /applications/{id}/commands`) happens on every Gateway `READY`
       (idempotent bulk overwrite) rather than needing Telegram's
       "register once" flag.
     - **`client.py`** — thin `requests`-based REST wrapper (DM channel
       open/send, bulk command registration, interaction
       respond/defer/followup endpoints), same shape as
       `TelegramNotifier`. **`helpers.py`** — near-verbatim `notify_*` port
       of Telegram's (same guard-clause order, same never-raises contract),
       swapping in `DiscordClient`'s DM send and Button components in place
       of Telegram's inline keyboard for the review Approve/Reject pair.
  3. **`User.discord_user_id`** (mirrors `telegram_chat_id`, admin/self-
     entered, "plausibly numeric" validation only — `^\d{17,20}$`, no
     leading `-` since Discord snowflakes are never negative, unlike a
     Telegram chat ID) and 4 new `SystemConfig` fields
     (`discord_notifications_enabled`, `encrypted_discord_bot_token`,
     `discord_bot_commands_enabled`, `discord_application_id` — the last
     one NOT secret, needed for the command-registration/followup REST
     URLs; no Discord equivalent of `telegram_last_update_id`, since a
     Gateway Resume's session state is inherently in-memory/per-connection
     and a fresh reconnect on restart is a valid, cheap fallback).
     Migration `0ac24b6bdb62` — hand-added `server_default='false'` to the
     two new NOT NULL booleans (Alembic's autogenerate doesn't infer one
     from the model's Python-side `default=False`, and `system_configs`
     already has an existing singleton row to backfill — same fixup this
     repo's own `telegram_notifications_enabled`/
     `telegram_bot_commands_enabled` migrations needed before it).
  4. **Mirrored form/route/template fields** across `account`, `users`, and
     `system_config` blueprints (Discord User ID next to Telegram Chat ID
     everywhere it appears; a new "Discord Integration" card on `/config`
     next to "Telegram Integration", sharing its Security Notification
     Recipient dropdown rather than duplicating it) — and the 5 existing
     Telegram notification call sites (`workflow/worker.py`'s
     `finish_step`/`_start_step`, `build/worker.py`'s
     `_claim_next_job`/`_update_batch_status`, `deployment/worker.py`'s
     `_claim_next_job`/`_update_run_status`, `auth/routes.py`'s `login()`
     security alerts) each gained an identical, independent Discord call
     right alongside — both are best-effort/never-raising, so calling both
     unconditionally is safe even when only one provider is configured for
     a given user. Forgot-password reset links deliberately stay
     Telegram-only (not part of this feature's scope).
  5. **New tests**: `tests/test_discord.py` (19, mirrors `test_telegram.py`
     — client REST behavior + every `notify_*`'s guard clauses),
     `tests/test_discord_worker.py` (21, mirrors `test_telegram_worker.py`'s
     white-box style at the interaction level — no `_tick()` equivalent to
     call since dispatch is event-driven, not polled; includes ordering
     assertions for the 4 deferred build interactions: ack before
     `compute_build_prefill`, followup after), `tests/test_discord_
     gateway.py` (13, op-code state machine in isolation). 1026 → 1079
     tests; full suite re-run clean after the `bot_shared.py` extraction
     specifically, and again after wiring in the 5 notification call
     sites, to catch anything the refactor reasoning missed.
  **Not done this session** (out of scope, no infrastructure to test
  against): actually creating a Discord Application/Bot and exercising this
  end-to-end against real Discord infrastructure — the Gateway protocol and
  interaction-ack timing genuinely can't be verified by the automated suite
  alone, called out explicitly in the plan's own verification section.
  6. **A same-session follow-up**: replaced a couple of "type a command
     manually" instructions with real Discord buttons, and gave the
     Discord-only message copy a friendlier pass — scoped up front via
     AskUserQuestion (Discord only, not Telegram; which messages: the
     `/run` confirmation, build/deploy/run-finished notifications, and the
     awaiting-review notification), then a mid-turn follow-up asked for
     warmer tone generally, then planned via plan-mode before implementing.
     - The `/run` confirmation's old "Use /status to check progress" text
       is now a real **Check Status** Button (`custom_id=f"status:
       {run.id}"`) that re-enters the exact same `_handle_status_select`
       `/status`'s own select already dispatches through — no new handler.
       `notify_run_finished` reuses the identical button (see
       `status_components()`, `app/services/discord/helpers.py`), so a
       finished-run push notification also needs nothing typed to check on
       it — entirely avoids needing a web link for this one.
     - `notify_deploy_finished`/`notify_build_finished`/
       `notify_awaiting_review` gained a **View Details**/**View in app**
       Link-style Button (style `5`, opens client-side, no bot round-trip)
       to `deployment_runs.detail`/`images.list_images`/`workflows.view_run`
       respectively — the first because there's no per-build detail page in
       this app at all (reuses the same `images.list_images` target the
       existing web success-flash link already points at,
       `app/blueprints/builders/routes.py:595`), the last because the web
       review panel can edit a Version Bump/Change Type the AI didn't
       confidently suggest, which Discord's approve-as-is-only buttons
       already explicitly punt back to the web UI for.
     - **The real design problem**: these three notifications fire from a
       background worker thread with only `app.app_context()`, no live
       HTTP request, and `url_for(..., _external=True)` raises outside one
       unless `SERVER_NAME` is configured — confirmed by grep that both
       existing `_external=True` call sites in this repo (forgot-password,
       an error-log share link) only ever run from a real request handler.
       Deliberately did **not** set a global `app.config["SERVER_NAME"]`
       to fix this — Flask then rejects any real request whose Host header
       doesn't match it exactly, a real risk given this app is reached by
       different hostnames/IPs across environments (bare-metal dev, a
       Podman trial by IP, various clusters). Instead: new
       `SystemConfig.app_base_url` (String, nullable, admin-set on
       `/config`'s existing General card — migration `3037a33b2e3e`) plus
       `app/services/discord/helpers.py`'s new `_external_url(endpoint,
       **values)`, which wraps a real `url_for(..., _external=True)` call
       in `current_app.test_request_context(base_url=config.app_base_url)`
       — Flask's own supported pattern for building a URL from outside a
       request, transient and thrown away immediately, touching no global
       config and risking no real request routing. Returns `None` (never
       raises) when `app_base_url` is unset, and every caller just omits
       the button in that case — same "auxiliary feature must never break
       the main flow" contract `notify_user` itself already follows.
     - Tone pass across `app/services/discord/worker.py`'s and `helpers.py`'s
       message strings (list prompts, permission/not-found/cancelled
       replies, `HELP_TEXT`, the build/group-build summaries) — warmer
       wording, no emoji anywhere (tried emoji first, including real
       Discord button `emoji` fields on the Confirm/Cancel and
       Approve/Reject pairs; removed everywhere per direct follow-up
       request). Deliberately left `format_review_summary`
       (`app/services/bot_shared.py`) untouched since it's shared with
       Telegram, and touching it would've leaked the tone change into a
       bot this follow-up's scope explicitly excluded.
     - New tests: a `test_discord_worker.py` case confirming the `/run`
       confirmation's button (not typed text) actually re-enters
       `_handle_status_select` when tapped; a new `TestNotificationButtons`
       class in `test_discord.py` (6 tests) covering each of the 3 Link
       buttons' presence/URL when `app_base_url` is set, their graceful
       omission when it isn't, and that `notify_run_finished`'s button is
       the interactive kind, not a Link. A handful of existing assertions
       on old exact/substring message text were updated to match the new
       copy (`test_status_select_rejects_someone_elses_run`,
       `test_reject_review_fails_the_step`,
       `test_build_cancel_is_immediate_not_deferred`). 1079 → 1086 tests;
       full suite re-run clean (an earlier run showed spurious failures in
       unrelated files purely from two `pytest` processes hitting the same
       Postgres test DB concurrently — a re-run by itself was clean).
- **Six sessions before that's work** (on top of everything below) — Deploy/Update/
  Restart's rollout wait (see the prior session's work just below for how
  that wait itself was added) now stops immediately on an obviously-fatal
  pod state instead of blocking out the full configured timeout — requested
  directly, then designed via plan-mode (AskUserQuestion locked the trigger
  set/poll interval/multi-target scope up front, then a Plan agent detailed
  the implementation) before implementing.
  `app/services/deployment/kubernetes_provider.py`'s `_wait_for_rollout()`
  used to just block on `kubectl rollout status --timeout=Ns`, which itself
  never reports failure early — a pod stuck in `CrashLoopBackOff`/
  `ImagePullBackOff`/etc. still held the app's single-flight deploy slot for
  the whole configured timeout (up to 1800s) before failing. New
  `FAIL_FAST_WAITING_REASONS` (`CrashLoopBackOff`, `ImagePullBackOff`,
  `ErrImagePull`, `InvalidImageName`, `CreateContainerConfigError`,
  `CreateContainerError`) is checked against every matching pod's
  `state.waiting.reason` (main and init containers alike) via new
  `_pod_fail_fast_reason()`, itself resolved from each rollout target's own
  `spec.selector.matchLabels` (now also extracted by `_rollout_targets()` —
  an absent/empty selector, or one expressed only via `matchExpressions`,
  just falls back to the old timeout-only behavior for that target, never an
  error). `_wait_for_rollout()`'s blocking per-target `_run_kubectl` call was
  replaced with new `_run_rollout_status_poll()`, which runs `kubectl
  rollout status` as its own `subprocess.Popen` and polls it every 3s (new
  `ROLLOUT_POLL_INTERVAL_SECONDS`) — checking natural completion first, then
  its own `hard_deadline` (Popen has no built-in `timeout=` like
  `subprocess.run`, so this replaces that), then the fail-fast probe — with
  the fail-fast probe running before the very first sleep so a bad state is
  caught immediately rather than after a full poll cycle. A detected
  fail-fast reason terminates the process (new `_terminate_process()`,
  reusing `stream_pod_logs()`'s own terminate/wait/kill-fallback idiom) and
  **aborts the whole wait right there** — for a manifest bundling several
  workloads, no remaining target is even started — since one workload
  already in one of these states means the deploy has already failed. An
  *ordinary* rollout failure/timeout (no fail-fast reason seen) keeps the
  pre-existing behavior of still attempting every remaining target.
  `tests/test_kubernetes_provider_wait_for_ready.py` grew from 12 to 26
  tests: the 6 pre-existing rollout-status tests were ported from mocking
  `subprocess.run` directly to a new `_FakePopen`/`_popen_factory` pair (a
  scripted `.poll()` sequence drives natural-exit-vs-still-running, same as
  a real Popen) with no behavior change; 7 new tests cover fail-fast
  aborting before the timeout, one target's fail-fast aborting the rest of a
  3-target manifest, an unselected/selector-less manifest falling back to
  timeout-only behavior unchanged (and never even calling the pod probe), a
  failing/erroring pod probe not crashing or being mistaken for fail-fast,
  and a fail-fast reason that only appears after the process already exited
  naturally never being checked; plus a parametrized test over all 6 trigger
  reasons and one for an init-container match, both directly against
  `_pod_fail_fast_reason()`. `APP_SUMMARY.md`'s "Rollout Wait Timeout
  (seconds)" paragraph was updated to describe this fail-fast behavior
  alongside the existing timeout description. No migration needed — no
  model/schema change, this only changes `KubernetesProvider`'s own internal
  polling.
- **Seven sessions before that's work** (on top of everything below):
  1. **Deploy/Update/Restart now waits for the rollout to actually become
     Ready before counting as a success, with a configurable timeout** —
     planned via plan-mode (AskUserQuestion locked the design up front, then
     a Plan agent detailed it) before implementing. Previously a
     `DeploymentExecution` was marked `"success"` the instant `kubectl apply`
     exited 0, never confirming the resulting pods actually came up healthy
     (the separate live-status poller only checks the resource still
     *exists*, not that it's *ready*). New `DeploymentManifest.
     wait_for_ready_timeout_seconds` (Integer, default 300, `0` = skip the
     wait — migration `77f615f52447`) travels with the manifest itself, so
     both manual triggers and Workflow-resolved manifests get it for free
     with zero orchestrator changes (a Workflow deploy step already just
     watches `DeploymentRun.status` for a terminal value).
     `KubernetesProvider.apply()`/`.restart()`
     (`app/services/deployment/kubernetes_provider.py`) now accept
     `wait_timeout_seconds`: after a successful apply, new
     `_rollout_targets()`/`_wait_for_rollout()` parse the rendered manifest
     YAML for every Deployment/StatefulSet/DaemonSet document and run
     `kubectl rollout status <kind>/<name> [-n <namespace>] --timeout=Ns` for
     each, against **one shared deadline** (not a fresh timeout per
     resource) so a manifest bundling several workloads can't multiply how
     long it holds the app's global single-flight deploy slot
     (`ix_deployment_executions_single_running`) — this wait runs
     synchronously inside the deploy worker, so every other queued deploy is
     blocked for its duration (a deliberate, precedented tradeoff — Kaniko
     builds already hold their own single-flight slot for up to 3600s), and
     the manifest form's new "Rollout Wait Timeout (seconds)" field (capped
     at 1800s) calls this out directly.
     `CustomAPIProvider`/`base.DeploymentProvider` accept and silently
     ignore `wait_timeout_seconds` — no rollout concept for "api"-type
     targets, matching the existing `get_live_status`/`restart`
     `NotImplementedError` pattern there. New
     `tests/test_kubernetes_provider_wait_for_ready.py` (12 tests: skip
     cases, namespace present/absent, multi-kind manifests, one-of-several
     failing, the shared-deadline math, restart threading the kwarg into its
     own apply() call, CustomAPIProvider ignoring it); `test_deployment_worker.py`
     (+3) and `test_deployment_manifests.py` (+6) cover the worker plumbing
     and the new form field/validation (including the classic WTForms
     `DataRequired`-treats-`0`-as-empty gotcha — used `Optional()` instead so
     the meaningful "0 = skip" value isn't rejected). Also had to fix a
     handful of pre-existing `monkeypatch.setattr(KubernetesProvider, "apply"/
     "restart", lambda self, yaml: ...)` two-arg lambdas across
     `test_deployment_worker.py` and `test_build_deploy_notifications.py`
     that broke once the worker started always passing the new
     `wait_timeout_seconds=` kwarg — caught by a full-suite run, not by
     the targeted test files alone.
  2. **Deployment Manifests index page: each manifest group's card now
     starts collapsed** instead of always showing its full manifest table —
     requested directly, not via plan-mode.
     `app/templates/deployment_manifests/index.html` — the group name,
     manifest-count badge, and action buttons (Deploy/Update/Restart/Stop
     Group) stay outside the collapse and always visible/clickable, so
     acting on a whole group never requires expanding it first; only the
     drag-to-reorder hint text and the manifest table itself sit inside a
     checkbox-driven daisyUI `collapse collapse-arrow` (no `checked`
     attribute, so it starts closed) — the same no-JS pattern already used
     for Documentation's Filters section. The "Ungrouped" table (not a real
     group) was left as-is. No JS/backend/migration changes were needed;
     SortableJS's drag-reorder still initializes fine against the collapsed
     table since daisyUI hides collapse content via a zero-height grid row,
     not `display:none`.
- **Eight sessions before that's work** (on top of everything below) — pressing Build,
  Deploy, Update, Stop, or Restart (single or "Whole group") on the
  Builders / Deployment Manifests index pages no longer navigates away to
  the Images / Deployment Runs list on success — it stays on the same
  index page, with the success flash message itself now containing a
  "View in Images" / "View in Deployment Runs" link
  (`markupsafe.Markup`-wrapped, since Jinja autoescapes plain `flash()`
  strings by default) instead. Requested directly, not via plan-mode.
  `app/blueprints/builders/routes.py`'s `build()` now redirects to
  `builders.index` (was `images.list_images`); `app/blueprints/
  deployment_manifests/routes.py`'s shared `_trigger_deploy_action()`/
  `_trigger_teardown_style_action()` (covering `deploy()`/`update()`/
  `stop()`/`restart()` alike, single-manifest or group) now redirect to
  `deployment_manifests.index` (was `deployment_runs.index`). The
  Deployment Pods `restart_workload()` action already redirected back to
  its own originating page, so it needed no change. Error-path redirects
  (validation failures, "nothing to do") were already same-page and are
  unchanged. Six existing `tests/test_deployment_manifests.py` assertions
  on the old `/deployment-runs/` redirect path were updated to
  `/deployment-manifests/` accordingly; no new tests added since this is a
  redirect-target/flash-content change to already-covered routes, not new
  behavior. No migration needed.
- **Nine sessions before that's work** (on top of everything below) — the Telegram bot
  integration (previously Workflow-only: `/run`/`/status`/`/review`) can now
  also trigger manual, non-Workflow Builds and Deployment Manifest
  actions — requested directly, not via plan-mode. No migration needed.
  1. **`/build`** (`app/services/telegram/worker.py`) — a linked user
     holding `builder.build` picks an active, accessible Builder with a
     `default_branch` set; the bot then runs
     `services.build.prefill.compute_build_prefill()`, the exact same
     "Preview from Git" engine the web trigger modal's AJAX preview uses,
     and only offers a one-tap "✅ Confirm build" when Bump Type, at least
     one Object (matched or new), and Change Type all resolved confidently
     — otherwise it explains what's missing and points back to the web UI,
     the same escape hatch `/review` already uses for build-metadata
     approval (Telegram has no form to fill in a missing field). Confirming
     recomputes the prefill fresh rather than trusting the earlier
     preview's values (callback_data can't carry object names/description —
     Telegram's 64-byte limit), then calls the same
     `build/worker.enqueue_build_batch()` the web `builders.build()` route
     calls, resolving objects via `Object.resolve()` the same way.
  2. **`/deploy`, `/update`, `/stop`, `/restart`** — a linked user holding
     the matching `deployment.deploy`/`.update`/`.stop`/`.restart`
     permission picks a manifest to act on. Table-driven
     (`DEPLOY_ACTIONS`) single handler
     (`_handle_manifest_action_callback`) re-implements the same checks
     `deployment_manifests.routes._trigger_deploy_action`/
     `_trigger_teardown_style_action` make server-side: `deploy`/`update`
     refuse a disabled (`is_active=False`) manifest, `stop`/`restart`
     deliberately don't (an archived-but-still-live manifest must stay
     stoppable — same reasoning as the web routes); all four re-check
     manifest + every target server's accessibility at callback time, not
     just at list-build time (a stale button — access revoked, or the
     manifest disabled/deleted, in between — must still be caught here).
     `/stop`/`/restart` only list manifests currently deployed on at least
     one target server (`is_currently_deployed`), so a tap is never a
     guaranteed "nothing currently deployed" dead end. All four funnel into
     the same `deployment/worker.enqueue_deployment_run()` the web routes
     call.
  3. **A manifest belonging to a `group_name` also gets a "Whole group: X"
     button** alongside its individual one, requested directly as part of
     this session's scope (confirmed via AskUserQuestion up front, along
     with the AI-prefill-approve-as-is approach for Build above) — tapping
     it deploys/updates/stops/restarts every member manifest together, in
     the same ascending-for-deploy/descending-for-teardown `manifest.order`
     sequence the web UI's own group actions use. Telegram's `callback_data`
     is capped at 64 bytes and can't embed every member's UUID, so the
     button instead encodes a short SHA-1 hash of the group name
     (`_group_hash`); the callback resolves it back to the real manifest set
     via `_manifests_in_group`, scanning distinct group names for a hash
     match (collision risk negligible at this app's real scale — a handful
     of groups, not thousands). A single-member group doesn't get a
     redundant group button (`_groups_among` only returns groups with more
     than one eligible member).
  4. **`/build` got the same "Whole group: X" treatment as a same-session
     follow-up request** — a `Builder.group_name` group also gets a group
     button (`_single_version_groups_among`/`_builder_keyboard`), reusing
     `_group_hash`/the same `_groups_among` helper (works unchanged against
     Builder too, since it only reads `.group_name`). One extra constraint
     Build's group has that Deploy's doesn't: `builders.routes.build()`
     hard-rejects a build spanning more than one Version, so a group button
     is only offered when every eligible member already shares one
     (checked again at callback time via `_resolve_group_build_target`, in
     case membership drifted between the list being shown and the tap) —
     otherwise it would be a guaranteed-fail tap. The group flow mirrors the
     single-builder one exactly: `gbuild:<hash>` runs
     `compute_build_prefill()` across every member's commits and only shows
     `gbconfirm`/`gbcancel` when confident; `gbconfirm` recomputes fresh and
     calls `enqueue_build_batch()` once with all members'
     `(builder, branch)` pairs, producing one `BuildBatch` covering the
     whole group (same as the web UI's own "Build Group" button).
  5. **No new notification wiring was needed** — `notify_build_started/
     finished` and `notify_deploy_started/finished`
     (`app/services/telegram/helpers.py`) already fire on every manually
     (non-Workflow-)triggered build/deploy regardless of whether it was
     triggered via Telegram or the web, as long as `requested_by`/
     `triggered_by` is set; Telegram-triggered ones just needed to actually
     set that field, same as the web routes already did.
  New `BOT_COMMANDS`/`HELP_TEXT` entries for all five commands. 41 tests
  now in `tests/test_telegram_worker.py` (29 new): permission gating,
  active/accessible/has-target-servers listing filters, single- and
  whole-group action success + activity-log attribution, the
  disabled-manifest and "nothing currently deployed" edge cases for
  deploy/stop, the AI-prefill confident-vs-not-confident branches (plus
  Confirm/Cancel) for Build, and the mixed-Version group-build rejection.
- **Ten sessions before that's work** (on top of everything below) — two independent bug
  fixes in the Deployment/Workflow pipeline, found via direct user reports
  rather than the test suite. No migration needed for either. Two commits,
  `45464ac` and `95d3b93`.
  1. **A Deployment Manifest "Restart" now re-resolves the manifest fresh
     before tearing down and reapplying, instead of blindly replaying
     whatever YAML was last deployed** (`app/services/deployment/worker.py`
     `_run_deployment`) — reported as "restarting to refresh a Secret
     doesn't update it, only Stop+Deploy does." Root cause:
     `run_action == "restart"` reused `execution.source_execution.
     rendered_yaml` (the previous deploy's cached output) verbatim, on the
     theory that "a restart doesn't change what's running, so there's
     nothing to re-resolve" — true for the image/version, false for a
     Secret's own literal YAML content or any other manifest edit made
     since that last deploy. Restart now calls `resolve_manifest(manifest)`
     the same way `deploy` does, then delete+applies the fresh result — so
     it also picks up a newer image if a `{{SYS:VERSION}}` placeholder now
     resolves to "latest," a real behavior change from "recycle exactly
     what's running" to "Stop+Deploy via one click," called out in the
     Restart confirmation modal's copy
     (`app/templates/deployment_manifests/index.html`). New regression
     test `test_restart_reresolves_instead_of_replaying_stale_content`
     (`tests/test_deployment_worker.py`) edits a manifest's `yaml_content`
     between deploy and restart and asserts the new content reaches both
     the stored execution and what's actually applied.
  2. **Fixed the Workflow orchestrator starting the same step 2–3 times on
     one "Run" click** — reported with a screenshot showing three duplicate
     "running" Build rows all as step #1 for a single trigger. Root cause:
     `entrypoint.sh` runs gunicorn with `--workers 3`; each worker
     *process* starts its own `workflow-orchestrator` background thread
     (`app/services/workflow/worker.py` `start_worker`), and its
     `_worker_started` guard is a process-local global — it only stops a
     second thread in the *same* process, not the other two processes' own
     threads (identical root cause, different symptom, to the Telegram
     `getUpdates` 409 bug fixed in an earlier session — see below). Since
     `_tick()`'s `WorkflowRun.query.filter_by(status="queued")` had no row
     locking, all three processes' threads could see the same queued run
     within the same ~2-second poll window and each call `_start_step()`
     on it, each enqueueing its own `BuildBatch`. Fixed by adding
     `.with_for_update(skip_locked=True)` to both of `_tick()`'s queries
     (queued and running runs) — the exact `SELECT ... FOR UPDATE SKIP
     LOCKED` claiming pattern the build/deploy workers already use safely,
     just never applied here. New test
     `TestTickSkipsLockedRuns::test_skips_a_run_locked_by_another_
     connection` (`tests/test_workflow_worker.py`) holds the target row's
     lock open on a second, independent DB connection (a real thread race
     turned out to be too timing-dependent to assert on reliably — both
     racing threads' plain SELECTs can easily complete before either
     commits on a fast local test DB, whether or not the fix is present)
     and asserts a concurrent `_tick()` skips it while locked, then picks
     it up cleanly once released; run on a bounded background-thread join
     so a missing fix fails fast with a clear message instead of hanging
     the suite (confirmed: without the fix, the racing `_tick()`'s own
     `UPDATE` blocks on the held lock rather than skipping past it).
     **Not yet redeployed** — the reporting user's own instance (a
     different machine this session has no access to) still has the three
     duplicate rows from before the fix; they're inert leftovers (no
     corruption, just wasted redundant builds), and that one run will keep
     showing 3x "Build" until this fix is actually deployed there.
- **Eleven sessions before that's work** (on top of everything below) — the "kaniko" build
  engine now actually works, for a self-hosted deploy onto a real
  Kubernetes + CRI-O cluster (<CLUSTER_NAME>) with no Docker-compatible socket
  to mount at all. No migration needed. Two commits, `928fa53` and
  `ec85143`.
  1. **`KanikoBuildEngine` rewritten to launch kaniko-executor as its own
     Kubernetes Job, not a bare subprocess** (`app/services/build/engine.py`)
     — an earlier session had disabled "kaniko" as a selectable Build
     Engine after a subprocess-run kaniko build corrupted the live app
     container's own filesystem (no daemon/chroot of its own). Re-enabled
     in `factory.py`/`system_config/forms.py` now that it's isolated in its
     own pod instead. The Job shares the app's own hostPath-backed volume
     (new `KANIKO_WORKSPACE_HOST_PATH` env var, must match the app
     Deployment's own hostPath) so it sees the exact repo clone `context_dir`
     already points at, and is pinned to the app pod's current node (new
     `NODE_NAME` Downward-API env var) since hostPath is node-local.
     Registry creds go in via a per-build Secret mounted at kaniko's
     expected config path, deleted (with the Job) after each build.
     `k8s/deployment.yaml` gained a `ServiceAccount`/`Role`/`RoleBinding`
     (Jobs/Pods+logs/Secrets, in-namespace) and wires `serviceAccountName`/
     `NODE_NAME`/`KANIKO_WORKSPACE_HOST_PATH` into the Deployment.
     `Dockerfile` no longer embeds the `kaniko-executor` binary (dead
     weight now — kaniko runs as its own pod using the official image, not
     a copy baked into this app's image). `tests/test_build_engine.py`
     rewritten for the Job-based flow; `test_build_factory.py`/
     `test_system_config.py` updated for "kaniko" being a normal choice
     again.
  2. **Fixed two bugs found by actually running a build against the real
     cluster** — `kubectl logs -f job/<name>` doesn't wait for a
     slow-starting pod by default; it failed immediately with `"container
     ... is waiting to start: ContainerCreating"` instead of retrying,
     confirmed via the user's own terminal output. Now passes
     `--pod-running-timeout=300s` explicitly. Separately, the fallback
     `KANIKO_JOB_STATUS_TIMEOUT_SECONDS` (waited for the Job to report
     succeeded/failed once log streaming ends) was left at 60s — nowhere
     near enough for a real image build — raised to 3600s, matching
     `DockerBuildEngine`'s own lack of any build-duration timeout.
  3. **Two DeploymentManifest DB rows edited/created directly (not via
     git)**, since this app deploys itself and the changes above needed a
     live manifest to actually take effect: the existing `MASIMPLE-CICD`
     manifest (deploys to <CLUSTER_NAME>) gained `serviceAccountName:
     masimple-cicd-builder`, the `NODE_NAME` env var, and
     `KANIKO_WORKSPACE_HOST_PATH` (set to `/home/<user>/masimple_cicd/data`,
     matching its existing hostPath). A new `MASIMPLE-CICD-RBAC` manifest
     was created (also targeting <CLUSTER_NAME>) holding the ServiceAccount/
     Role/RoleBinding from `k8s/deployment.yaml` — **created but not yet
     deployed** (<CLUSTER_NAME>'s client cert was already known-expired since
     2026-08-09, so deploying it was deliberately not attempted this
     session).
  - **Still open**: this app builds/deploys *itself*, so the fixes in (2)
    above only take effect once a new image containing them is actually
    built and deployed — but building that image through this same
    cluster's kaniko path would hit the very same (now-fixed-in-source,
    not-yet-fixed-in-the-running-pod) bug. A one-time bootstrap build/push
    from outside the current broken loop (e.g. `docker build`/`docker push`
    from a workstation with real Docker, or any other CI already
    available) is needed to break the cycle; after that, kaniko builds
    through this app — including future builds of itself — should work
    end-to-end. The RBAC manifest also still needs an actual Deploy once
    <CLUSTER_NAME>'s cert is sorted.
- **Twelve sessions before that's work** (on top of everything below) — commit messages
  now drive Bump Type/Object(s)/Change Type more directly, plus a way to
  actually try that out and understand it from `/ai-settings`. No
  migration needed for any of it.
  1. **Object(s)/Change Type are now read straight out of the commit
     messages first, only falling back to the AI's own guess when nothing
     matched directly** — Bump Type already worked this way (Conventional
     Commits regex, `bump_heuristic.suggest_bump_type`, never AI); this
     extends the same priority to the two AI-assisted fields. New
     `_match_existing_from_commits()`/`_name_appears_in_text()`
     (`app/services/ai/build_prefill.py`) do a whole-word, case-insensitive
     search for each *existing* Object/Change Type name literally spelled
     out anywhere in the commit messages — found matches are used as-is,
     no AI call needed for that field; `suggest_metadata()` still always
     calls the AI too (still the only way to get `description`, and the
     only way to discover a genuinely *new* Object name), but a direct
     match now wins over whatever the AI guessed for the same field.
     Bonus: since direct matches don't depend on the AI succeeding at all,
     they now survive even when no AI provider is configured or the call
     fails — previously a broken AI setup meant every field came back
     blank; now only the AI-only parts (`description`, brand-new Object
     suggestions) do.
  2. **`major:`/`minor:`/`patch:` are now recognized as an explicit Bump
     Type prefix, taking priority over everything else** — requested after
     confirming (by testing directly) that writing e.g. `Major: ...` was
     previously silently misclassified as `patch`, since
     `bump_heuristic.classify_commit()` only ever mapped `feat`/`feature`
     to minor and a `!`/`BREAKING CHANGE` marker to major; the word
     "major" itself wasn't recognized at all. `classify_commit()` now
     checks for a literal `major`/`minor`/`patch` type-word prefix first,
     before the `!`/`BREAKING CHANGE`/`feat` checks — so an explicit word
     wins even over a conflicting marker on the same line (e.g.
     `minor!: ...` resolves to `minor`, not `major`), on the reasoning
     that the developer explicitly stating their intent is the clearest
     possible signal.
  3. **A "How does the 'Preview from Git' autofill work?" note, with
     worked examples, on `/ai-settings`** — a plain-language explanation of
     the above (Bump Type is heuristic-only/never AI; Object(s)/Change
     Type check the commit message directly before ever asking the AI;
     Description is always AI-drafted) plus side-by-side commit-message
     examples showing a well-labeled message resolving three of four
     fields without any AI guessing versus a vague one leaving more for
     the AI to work out. Uses the same collapse-arrow (checkbox-driven, no
     JS) pattern as Documentation's Filters section.
  4. **A "Test a commit message" tool, also on `/ai-settings`, in its own
     collapsible** — type one or more commit messages (one per line) and
     see exactly what Bump Type/Object(s)/Change Type/Description would
     come out, using the *real* `suggest_bump_type`/`suggest_metadata`
     functions, not a simulation — without needing a real git commit or
     build trigger to find out. New `TestCommitMessageForm`
     (`app/blueprints/ai_settings/forms.py`) and `test_commit_message`
     route (same `aiprovider.manage` permission gate as the rest of the
     page); nothing is persisted, the page just re-renders directly with
     the result. Two bugs caught and fixed while building this, both
     before commit: an initial `test_form.is_submitted()` check for "was
     anything submitted" only looks at the HTTP method, not which form was
     actually posted, so it would have spuriously shown the tester's
     status message on an unrelated failed submission elsewhere on the
     same page (e.g. an invalid AI Provider create) — replaced with an
     explicit flag from the route. That flag then turned out to be
     unreachable anyway: WTForms' `DataRequired` already strips-and-rejects
     an all-whitespace textarea submission before the route's own code
     ever runs, so the dead branch was removed and the field's own
     standard validation-error display handles that case instead.
  Also considered and fully reverted before landing on the above (no trace
  left — never committed): a first attempt at "make the AI prompt
  configurable" via a new `BuildMetadataPromptConfig` singleton model +
  migration + `/ai-settings` form for free-text "extra guidance" per
  field. Abandoned once the user redirected priorities toward "read it
  from the commit message first" instead — the migration was downgraded
  and dropped from the dev DB, and every file touched for it was restored/
  removed, so there's nothing to be confused by if this comes up again.
  New/changed tests: `tests/test_build_prefill.py` (+5, direct-match
  priority and its AI-failure resilience), `tests/test_bump_heuristic.py`
  (+6, explicit word recognition and its priority over conflicting
  markers), `tests/test_ai_settings.py` (+6, the tester route including a
  regression test for the `is_submitted()` bug above).
- **Thirteen sessions before that's work** (on top of everything below) — a Telegram bot
  integration, built in three parts in sequence (the first two planned via
  plan-mode with the user before implementation; the third — build/deploy
  notifications — was a small enough follow-up request to just implement
  directly). Migration `041a67231254`.
  1. **Workflows can now be run and checked from Telegram, not just
     notified about.** `app/services/telegram/worker.py` (new) is a fifth
     independent background poll thread — long-polls the Bot API's
     `getUpdates` (no public HTTPS/webhook needed, unlike a push-based
     alternative; works for the Podman trial deploy and bare-metal dev
     alike, since neither is reachable from the public internet) and
     registers a native "/" command menu inside the Telegram chat via
     `setMyCommands` (`/start`, `/run`, `/status`, `/review` — the last one
     is part 2 below). `/run` shows an inline-keyboard pick of active
     Workflows the sending chat's linked `User.telegram_chat_id` can see
     (`Workflow.is_accessible_to()`) and holds `workflow.run` for; tapping
     one calls the existing `enqueue_workflow_run()`, same as the web UI's
     Run button. `/status` lists that user's own last 5 runs; tapping one
     replies with its per-step status (same fields the existing
     `/workflows/runs/<id>/status` JSON route already exposes). New
     `SystemConfig.telegram_bot_commands_enabled` (a **separate** toggle
     from the pre-existing `telegram_notifications_enabled`, reusing the
     same bot token) gates all inbound command handling — a new checkbox on
     `/config`'s Telegram Integration section. `SystemConfig.
     telegram_last_update_id` persists the `getUpdates` offset across
     process restarts, so a redeploy doesn't replay (and re-run) old
     commands. `app/utils/logger.py`'s `log_activity()` gained optional
     `user`/`ip_address` kwargs, since this worker thread has an app
     context but no Flask *request* context to read
     `current_user`/`request.remote_addr` from (mirrors how
     `app/utils/error_logger.py`'s `log_error()` already guards its own
     request-only reads with `has_request_context()`) — every existing
     call site is unaffected since both default to the old behavior. Also
     new: a Workflow run now pushes a Telegram notification to whoever
     triggered it the moment it reaches a terminal status
     (`notify_run_finished()`, hooked into `workflow/worker.py`'s shared
     `finish_step()`), regardless of whether it was triggered via Telegram
     or the web.
  2. **A build step paused for human review (`awaiting_review`, from the
     prior session's auto-generate-at-run-time feature) can now be
     approved or rejected from Telegram too**, not just the web review
     panel — asked as a direct follow-up once part 1 above landed. The
     step's triggering user gets a push notification the moment it pauses
     (`notify_awaiting_review()`), showing the AI-suggested Bump
     Type/Change Type/Object(s)/Description with inline ✅ Approve/❌
     Reject buttons attached; any `workflow.run` holder can also pull the
     same thing up on demand via a new `/review` command — a **shared**
     review queue across every workflow they can see, not just their own
     triggered runs (matching the web panel's own
     `_awaiting_review_step_run_or_404` authorization rule, deliberately
     wider than `/status`'s "your own runs only" scope). Telegram approves
     only the suggestion **as-is** — there's no dropdown inside a Telegram
     chat to edit a missing value the way the web form's fields allow, so
     a step whose Bump Type or Change Type wasn't confidently suggested
     just points back to the web UI instead of guessing. The approve/
     reject logic itself was extracted out of `workflows/routes.py`'s
     `approve_step_run`/`reject_step_run` views and into two new shared
     functions, `approve_awaiting_step()`/`reject_awaiting_step()`
     (`app/services/workflow/worker.py`) — the web route and the Telegram
     callback now both call the same implementation instead of
     duplicating the "resolve builders, enqueue the real BuildBatch" logic
     a second time.
  3. **Manual (non-Workflow) builds and deploys now also push a Telegram
     notification on start and finish**, mirroring the Workflow-run
     notification from part 1 — requested as a direct follow-up once parts
     1–2 landed. Hooked into `app/services/build/worker.py`'s
     `_claim_next_job()`/`_update_batch_status()` and
     `app/services/deployment/worker.py`'s `_claim_next_job()`/
     `_update_run_status()` — the same places those modules already
     compute a batch/run's aggregate status — guarded so a multi-image
     batch or multi-execution run only notifies once each way (start: the
     first image/execution actually claimed; finish: the first status
     recomputation that lands on a terminal value, tracked by comparing
     against the status just before recomputing). Deliberately **skipped**
     when the `BuildBatch`/`DeploymentRun` was actually enqueued by a
     Workflow step (checked via `WorkflowStepRun.batch_id`/
     `.deployment_run_id` — see `_is_workflow_driven_batch`/
     `_is_workflow_driven_run` in `app/services/telegram/helpers.py`) —
     that already gets its own Workflow-level notification from part 1, so
     this avoids double-notifying on every workflow build/deploy step.
  4. **Fixed a `RuntimeError: Telegram API error (409): Conflict: terminated
     by other getUpdates request` crashing the bot poll thread in
     production**, found via a real traceback after deploying parts 1–3
     above. Root cause: gunicorn runs **3 worker processes**; the
     `_worker_started` guard in `app/services/telegram/worker.py` is a
     Python module-level global, so it only stops a *second thread in the
     same process* from starting, not the other 2 gunicorn processes each
     starting their own `telegram-bot` thread — all 3 ended up long-polling
     Telegram's `getUpdates` with the same bot token at once, which
     Telegram rejects outright (unlike the build/deploy/workflow workers,
     which are fine with several processes concurrently polling their own
     DB queue via `SELECT ... FOR UPDATE SKIP LOCKED` — `getUpdates` has no
     such queue, it's a single-consumer API). Fixed with a Postgres
     session-level advisory lock: new `_become_poll_leader()` blocks each
     process's `telegram-bot` thread on `pg_advisory_lock` before it starts
     polling, so only one gunicorn worker process is ever the active leader
     at a time; the lock is taken on a connection `.detach()`ed from the
     SQLAlchemy pool (so it isn't recycled or counted against `pool_size`)
     and held open for the process's life. If the leader process dies,
     Postgres releases the lock automatically and one of the other
     processes' blocked threads takes over — no manual failover needed.
     Verified against the real dev Postgres instance that a second acquirer
     genuinely blocks until the first releases. **Not covered by the
     automated test suite** (all 36 `test_telegram*.py` tests exercise
     `_tick()` directly and still pass unchanged) — this is inherently a
     multi-process/real-Postgres concern the existing white-box tests don't
     spin up; worth re-confirming after this next reaches a real
     multi-worker deploy (Podman trial or otherwise) with
     `telegram_bot_commands_enabled` on.
  New test files: `tests/test_telegram_worker.py` (bot command/callback
  dispatch, white-box on `_tick()`, same pattern as
  `tests/test_workflow_worker.py`), `tests/test_build_deploy_notifications.py`
  (start/finish hooks + the workflow-driven skip); plus additions to the
  existing `tests/test_telegram.py` (`notify_run_finished`,
  `notify_awaiting_review`).
- **Fourteen sessions before that's work** (on top of everything below), already
  committed and pushed to `origin/main`:
  1. **Workflow build steps can auto-generate their Version Bump/Change
     Type/Object/Message at run time instead of requiring them typed in at
     authoring time**, with an optional human-review gate. Reuses the
     existing heuristic (Conventional-Commits regex, `bump_heuristic.py`) +
     AI (`compute_build_prefill()`) engine that already powered the
     authoring-time "Preview from Git" modal — just invokes it from
     `app/services/workflow/worker.py::_start_step()` on every actual run
     instead of only at step-authoring time. Two new `WorkflowStep` columns:
     `auto_generate_build_metadata` (leaves the four fields blank/optional
     when set — `BuildStepForm`'s validators changed from `DataRequired()`
     to `Optional()`, with the route enforcing all-or-nothing) and
     `require_review_before_build` (default `True`, matching this app's
     existing "never apply raw AI output unseen" rule — see
     `build_prefill.py`'s own docstring). With review off, the generated
     values are applied immediately; with review on, `_start_step()` parks
     a `WorkflowStepRun` in a new `"awaiting_review"` status (no `batch_id`
     yet — the orchestrator's poll loop already no-ops on any non-`"running"`
     step_run, so this is safe with no other changes needed) with the
     suggestions stashed in four new nullable columns
     (`suggested_bump_type`/`suggested_change_type_id`/
     `suggested_object_names`/`suggested_description`). Two new routes,
     `workflows.approve_step_run`/`reject_step_run` (gated by the existing
     `workflow.run` permission), let a human edit-then-approve (enqueues the
     real `BuildBatch`) or reject (fails the step via a renamed, now-public
     `finish_step()`, previously private `_finish_step()`, in
     `workflow/worker.py`) from a new review panel on the Workflow Run
     detail page. That page's live-status-polling JS reloads once, the
     first time a step transitions into `awaiting_review` while already
     being watched, since the review panel itself is server-rendered
     outside the polled step table (so it doesn't get wiped by the poller's
     own `innerHTML` replacement) and can't otherwise appear without a
     manual refresh. Migration `12fa3cb1cfd5`.
  2. **Every "Delete" (or similar) button that can currently fail with a
     post-click flash error is now disabled up front, with a tooltip
     explaining why** — 16 such guards found and fixed across 10
     blueprints (Workflows ×2, Versions, Git Sources ×2, Deployment Servers
     ×2, Dockerfiles, Builders ×2, Permissions ×2, Deployment Manifests ×3,
     Registries; Roles' pre-existing `is_system` guard, which already hid
     the button entirely, was left as-is; Menus' guard just needed its
     already-computed-but-unused `has_children_map` wired into the
     template; Users' self-delete guard turned out to already be handled
     too). New shared macro `app/templates/partials/_macros.html`'s
     `disabled_attrs(reason)` renders `disabled title="..."` when given a
     reason, nothing otherwise — imported into every affected template.
     Each blueprint's index/detail route now computes a `{id: reason}` dict
     using the exact same query its own delete route already runs, so the
     tooltip text always matches what the flash message would have said.
     Also added: a "Run" button directly on the Workflows **index** page
     (not just the detail page), reusing the exact same form/disabled-state
     pattern as the existing one.
  3. **A "Disable" button now appears next to Delete, exactly when Delete
     is blocked, for the 8 "resource" blueprints** (Version, Git Sources,
     Deployment Server, Dockerfile, Builder, Deployment Manifest, Registry,
     Workflow) — archiving the item onto a new `/<blueprint>/archived` page
     (hidden from the main list) with a "Restore" button to bring it back.
     Confirmed with the user up front: Disable only shows when Delete is
     already blocked (not a general always-available archive action); scope
     is these 8 "resource" blueprints, not Roles/Permissions/Menus/Users;
     and disabling must be **functionally** enforced, not just cosmetic. New
     `is_active` column (migration `c5ebe879231b`) on all 7 of these models
     that didn't already have one — `Workflow` reused its pre-existing
     `is_active`. Every dropdown that offers one of these for a *new*
     selection elsewhere (e.g. Version/Dockerfile/RegistryTarget on the
     Builder create/edit form, DeploymentServer on the Manifest form,
     Builder/DeploymentManifest in Workflow step authoring) now filters to
     active-only, with a "keep the current value visible" fallback
     (mirroring the pre-existing `_branch_choices()` pattern in
     `builders/routes.py`) on an *existing* reference's own edit form, so
     disabling something already in use doesn't silently drop it or break
     re-saving an unrelated field. The two places that matter most for real
     enforcement (not just hiding a dropdown option):
     `app/services/workflow/resolver.py`'s
     `resolve_builders_from_selection()`/`resolve_step_manifests()` — the
     run-time group/individual-selection resolver a saved `WorkflowStep`
     re-runs on *every* run, not just once at authoring — now drop a
     disabled Builder/Manifest there too; and
     `deployment_manifests.routes.py`'s `deploy()`/`update()` (via
     `_trigger_deploy_action()`) now explicitly refuse a disabled manifest,
     while `stop()`/`restart()` (via `_trigger_teardown_style_action()`)
     deliberately do **not** — a manifest can be archived while still
     live (that's one of its own three delete-blocking reasons), and
     something archived while still deployed must stay stoppable; only
     *new* rollouts of it are blocked. `builders.build()`/`build_preview()`
     also explicitly reject a disabled Builder id even if POSTed directly,
     bypassing the (already-filtered) UI checkboxes.
  Two prior test-coverage gaps found and closed along the way, unrelated to
  the features themselves: the `menus` and `permissions` blueprints had **no
  test file at all** before this session (`tests/test_menus.py`,
  `tests/test_permissions.py` are new).
- **Fifteen sessions before that's work** (on top of everything below), already
  pushed to `origin/main`:
  1. **The container image never had `kubectl` installed at all** — every
     `DeploymentServer` action (test-connection, apply/delete, pods/
     secrets/configmaps management, rollout restarts — anything going
     through `KubernetesProvider`, which shells out to `kubectl` rather
     than using a Kubernetes REST client) failed with `RuntimeError: Could
     not reach cluster: [Errno 2] No such file or directory: 'kubectl'` the
     moment someone deployed this app's own image to a real environment,
     surfaced when the user deployed to their own Kubernetes cluster (one
     this session has no access to). `Dockerfile` already copied in a
     `docker` CLI and `kaniko-executor` as pinned static binaries but
     simply never did the equivalent for `kubectl`. Fixed by downloading
     the official release binary (`https://dl.k8s.io/release/${KUBECTL_
     VERSION}/bin/linux/$(dpkg --print-architecture)/kubectl`, arch-aware)
     into `/usr/local/bin/kubectl`, pinned via a new `KUBECTL_VERSION`
     build arg (default `v1.30.4`, overridable with `--build-arg
     KUBECTL_VERSION=vX.Y.Z` if a cluster needs a version closer to its own
     — kubectl supports ±1 minor version skew from the server). Verified
     by actually building the image locally (`docker build .`) and running
     `kubectl version --client` inside it — v1.30.4, works. `curl` was
     added to the apt-get line too (only needed transiently to fetch the
     binary).
  2. **Editing a Kubernetes Secret's value now auto-restarts the Deployments
     that consume it.** Root-caused a report of "updating a secret in
     `/deployment-pods` doesn't update the Kubernetes secret" — the Secret
     *object* was actually being patched correctly all along (`stringData`
     unconditionally overrides `data` for the same key at the API-server
     level, regardless of `kubectl apply` merge history); the real gap was
     that Kubernetes only injects a Secret's values into a container's env
     vars once, at container start, so an already-running Pod never picks
     up the new value on its own (confirmed by the reporter via `kubectl
     exec ... echo $VAR` still showing the old value). Fixed by adding
     `KubernetesProvider.find_deployments_using_secret()`
     (`app/services/deployment/kubernetes_provider.py`) — scans every
     Deployment in a namespace for a pod-template reference to a given
     Secret (`env[].valueFrom.secretKeyRef`, `envFrom[].secretRef`, or
     `volumes[].secret.secretName`, across containers and initContainers)
     — and wiring `edit_secret()`
     (`app/blueprints/deployment_pods/routes.py`) to roll-restart
     (`kubectl rollout restart deployment/<name>`) every match right after
     a successful opaque-secret update (only when a key was actually
     added/changed/removed, never on a no-op save). `_apply_and_respond()`
     gained a generic `on_success` hook for this. Each restart gets its own
     `RESTART_WORKLOAD` activity-log entry; a scan/restart failure is
     logged but never turns the secret update itself into a failure, since
     the Secret was already applied successfully by that point. The
     documented `kubectl apply` merge caveat for *removing* a key on a
     secret's very first edit (see `update_secret()`'s own docstring) is
     still unfixed — separate, narrower issue, not what was reported here.
  3. **A missing/malformed `CREDENTIAL_ENCRYPTION_KEY` no longer 500s.**
     Found via a real deployment attempt (`k8s/deployment.yaml`'s Secret
     still had its literal `CREDENTIAL_ENCRYPTION_KEY: "<GENERATE_A_FERNET_
     KEY>"` placeholder, never filled in) — saving System Config with a
     Telegram bot token crashed with a raw, unstyled "Internal Server
     Error" instead of anything actionable. `app/utils/crypto.py`'s
     `_get_cipher()` now raises a new `CredentialEncryptionError`
     (a `RuntimeError` subclass) with a clear, actionable message — both
     for the pre-existing "not set" case and a new "set but not a valid
     Fernet key" case (catches the `ValueError` `Fernet(...)` raises on a
     malformed/placeholder value) — and `decrypt()`'s existing "stored
     credential could not be decrypted" case now raises the same type. A
     new global `app.errorhandler(CredentialEncryptionError)` in
     `app/__init__.py` turns it into a normal flash + redirect back to
     `request.referrer` (still logs an `ErrorLog` entry itself, since
     catching it here means Flask's `got_request_exception` signal no
     longer fires for it) — covers every `encrypt()`/`decrypt()` call site
     app-wide (system config, AI settings, Git sources, registries,
     deployment servers), not just the Telegram token field that surfaced
     it. **Still true and unresolved**: `k8s/deployment.yaml`'s Secret
     placeholders (`CREDENTIAL_ENCRYPTION_KEY`, `SECRET_KEY`,
     `DATABASE_URL`, `ADMIN_PASSWORD`) are not filled in — the user is
     deploying to their own cluster this app has no access to, so this
     needs a real Fernet key (`python -c "from cryptography.fernet import
     Fernet; print(Fernet.generate_key().decode())"`) and the other real
     values set on their end, applied out-of-band (not committed into this
     file) before `/config/` (or anything else that encrypts a credential)
     will work there.
- **Everything before this session is committed and pushed to
  `origin/main`**, most recently as
  six commits from one session — all found and fixed by actually trying to
  *run* this app for the first time, via a new Podman-based trial deploy
  (`docker-compose.podman.yml`, see below) rather than only the usual
  bare-metal `.venv` dev flow. None of it was caught by the test suite alone:
  1. **Kubernetes manifests + the Podman trial-deploy compose file** —
     `k8s/deployment.yaml` (Namespace/Secret/Deployment/Service) +
     `k8s/network-policy.yaml`, a starting point for an actual cluster
     deploy; every per-environment value (registry/image, DB credentials,
     NetworkPolicy IP whitelist, the `hostPath` for `/app/data`) is an
     obvious `<PLACEHOLDER>` — none of it is real yet.
     `docker-compose.podman.yml` is the web-only (no `db` service) compose
     file actually used this session — points straight at an existing
     external Postgres server (`PODMAN_DATABASE_URL` in `.env`, separate
     from bare-metal dev's own `DATABASE_URL`) rather than a
     compose-managed one, and mounts Podman's rootless API socket
     (`systemctl --user enable --now podman.socket`) at the same
     `/var/run/docker.sock` path the image builder's `docker` CLI expects.
  2. **Clipboard copy buttons fixed on insecure (non-`localhost`) origins**
     — `navigator.clipboard` only exists in a secure context (HTTPS, or
     literally the hostname `localhost`); opening the app via any other
     hostname/IP over plain HTTP left every copy button throwing
     (`Cannot read properties of undefined (reading 'writeText')`). A
     `document.execCommand("copy")` fallback was tried first but confirmed
     in practice to sometimes report success on an insecure origin while
     silently never reaching the real OS clipboard (a Chromium quirk, not
     something page script can reliably detect). Both copy buttons
     (`copy-to-clipboard.js`, `yaml_generator.js`) now fall back to
     `window.prompt()` instead — real browser-native UI, not page-scripted,
     so a manual Ctrl+C/Cmd+C out of it always actually works.
  3. **Build/push pipeline hardened; Kaniko disabled app-wide** — several
     fixes discovered trying to actually trigger a build against the
     Podman trial deploy:
     - **Kaniko is no longer selectable** as a build engine — removed from
       `SystemConfig.build_engine`'s choices
       (`app/blueprints/system_config/forms.py`) and
       `app/services/build/factory.py`'s `_ENGINES` map.
       `KanikoBuildEngine` itself (`app/services/build/engine.py`) is left
       intact for later, just unreachable. **Why**: it runs
       `kaniko-executor` as a bare subprocess of this app, with no
       container/chroot of its own — confirmed in practice that building
       this repo's *own* multi-stage Dockerfile extracted
       `node:20-alpine`'s layers straight onto the **running app
       container's own filesystem** (overwrote `/etc/os-release` to
       report Alpine instead of Debian, dropped Alpine's `node`/`npm`
       binaries into `/usr/local/bin`). The real fix is running kaniko in
       its own throwaway container per build (e.g. `docker run` over the
       same socket `DockerBuildEngine` already uses) — this change just
       stops it from being triggerable until that's built. If this
       resurfaces: the live app container had to be recreated
       (`podman-compose down && up --build`) to clear the contamination:
       a plain restart wouldn't have, since it was in the container's own
       writable layer, not a volume.
     - **`DockerHubProvider.docker_config_auth_key`** (new property on
       `RegistryProvider`, defaults to `registry_host`) — Docker Hub is
       special-cased in the Docker/OCI credential convention: an
       unqualified reference (no host prefix, e.g. `myuser/myapp`)
       resolves to the default registry `index.docker.io`, and both
       `docker login` and go-containerregistry (Kaniko's credential-file
       lookup) key that default's auth entry under the legacy string
       `"https://index.docker.io/v1/"` — **not** `registry_host`
       (`registry-1.docker.io`, the real pull/push API host). This bit
       twice: Kaniko's generated `~/.docker/config.json` was keyed by
       `registry_host`, so it found no matching credentials and pushed
       anonymously (401); and `docker_client.login()` omitted `registry=`
       entirely, which a real `dockerd` defaults internally but Podman's
       Docker-API-compatible `/auth` endpoint does not, and 500'd trying
       to ping `https:///v2/` with no host at all. Both now use
       `docker_config_auth_key`.
     - **`DockerBuildEngine.CLIENT_TIMEOUT_SECONDS = 600`** — docker-py's
       default 60s is a **per-read** socket timeout, too tight pushing a
       real several-hundred-MB image through Podman's Docker-API socket
       (slower than a native `dockerd` push); raised a bare `ReadTimeout`
       mid-push with no retry.
     - **`BuildEngine.cleanup_local_image()`** — a Docker-engine build's
       locally-loaded image (buildx's `--load`) was never removed after a
       successful push, growing local daemon storage by a full image on
       *every single build, forever* — confirmed reaching 9.4GB / 105
       images (69% reclaimable) on the trial-deploy host from ordinary use
       plus this session's own repeated rebuilds. Default no-op on the
       base class for engines that push as part of `build_image()` itself
       (Kaniko), since those never load anything locally to begin with;
       `DockerBuildEngine` overrides it to actually remove the image.
       Called by the worker right after a successful push, best-effort —
       a cleanup failure is logged (`ErrorLog`, source
       `worker.cleanup_local_image`) but never flips the build to
       `failed`.
     - **`ImageBuild.error_log_id`** (new nullable FK, migration
       `7d79f7acc529`) — links a failed build to the `ErrorLog` row its
       own failure created (both `log_error()` call sites in
       `_run_build` now capture the returned entry), so `/images` shows a
       direct "View error" link per failed row instead of making someone
       go search Error Logs for the matching entry — gated behind
       `logs.view`, same permission the Error Logs page itself requires.
       Pre-existing failed builds (from before this migration) were
       backfilled by hand, matching each `ImageBuild.id` embedded
       verbatim in its `ErrorLog.message` text (`log_error`'s
       `description=f"Build {build.id} ..."`) — no script for this was
       kept, it was a one-off run directly against the DB.
  4. **Fixed background worker threads silently not starting, or dying,
     under gunicorn** — two separate bugs found chasing a build stuck
     permanently in `queued`:
     - All four background poll threads (build worker, deploy worker,
       deploy status poller, workflow orchestrator) shared this guard,
       meant to stop Flask's *own* dev-server reloader from
       double-starting them in its doomed parent watcher process:
       `if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true": return`.
       `app.debug` is just a config flag with no bearing on which WSGI
       server is actually running the app — gunicorn never sets
       `WERKZEUG_RUN_MAIN` either, so **any** deployment with
       `FLASK_ENV=development` (this repo's own `.env`, reused directly
       as `docker-compose`'s `env_file`) silently never started *any* of
       these threads at all under gunicorn: nothing was ever polling the
       build/deploy queues, triggered work just sat "queued" forever with
       no error anywhere. New `app/utils/runtime.py`'s
       `is_werkzeug_reloader_parent()` also checks `"gunicorn" in
       sys.modules` — only a real gunicorn worker process has that
       loaded — to tell it apart from Werkzeug's reloader parent, which
       does not.
     - Separately (and this is what actually caused the "stuck in
       queued" incident, once the guard bug above was already fixed):
       the build and deploy workers' `_poll_loop`s had **no
       per-iteration error handling at all**, unlike the heartbeat and
       status-poll loops, which already did. One uncaught exception (a
       schema briefly out of sync mid-deploy — the `error_log_id` column
       above didn't exist yet on this trial-deploy DB for a few minutes
       between deploying the code and running the migration against it)
       permanently killed the thread, with no way to recover short of
       restarting the whole process — the DB fix alone didn't help,
       since the thread was already dead. Both now wrap the claim/reap
       step in try/except: log-and-retry instead of dying.
  5. **First-time database setup wizard** — `entrypoint.sh` no longer runs
     `flask db upgrade` + the seed scripts unconditionally on every
     container start (still waits for DB connectivity first). A new
     `/setup` page (`app/blueprints/setup/`, `app/utils/setup_status.py`)
     now gates every other route — via a `before_request` hook in
     `app/__init__.py` — until the DB is confirmed at migration head
     *and* seeded (Alembic's current-vs-head revision, plus whether a
     `User` row exists). Shows DB connectivity and empty/non-empty status
     either way; a button always lets you run the same migrate+seed steps
     `entrypoint.sh` used to, regardless of which state it's in. Skipped
     entirely under `TestingConfig` (`app.testing`), since the test DB is
     built via `db.create_all()`, not Alembic, and would otherwise never
     look "set up" to this check. **Note**: this means a future deploy
     shipping new migrations will now show `/setup` again too, not just a
     brand-new install — routine upgrades are no longer silently
     auto-migrated on boot. Ask if you'd rather restore auto-migration for
     upgrades and keep `/setup` as a fresh-install-only fallback instead.
     - Follow-on fix, found the hard way (a bare 500 on `/setup` itself):
       hitting any route before/while the DB isn't fully set up could
       poison the shared SQLAlchemy session — a failed query leaves its
       transaction aborted until explicitly rolled back — which then made
       *every other* query in that same request fail too, including the
       error-logging path itself trying to look up `current_user` to
       attribute the error, turning what should've been a clean redirect
       into a raw, unstyled "Internal Server Error". `load_user()`
       (`app/__init__.py`) and `log_error()`
       (`app/utils/error_logger.py`) now catch and roll back instead of
       letting it propagate. `is_setup_complete()` also stopped caching
       "complete" forever in-process — it re-checks every time — since a
       permanent cache meant a DB that lost its tables *after* first
       being confirmed complete (e.g. someone manually dropped them) was
       never re-detected as needing setup again.
  6. **Default sidebar icons for menus that were missing one** — only
     Dockerfiles/YAML Generator/Workflows had an `icon` set; every other
     menu item (Home, Users, Roles, Deployment, System, ...) rendered
     with no icon at all, next to the ones that did. Added a matching
     Lucide icon (`seeds/seed_menu.py`) for each remaining item, plus a
     one-off backfill (`migrate_add_missing_icons`) so already-seeded
     databases pick them up too, not just fresh installs.
  Anything older is covered by `git log`/`AI_CONTEXT.md`, not repeated here.
- **Migration head is now `77f615f52447`** (this session's
  `wait_for_ready_timeout_seconds` column on `deployment_manifests`, added
  with `server_default='300'` so existing rows backfilled with no manual
  script — see this session's work above) (`7d79f7acc529` → `12fa3cb1cfd5`
  → `c5ebe879231b` (an earlier session's workflow-auto-generate and
  `is_active` columns) → `041a67231254` (a prior session's
  `telegram_bot_commands_enabled`/`telegram_last_update_id` columns on
  `SystemConfig`) → `77f615f52447`) — applied to the bare-metal `.venv` dev
  DB (`masimple_cicd`). **Not yet applied to the Podman
  trial-deploy DB** (an external Postgres server, dbname `postgres` — see
  `docker-compose.podman.yml`'s `PODMAN_DATABASE_URL` in `.env`) — that
  deploy hasn't been re-run since `c5ebe879231b` landed, let alone
  `041a67231254`/`77f615f52447`; it'll show `/setup` again (or need `flask
  db upgrade` run against it directly) next time it's touched.
- **This session's Podman trial deploy is worth repeating after any future
  change to the build/deploy pipeline** — every fix in commit 3/4 above was
  found only by actually running the app end-to-end this way; none of it
  was (or realistically could be, without a live daemon/socket) caught by
  the test suite. `podman-compose -f docker-compose.podman.yml up -d
  --build` from a shell with `podman.socket` enabled
  (`systemctl --user enable --now podman.socket`) is enough to stand it
  back up.
- **`seeds/seed_menu.py`'s label-drift risk is dormant, not fixed** — see
  `AI_CONTEXT.md` Part 7 and the `seed_menu_label_mismatch` memory (stale/
  historical) if this resurfaces.
- Run tests via:
  ```bash
  source .venv/bin/activate && set -a && source .env && set +a
  FLASK_ENV=testing python -m pytest tests/ -q
  ```
  (`.env`'s `DATABASE_URL`/`TEST_DATABASE_URL` already point at the WSL2
  gateway IP `<DOCKER_BRIDGE_GATEWAY_IP>` directly, not the `db` Docker Compose hostname —
  no `sed` swap needed from inside the sandbox.)
- CSS changes need a rebuild to actually show up: `npm run build:css`.
- **gunicorn runs `--worker-class gthread --threads 8 --timeout 120`**
  (`entrypoint.sh`), not plain sync workers — changed to support the pod-logs
  SSE stream. Keep this in mind before adding any other long-lived-connection
  feature: worker/thread capacity is a real, finite budget (3 workers × 4
  threads), not "one request per worker, always fine." All four background
  poll threads (build/deploy/status/workflow) now correctly start in *every*
  one of these worker processes even with `FLASK_ENV=development` — see
  commit 4 above; this was silently broken before this session, with no
  error anywhere to indicate it.
- **<CLUSTER_NAME>'s client certificate expired 2026-08-09** — a real, live
  dev-DB `DeploymentServer` row. "Test Connection"/deploys/pod browsing
  against it will fail with "the server has asked for the client to provide
  credentials" (TLS handshake succeeds, cert is just past its
  `not_valid_after`) until someone re-issues a kubeconfig for it from the
  cluster side — not something fixable from this app.
- Enduring infra facts:
  - When manually curling a POST endpoint for verification (not via pytest,
    which disables CSRF under `TestingConfig`), remember that a form
    instantiated with `prefix=...` (which most create/edit forms in this
    app use — `CREATE_PREFIX`, `_edit_prefix(id)`, etc.) prefixes **every**
    field including the hidden `csrf_token` itself, e.g.
    `manifest-<uuid>-csrf_token`, not a bare `csrf_token` — grep the actual
    rendered `id="..."` first rather than assuming the field name. An
    AJAX-only endpoint not backed by a rendered form at all (e.g.
    `/yaml-generator/generate/<kind>`) instead reads the CSRF token from a
    `data-csrf` attribute on a hidden per-page `<span>` and sends it as the
    `X-CSRFToken` header — Flask-WTF's global `CSRFProtect` checks that
    header automatically, and the form itself is instantiated with
    `meta={"csrf": False}` so its own embedded `csrf_token` field
    (which the AJAX body never includes) doesn't also get checked and fail.
  - **Both `"docker"` and `"kaniko"` are now selectable `SystemConfig.
    build_engine` choices** (see this session's work above for the kaniko
    rewrite). `DockerBuildEngine` shells out to `docker buildx build`;
    against Podman's socket specifically (no native BuildKit support
    server-side), buildx's `docker-container` driver transparently spins
    up its own `moby/buildkit` container to do the real work instead —
    confirmed working end-to-end (build, run, correct output) — rather
    than needing the daemon itself to support BuildKit. `KanikoBuildEngine`
    needs no Docker/CRI socket at all — it launches kaniko-executor as its
    own Kubernetes Job instead — but does need `KANIKO_WORKSPACE_HOST_PATH`
    set and its ServiceAccount/Role/RoleBinding applied (see
    `k8s/deployment.yaml`).
  - The "docker" build engine runs bare-metal on the host (shells out to the
    host's own `docker` CLI over the mounted socket, real `dockerd` or
    Podman's Docker-API-compatible socket alike); "kaniko" runs in its own
    pod, isolated from *this app's own* container entirely (the earlier
    subprocess-based version's actual problem was the opposite of
    daemonless isolation: no isolation from this app's own container at
    all — see this session's work above).
    `buildx` needed on the host (or in this app's image, which already has
    it) for local "docker"-engine builds regardless of the Dockerfile's own
    copy.
  - `REPO_CLONE_ROOT` (`<app>/data/repos`) has a persistent named Docker
    volume (`repo_clones`, `docker-compose.yml`) — registered repos' local
    clones survive container restarts. This is a Docker-*managed* named
    volume, **not** a bind mount to the project's own `./data/repos` folder
    on the host — editing/adding a file under the project checkout's
    `data/repos` does nothing; reach the real clone via
    `docker compose exec web ls /app/data/repos`. The new `k8s/deployment.yaml`
    takes a different approach for an actual cluster deploy: a `hostPath`
    volume mounted at `/app/data` (not a PVC) with a placeholder node path,
    per explicit request — ties the pod to whichever node has that
    directory unless a `nodeSelector`/`nodeName` is also added.
  - The app now runs **five** independent background poll threads (build
    worker, deploy worker, deploy live-status poller, workflow
    orchestrator, and this session's Telegram bot long-poller — thread
    name `telegram-bot`), each with its own DB-queue/external poll target;
    none execute each other's work. Both the build and deploy workers
    additionally run a **heartbeat** thread each: every claimed job's
    `heartbeat_at` is ticked every 15s while it runs, and a stale/missing
    heartbeat (>60s) on the single `status='running'` row is auto-reaped
    as a failure. The Telegram bot thread has no heartbeat of its own —
    Telegram's `getUpdates` itself already blocks server-side up to 25s
    per poll, so a hung/crashed thread just silently stops responding to
    commands rather than needing a stale-job reaper. All five poll threads
    (and both build/deploy heartbeat threads) reliably start under
    gunicorn, same `is_werkzeug_reloader_parent()` guard every one of
    them uses — see commit 4 in the six-commits section above for the
    original bug this guard fixed.
  - **If `SystemConfig.telegram_notifications_enabled` or
    `telegram_bot_commands_enabled` is turned on**, whatever host runs
    this app needs outbound HTTPS access to `api.telegram.org` — the Bot
    API calls are plain `requests` calls (10s timeout on `sendMessage`, up
    to 35s on the bot-commands thread's `getUpdates` long-poll) with no
    retry; a network-level block just makes every outbound notification
    silently fail (logged to Error Logs, never raised into
    the login/reset flow calling it).
