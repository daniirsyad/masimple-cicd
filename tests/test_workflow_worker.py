"""Tests for the workflow orchestrator (app/services/workflow/worker.py).

Neither the real build worker nor the real deploy worker runs under TESTING
(see their own start_worker's TESTING-skip guard), so a step's underlying
BuildBatch/DeploymentRun stays "queued" forever unless a test manually
flips its status — exactly standing in for what those workers would do in
production. _tick() is called directly (white-box) to advance the
orchestrator one step at a time between those manual status flips.
"""
import threading

import pytest
from sqlalchemy import text

from app.extensions import db
from app.models import (
    BuildBatch,
    ChangeType,
    DeploymentManifest,
    DeploymentRun,
    GitSource,
    RegistryTarget,
    Repository,
    Version,
    VersionType,
    Workflow,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepRun,
)
from app.services.workflow.worker import _tick, enqueue_workflow_run
from app.utils.system_config import get_system_config


@pytest.fixture
def base_entities(app):
    with app.app_context():
        git_source = GitSource(name="conn", provider_type="github", encrypted_token="x")
        db.session.add(git_source)
        db.session.flush()
        repository = Repository(
            git_source_id=git_source.id, full_name="org/repo", local_path="/tmp/repo", status="ready"
        )
        db.session.add(repository)
        registry_target = RegistryTarget(name="reg", provider_type="dockerhub")
        db.session.add(registry_target)
        version_type = VersionType(name="DEV")
        db.session.add(version_type)
        db.session.flush()
        version = Version(name="svc", version_type_id=version_type.id)
        db.session.add(version)
        change_type = ChangeType(name="Bug Fix")
        db.session.add(change_type)
        db.session.commit()
        return {
            "repository_id": repository.id,
            "registry_target_id": registry_target.id,
            "version_id": version.id,
            "change_type_id": change_type.id,
        }


def _make_builder(base_entities, name="b1", group_name=None):
    from app.models import Builder

    builder = Builder(
        name=name,
        version_id=base_entities["version_id"],
        repository_id=base_entities["repository_id"],
        default_branch="main",
        group_name=group_name,
        registry_target_id=base_entities["registry_target_id"],
    )
    db.session.add(builder)
    db.session.flush()
    return builder


def _make_manifest(name="m1", group_name=None):
    manifest = DeploymentManifest(name=name, yaml_content="kind: Pod", group_name=group_name)
    db.session.add(manifest)
    db.session.flush()
    return manifest


def _make_build_step(workflow, base_entities, builders, order=0, on_failure="stop"):
    step = WorkflowStep(
        workflow_id=workflow.id,
        order=order,
        step_type="build",
        on_failure=on_failure,
        bump_type="patch",
        change_type_id=base_entities["change_type_id"],
        object="svc",
    )
    db.session.add(step)
    db.session.flush()
    step.selected_builders = builders
    return step


def _make_deploy_step(workflow, manifests, order=0, on_failure="stop"):
    step = WorkflowStep(workflow_id=workflow.id, order=order, step_type="deploy", on_failure=on_failure)
    db.session.add(step)
    db.session.flush()
    step.selected_manifests = manifests
    return step


def _make_auto_build_step(workflow, builders, order=0, on_failure="stop", require_review_before_build=True):
    step = WorkflowStep(
        workflow_id=workflow.id,
        order=order,
        step_type="build",
        on_failure=on_failure,
        auto_generate_build_metadata=True,
        require_review_before_build=require_review_before_build,
    )
    db.session.add(step)
    db.session.flush()
    step.selected_builders = builders
    return step


