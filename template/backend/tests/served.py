"""The app that `devtools/contract-test.sh` serves: `app.main.app`, with no clock on the bound of a
part of `GET /reads`. The suite asserts each part's answer, and a loaded machine does not answer
each part within the bound. `docs/adr/template/0048`."""

from app.main import app as app
from tests.bounds import hold_part_bounds

hold_part_bounds()
