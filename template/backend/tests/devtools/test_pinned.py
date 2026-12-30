"""`devtools/pinned.sh` makes one request for a release asset and keeps only the file whose hash
is the pin. `docs/adr/template/0045`."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

PINNED = Path(__file__).resolve().parents[3] / "devtools" / "pinned.sh"
ASSET = b"the release asset"
CURL = """import os
import sys
from pathlib import Path

with open(os.environ["REQUEST_LOG"], "a") as log:
    log.write(sys.argv[-1] + "\\n")
if os.environ["ANSWER"] == "":
    sys.exit(22)
Path(sys.argv[sys.argv.index("-o") + 1]).write_text(os.environ["ANSWER"])
"""


@pytest.mark.parametrize("answer", [ASSET.decode(), "another file", ""])
def test_a_fetch_makes_one_request_and_keeps_only_the_pinned_file(
    tmp_path: Path, answer: str
) -> None:
    curl = tmp_path / "curl"
    _ = curl.write_text(f"#!{sys.executable}\n{CURL}")
    curl.chmod(0o755)
    log = tmp_path / "requests"
    pin = hashlib.sha256(ASSET).hexdigest()

    result = subprocess.run(
        ["sh", str(PINNED), "owner/tool", "v1", "tool.tar.gz", pin],
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "REQUEST_LOG": str(log),
            "ANSWER": answer,
        },
        capture_output=True,
        text=True,
    )

    held = tmp_path / "cache" / "pinned" / f"{pin}-tool.tar.gz"
    assert (result.returncode == 0) is (answer == ASSET.decode()), result.stderr
    assert log.read_text().splitlines() == [
        "https://github.com/owner/tool/releases/download/v1/tool.tar.gz"
    ]
    assert held.exists() is (answer == ASSET.decode())
