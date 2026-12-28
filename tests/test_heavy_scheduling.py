"""Admission regressions use isolated locks, probes and short-lived job actors."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from test_heavy_ci_covered import ROOT, heavy, repos  # Shared isolated fixtures.


ACTOR = r'''
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

loader = importlib.machinery.SourceFileLoader("heavy_actor", sys.argv[1])
spec = importlib.util.spec_from_loader(loader.name, loader)
heavy = importlib.util.module_from_spec(spec)
loader.exec_module(heavy)
base, state = Path(sys.argv[2]), Path(sys.argv[3])
heavy.SLOTS_DIR = state / "slots"
heavy.CONFIG_PATH = state / "projects.conf"
heavy.LOW_CONFIG_PATH = state / "low-projects.conf"
heavy.REMINDER_SECONDS = 0
heavy.available_memory = lambda: json.loads((base / "memory").read_text())["available"]
heavy.memory_pressure = lambda: json.loads((base / "memory").read_text())["pressure"]
heavy.total_memory = lambda: None  # Fixed 8 GiB minimum on any host.
# Never patch the process-wide time module: Git's subprocess timeout uses it.
polls = 0
def poll(_):
    global polls
    polls += 1
    (base / "polls").write_text(str(polls))
    time.sleep(0.01)
heavy.time = SimpleNamespace(**vars(time))
heavy.time.sleep = poll
def execute(executable, argv):
    (base / "acquired").write_text(json.dumps({"argv": argv, "time": time.monotonic_ns()}))
    while not (base / "release").exists():
        time.sleep(0.01)
    raise SystemExit(0)
if (base / "no-queue").exists():  # A sandbox that can't write queue records.
    heavy.register_waiter = lambda project, job_class: (None, None)
if not (base / "real-exec").exists():
    heavy.os.execvp = execute
else:
    heavy.os.environ["HEAVY_TEST_BASE"] = str(base)
sys.argv = ["heavy", *json.loads((base / "command").read_text())]
raise SystemExit(heavy.main())
'''


class Jobs:
    def __init__(self, root):
        self.root = root
        self.root.mkdir()
        self.priority = root / "projects.conf"
        self.low = root / "low-projects.conf"
        self.actors = []

    def start(self, cwd, available=20, pressure=(0., 0.), command=None, real=False, queue=True):
        base = self.root / f"job-{len(self.actors)}"
        base.mkdir()
        if not queue:
            (base / "no-queue").touch()
        self.memory(base, available, pressure)
        (base / "command").write_text(json.dumps(command or ["true", str(base)]))
        if real:
            (base / "real-exec").touch()
        log = (base / "stderr").open("w")
        environment = dict(os.environ)
        for name in ("HEAVY_LOCAL_FULL", "HEAVY_CI_COVERED_CONFIG", "HEAVY_ALLOW_DUPLICATE"):
            environment.pop(name, None)
        process = subprocess.Popen([sys.executable, "-c", ACTOR, str(ROOT / "bin/heavy"),
                                    str(base), str(self.root)], cwd=cwd,
                                   env=environment, stderr=log)
        log.close()
        self.actors.append((process, base))
        return base

    def memory(self, job, available, pressure=(0., 0.)):
        temporary = job / "memory.tmp"
        temporary.write_text(json.dumps({"available": None if available is None else available * 1024**3,
                                         "pressure": pressure}))
        temporary.replace(job / "memory")

    def until(self, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if predicate():
                return
            for process, base in self.actors:
                if process.poll() not in (None, 0, -15, -9):
                    pytest.fail(f"actor exited {process.returncode}: {(base / 'stderr').read_text()}")
            time.sleep(0.01)
        pytest.fail("timed out: " + "\n".join((base / "stderr").read_text()[-2000:]
                                             for _, base in self.actors))

    def acquired(self, job):
        self.until(lambda: (job / "acquired").exists())
        return json.loads((job / "acquired").read_text())

    def blocked(self, job, reason):
        self.until(lambda: reason in (job / "stderr").read_text() and (job / "polls").exists())
        polls = int((job / "polls").read_text() or "0")
        self.until(lambda: int((job / "polls").read_text() or "0") >= polls + 2)
        assert not (job / "acquired").exists()

    def release(self, job):
        (job / "release").touch()
        process = next(process for process, base in self.actors if base == job)
        assert process.wait(timeout=5) == 0, (job / "stderr").read_text()

    def stop(self, job):
        process = next(process for process, base in self.actors if base == job)
        process.terminate()
        process.wait(timeout=5)

    def close(self):
        for process, _ in self.actors:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)


@pytest.fixture
def jobs(tmp_path):
    instance = Jobs(tmp_path / "state")
    try:
        yield instance
    finally:
        instance.close()


def test_burst_of_18_waiters_yields_to_project_without_holders(jobs, repos):
    first, second = repos["example-api"][1], repos["unknown"][1]
    holders = [jobs.start(first) for _ in range(4)]
    for holder in holders:
        jobs.acquired(holder)
    burst = [jobs.start(first) for _ in range(18)]
    for waiter in burst:
        jobs.blocked(waiter, "slots full")
    single = jobs.start(second)
    jobs.blocked(single, "slots full")
    jobs.release(holders[0])
    jobs.acquired(single)
    assert not any((job / "acquired").exists() for job in burst)


def test_equal_holder_counts_break_ties_by_waiting_order(jobs, repos):
    # Both projects have zero holders when the RAM gate opens.
    early = jobs.start(repos["example-api"][1], available=0)
    jobs.blocked(early, "RAM below")
    late = jobs.start(repos["unknown"][1])
    jobs.blocked(late, "fair share")
    jobs.memory(early, 20)
    assert jobs.acquired(early)["time"] < jobs.acquired(late)["time"]


def test_worktrees_and_nested_directories_share_holder_counts(jobs, repos):
    main, worktree = repos["example-api"]
    nested = worktree / "nested"
    nested.mkdir()
    holders = [jobs.start(main), jobs.start(nested), jobs.start(worktree), jobs.start(main)]
    for job in holders:
        jobs.acquired(job)
    early = jobs.start(nested)
    jobs.blocked(early, "slots full")
    late = jobs.start(repos["unknown"][0])
    jobs.blocked(late, "slots full")
    jobs.release(holders[0])
    jobs.acquired(late)
    assert not (early / "acquired").exists()


@pytest.mark.parametrize("tier", ["normal", "priority"])
def test_low_waits_while_higher_tier_waits(jobs, repos, tier):
    higher = repos["example-api"][0]
    low_cwd = repos["unknown"][0]
    jobs.low.write_text(str(low_cwd))
    if tier == "priority":
        jobs.priority.write_text(str(higher))
    waiting = jobs.start(higher, available=0)
    jobs.blocked(waiting, "RAM below")
    low = jobs.start(low_cwd)
    jobs.blocked(low, f"{tier} jobs waiting")
    assert "low priority waiting for idle resources" in (low / "stderr").read_text()
    jobs.memory(waiting, 20)
    jobs.acquired(waiting)
    jobs.acquired(low)  # Running higher-tier work does not prohibit leftover resources.


def test_low_waits_for_normal_waiter_without_queue_record(jobs, repos):
    low_cwd = repos["unknown"][0]
    jobs.low.write_text(str(low_cwd))
    waiting = jobs.start(repos["example-api"][0], available=0, queue=False)
    jobs.blocked(waiting, "RAM below")
    low = jobs.start(low_cwd)
    jobs.blocked(low, "normal jobs waiting")
    jobs.memory(waiting, 20)
    jobs.acquired(waiting)
    jobs.acquired(low)


def test_low_cap_leaves_slots_for_normal_and_priority(jobs, repos):
    low_cwd, normal_cwd, priority_cwd = (repos[name][0] for name in ("unknown", "example-api", "example-app"))
    jobs.low.write_text(str(low_cwd))
    jobs.priority.write_text(str(priority_cwd))
    running = [jobs.start(low_cwd) for _ in range(2)]
    for job in running:
        jobs.acquired(job)
    third = jobs.start(low_cwd)
    jobs.blocked(third, "low-class cap (2 held)")
    normal = jobs.start(normal_cwd)
    jobs.acquired(normal)
    priority = jobs.start(priority_cwd)
    jobs.acquired(priority)
    assert not (third / "acquired").exists()
    jobs.release(running[0])
    jobs.acquired(third)


@pytest.mark.parametrize("available,pressure,reason", [
    (11.99, (0., 0.), "RAM below 12 GiB"),
    (12, (0., 1.), "PSI"),
    (12, (10., 0.), "PSI"),
    (None, (0., 0.), "available RAM unknown"),
    (12, None, "memory pressure unknown"),
])
def test_low_has_stricter_memory_gate(jobs, repos, available, pressure, reason):
    cwd = repos["unknown"][0]
    jobs.low.write_text(str(cwd))
    low = jobs.start(cwd, available, pressure)
    jobs.blocked(low, reason)
    jobs.memory(low, 12, (0., .99))
    jobs.acquired(low)


@pytest.mark.parametrize("total,low,minimum", [
    (16, False, 5.6), (64, False, 8), (None, False, 8), (16, True, 9.6),
])
def test_minimum_scales_with_total_ram(heavy, total, low, minimum):
    total = total and total * 1024**3
    assert heavy.min_available(total, low) == pytest.approx(minimum * 1024**3)


def test_normal_keeps_existing_memory_thresholds(jobs, repos):
    job = jobs.start(repos["unknown"][0], available=8, pressure=(9.99, 1.99))
    assert jobs.acquired(job)["argv"][0] == "true"


def test_priority_wins_double_match_and_uses_original_command(jobs, repos):
    cwd = repos["unknown"][0]
    jobs.low.write_text(f"# comments and blank lines\n\n{cwd} # low\n")
    jobs.priority.write_text(f"{cwd} # priority\n")
    running = [jobs.start(cwd, available=8, pressure=(0., 1.5)) for _ in range(4)]
    for job in running:
        assert jobs.acquired(job)["argv"][0] == "true"


@pytest.mark.parametrize("identity", ["git", "non-git", "alias"])
def test_priority_project_fairness_and_precedence_are_preserved(jobs, repos, tmp_path, identity):
    first, second = repos["example-api"][0], repos["example-app"][0]
    prefixes = (first, second)
    if identity == "non-git":
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        prefixes = (first, second)
    elif identity == "alias":
        prefixes = (tmp_path / "alias-a", tmp_path / "alias-b")
        for alias, target in zip(prefixes, (first, second)):
            alias.symlink_to(target, target_is_directory=True)
    jobs.priority.write_text("\n".join(map(str, prefixes)))
    holders = [jobs.start(first) for _ in range(4)]
    for job in holders:
        jobs.acquired(job)
    earlier = jobs.start(first)
    jobs.blocked(earlier, "slots full")
    later = jobs.start(second)
    jobs.blocked(later, "slots full")
    normal = jobs.start(repos["unknown"][0])
    jobs.blocked(normal, "priority jobs waiting")
    jobs.release(holders[0])
    jobs.acquired(later)
    assert not (earlier / "acquired").exists()
    assert not (normal / "acquired").exists()


def test_configs_are_reread_while_waiting(jobs, repos):
    cwd = repos["unknown"][0]
    jobs.low.write_text(str(cwd))
    low = jobs.start(cwd, available=8)
    jobs.blocked(low, "RAM below 12 GiB")
    jobs.low.unlink()
    assert jobs.acquired(low)["argv"][0] == "true"


def test_priority_config_can_promote_waiting_low_job(jobs, repos):
    cwd = repos["unknown"][0]
    jobs.low.write_text(str(cwd))
    low = jobs.start(cwd, available=8)
    jobs.blocked(low, "RAM below 12 GiB")
    jobs.priority.write_text(str(cwd))
    assert jobs.acquired(low)["argv"][0] == "true"


def test_crashed_waiter_does_not_block_other_projects(jobs, repos):
    early = jobs.start(repos["example-api"][0], available=0)
    jobs.blocked(early, "RAM below")
    later = jobs.start(repos["unknown"][0])
    jobs.blocked(later, "fair share")
    jobs.stop(early)
    jobs.acquired(later)
    assert list((jobs.root / "slots/queue").iterdir()) == []


def test_low_keeps_ci_covered_refusal(jobs, repos):
    cwd = repos["example-rust"][0]
    jobs.low.write_text(str(cwd))
    job = jobs.start(cwd, command=["cargo", "test"])
    process = next(process for process, base in jobs.actors if base == job)
    assert process.wait(timeout=5) == 78
    assert "whole suite covered by CI" in (job / "stderr").read_text()
    assert not (jobs.root / "slots").exists()


def test_low_keeps_duplicate_refusal(jobs, repos):
    cwd = repos["unknown"][0]
    jobs.low.write_text(str(cwd))
    first = jobs.start(cwd, command=["true"])
    jobs.acquired(first)
    second = jobs.start(cwd, command=["true"])
    process = next(process for process, base in jobs.actors if base == second)
    assert process.wait(timeout=5) == 75
    assert "identical command already running" in (second / "stderr").read_text()


def test_network_skips_slots_but_keeps_ci_and_duplicate_checks(jobs, repos):
    cwd = repos["unknown"][0]
    first = jobs.start(cwd, available=0, command=["--network", "true"])
    assert jobs.acquired(first)["argv"] == ["true"]
    second = jobs.start(cwd, command=["--network", "true"])
    assert jobs.actors[-1][0].wait(timeout=5) == 75
    assert "identical command already running" in (second / "stderr").read_text()
    covered = jobs.start(repos["example-rust"][0], command=["--network", "cargo", "test"])
    assert jobs.actors[-1][0].wait(timeout=5) == 78
    assert "whole suite covered by CI" in (covered / "stderr").read_text()


@pytest.mark.parametrize("platform,tool,expected", [
    ("linux", "/usr/bin/ionice", ["/usr/bin/ionice", "-c", "3"]),
    ("linux", None, []),
    ("darwin", "/usr/bin/taskpolicy", ["/usr/bin/taskpolicy", "-b"]),
    ("darwin", None, []),
])
def test_low_cpu_and_io_wrapping(heavy, monkeypatch, platform, tool, expected):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(heavy.shutil, "which", lambda _: tool)
    command = ["program", "arg with spaces", "$(literal)"]
    assert heavy.low_command(command) == ["nice", "-n", "19", *expected, *command]


def test_low_main_applies_wrapper(jobs, repos):
    cwd = repos["unknown"][0]
    jobs.low.write_text(str(cwd))
    job = jobs.start(cwd, command=["true", "arg with spaces"])
    argv = jobs.acquired(job)["argv"]
    assert argv[:3] == ["nice", "-n", "19"]
    assert argv[-2:] == ["true", "arg with spaces"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux nice/ionice proof")
def test_real_low_exec_preserves_locks_and_scheduling_priority(jobs, repos):
    cwd = repos["unknown"][0]
    jobs.low.write_text(str(cwd))
    # Execute the real wrappers and retain all slot locks across exec.
    script = r'''
import json, os, pathlib, shutil, subprocess, sys, time
base = pathlib.Path(os.environ["HEAVY_TEST_BASE"])
record = {"nice": os.getpriority(os.PRIO_PROCESS, 0)}
if shutil.which("ionice"):
    record["io"] = subprocess.check_output(["ionice", "-p", str(os.getpid())], text=True).strip()
(base / "acquired").write_text(json.dumps(record))
while not (base / "release").exists():
    time.sleep(.01)
'''
    command = [sys.executable, "-c", script, str(jobs.root)]
    first = jobs.start(cwd, command=command, real=True)
    second = jobs.start(cwd, command=[*command, "distinct"], real=True)
    for job in (first, second):
        record = jobs.acquired(job)
        assert record["nice"] == 19
        if "io" in record:
            assert record["io"] == "idle"
    queued = jobs.start(cwd)
    jobs.blocked(queued, "low-class cap (2 held)")
    jobs.release(first)
    jobs.acquired(queued)


def test_config_parsing_and_non_git_fallback(heavy, tmp_path, monkeypatch):
    cwd = tmp_path / "side-project"
    cwd.mkdir()
    config = tmp_path / "low.conf"
    alias = tmp_path / "alias"
    alias.symlink_to(cwd, target_is_directory=True)
    config.write_text(f"# comment\n\n{alias} # inline\n")
    assert heavy.priority_projects(cwd, config) == ("alias", {"alias"})
    assert heavy.priority_projects(tmp_path / "side-project-other", config)[0] is None
    monkeypatch.setenv("HOME", str(tmp_path))
    config.write_text("~/side-project\n")
    assert heavy.priority_projects(cwd, config)[0] == "side-project"
    assert heavy.priority_projects(cwd, tmp_path / "missing") == (None, set())
    assert heavy.repository_name(cwd) is None
    # Scratch run folders share their project's locks instead of adding 20 files each.
    run = tmp_path / ".cache/agent-scratch/example-cad/runs/0101-abcd"
    run.mkdir(parents=True)
    assert heavy.project_name(run) == "example-cad"
    assert heavy.project_name(cwd) == str(cwd)


@pytest.mark.parametrize("available,level,allowed", [(12, 1, True), (11.99, 1, False),
                                                   (12, 2, False), (12, 4, False)])
def test_mac_low_requires_extra_ram_and_normal_pressure(heavy, tmp_path, monkeypatch, available, level, allowed):
    cwd = tmp_path / "low"
    cwd.mkdir()
    config = tmp_path / "low.conf"
    config.write_text(str(cwd))
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "argv", ["heavy", "true"])
    monkeypatch.setattr(heavy, "CONFIG_PATH", tmp_path / "missing")
    monkeypatch.setattr(heavy, "LOW_CONFIG_PATH", config)
    monkeypatch.setattr(heavy, "available_memory", lambda: available * 1024**3)
    monkeypatch.setattr(heavy, "total_memory", lambda: 64 * 1024**3)
    monkeypatch.setattr(heavy.subprocess, "check_output", lambda *a, **k: str(level))

    def execute(executable, argv):
        assert allowed
        assert argv[:3] == ["nice", "-n", "19"]
        raise SystemExit(0)

    def wait(_):
        assert not allowed
        raise KeyboardInterrupt

    monkeypatch.setattr(heavy.os, "execvp", execute)
    timer = SimpleNamespace(**vars(time))
    timer.sleep = wait
    monkeypatch.setattr(heavy, "time", timer)
    if allowed:
        with pytest.raises(SystemExit) as result:
            heavy.main()
        assert result.value.code == 0
    else:
        assert heavy.main() == 130