class TestSingleBuildStepRun:
    def test_run_advances_through_queued_running_success(self, app, base_entities):
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            builder = _make_builder(base_entities)
            _make_build_step(workflow, base_entities, [builder])
            db.session.commit()

            run = enqueue_workflow_run(workflow, triggered_by=None)
            assert run.status == "queued"

            _tick(app)
            db.session.refresh(run)
            assert run.status == "running"
            step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id).one()
            assert step_run.status == "running"
            batch = BuildBatch.query.get(step_run.batch_id)
            assert batch is not None

            # Simulate the (not-running-under-TESTING) build worker finishing it.
            batch.status = "success"
            db.session.commit()

            _tick(app)
            db.session.refresh(run)
            db.session.refresh(step_run)
            assert step_run.status == "success"
            assert run.status == "success"
            assert run.has_failed_step is False

    def test_step_with_nothing_resolved_fails_immediately_without_a_batch(self, app, base_entities):
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            _make_build_step(workflow, base_entities, [])  # nothing selected
            db.session.commit()

            run = enqueue_workflow_run(workflow, triggered_by=None)
            _tick(app)

            db.session.refresh(run)
            assert run.status == "failed"
            step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id).one()
            assert step_run.status == "failed"
            assert step_run.batch_id is None
            assert "No builders resolved" in step_run.error


class TestMultiStepRun:
    def test_build_then_deploy_advances_across_two_real_queues(self, app, base_entities):
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            builder = _make_builder(base_entities)
            manifest = _make_manifest()
            _make_build_step(workflow, base_entities, [builder], order=0)
            _make_deploy_step(workflow, [manifest], order=1)
            db.session.commit()

            run = enqueue_workflow_run(workflow, triggered_by=None)
            _tick(app)  # starts step 0 (build)

            build_step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id, step_order=0).one()
            batch = BuildBatch.query.get(build_step_run.batch_id)
            batch.status = "success"
            db.session.commit()

            _tick(app)  # finishes step 0, starts step 1 (deploy)

            db.session.refresh(run)
            assert run.status == "running"
            deploy_step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id, step_order=1).one()
            assert deploy_step_run.status == "running"
            deployment_run = DeploymentRun.query.get(deploy_step_run.deployment_run_id)
            assert deployment_run is not None

            deployment_run.status = "success"
            db.session.commit()

            _tick(app)  # finishes step 1

            db.session.refresh(run)
            assert run.status == "success"

    def test_failure_with_on_failure_stop_halts_the_run(self, app, base_entities):
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            builder = _make_builder(base_entities)
            manifest = _make_manifest()
            _make_build_step(workflow, base_entities, [builder], order=0, on_failure="stop")
            _make_deploy_step(workflow, [manifest], order=1)
            db.session.commit()

            run = enqueue_workflow_run(workflow, triggered_by=None)
            _tick(app)

            build_step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id, step_order=0).one()
            BuildBatch.query.get(build_step_run.batch_id).status = "failed"
            db.session.commit()

            _tick(app)

            db.session.refresh(run)
            assert run.status == "failed"
            assert run.has_failed_step is True
            # The deploy step never started — on_failure="stop" halted the run.
            assert WorkflowStepRun.query.filter_by(workflow_run_id=run.id, step_order=1).first() is None

    def test_failure_with_on_failure_continue_still_runs_the_next_step(self, app, base_entities):
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            builder = _make_builder(base_entities)
            manifest = _make_manifest()
            _make_build_step(workflow, base_entities, [builder], order=0, on_failure="continue")
            _make_deploy_step(workflow, [manifest], order=1)
            db.session.commit()

            run = enqueue_workflow_run(workflow, triggered_by=None)
            _tick(app)

            build_step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id, step_order=0).one()
            BuildBatch.query.get(build_step_run.batch_id).status = "failed"
            db.session.commit()

            _tick(app)  # step 0 fails but continues into step 1

            deploy_step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id, step_order=1).one()
            DeploymentRun.query.get(deploy_step_run.deployment_run_id).status = "success"
            db.session.commit()

            _tick(app)

            db.session.refresh(run)
            assert run.status == "completed_with_failures"
            assert run.has_failed_step is True


