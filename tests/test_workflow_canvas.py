"""Saving a workflow's steps from its canvas (app/blueprints/workflows/canvas.py)."""
import json
import re

import pytest

from app.extensions import db
from app.models import (
    Builder,
    ChangeType,
    DeploymentManifest,
    Role,
    Workflow,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepRun,
)

DEPLOY = {"type": "deploy", "groups": [], "items": [], "fail": "stop"}
BUILD = {
    "type": "build", "groups": [], "items": [], "fail": "stop", "auto": True, "review": True,
    "bump": "", "change": "", "object": "", "notes": "",
}


@pytest.fixture
def ids(app):
    with app.app_context():
        workflow = Workflow(name="wf")
        rows = {
            "workflow": workflow,
            "manifest": DeploymentManifest(name="solo", yaml_content="kind: Pod"),
            "grouped_manifest": DeploymentManifest(name="web", yaml_content="kind: Pod", group_name="prod"),
            "builder": Builder(name="api"),
            "grouped_builder": Builder(name="app", group_name="apps"),
            "change": ChangeType(name="Fix"),
        }
        db.session.add_all(rows.values())
        db.session.commit()
        return {name: str(row.id) for name, row in rows.items()}


@pytest.fixture
def client_(perm_client):
    return perm_client("workflow.view", "workflow.manage")


def _canvas(client, ids):
    html = client.get(f"/workflows/{ids['workflow']}").data.decode()
    return json.loads(re.search(r"data-canvas-data>(.*?)</script>", html, re.S).group(1))


def _save(client, ids, steps, line, revision=None, **extra):
    payload = {"revision": revision or _canvas(client, ids)["revision"], "steps": steps, "line": line, "wires": {}}
    return client.post(f"/workflows/{ids['workflow']}/steps", json={**payload, **extra})


def _add_two_deploys(client, ids):
    card = {**DEPLOY, "items": [ids["manifest"]]}
    response = _save(client, ids, {"new-1": card, "new-2": card}, ["new-1", "new-2"])
    assert response.status_code == 200, response.json
    return response.json["state"]


def test_saves_every_kind_of_step_and_returns_the_same_state_the_page_loads(app, client_, ids):
    steps = {
        "new-1": {**BUILD, "groups": ["apps"], "items": [ids["builder"]], "notes": " note "},
        "new-2": {**BUILD, "items": [ids["builder"]], "auto": False, "bump": "minor", "change": ids["change"], "object": "API"},
        "new-3": {**DEPLOY, "groups": ["prod"], "fail": "continue"},
        "new-4": {**DEPLOY, "type": "check", "items": [ids["manifest"]], "wait": 300},
    }
    response = _save(client_, ids, steps, ["new-3", "new-1", "new-2", "new-4"])
    assert response.status_code == 200, response.json
    state = response.json["state"]
    assert _canvas(client_, ids)["state"] == state

    with app.app_context():
        deploy, auto, manual, check = WorkflowStep.query.order_by(WorkflowStep.order).all()
        assert (deploy.step_type, deploy.on_failure) == ("deploy", "continue")
        assert [group.group_name for group in deploy.selected_groups] == ["prod"]
        assert auto.auto_generate_build_metadata and auto.require_review_before_build
        assert (auto.bump_type, auto.change_type_id, auto.object) == (None, None, None)
        assert auto.additional_description == "note"
        assert (manual.bump_type, manual.object, str(manual.change_type_id)) == ("minor", "API", ids["change"])
        assert [builder.name for builder in manual.selected_builders] == ["api"]
        assert check.check_wait_seconds == 300


def test_rewiring_reorders_and_keeps_the_same_steps(client_, ids):
    state = _add_two_deploys(client_, ids)
    first, second = state["line"]
    response = _save(client_, ids, state["steps"], [second, first])
    assert response.json["state"]["line"] == [second, first]
    assert set(response.json["state"]["steps"]) == {first, second}


def test_a_card_off_the_line_keeps_its_wire_and_place_and_may_be_unfinished(app, client_, ids):
    steps = {"new-1": {**DEPLOY, "items": [ids["manifest"]]}, "new-2": {**DEPLOY}, "new-3": {**BUILD, "auto": False}}
    positions = {"new-1": [10, 20], "new-2": [30, 40], "new-3": [50, -60]}
    response = _save(client_, ids, steps, ["new-1"], wires={"new-2": "new-3"}, positions=positions)
    assert response.status_code == 200, response.json
    state = response.json["state"]
    assert len(state["line"]) == 1 and len(state["steps"]) == 3
    [(a, b)] = state["wires"].items()
    assert (state["steps"][a]["type"], state["steps"][b]["type"]) == ("deploy", "build")
    assert state["positions"][a] == [30, 40] and state["positions"][b] == [50, 0]


