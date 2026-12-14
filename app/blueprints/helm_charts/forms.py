from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileRequired
from wtforms import SelectField, StringField, SubmitField
from wtforms.validators import DataRequired, Length, Optional


class HelmChartUploadForm(FlaskForm):
    chart_file = FileField("Chart file (.tgz or .zip)", validators=[FileRequired("Choose a chart file (.tgz or .zip).")])
    submit = SubmitField("Upload")


class HelmGitChartForm(FlaskForm):
    # Choices (the registered repositories) are set in routes.
    repository_id = SelectField("Repository", choices=[], validators=[DataRequired("Choose a repository.")])
    git_ref = StringField("Branch or tag", validators=[DataRequired("Enter a branch or tag."), Length(max=200)])
    chart_path = StringField("Chart folder", validators=[Optional(), Length(max=500)])
    submit = SubmitField("Save chart")