class TestAutoGeneratedBuildStep:
    """WorkflowStep.auto_generate_build_metadata=True steps get their Bump
    Type/Change Type/Object/Message from compute_build_prefill() at run time
    instead of replaying stored values — see worker._start_step. Mocked out
    here (same as TestBuildStepPreview in tests/test_workflows_routes.py)
    since the real thing needs a git repo to sync.
    """

    def test_without_review_enqueues_immediately_using_prefill_values(self, app, base_entities, monkeypatch):
        import app.services.workflow.worker as worker
        from app.models import BuildBatch, Object

        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            builder = _make_builder(base_entities)
            _make_auto_build_step(workflow, [builder], require_review_before_build=False)
            db.session.commit()
            change_type_id = base_entities["change_type_id"]

            monkeypatch.setattr(
                worker,
                "compute_build_prefill",
                lambda builder_branches, additional_description=None: {
                    "bump_type": "minor",
                    "matched_objects": [],
                    "new_object_names": ["checkout-flow"],
                    "change_type_id": change_type_id,
                    "description": "AI-drafted release notes.",
                    "commit_count": 3,
                },
            )

            run = enqueue_workflow_run(workflow, triggered_by=None)
            _tick(app)

            step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id).one()
            assert step_run.status == "running"
            batch = BuildBatch.query.get(step_run.batch_id)
            assert batch is not None
            assert batch.bump_type == "minor"
            assert batch.change_type_id == change_type_id
            assert [obj.name for obj in batch.objects] == ["checkout-flow"]
            assert Object.query.filter_by(name="checkout-flow").first() is not None

    def test_with_review_pauses_and_never_enqueues(self, app, base_entities, monkeypatch):
        import app.services.workflow.worker as worker

        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            builder = _make_builder(base_entities)
            _make_auto_build_step(workflow, [builder], require_review_before_build=True)
            db.session.commit()
            change_type_id = base_entities["change_type_id"]

            monkeypatch.setattr(
                worker,
                "compute_build_prefill",
                lambda builder_branches, additional_description=None: {
                    "bump_type": "major",
                    "matched_objects": [],
                    "new_object_names": ["billing"],
                    "change_type_id": change_type_id,
                    "description": "Draft description.",
                    "commit_count": 5,
                },
            )

            run = enqueue_workflow_run(workflow, triggered_by=None)
            _tick(app)

            db.session.refresh(run)
            assert run.status == "running"
            step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id).one()
            assert step_run.status == "awaiting_review"
            assert step_run.batch_id is None
            assert step_run.suggested_bump_type == "major"
            assert step_run.suggested_change_type_id == change_type_id
            assert step_run.suggested_object_names == "billing"
            assert step_run.suggested_description == "Draft description."

            # A second tick must not enqueue anything or move the run along
            # — it just sits here until a human approves/rejects it.
            _tick(app)
            db.session.refresh(step_run)
            assert step_run.status == "awaiting_review"
            assert step_run.batch_id is None


