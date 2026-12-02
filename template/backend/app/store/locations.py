"""The locations that the template's own code reads: the jobs, and the audit events.

The template owns this module and updates it. The project's locations are in `app/locations.py`.
`app/shapes.py` is the mechanism. `docs/adr/template/0035`.
"""

from typing import Final

from app.audit_events import RecordedAuditEvent
from app.models import Job
from app.shapes import Location
from app.store.jobs import Asked, JobRow

JOBS: Final = Location("jobs", JobRow, read_as=(Job, Asked))
AUDIT_EVENTS: Final = Location("audit_events", RecordedAuditEvent)

JOB_INPUTS: Final = "jobs.input"
"""The input of a job, read as the input type of its kind's `Handler`. `devtools/shapes.py` builds
its shape from `app/jobs.py`."""

READ_INTO_NO_MODEL: Final = frozenset({"applied_once", "job_claims"})
"""The template's tables that no build reads into a model."""
