import subprocess
from pathlib import Path

from tests.test_gate import CPUS


def cpus(own_cgroup: Path, cgroups: Path) -> int:
    counted = subprocess.run(
        ["sh", str(CPUS), str(own_cgroup), str(cgroups)], capture_output=True, text=True, check=True
    )
    return int(counted.stdout)


def a_cgroup(tmp_path: Path, limits: dict[str, str]) -> tuple[Path, Path]:
    own_cgroup = tmp_path / "cgroup"
    own_cgroup.write_text("0::/sandbox/gate\n")
    cgroups = tmp_path / "cgroups"
    (cgroups / "sandbox" / "gate").mkdir(parents=True)
    for group, limit in limits.items():
        (cgroups / group / "cpu.max").write_text(f"{limit}\n")
    return own_cgroup, cgroups


def test_a_machine_with_no_cgroup_gives_every_online_cpu(tmp_path: Path):
    assert cpus(tmp_path / "none", tmp_path) >= 1


def test_a_cpu_limit_on_a_parent_cgroup_lowers_the_count_rounded_up(tmp_path: Path):
    online = cpus(tmp_path / "none", tmp_path)

    limited = cpus(*a_cgroup(tmp_path, {"sandbox": "150000 100000", "sandbox/gate": "max 100000"}))

    assert limited == min(online, 2)


def test_the_tightest_cpu_limit_on_the_path_wins(tmp_path: Path):
    limited = cpus(
        *a_cgroup(tmp_path, {"sandbox": "50000 100000", "sandbox/gate": "400000 100000"})
    )

    assert limited == 1


def test_a_cgroup_path_that_is_not_absolute_is_refused(tmp_path: Path):
    own_cgroup = tmp_path / "cgroup"
    own_cgroup.write_text("0::sandbox\n")

    counted = subprocess.run(
        ["sh", str(CPUS), str(own_cgroup), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert counted.returncode != 0
    assert "is not an absolute path" in counted.stderr