class TestInterruptedStart:
    """A run must neither start a step twice nor stay "running" for good when
    starting that step goes wrong."""

    def _run(self, base_entities, monkeypatch, steps_before=0, review=False):
        import app.services.build.prefill as prefill

        def unreachable(git_source):
            raise RuntimeError("git is unreachable")

        monkeypatch.setattr(prefill, "provider_for_git_source", unreachable)
        get_system_config()  # exists on a real install; creating it mid-start would commit and hide the bug
        workflow = Workflow(name="wf")
        db.session.add(workflow)
        db.session.flush()
        for order in range(steps_before):
            _make_deploy_step(workflow, [_make_manifest(name=f"m{order}")], order=order)
        _make_auto_build_step(
            workflow, [_make_builder(base_entities)], order=steps_before, require_review_before_build=review
        )
        db.session.commit()
        return enqueue_workflow_run(workflow, triggered_by=None)

    @pytest.mark.parametrize("review", [False, True])
    def test_failed_git_sync_starts_the_first_step_once(self, app, base_entities, monkeypatch, review):
        with app.app_context():
            run = self._run(base_entities, monkeypatch, review=review)
            for _ in range(3):
                _tick(app)
            db.session.refresh(run)
            assert run.status == "running"
            assert run.step_runs.count() == 1
            assert BuildBatch.query.count() == (0 if review else 1)

    def test_failed_git_sync_on_a_later_step_does_not_hang_the_run(self, app, base_entities, monkeypatch):
        with app.app_context():
            run = self._run(base_entities, monkeypatch, steps_before=1)
            _tick(app)
            DeploymentRun.query.one().status = "success"
            db.session.commit()
            _tick(app)
            BuildBatch.query.one().status = "success"
            db.session.commit()
            _tick(app)
            db.session.refresh(run)
            assert run.status == "success"

    def test_worker_stopped_while_starting_fails_the_step(self, app, base_entities, monkeypatch):
        import app.services.workflow.worker as worker

        def stopped(*args, **kwargs):
            raise SystemExit  # what worker.py does on SIGTERM

        with app.app_context():
            run = self._run(base_entities, monkeypatch)
            monkeypatch.setattr(worker, "compute_build_prefill", stopped)
            with pytest.raises(SystemExit):
                _tick(app)
            db.session.rollback()
            _tick(app)
            db.session.refresh(run)
            assert run.status == "failed"
            assert "Interrupted" in run.step_runs.one().error
            assert BuildBatch.query.count() == 0
            assert worker.retry_step(run, run.step_runs.all(), run.workflow.line_steps.all()) is not None

    def test_worker_stopped_between_steps_carries_on(self, app, base_entities, monkeypatch):
        import app.services.workflow.worker as worker

        def stopped(*args):
            raise SystemExit

        with app.app_context():
            run = self._run(base_entities, monkeypatch, steps_before=1)
            _tick(app)
            DeploymentRun.query.one().status = "success"
            db.session.commit()
            with monkeypatch.context() as patch:
                patch.setattr(worker, "_start_step", stopped)
                with pytest.raises(SystemExit):
                    _tick(app)
            db.session.rollback()
            _tick(app)
            db.session.refresh(run)
            assert run.status == "running"
            assert [step_run.status for step_run in run.step_runs] == ["success", "running"]

    def test_run_already_stuck_between_steps_is_failed_not_resumed(self, app, base_entities, monkeypatch):
        with app.app_context():
            run = self._run(base_entities, monkeypatch, steps_before=1)
            _tick(app)
            run.step_runs.one().status = "success"  # but the run never moved on
            db.session.commit()
            _tick(app)
            db.session.refresh(run)
            assert run.status == "failed"
            assert BuildBatch.query.count() == 0

    def test_rejecting_a_step_leaves_the_next_one_to_the_worker(self, app, base_entities, monkeypatch):
        from app.services.workflow.worker import reject_awaiting_step

        with app.app_context():
            run = self._run(base_entities, monkeypatch, review=True)
            step = run.workflow.steps.one()
            step.on_failure = "continue"
            _make_deploy_step(run.workflow, [_make_manifest()], order=1)
            db.session.commit()
            _tick(app)
            reject_awaiting_step(run.step_runs.one())
            assert run.status == "queued"
            assert DeploymentRun.query.count() == 0
            _tick(app)
            db.session.refresh(run)
            assert run.status == "running"
            assert DeploymentRun.query.count() == 1


class TestBuildStepValidation:
    def test_builders_across_different_versions_fail_the_step(self, app, base_entities):
        with app.app_context():
            other_version_type = VersionType(name="PROD")
            db.session.add(other_version_type)
            db.session.flush()
            other_version = Version(name="other-svc", version_type_id=other_version_type.id)
            db.session.add(other_version)
            db.session.flush()

            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            builder_a = _make_builder(base_entities, name="a")
            builder_b = _make_builder({**base_entities, "version_id": other_version.id}, name="b")
            _make_build_step(workflow, base_entities, [builder_a, builder_b])
            db.session.commit()

            run = enqueue_workflow_run(workflow, triggered_by=None)
            _tick(app)

            db.session.refresh(run)
            assert run.status == "failed"
            step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run.id).one()
            assert "same Version" in step_run.error


