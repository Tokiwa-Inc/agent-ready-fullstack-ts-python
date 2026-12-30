import os
import signal
import subprocess
from pathlib import Path

import pytest

from tests.test_gate import WATCH_MEMORY, a_clone_with_a_gate, gate_clock, run_the_gate


def test_a_gate_within_its_budget_on_the_clock_passes_and_says_so(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, "echo ran >> ran.log", budget=5)

    ran = run_the_gate(clone)

    assert ran.returncode == 0, ran.stderr
    assert "0s on the clock of a 5s budget" in ran.stderr


def test_a_gate_whose_checks_take_longer_than_its_budget_on_the_clock_is_over_it(
    tmp_path: Path,
):
    clone = a_clone_with_a_gate(tmp_path, "sh checks.sh", budget=1)
    (clone / "checks.sh").write_text(f'echo 2 > "{gate_clock(clone)}"\n', encoding="utf-8")

    ran = run_the_gate(clone)

    assert ran.returncode != 0
    assert "2s on the clock of a 1s budget" in ran.stderr
    assert "Over budget" in ran.stderr


def held_until_sampled(tmp_path: Path, tools: Path, held_bytes: int) -> str:
    """A shell command that holds `held_bytes` bytes until `watch-memory.pl` has taken a whole
    sample of them. It writes a `ps` into `tools`, which must be first on the watched path. Each
    sample starts with one `ps` call, so the second call that finds the bytes held releases the
    command."""
    holds, listed, release = tmp_path / "holds", tmp_path / "listed", tmp_path / "release"
    os.mkfifo(release)
    tools.mkdir(exist_ok=True)
    (tools / "ps").write_text(
        "#!/bin/sh\n"
        "PATH=/usr/bin:/bin\n"
        f'if [ -e "{listed}" ]; then rm "{listed}" "{holds}"; : > "{release}"\n'
        f'elif [ -e "{holds}" ]; then : > "{listed}"; fi\n'
        'exec ps "$@"\n'
    )
    (tools / "ps").chmod(0o755)
    return (
        'perl -e \'$held = "a" x $ARGV[0]; open($holds, ">", $ARGV[1]) or die $!; '
        'open($release, "<", $ARGV[2]) or die $!; <$release>\' '
        f'{held_bytes} "{holds}" "{release}"'
    )


def test_a_gate_within_its_memory_budget_passes_and_says_so(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, "echo ran >> ran.log", memory_budget_mib=5000)

    ran = run_the_gate(clone)

    assert ran.returncode == 0, ran.stderr
    assert "MiB at the peak of a 5000 MiB budget on" in ran.stderr


def test_a_gate_whose_child_holds_more_than_its_memory_budget_is_over_it(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, "sh hold.sh", memory_budget_mib=100)
    hold = held_until_sampled(tmp_path, tmp_path / "bin", 300_000_000)
    (clone / "hold.sh").write_text(f"{hold}\n", encoding="utf-8")

    ran = run_the_gate(clone)

    assert ran.returncode != 0
    assert "Over the memory budget" in ran.stderr


def test_the_gate_gives_its_recipe_the_cpus_of_the_machine(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, 'echo "$$GATE_CPUS" >> ran.log')
    machine = subprocess.run(
        ["sh", str(clone / "devtools" / "cpus.sh")], capture_output=True, text=True, check=True
    )

    ran = run_the_gate(clone)

    assert ran.returncode == 0, ran.stderr
    assert (clone / "ran.log").read_text() == machine.stdout


def watched(tmp_path: Path, command: str, path: str = "/usr/bin:/bin") -> str:
    """The peak and the source that watch-memory.pl records about `command`, with `tmp_path/proc`
    as the process file system. A watcher that does not read what `command` waits for is killed
    after a minute."""
    record = tmp_path / "record"
    watcher = subprocess.Popen(
        ["perl", str(WATCH_MEMORY), str(record), "sh", "-ec", command],
        env={"PATH": path, "WATCH_MEMORY_PROC_ROOT": str(tmp_path / "proc")},
        start_new_session=True,
    )
    try:
        assert watcher.wait(timeout=60) == 0
    finally:
        if watcher.poll() is None:
            os.killpg(watcher.pid, signal.SIGKILL)
    return f"{record.read_text().strip()} {(tmp_path / 'record.source').read_text().strip()}"