def test_a_workflow_with_only_loose_steps_cannot_run(app, perm_client, ids):
    client = perm_client("workflow.view", "workflow.manage", "workflow.run")
    _save(client, ids, {"new-1": {**DEPLOY, "items": [ids["manifest"]]}}, [])
    response = client.post(f"/workflows/{ids['workflow']}/run", follow_redirects=True)
    assert b"Add at least one step" in response.data
    with app.app_context():
        assert WorkflowRun.query.count() == 0


@pytest.mark.parametrize("remove", [True, False], ids=["deleted", "taken off the line"])
def test_a_run_on_a_step_that_leaves_the_line_stops_and_keeps_its_history(app, client_, ids, remove):
    state = _add_two_deploys(client_, ids)
    first, second = state["line"]
    with app.app_context():
        run = WorkflowRun(workflow_id=ids["workflow"], status="running", current_step_id=first)
        db.session.add(run)
        db.session.flush()
        db.session.add(WorkflowStepRun(
            workflow_run_id=run.id, workflow_step_id=first, step_order=0, step_type="deploy", status="running"
        ))
        db.session.commit()
        run_id = run.id
    assert _canvas(client_, ids)["running"] == [first]

    steps = {key: card for key, card in state["steps"].items() if not (remove and key == first)}
    assert _save(client_, ids, steps, [second]).status_code == 200
    with app.app_context():
        assert (db.session.get(WorkflowStep, first) is None) is remove
        assert db.session.get(WorkflowRun, run_id).status == "failed"
        step_run = WorkflowStepRun.query.one()
        assert step_run.status == "failed" and (step_run.workflow_step_id is None) is remove


def test_a_save_on_an_outdated_page_is_refused(client_, ids):
    old = _canvas(client_, ids)["revision"]
    state = _add_two_deploys(client_, ids)
    response = _save(client_, ids, {}, [], revision=old)
    assert response.status_code == 409 and "changed since" in response.json["error"]
    assert _canvas(client_, ids)["state"] == state


def test_refused_cards_name_the_card_and_change_nothing(client_, ids):
    good = {**DEPLOY, "items": [ids["manifest"]]}
    bad_cards = [
        {**DEPLOY},  # nothing picked
        {**DEPLOY, "items": [ids["grouped_manifest"]]},  # only reachable through its group
        {**DEPLOY, "items": ["not-an-id"]},
        {**DEPLOY, "groups": ["nope"]},
        {**good, "fail": "explode"},
        {**good, "type": "party"},
        {**good, "type": "check", "wait": 7},
        {**good, "type": "check", "wait": []},
        {**BUILD, "items": [ids["grouped_builder"]]},
        {**BUILD, "items": [ids["builder"]], "auto": False, "bump": "patch", "change": ids["change"]},  # no object
        {**BUILD, "items": [ids["builder"]], "auto": False, "bump": "patch", "change": "x", "object": "API"},
    ]
    for bad in bad_cards:
        response = _save(client_, ids, {"new-1": good, "new-2": bad}, ["new-1", "new-2"])
        assert response.status_code == 400 and response.json["step"] == "new-2", bad
    assert _canvas(client_, ids)["state"]["steps"] == {}


def test_broken_wiring_is_refused(client_, ids):
    steps = {key: {**DEPLOY, "items": [ids["manifest"]]} for key in ("a", "b", "c")}
    for line, extra in [
        (["a", "a"], {}),
        (["a", "gone"], {}),
        ("abc", {}),
        ([], {"wires": {"a": "b", "b": "a"}}),
        ([], {"wires": {"a": "c", "b": "c"}}),
        (["a"], {"wires": {"a": "b"}}),
        (["a"], {"wires": ["b"]}),
        (["a"], {"positions": {"a": [1, 2]}}),
        (["a"], {"positions": [1]}),
        (["a"], {"positions": {"a": [1, 2], "b": ["x", 2], "c": [1, 2]}}),
    ]:
        assert _save(client_, ids, steps, line, **extra).status_code == 400, (line, extra)
    assert client_.post(f"/workflows/{ids['workflow']}/steps", json=[1]).status_code == 400


def test_a_pick_that_was_archived_stays_until_removed(app, client_, ids):
    state = _add_two_deploys(client_, ids)
    with app.app_context():
        db.session.get(DeploymentManifest, ids["manifest"]).is_active = False
        db.session.commit()
    canvas = _canvas(client_, ids)
    assert canvas["manifests"]["gone"] and canvas["manifests"]["names"][ids["manifest"]] == "solo"
    assert ids["manifest"] not in canvas["manifests"]["items"]
    assert _save(client_, ids, state["steps"], state["line"][::-1]).status_code == 200


def test_a_viewer_gets_the_canvas_without_the_editing_controls(app, perm_client, ids):
    client = perm_client("workflow.view")
    with app.app_context():
        db.session.get(Workflow, ids["workflow"]).allowed_roles = [Role.query.filter_by(name="PermClientRole").one()]
        db.session.commit()
    html = client.get(f"/workflows/{ids['workflow']}").data.decode()
    assert 'data-can-manage="false"' in html
    assert 'data-do="add"' not in html and 'data-do="save"' not in html
