from flask import Blueprint

deployment_map_bp = Blueprint("deployment_map", __name__)

from app.blueprints.deployment_map import routes  # noqa: E402,F401
