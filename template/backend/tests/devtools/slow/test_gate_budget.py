import subprocess
from pathlib import Path

from tests.test_gate import a_clone_with_a_gate, run_the_gate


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
    clone = a_clone_with_a_gate(
        tmp_path,
        "echo ran >> ran.log",
        memory_budget_mib=5000,
        memory_per_cpu_mib=0,
        machine_memory=str(tmp_path / "no-meminfo"),
    )

    ran = run_the_gate(clone)

    assert ran.returncode == 0, ran.stderr
    assert "MiB at the peak of a 5000 MiB budget" in ran.stderr


def test_a_gate_whose_child_holds_more_than_its_memory_budget_is_over_it(tmp_path: Path):
    clone = a_clone_with_a_gate(tmp_path, HOLD_300_MB, memory_budget_mib=100)

    ran = run_the_gate(clone)

    assert ran.returncode != 0
    assert "Over the memory budget" in ran.stderr


def a_machine(tmp_path: Path, available_mib: int) -> str:
    machine = tmp_path / "meminfo"
    machine.write_text(
        f"MemTotal:       {64 * 1024 * 1024} kB\nMemAvailable:   {available_mib * 1024} kB\n"
    )
    return str(machine)


def test_the_gate_gives_its_recipe_the_cpus_of_the_machine(tmp_path: Path):
    clone = a_clone_with_a_gate(
        tmp_path,
        'echo "$$GATE_CPUS" >> ran.log',
        memory_budget_mib=1000,
        machine_memory=a_machine(tmp_path, 60 * 1024),
    )
    machine = subprocess.run(
        ["sh", str(clone / "devtools" / "cpus.sh")], capture_output=True, text=True, check=True
    )

    ran = run_the_gate(clone)

    assert ran.returncode == 0, ran.stderr
    assert (clone / "ran.log").read_text() == machine.stdout


def test_a_gate_on_a_machine_short_of_memory_takes_fewer_cpus_and_says_so(tmp_path: Path):
    clone = a_clone_with_a_gate(
        tmp_path,
        'echo "$$GATE_CPUS" >> ran.log',
        memory_budget_mib=1000,
        memory_per_cpu_mib=1000,
        headroom_mib=1024,
        machine_memory=a_machine(tmp_path, 1024 + 1000 + 1500),
    )

    ran = run_the_gate(clone)

    assert ran.returncode == 0, ran.stderr
    assert (clone / "ran.log").read_text() == "1\n"
    assert "CPUs: this machine has 3524 MiB available" in ran.stderr
