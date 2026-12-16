"""Each location that this project reads: a table that a model reads, a JSON column, or a value
outside the database.

The project owns this module: the template writes it once and an update never touches it, so
declare each place your code reads a stored value here, as a `Location`, and read through it. A
module that a generator writes holds its own locations: name it in `INCLUDES`.
`tests/integration/test_locations.py` fails on a table or a JSON column that no location and no
entry of `READ_INTO_NO_MODEL` names. `app/store/locations.py` holds the template's own, and
`docs/adr/template/0035` says why.
"""

from typing import Final

from app.models.tasks import Task
from app.shapes import Location

TASKS: Final = Location("tasks", Task)

READ_INTO_NO_MODEL: Final[frozenset[str]] = frozenset()
"""Each table or JSON column of the project's that no build reads into a model."""

NOT_LOCATED_YET: Final[frozenset[str]] = frozenset()
"""Each table or JSON column of the project's that a model reads and no location names yet. It
only shrinks: `tests/test_list_debt.py` holds it to `backend/.list-debt.json`."""
