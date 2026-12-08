"""Admin console (staff only: admins & instructors)."""
from flask import Blueprint

from ..utils import STAFF_ROLES, guard

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
def require_staff():
    return guard(*STAFF_ROLES)


from . import assessments, commerce, community, courses, dashboard, enrollments, schedule, students, system  # noqa: E402,F401
