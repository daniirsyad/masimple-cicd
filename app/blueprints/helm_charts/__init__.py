from flask import Blueprint

helm_charts_bp = Blueprint("helm_charts", __name__)

from app.blueprints.helm_charts import routes  # noqa: E402,F401
