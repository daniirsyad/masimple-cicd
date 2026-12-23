from flask import Blueprint

releases_bp = Blueprint("releases", __name__)

from app.blueprints.releases import routes  # noqa: E402,F401
