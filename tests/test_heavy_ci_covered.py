"""Policy regressions use fake repos and never acquire the machine's slots."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import types

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def heavy(monkeypatch, tmp_path):
    loader = importlib.machinery.SourceFileLoader("heavy_under_test", str(ROOT / "bin/heavy"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.delenv("HEAVY_CI_COVERED_CONFIG", raising=False)
    monkeypatch.delenv("HEAVY_LOCAL_FULL", raising=False)
    monkeypatch.setattr(module, "SLOTS_DIR", tmp_path / "slots")
    return module


@pytest.fixture
def repos(tmp_path):
    paths = {}
    for name in ("example-app", "example-api", "example-service", "example-rust", "unknown"):
        main = tmp_path / "Projects" / name
        main.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(main)], check=True)
        # The same on-disk layout as git worktree add, without any test commit.
        worktree = tmp_path / ".worktrees" / name / "focused"
        worktree.mkdir(parents=True)
        metadata = main / ".git/worktrees/focused"
        metadata.mkdir(parents=True)
        (metadata / "commondir").write_text("../..\n")
        (metadata / "HEAD").write_text((main / ".git/HEAD").read_text())
        (metadata / "gitdir").write_text(str(worktree / ".git") + "\n")
        (worktree / ".git").write_text(f"gitdir: {metadata}\n")
        paths[name] = (main, worktree)
    return paths


def decision(heavy, cwd, command):
    return heavy.ci_covered_rule(cwd, shlex.split(command), heavy.ci_covered_rules())


@pytest.mark.parametrize("repo,command", [
    ("example-app", "pnpm exec vitest run --project integration"),
    ("example-app", "pnpm exec vitest run --project=rls --reporter=json --outputFile /tmp/result.json"),
    ("example-app", "env CI=1 pnpm --filter @example-app/api exec vitest run --project integration"),
    ("example-app", "pnpm run test:integration -- --shard=1/4"),
    ("example-app", "pnpm -w exec vitest run --project integration"),
    ("example-app", "pnpm test:rls"),
    ("example-app", "npx --yes vitest run --project integration"),
    ("example-app", "npx vitest@5.0.5 run --project integration"),
    ("example-app", "./node_modules/.bin/vitest --project integration run"),
    ("example-app", "pnpm exec vitest run"),
    ("example-app", "npx vitest run --project touch --project web --project unit --project ui"),
    ("example-app", "pnpm exec vitest run --project unit"),
    ("example-app", "pnpm exec vitest run --project ui"),
    ("example-app", "pnpm exec vitest run --project touch"),
    ("example-app", "pnpm exec vitest run --project web"),
    ("example-app", "npx vitest run --project '*'"),
    ("example-app", "npx vitest run --project 't*'"),
    ("example-app", "npx vitest run --project '!unit'"),
    ("example-app", "pnpm test"),
    ("example-app", "pnpm --filter @example-app/e2e exec playwright test search.spec.ts list.spec.ts cart.spec.ts profile.spec.ts tablet.spec.ts checkout.spec.ts"),
    ("example-app", "pnpm exec playwright test one.spec.ts two.spec.ts three.spec.ts"),
    ("example-app", "pnpm --filter @example-app/e2e test"),
    ("example-app", "pnpm test:e2e"),
    ("example-app", "pnpm exec playwright test --config e2e.config.ts --workers=2"),
    ("example-app", "pnpm exec playwright test --config fake.spec.ts"),
    ("example-app", "pnpm exec playwright test '*.spec.ts'"),
    ("example-app", "pnpm exec playwright test one.spec.ts two.spec.ts three.spec.ts --grep foo"),
    ("example-api", "pnpm eval:assistant --report-dir /tmp/x"),
    ("example-api", "pnpm test:unit"),
    ("example-api", "pnpm test:frontend"),
    ("example-api", "pnpm --filter @example-api/admin test:unit"),
    ("example-api", "pnpm --filter @example-api/admin test:frontend --shard=1/2"),
    ("example-api", "pnpm --filter @example-api/shared exec vitest run tests"),
    ("example-api", "pnpm exec turbo run test:frontend --filter=@example-api/widget"),
    ("example-api", "pnpm test"),
    ("example-api", "pnpm test:all"),
    ("example-api", "node apps/api/scripts/run-vitest.mjs --unit --test-list unit"),
    ("example-api", "env A=B pnpm run eval:assistant --report-dir=/tmp/x"),
    ("example-api", "pnpm eval:assistant --report-dir /tmp/fake.test.ts"),
    ("example-api", "pnpm test:integration -- --reporter=json"),
    ("example-api", "pnpm --filter @example-api/api run test:integration"),
    ("example-api", "pnpm exec turbo run test:integration --filter=@example-api/api"),
    ("example-api", "node apps/api/scripts/run-integration-tests.mjs --test-list integration"),
    ("example-api", "node scripts/run-assistant-eval-mode.mjs"),
    ("example-api", "pnpm test:e2e --shard=1/3"),
    ("example-service", "pnpm test"),
    ("example-service", "pnpm --filter @example-service/core test --maxWorkers=4"),
    ("example-service", "pnpm exec turbo run test --filter='!@example-service/core' --concurrency=2"),
    ("example-service", "pnpm test:coverage"),
    ("example-service", "pnpm check:all"),
    ("example-service", "node --test 'scripts/*.test.mjs'"),
    ("example-service", "pnpm exec vitest run --coverage"),
    ("example-service", "pnpm test:e2e"),
    ("example-service", "node --env-file-if-exists=.env scripts/run-e2e.mjs"),
    ("example-rust", "cargo test"),
    ("example-rust", "cargo +stable test --frozen --offline --release --manifest-path rust/sample-core/Cargo.toml"),
    ("example-rust", "env RUSTC=/usr/bin/rustc /usr/bin/cargo test --frozen --profile release --manifest-path rust/sample-core/Cargo.toml"),
    ("example-rust", "cargo test --package sample-core --features events --jobs 2"),
    ("example-rust", "cargo test -- --nocapture --test-threads 1"),
    ("example-rust", "cargo test --manifest-path fake.test.ts"),
])
def test_refuses_whole_suites(heavy, repos, repo, command):
    for cwd in repos[repo]:
        assert decision(heavy, cwd, command) is not None


@pytest.mark.parametrize("repo,command", [
    ("example-app", "pnpm exec vitest run --project integration apps/api/test/foo.test.ts"),
    ("example-app", "pnpm exec vitest run --project integration -t 'a focused test'"),
    ("example-app", "pnpm exec vitest run --project integration -tfocused"),
    ("example-app", "pnpm exec vitest run --project integration --testNamePattern=focused"),
    ("example-app", "pnpm exec vitest run --project owner-only"),
    ("example-app", "npx vitest run --project touch --project web --project unit --project ui -t 'focused case'"),
    ("example-app", "npx vitest run --project touch --project web --project unit --project ui --changed"),
    ("example-app", "npx vitest run --project touch --project web --project unit --project ui apps/web/src/foo.test.tsx"),
    ("example-app", "pnpm test:integration --changed"),
    ("example-app", "pnpm typecheck"),
    ("example-app", "pnpm test:area --changed --base HEAD"),
    ("example-app", "pnpm exec turbo run build --filter=./packages/*"),
    ("example-app", "pnpm exec playwright test one.spec.ts"),
    ("example-app", "pnpm --filter @example-app/e2e exec playwright test one.spec.ts two.spec.ts"),
    ("example-app", "pnpm test:e2e e2e/specs/one.spec.ts:42"),
    ("example-app", "pnpm exec playwright test --grep 'one case'"),
    ("example-app", "pnpm exec playwright test --grep=focused"),
    ("example-app", "pnpm exec playwright install --with-deps chromium"),
    ("example-app", "pnpm exec vitest list --project integration"),
    ("example-app", "pnpm test:integration --help"),
    ("example-api", "pnpm --filter @example-api/api test:integration src/tests/foo.integration.test.ts"),
    ("example-api", "pnpm test:integration --changed --base HEAD"),
    ("example-api", "pnpm eval:assistant:live"),
    ("example-api", "pnpm --filter @example-api/shared exec vitest run tests/foo.test.ts"),
    ("example-api", "pnpm test:unit --changed"),
    ("example-api", "pnpm test:frontend -t focused"),
    ("example-api", "pnpm test:e2e one.spec.ts"),
    ("example-service", "pnpm test:visual:update"),
    ("example-service", "pnpm test:e2e --update-snapshots one.spec.ts"),
    ("example-service", "pnpm --filter @collections/domain test src/foo.test.ts"),
    ("example-service", "node --test scripts/run-e2e.test.mjs"),
    ("example-api", "node --test apps/admin/scripts/run-frontend-tests.node-test.mjs"),
    ("example-service", "pnpm typecheck"),
    ("example-service", "pnpm exec turbo run build --filter=./packages/*"),
    ("example-rust", "cargo test collision"),
    ("example-rust", "cargo test --frozen --manifest-path rust/sample-core/Cargo.toml collision"),
    ("example-rust", "cargo test --test events"),
    ("example-rust", "cargo test --test=events"),
    ("example-rust", "cargo test --lib"),
    ("example-rust", "cargo test -- --exact collision"),
    ("example-rust", "cargo test -- --nocapture collision"),
    ("example-rust", "cargo test -- --test-threads=1 collision"),
    ("example-rust", "cmake --build build --parallel"),
    ("unknown", "pnpm test:integration"),
    ("unknown", "npx playwright test"),
])
def test_allows_focused_and_uncovered_commands(heavy, repos, repo, command):
    for cwd in repos[repo]:
        assert decision(heavy, cwd, command) is None


@pytest.mark.parametrize("repo", ["example-app", "example-api", "example-service", "example-rust"])
@pytest.mark.parametrize("command", [
    "pnpm typecheck", "pnpm build", "pnpm run typecheck", "pnpm run build",
    "pnpm exec turbo run build --filter=./packages/*", "pnpm exec turbo run typecheck", "cmake --build build",
])
def test_builds_and_typechecks_stay_allowed_everywhere(heavy, repos, repo, command):
    assert decision(heavy, repos[repo][1], command) is None


@pytest.mark.parametrize("shell", [
    'pnpm exec vitest run --project integration',
    'env CI=1 pnpm exec vitest run --project integration',
    'true && pnpm exec vitest run --project integration',
    'pnpm typecheck; pnpm exec vitest run --project integration',
    'pnpm typecheck\npnpm exec vitest run --project integration',
    'pnpm exec vitest run --project integration || true',
    '(pnpm exec vitest run --project integration)',
])
def test_shell_best_effort(heavy, repos, shell):
    assert heavy.ci_covered_rule(repos["example-app"][1], ["bash", "-lc", shell],
                                 heavy.ci_covered_rules()) is not None


def test_shell_narrowing_is_local_to_each_command(heavy, repos):
    command = ["bash", "-c", "pnpm test:integration foo.test.ts && pnpm test:integration"]
    assert heavy.ci_covered_rule(repos["example-app"][1], command, heavy.ci_covered_rules())


def test_worktree_and_nested_identity(heavy, repos):
    main, worktree = repos["example-app"]
    nested = worktree / "apps/api"
    nested.mkdir(parents=True)
    assert heavy.repository_name(main) == "example-app"
    assert heavy.repository_name(worktree) == "example-app"
    assert heavy.repository_name(nested) == "example-app"


def test_non_git_or_git_failure_is_allowed(heavy, tmp_path, monkeypatch):
    assert decision(heavy, tmp_path, "pnpm test:integration") is None
    monkeypatch.setattr(heavy.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(
        subprocess.TimeoutExpired("git", 2)))
    assert heavy.repository_name(tmp_path) is None


@pytest.mark.parametrize("content", [
    "{", "{}", '[{"repo":"example-api"}]',
    '[{"repo":"example-api","name":"eval","commands":[[]],"evidence":"ci:1"}]',
    '[{"repo":"example-api","name":"eval","commands":[["x"]],"kind":"typo","evidence":"ci:1"}]',
    '[{"repo":"example-api","name":"eval","commands":[["x"]],"unknown":true,"evidence":"ci:1"}]',
])
def test_invalid_config_fails_open_atomically(heavy, repos, tmp_path, monkeypatch, capsys, content):
    config = tmp_path / "invalid.conf"
    config.write_text(content)
    monkeypatch.setenv("HEAVY_CI_COVERED_CONFIG", str(config))
    assert heavy.check_ci_covered(repos["example-api"][0], ["pnpm", "eval:assistant"])
    assert capsys.readouterr().err.count("[heavy] warning:") == 1


def test_unreadable_config_fails_open(heavy, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HEAVY_CI_COVERED_CONFIG", str(tmp_path / "missing"))
    assert heavy.check_ci_covered(tmp_path, ["true"])
    assert capsys.readouterr().err.count("[heavy] warning:") == 1


def test_config_override(heavy, repos, tmp_path, monkeypatch):
    config = tmp_path / "test.conf"
    config.write_text(json.dumps([{"repo": "unknown", "name": "test-only", "commands": [["true"]],
                                   "evidence": "test fixture"}]))
    monkeypatch.setenv("HEAVY_CI_COVERED_CONFIG", str(config))
    assert heavy.check_ci_covered(repos["example-api"][0], ["pnpm", "eval:assistant"])
    assert not heavy.check_ci_covered(repos["unknown"][0], ["true"])


def test_main_refuses_before_any_slots(heavy, repos, monkeypatch, capsys):
    monkeypatch.chdir(repos["example-app"][1])
    monkeypatch.setattr(sys, "argv", ["heavy", "--", "pnpm", "exec", "vitest", "run", "--project", "integration"])
    monkeypatch.setattr(heavy, "provision_locks", lambda: pytest.fail("touched queue"))
    assert heavy.main() == 78
    assert not heavy.SLOTS_DIR.exists()
    assert capsys.readouterr().err == (
        '[heavy] refused: example-app/vitest-projects is a whole suite covered by CI. '
        'Run focused tests, push, let CI run the suite, and merge when green. '
        'Accepted overrides: HEAVY_LOCAL_FULL="ci-down: <why CI is broken>", '
        '"ci-repro: <specific CI failure>" or "no-ci: <suite absent from CI>". '
        'A brief requiring a local run is not a valid reason.\n')


def test_override_is_logged_and_empty_does_not_count(heavy, repos, monkeypatch, capsys):
    cwd = repos["example-api"][1]
    command = ["pnpm", "eval:assistant", "--report-dir", "/tmp/x"]
    monkeypatch.setenv("HEAVY_LOCAL_FULL", "")
    assert not heavy.check_ci_covered(cwd, command)
    assert not heavy.SLOTS_DIR.exists()
    monkeypatch.setenv("HEAVY_LOCAL_FULL", "ci-repro: specific CI failure\nwith context")
    assert heavy.check_ci_covered(cwd, command)
    lines = (heavy.SLOTS_DIR / "local-full.log").read_text().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["cwd"] == str(cwd)
    assert record["command"] == command
    assert record["reason"] == "ci-repro: specific CI failure\nwith context"
    assert record["timestamp"].endswith("Z")
    assert "override for example-api/assistant-eval" in capsys.readouterr().err


def test_override_log_failure_does_not_block(heavy, repos, tmp_path, monkeypatch):
    invalid_directory = tmp_path / "file"
    invalid_directory.write_text("not a directory")
    monkeypatch.setattr(heavy, "SLOTS_DIR", invalid_directory)
    monkeypatch.setenv("HEAVY_LOCAL_FULL", "ci-down: runner is offline")
    assert heavy.check_ci_covered(repos["example-api"][0], ["pnpm", "eval:assistant"])


@pytest.mark.parametrize("command,reason", [
    (["pnpm", "test:integration"], "ci-down: runner is offline"),
    (["pnpm", "exec", "playwright", "test", "one.spec.ts", "two.spec.ts", "three.spec.ts"], "ci-repro: job 123 failed"),
    (["pnpm", "typecheck"], None),
    (["pnpm", "test:area", "--changed", "--base", "HEAD"], None),
])
def test_allowed_job_keeps_existing_admission(heavy, repos, tmp_path, monkeypatch, command, reason):
    monkeypatch.chdir(repos["example-app"][1])
    monkeypatch.setattr(sys, "argv", ["heavy", *command])
    monkeypatch.setattr(heavy, "CONFIG_PATH", tmp_path / "no-priority-projects")
    monkeypatch.setattr(heavy, "LOW_CONFIG_PATH", tmp_path / "no-low-projects")
    monkeypatch.setattr(heavy, "available_memory", lambda: 16 * 1024**3)
    monkeypatch.setattr(heavy, "memory_pressure", lambda: (0., 0.))
    if reason:
        monkeypatch.setenv("HEAVY_LOCAL_FULL", reason)

    def execute(executable, argv):
        assert executable == command[0]
        assert argv == command
        assert (heavy.SLOTS_DIR / "admission.lock").exists()
        raise SystemExit(0)

    monkeypatch.setattr(heavy.os, "execvp", execute)
    # Replace only heavy's own `time`: subprocess.run(timeout=...) inside repo
    # discovery sleeps through the shared module, which isn't queue waiting.
    fake_time = types.ModuleType("time")
    fake_time.__dict__.update(heavy.time.__dict__)
    fake_time.sleep = lambda _: pytest.fail("job waited")
    monkeypatch.setattr(heavy, "time", fake_time)
    with pytest.raises(SystemExit) as result:
        heavy.main()
    assert result.value.code == 0


@pytest.mark.parametrize("reason", [
    "ci-down: runners offline", "ci-repro: Actions job 123 failed", "no-ci: CI skips this suite",
    "ci-down:\nrunner offline", "no-ci:no workflow",
])
def test_override_prefixes_accepted(heavy, repos, monkeypatch, reason):
    monkeypatch.setenv("HEAVY_LOCAL_FULL", reason)
    assert heavy.check_ci_covered(repos["example-api"][0], ["pnpm", "eval:assistant"])
    assert json.loads((heavy.SLOTS_DIR / "local-full.log").read_text())["reason"] == reason


@pytest.mark.parametrize("reason", [
    "", " ", "CI down", "brief requires it", "reproduce failure", "ci-down:", "ci-repro: \n\t",
    "no-ci:", "no-ci:   ", " ci-down: runners offline", "CI-DOWN: runners offline",
    "other: failed", "ci-downstream: failure",
])
def test_override_prefixes_refused_before_queue(heavy, repos, monkeypatch, capsys, reason):
    monkeypatch.setenv("HEAVY_LOCAL_FULL", reason)
    monkeypatch.chdir(repos["example-api"][0])
    monkeypatch.setattr(sys, "argv", ["heavy", "pnpm", "eval:assistant"])
    monkeypatch.setattr(heavy, "provision_locks", lambda: pytest.fail("touched queue"))
    assert heavy.main() == 78
    assert not heavy.SLOTS_DIR.exists()
    message = capsys.readouterr().err
    assert all(prefix in message for prefix in ("ci-down:", "ci-repro:", "no-ci:"))
    assert "A brief requiring a local run is not a valid reason" in message


def test_installed_symlink_finds_tracked_config(tmp_path, repos):
    link = tmp_path / "installed-heavy"
    link.symlink_to(ROOT / "bin/heavy")
    env = {**os.environ, "HOME": str(tmp_path / "home")}
    for name in ("HEAVY_LOCAL_FULL", "HEAVY_CI_COVERED_CONFIG"):
        env.pop(name, None)
    result = subprocess.run([str(link), "pnpm", "test:integration"],
                            cwd=repos["example-app"][1], env=env,
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 78
    assert "example-app/integration-and-rls-scripts" in result.stderr
    assert not (tmp_path / "home/.cache/heavy-slots").exists()


def test_pnpm_binary_shorthand_matches_exec(heavy, repos):
    worktree = repos["example-app"][1]
    assert decision(heavy, worktree, "pnpm vitest run --project integration")
    assert not decision(heavy, worktree, "pnpm vitest run --project integration apps/api/a.test.ts")


@pytest.mark.parametrize("repo,command", [
    ("example-api", "pnpm eval:assistant --limit 1"),
    ("example-api", "pnpm eval:assistant --ids booking-1"),
    ("example-service", "node --test --test-name-pattern=check"),
    ("example-app", "pnpm exec vitest run --project web --grep=false"),
    ("example-app", "pnpm exec vitest run --project web --grep=0"),
])
def test_runner_selectors_narrow(heavy, repos, repo, command):
    assert not decision(heavy, repos[repo][1], command)


def test_disabled_changed_flag_is_not_narrowing(heavy, repos):
    assert decision(heavy, repos["example-app"][1], "pnpm exec vitest run --project web --changed=false")