READ_TWICE_BESIDE_A_CHILD = """
own="{proc}/$$"
mkdir "$own"
echo $$ > "{proc}/root"
mkfifo "$own/first" "$own/second" "$own/end"
cat "$own/end" &
mkdir "{proc}/$!"
printf '{child}' > "{proc}/$!/{file}"
mv "$own/first" "$own/{file}"
exec 3>"$own/{file}"
mv "$own/second" "$own/{file}"
printf '{root}' >&3
exec 3>&-
exec 3>"$own/{file}"
printf '{root}' > "$own/last"
mv "$own/last" "$own/{file}"
printf '{root}' >&3
exec 3>&-
kill $!
"""
"""A watched command that gives itself and its child a fake process file, writes its process id to
`{proc}/root`, and ends after the watcher has read its own file two times. Each read is a FIFO,
so no step waits on time. The second read lists the processes after the first one, so it sees the
child."""


@pytest.mark.parametrize(
    ("file", "root", "child", "source"),
    [
        ("smaps_rollup", "Pss_Anon: 204800 kB\\n", "Pss_Anon: 102400 kB\\n", "pss"),
        (
            "smaps",
            "Rss: 999999 kB\\nAnonymous: 102400 kB\\nAnonHugePages: 9 kB\\nAnonymous: 102400 kB\\n",
            "Anonymous: 102400 kB\\n",
            "anonymous",
        ),
    ],
)
def test_the_anonymous_memory_of_the_tree_is_counted_and_of_no_other_process(
    tmp_path: Path, file: str, root: str, child: str, source: str
):
    proc = tmp_path / "proc"
    for process in ("self", "1"):
        (proc / process).mkdir(parents=True)
        (proc / process / file).write_text(root.replace("\\n", "\n"))

    record = watched(
        tmp_path,
        READ_TWICE_BESIDE_A_CHILD.format(proc=proc, file=file, root=root, child=child),
    )

    assert record == f"300 {source}"


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param("0 $root 0", id="a-row-with-no-process-id"),
        pytest.param("99001 $root 0\\n99002 99001 0\\n99001 99002 0", id="a-cycle"),
    ],
)
def test_a_process_list_that_is_not_a_tree_adds_no_other_process(tmp_path: Path, rows: str):
    """gVisor lists a process that exits under the list as process 0, a child of its parent. The
    list is not read at one instant, so it can also hold a cycle."""
    proc = tmp_path / "proc"
    for process in ("self", "1"):
        (proc / process).mkdir(parents=True)
        (proc / process / "smaps_rollup").write_text("Pss_Anon: 204800 kB\n")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "ps").write_text(
        "#!/bin/sh\n"
        "PATH=/usr/bin:/bin\n"
        'ps "$@"\n'
        f'if [ -s "{proc}/root" ]; then root=$(cat "{proc}/root"); printf "{rows}\\n"; fi\n'
    )
    (tools / "ps").chmod(0o755)

    record = watched(
        tmp_path,
        READ_TWICE_BESIDE_A_CHILD.format(
            proc=proc,
            file="smaps_rollup",
            root="Pss_Anon: 204800 kB\\n",
            child="Pss_Anon: 102400 kB\\n",
        ),
        path=f"{tools}:/usr/bin:/bin",
    )

    assert record == "300 pss"


def test_with_no_process_memory_file_the_resident_memory_of_the_tree_is_counted(tmp_path: Path):
    tools = tmp_path / "bin"

    record = watched(
        tmp_path,
        held_until_sampled(tmp_path, tools, 100_000_000),
        path=f"{tools}:/usr/bin:/bin",
    )

    count, source = record.split()
    assert source == "rss"
    assert int(count) >= 95
