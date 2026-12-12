import subprocess
from pathlib import Path

from tests.test_gate import WATCH_MEMORY, a_clone_with_a_gate, run_the_gate


def test_a_gate_within_its_budget_on_the_clock_passes_and_says_so(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, "echo ran >> ran.log", budget=5)

    ran = run_the_gate(clone)

    assert ran.returncode == 0, ran.stderr
    assert "s on the clock of a 5s budget" in ran.stderr


def test_a_gate_that_waits_past_its_budget_on_the_clock_is_over_it(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, "sleep 2; echo ran >> ran.log", budget=1)

    ran = run_the_gate(clone)

    assert ran.returncode != 0
    assert "Over budget" in ran.stderr


HOLD_300_MB = """perl -e '$$held = "a" x 300_000_000; sleep 2'"""


def test_a_gate_within_its_memory_budget_passes_and_says_so(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, "echo ran >> ran.log", memory_budget_mib=5000)

    ran = run_the_gate(clone)

    assert ran.returncode == 0, ran.stderr
    assert "MiB at the peak of a 5000 MiB budget on" in ran.stderr


def test_a_gate_whose_child_holds_more_than_its_memory_budget_is_over_it(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, HOLD_300_MB, memory_budget_mib=100)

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


def watched(tmp_path: Path, own: str, grows: str, after: str) -> str:
    """The peak and the source that watch-memory.pl records about a command that writes `after`
    into `grows`, a file under a cgroup root at `tmp_path`, while `own` names the cgroups of the
    process."""
    (tmp_path / "own").write_text(own)
    record = tmp_path / "record"
    command = f"printf '{after}' > {grows}; sleep 1.2"
    subprocess.run(
        ["perl", str(WATCH_MEMORY), str(record), "sh", "-c", command],
        env={
            "PATH": "/usr/bin:/bin",
            "WATCH_MEMORY_CGROUP_ROOT": str(tmp_path),
            "WATCH_MEMORY_OWN_CGROUPS": str(tmp_path / "own"),
            "WATCH_MEMORY_PROC_ROOT": str(tmp_path / "no-proc"),
        },
        check=True,
    )
    return f"{record.read_text().strip()} {(tmp_path / 'record.source').read_text().strip()}"


def test_a_cgroup_v2_counts_the_anonymous_memory_gained_while_the_command_ran(tmp_path: Path):
    (tmp_path / "gate").mkdir()
    stat = tmp_path / "gate" / "memory.stat"
    stat.write_text(f"file 999999999\nanon {100 * 1024 * 1024}\n")

    record = watched(tmp_path, "0::/gate\n", str(stat), f"anon {300 * 1024 * 1024}\\n")

    assert record == "200 cgroup"


def test_a_cgroup_v1_with_no_stat_counts_its_usage(tmp_path: Path):
    (tmp_path / "memory").mkdir()
    usage = tmp_path / "memory" / "memory.usage_in_bytes"
    usage.write_text(f"{33 * 1024 * 1024}\n")

    record = watched(tmp_path, "4:memory:/\n", str(usage), f"{1573 * 1024 * 1024}\\n")

    assert record == "1540 cgroup"


def test_with_no_cgroup_the_resident_memory_of_the_tree_is_counted(tmp_path: Path):
    record = watched(tmp_path, "", str(tmp_path / "ignored"), "x")

    count, source = record.split()
    assert source == "rss"
    assert int(count) > 0


def test_smaps_rollup_counts_proportional_anonymous_memory_of_the_tree_and_ignores_siblings(
    tmp_path: Path,
):
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "smaps_rollup").write_text("Pss_Anon:       1024 kB\n")
    (proc / "1").mkdir()
    (proc / "1" / "smaps_rollup").write_text("Pss_Anon:  999999999 kB\n")
    cg = tmp_path / "cg"
    (cg / "gate").mkdir(parents=True)
    (cg / "gate" / "memory.stat").write_text(f"anon {50 * 1024 * 1024}\n")
    (tmp_path / "own").write_text("0::/gate\n")
    record = tmp_path / "record"
    script = (
        f'mkdir -p "{proc}/$$" && '
        f'printf "Pss_Anon:     204800 kB\\n" > "{proc}/$$/smaps_rollup"; '
        f'perl -e \'mkdir "{proc}/$$"; open my $f, ">", "{proc}/$$/smaps_rollup" or die $!; '
        f'print $f "Pss_Anon:     102400 kB\\n"; close $f; select undef, undef, undef, 1.5\' & '
        f"sleep 1.2; wait"
    )

    subprocess.run(
        ["perl", str(WATCH_MEMORY), str(record), "sh", "-c", script],
        env={
            "PATH": "/usr/bin:/bin",
            "WATCH_MEMORY_PROC_ROOT": str(proc),
            "WATCH_MEMORY_CGROUP_ROOT": str(cg),
            "WATCH_MEMORY_OWN_CGROUPS": str(tmp_path / "own"),
        },
        check=True,
    )

    got = f"{record.read_text().strip()} {(tmp_path / 'record.source').read_text().strip()}"
    assert got == "300 pss"
