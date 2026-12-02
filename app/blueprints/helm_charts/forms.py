from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileRequired
from wtforms import SubmitField


class HelmChartUploadForm(FlaskForm):
    chart_file = FileField("Chart file (.tgz or .zip)", validators=[FileRequired("Choose a chart file (.tgz or .zip).")])
    submit = SubmitField("Upload")