class TestTickSkipsLockedRuns:
    """gunicorn runs multiple worker *processes* (see entrypoint.sh's
    --workers 3), each starting its own workflow-orchestrator thread;
    start_worker's _worker_started guard only stops a second thread in the
    *same* process, not the other processes' own threads. Without _tick()'s
    SELECT ... FOR UPDATE SKIP LOCKED, racing _tick() calls could each see
    the same queued WorkflowRun and each start its first step, enqueueing
    duplicate BuildBatches for one workflow run — reproduced live once
    already (three duplicate 'running' Build rows for step #1 on a single
    trigger).

    A real thread race is too timing-dependent to assert on reliably (both
    threads' queries can easily complete before either commits, on a fast
    local test DB, whether or not the locking fix is even present) — so
    instead this deterministically holds the row's lock open on a second,
    independent connection (simulating another process's _tick() already
    mid-transaction on it) and asserts a concurrent _tick() skips it while
    locked, then picks it up cleanly once released. Without the fix, a
    plain (non-locking) SELECT still sees the row as "queued" and proceeds
    to _start_step(), whose own UPDATE then blocks waiting on the lock held
    here — run on a background thread with a bounded join so a missing fix
    fails the test loudly instead of hanging the suite.
    """

    def test_skips_a_run_locked_by_another_connection(self, app, base_entities):
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            builder = _make_builder(base_entities)
            _make_build_step(workflow, base_entities, [builder])
            db.session.commit()

            run = enqueue_workflow_run(workflow, triggered_by=None)
            run_id = run.id

            other_conn = db.engine.connect()
            other_txn = other_conn.begin()
            other_conn.execute(text("SELECT * FROM workflow_runs WHERE id = :id FOR UPDATE"), {"id": str(run_id)})

            tick_thread = threading.Thread(target=_tick, args=(app,), daemon=True)
            tick_thread.start()
            tick_thread.join(timeout=5)
            blocked = tick_thread.is_alive()
            other_txn.rollback()
            other_conn.close()
            if blocked:
                tick_thread.join(timeout=5)  # let it unblock now the lock is released, don't leak the thread
                pytest.fail(
                    "_tick() blocked on the locked WorkflowRun instead of skipping it — "
                    "the SELECT ... FOR UPDATE SKIP LOCKED fix appears to be missing."
                )

            assert WorkflowStepRun.query.filter_by(workflow_run_id=run_id).count() == 0
            assert WorkflowRun.query.get(run_id).status == "queued"

            _tick(app)
            step_runs = WorkflowStepRun.query.filter_by(workflow_run_id=run_id).all()
            assert len(step_runs) == 1
            assert BuildBatch.query.count() == 1


class TestPollLoopHandlesATickException:
    """_poll_loop's except handler now rolls back and removes the session
    before logging (mirroring the identical pattern already in
    app/services/build/worker.py's and app/services/deployment/worker.py's
    own _poll_loop), instead of only logging the error as it did before.
    Flask-SQLAlchemy's own teardown_appcontext hook already returns a
    context's connection to the pool when that context is popped — even on
    an exception — so this isn't plugging a connection leak; it's keeping
    the workflow orchestrator's exception handling consistent with its two
    sibling workers' already-established defensive pattern, and guarding
    against a session left in a state that would need an explicit rollback
    on some other Flask-SQLAlchemy configuration. Verifies the handler
    actually calls them rather than asserting any downstream effect.
    """

    def test_rollback_and_remove_are_called_when_a_tick_raises(self, app, monkeypatch):
        from app.services.workflow import worker as workflow_worker

        def failing_tick(_app):
            raise RuntimeError("boom")

        class _StopLoop(Exception):
            pass

        calls = []
        real_rollback = db.session.rollback
        real_remove = db.session.remove

        def spy_rollback():
            calls.append("rollback")
            return real_rollback()

        def spy_remove():
            calls.append("remove")
            return real_remove()

        def sleep_once(_seconds):
            raise _StopLoop()

        monkeypatch.setattr(workflow_worker, "become_leader", lambda _app, _key: None)
        monkeypatch.setattr(workflow_worker, "_tick", failing_tick)
        monkeypatch.setattr(workflow_worker.time, "sleep", sleep_once)
        monkeypatch.setattr(db.session, "rollback", spy_rollback)
        monkeypatch.setattr(db.session, "remove", spy_remove)

        with pytest.raises(_StopLoop):
            workflow_worker._poll_loop(app)

        # Flask's own teardown_appcontext hook removes the session again
        # when the except handler's `with app.app_context()` exits, on top
        # of the explicit call below it — assert the explicit call happened
        # (rollback, then remove) rather than an exact call count.
        assert calls[:2] == ["rollback", "remove"]


