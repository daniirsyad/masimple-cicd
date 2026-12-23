from flask_wtf import FlaskForm
from wtforms import BooleanField, SelectField, SelectMultipleField, StringField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional
from wtforms.widgets import CheckboxInput, ListWidget


class MultiCheckboxField(SelectMultipleField):
    widget = ListWidget(prefix_label=False)
    option_widget = CheckboxInput()


class WorkflowForm(FlaskForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=120)])
    description = TextAreaField("Description (optional)", validators=[Optional()])
    group_name = StringField("Group (optional)", validators=[Optional(), Length(max=120)])
    is_active = BooleanField("Active (inactive workflows can't be run)", default=True)
    allowed_role_ids = MultiCheckboxField(
        "Allowed Roles (leave empty to restrict to workflow.manage users only)", validators=[Optional()]
    )
    submit = SubmitField("Save Workflow")


class ApproveBuildStepForm(FlaskForm):
    """Edits an "awaiting_review" WorkflowStepRun's AI-suggested values
    before they're actually applied — see workflows.routes.approve_step_run.
    Which builders the step targets is fixed on the workflow's canvas, not
    editable per run here.
    """

    bump_type = SelectField("Version Bump", validators=[DataRequired()])
    change_type_id = SelectField("Change Type", validators=[DataRequired()])
    object = StringField("Object(s) (comma-separated)", validators=[Optional(), Length(max=1000)])
    description = TextAreaField("Message", validators=[Optional()])
    submit = SubmitField("Approve & Build")
