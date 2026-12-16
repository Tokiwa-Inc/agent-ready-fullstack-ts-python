"""The locations that the template's own code reads: the jobs, and the audit events.

The template owns this module and updates it. The project's locations are in `app/locations.py`.
`app/shapes.py` is the mechanism. `docs/adr/template/0035`.
"""

from typing import Final

from app.audit_events import RecordedAuditEvent
from app.models.jobs import Job
from app.shapes import Location
from app.store.jobs import Asked, JobRow

JOBS: Final = Location("jobs", JobRow, read_as=(Job, Asked))
AUDIT_EVENTS: Final = Location("audit_events", RecordedAuditEvent)

READ_INTO_NO_MODEL: Final = frozenset({"applied_once", "job_claims", "read_versions"})
"""The template's tables that no build reads into a model."""