class TestRunInOrderSequence:
    """enqueue_workflow_sequence + _release_waiting_runs: one click, several
    workflows, each starting when the one before it finishes."""

    @staticmethod
    def _workflows(count=3):
        workflows = []
        for index in range(count):
            workflow = Workflow(name=f"wf{index}")
            db.session.add(workflow)
            db.session.flush()
            _make_deploy_step(workflow, [_make_manifest(name=f"m{index}")])
            workflows.append(workflow)
        db.session.commit()
        return workflows

    @staticmethod
    def _finish(run, status):
        run.status = status
        db.session.commit()

    def test_runs_are_created_in_order_and_only_the_first_is_queued(self, app):
        from app.services.workflow.worker import enqueue_workflow_sequence

        with app.app_context():
            runs = enqueue_workflow_sequence(self._workflows(), triggered_by=None)
            assert [r.status for r in runs] == ["queued", "waiting", "waiting"]
            assert [r.sequence_position for r in runs] == [0, 1, 2]
            assert runs[1].after_run_id == runs[0].id and runs[2].after_run_id == runs[1].id
            assert len({r.sequence_id for r in runs}) == 1

    def test_next_waits_until_the_one_before_succeeds(self, app):
        from app.services.workflow.worker import enqueue_workflow_sequence

        with app.app_context():
            first, second, third = enqueue_workflow_sequence(self._workflows(), triggered_by=None)
            _tick(app)
            for run in (first, second, third):
                db.session.refresh(run)
            assert first.status == "running" and second.status == "waiting"

            self._finish(first, "success")
            _tick(app)
            db.session.refresh(second)
            db.session.refresh(third)
            assert second.status == "running"
            assert third.status == "waiting"

    def test_a_failure_skips_the_rest_when_set_to_stop(self, app):
        from app.services.workflow.worker import enqueue_workflow_sequence

        with app.app_context():
            first, second, third = enqueue_workflow_sequence(self._workflows(), triggered_by=None)
            self._finish(first, "failed")
            _tick(app)
            _tick(app)
            db.session.refresh(second)
            db.session.refresh(third)
            assert second.status == "skipped" and second.skipped_reason == "Skipped because wf0 didn't succeed."
            assert third.status == "skipped" and third.skipped_reason == "Skipped because wf1 was skipped."

    def test_a_failure_keeps_going_when_set_to_continue(self, app):
        from app.services.workflow.worker import enqueue_workflow_sequence

        with app.app_context():
            first, second, _ = enqueue_workflow_sequence(self._workflows(), triggered_by=None, on_failure="continue")
            self._finish(first, "completed_with_failures")
            _tick(app)
            db.session.refresh(second)
            assert second.status == "running"

    def test_a_workflow_paused_meanwhile_is_skipped_not_started(self, app):
        from app.services.workflow.worker import enqueue_workflow_sequence

        with app.app_context():
            workflows = self._workflows(2)
            first, second = enqueue_workflow_sequence(workflows, triggered_by=None)
            workflows[1].is_active = False
            self._finish(first, "success")
            _tick(app)
            db.session.refresh(second)
            assert second.status == "skipped" and "paused" in second.skipped_reason

    def test_deleting_a_waiting_runs_workflow_skips_it(self, app):
        from app.services.workflow.worker import enqueue_workflow_sequence, fail_active_runs

        with app.app_context():
            _, second = enqueue_workflow_sequence(self._workflows(2), triggered_by=None)
            fail_active_runs([second], "Workflow 'wf1' was deleted.")
            db.session.commit()
            assert second.status == "skipped" and second.skipped_reason == "Workflow 'wf1' was deleted."


def test_a_run_skips_steps_off_the_line(app, base_entities):
    with app.app_context():
        workflow = Workflow(name="wf")
        db.session.add(workflow)
        db.session.flush()
        manifest = _make_manifest()
        steps = [_make_deploy_step(workflow, [manifest], order=n) for n in range(4)]
        steps[0].on_line = steps[2].on_line = False
        db.session.commit()
        run_id = enqueue_workflow_run(workflow, None).id
        on_line = [steps[1].id, steps[3].id]

    for _ in range(3):
        _tick(app)
        with app.app_context():
            DeploymentRun.query.update({"status": "success"})
            db.session.commit()
        _tick(app)

    with app.app_context():
        assert db.session.get(WorkflowRun, run_id).status == "success"
        step_runs = WorkflowStepRun.query.filter_by(workflow_run_id=run_id).order_by(WorkflowStepRun.step_order)
        assert [step_run.workflow_step_id for step_run in step_runs] == on_line
