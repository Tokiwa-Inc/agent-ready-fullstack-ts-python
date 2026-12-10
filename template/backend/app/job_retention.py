"""How long the jobs that ended stay. The project owns this module: the template writes it once
and an update never touches it, so set your own numbers here.

Keep a job past the longest time a reader of an ended job needs it. A reader that takes "no job"
to mean "never asked" asks again once a worker deletes the job. `app/store/jobs.py` is the
mechanism. `docs/adr/template/0027`.
"""

from typing import Final

from app.store.jobs import Retention as Retention

RETENTION: Final = Retention(keep=7 * 24 * 3600.0, period=60.0, page=500, pages=10)
