"""Tests for GitService — git operations via subprocess."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from backend.config import CPLConfig
from backend.services.git.git_service import GitError, GitService

# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def config() -> CPLConfig:
    return CPLConfig()


@pytest.fixture
def git_service(config: CPLConfig) -> GitService:
    return GitService(config)


def _mock_subprocess(
    stdout: str = "",
    stderr: str = "",
    returncode: int = 0,
) -> AsyncMock:
    """Create a mock for asyncio.create_subprocess_exec that returns a process."""
    mock_proc = AsyncMock()
    mock_proc.communicate = AsyncMock(return_value=(stdout.encode(), stderr.encode()))
    mock_proc.returncode = returncode
    return mock_proc


# ------------------------------------------------------------------
# Static / utility methods (original tests preserved)
# ------------------------------------------------------------------


class TestRuntimeContract:
    async def test_creation_rejects_traversal_without_git(self, tmp_path):
        service = GitService(CPLConfig())
        service._run_git = AsyncMock(return_value="main")
        rejected = False
        try:
            await service.create_worktree(str(tmp_path), "..\\escape", "main")
        except GitError:
            rejected = True
        assert rejected
        service._run_git.assert_not_awaited()

    async def test_creation_preserves_existing_directory(self, tmp_path):
        service = GitService(CPLConfig())
        service._run_git = AsyncMock(return_value="main")
        target = tmp_path / ".codeplane-worktrees" / "existing"
        target.mkdir(parents=True)
        marker = target / "keep.txt"
        marker.write_text("valuable", encoding="utf-8")
        rejected = False
        try:
            await service.create_worktree(str(tmp_path), "existing", "main", "existing-branch")
        except GitError:
            rejected = True
        assert rejected
        assert marker.read_text(encoding="utf-8") == "valuable"
        assert not any(c.args[:2] == ("branch", "-D") for c in service._run_git.call_args_list)


class TestRecoveryWitness:
    @pytest.fixture
    async def recovery_repo(self, git_service, tmp_path):
        tmp_path = tmp_path / "repository"
        tmp_path.mkdir()
        await git_service.run_git("init", "--initial-branch=main", cwd=tmp_path)
        await git_service.run_git("config", "user.name", "Recovery fixture", cwd=tmp_path)
        await git_service.run_git("config", "user.email", "recovery@example.invalid", cwd=tmp_path)
        (tmp_path / "source.txt").write_bytes(b"retained bytes\n")
        (tmp_path / ".gitignore").write_text("ignored.txt\n")
        await git_service.add_all(cwd=tmp_path)
        await git_service.commit(
            "test: retain recovery fixture\n\nCo-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
            cwd=tmp_path,
        )
        return tmp_path

    async def witness(self, service, root, paths):
        from backend.services.action_policy.assessment import DECISION_SECONDS, MAX_INPUT_BYTES

        return await service.recovery_witness(
            cwd=root,
            paths=tuple(paths),
            deadline=asyncio.get_running_loop().time() + DECISION_SECONDS,
            max_input_bytes=MAX_INPUT_BYTES,
        )

    async def test_retained_bytes_and_new_target_absence_are_read_only_witnesses(self, git_service, recovery_repo):
        root = recovery_repo
        before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
        witness = await self.witness(git_service, root, ["source.txt", "new.txt"])
        assert witness is not None
        assert witness.commit == await git_service.rev_parse("HEAD", cwd=root)
        assert {target.path: target.blob is not None for target in witness.targets} == {
            "new.txt": False,
            "source.txt": True,
        }
        assert await self.witness(git_service, root, [target.path for target in witness.targets]) == witness
        assert {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before

    @pytest.mark.parametrize("changed_sample", [None, 2, 3], ids=["stable", "during-read", "after-git"])
    async def test_distinct_path_and_handle_ctimes_keep_both_change_fences(
        self, git_service, recovery_repo, monkeypatch, changed_sample
    ):
        target = (recovery_repo / "source.txt").stat()
        original = os.fstat
        samples = 0

        def handle_stat(fd):
            nonlocal samples
            observed = original(fd)
            if (observed.st_dev, observed.st_ino) != (target.st_dev, target.st_ino):
                return observed
            samples += 1
            # Windows path stat can report birth time while fstat reports change time.
            changed = changed_sample is not None and samples >= changed_sample
            return os.stat_result(
                observed,
                {
                    "st_atime_ns": observed.st_atime_ns,
                    "st_mtime_ns": observed.st_mtime_ns,
                    "st_ctime_ns": observed.st_ctime_ns + 1_000_000_000 + int(changed),
                },
            )

        monkeypatch.setattr(os, "fstat", handle_stat)
        witness = await self.witness(git_service, recovery_repo, ["source.txt"])
        if changed_sample is None:
            assert witness is not None
            assert samples == 3
        else:
            assert witness is None
            assert samples == changed_sample

    @pytest.mark.parametrize("kind", ["dirty", "staged", "untracked", "ignored-new", "directory"])
    async def test_missing_current_byte_proof_stays_unknown(self, git_service, recovery_repo, kind):
        root = recovery_repo
        target = "source.txt"
        if kind in {"dirty", "staged"}:
            (root / target).write_text("valuable uncommitted bytes\n")
            if kind == "staged":
                await git_service.run_git("add", target, cwd=root)
        elif kind == "untracked":
            target = "untracked.txt"
            (root / target).write_text("valuable untracked bytes\n")
        elif kind == "ignored-new":
            target = "ignored.txt"
        else:
            target = "directory"
            (root / target).mkdir()
        assert await self.witness(git_service, root, [target]) is None

    @pytest.mark.parametrize("change", ["bytes", "ref", "new-target-created"])
    async def test_consumption_recheck_detects_changed_bytes_ref_and_absence(self, git_service, recovery_repo, change):
        root = recovery_repo
        paths = ["source.txt", "new.txt"]
        before = await self.witness(git_service, root, paths)
        assert before is not None
        if change == "bytes":
            (root / "source.txt").write_text("changed during assessment\n")
        elif change == "ref":
            await git_service.commit(
                "test: advance witness reference\n\n"
                "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
                cwd=root,
                allow_empty=True,
            )
        else:
            (root / "new.txt").write_text("new valuable data appeared\n")
        assert await self.witness(git_service, root, paths) != before

    async def test_git_filters_are_never_executed_for_recovery_evidence(self, git_service, recovery_repo):
        root = recovery_repo
        (root / ".gitattributes").write_text("source.txt filter=forbidden\n")
        await git_service.run_git(
            "config",
            "filter.forbidden.clean",
            "touch recovery-filter-was-run",
            cwd=root,
        )
        witness = await self.witness(git_service, root, ["source.txt"])
        assert witness is not None
        assert not (root / "recovery-filter-was-run").exists()

    async def test_current_byte_work_respects_the_existing_input_bound(self, git_service, recovery_repo):
        from backend.services.action_policy.assessment import MAX_INPUT_BYTES

        (recovery_repo / "source.txt").write_bytes(b"x" * (MAX_INPUT_BYTES + 1))
        await git_service.add_all(cwd=recovery_repo)
        await git_service.commit(
            "test: retain oversized fixture\n\nCo-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
            cwd=recovery_repo,
        )
        assert await self.witness(git_service, recovery_repo, ["source.txt"]) is None

    async def test_partial_repository_and_aliased_targets_cannot_supply_a_witness(self, git_service, recovery_repo):
        root = recovery_repo
        os.link(root / "source.txt", root / "alias.txt")
        assert await self.witness(git_service, root, ["source.txt"]) is None
        (root / "alias.txt").unlink()
        await git_service.run_git("config", "remote.fixture.promisor", "true", cwd=root)
        assert await self.witness(git_service, root, ["source.txt"]) is None

    async def test_witness_deadline_cancels_the_owned_git_operation(self, git_service, recovery_repo, monkeypatch):
        ended = asyncio.Event()

        async def blocked(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()

        monkeypatch.setattr(git_service, "_run_git", blocked)
        assert (
            await git_service.recovery_witness(
                cwd=recovery_repo,
                paths=("source.txt",),
                max_input_bytes=32768,
                deadline=asyncio.get_running_loop().time() + 0.01,
            )
            is None
        )
        assert ended.is_set()

    async def test_absence_is_rechecked_after_git_work_finishes(self, git_service, recovery_repo, monkeypatch):
        original = git_service._run_git
        head_reads = 0

        async def changed_after_git(*args, **kwargs):
            nonlocal head_reads
            result = await original(*args, **kwargs)
            if args == ("rev-parse", "--verify", "HEAD^{commit}"):
                head_reads += 1
                if head_reads == 2:
                    (recovery_repo / "new.txt").write_text("valuable bytes appeared during inspection\n")
            return result

        monkeypatch.setattr(git_service, "_run_git", changed_after_git)
        assert await self.witness(git_service, recovery_repo, ["new.txt"]) is None

    @pytest.mark.skipif(os.name == "nt", reason="POSIX backslashes are literal filename characters")
    async def test_separator_normalization_cannot_certify_different_native_bytes(self, git_service, recovery_repo):
        root = recovery_repo
        external = root.parent / "outside.txt"
        external.write_text("valuable bytes outside this repository\n")
        (root / "outside.txt").write_text("different retained workspace bytes\n")
        (root / "a" / "b").mkdir(parents=True)
        (root / r"a\b").mkdir()
        await git_service.run_git("add", "outside.txt", cwd=root)
        await git_service.commit(
            "test: retain distinct bytes\n\nCo-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
            cwd=root,
        )
        declared = r"a\b/../../outside.txt"
        assert (root / declared).resolve() == external
        assert (root / declared).read_bytes() == external.read_bytes()
        assert await self.witness(git_service, root, [declared]) is None


class TestIsRemoteUrl:
    def test_https_url(self) -> None:
        assert GitService.is_remote_url("https://github.com/org/repo.git") is True

    def test_ssh_url(self) -> None:
        assert GitService.is_remote_url("git@github.com:org/repo.git") is True

    def test_ssh_protocol_url(self) -> None:
        assert GitService.is_remote_url("ssh://git@github.com/org/repo.git") is True
        assert GitService.is_remote_url("git://example.com/org/repo.git") is True
        assert GitService.is_remote_url("file:///tmp/repo.git") is True

    def test_local_path_not_remote(self) -> None:
        assert GitService.is_remote_url("/repos/test") is False

    def test_relative_path_not_remote(self) -> None:
        assert GitService.is_remote_url("./repos/test") is False

    def test_http_url(self) -> None:
        assert GitService.is_remote_url("http://example.com/repo.git") is True

    def test_empty_string(self) -> None:
        assert GitService.is_remote_url("") is False

    def test_bare_name(self) -> None:
        assert GitService.is_remote_url("my-repo") is False


# ------------------------------------------------------------------
# _run_git
# ------------------------------------------------------------------


class TestRunGit:
    @pytest.mark.parametrize("phase", ["initial", "collision"])
    async def test_recipe_snapshot_does_not_reuse_a_descendant_ref(self, git_service, tmp_path, monkeypatch, phase):
        await git_service.run_git("init", cwd=tmp_path)
        await git_service.run_git("config", "user.name", "Recipe test", cwd=tmp_path)
        await git_service.run_git("config", "user.email", "recipe@example.invalid", cwd=tmp_path)
        source = tmp_path / "source.txt"
        source.write_text("committed\n")
        await git_service.add_all(cwd=tmp_path)
        await git_service.commit("Initial fixture", cwd=tmp_path)
        head = await git_service.rev_parse("HEAD", cwd=tmp_path)
        source.write_text("staged\n")
        await git_service.add_all(cwd=tmp_path)
        source.write_text("unstaged\n")
        index = await git_service.run_git("write-tree", cwd=tmp_path)
        status = await git_service.run_git("status", "--porcelain", cwd=tmp_path)
        parent = "refs/codeplane/recipe-inputs/parent"
        descendant = f"{parent}/child"
        original = git_service._run_git
        if phase == "initial":
            await git_service.update_ref(descendant, head, cwd=tmp_path)
        else:

            async def insert_descendant(*args, **kwargs):
                if args[:2] == ("update-ref", parent):
                    await original("update-ref", descendant, head, cwd=tmp_path)
                return await original(*args, **kwargs)

            monkeypatch.setattr(git_service, "_run_git", insert_descendant)
        with pytest.raises(GitError):
            await git_service.capture_worktree_commit(cwd=tmp_path, snapshot_ref=parent)
        assert await git_service.rev_parse(descendant, cwd=tmp_path) == head
        with pytest.raises(GitError):
            await git_service.run_git("show-ref", "--verify", parent, cwd=tmp_path)
        assert await git_service.rev_parse("HEAD", cwd=tmp_path) == head
        assert await git_service.run_git("write-tree", cwd=tmp_path) == index
        assert await git_service.run_git("status", "--porcelain", cwd=tmp_path) == status
        assert source.read_text() == "unstaged\n"

    @pytest.mark.skipif(os.name != "posix", reason="POSIX process-group cancellation")
    async def test_cancellation_reaps_the_owned_git_process(self, git_service, tmp_path, monkeypatch):
        spawn = asyncio.create_subprocess_exec
        started = asyncio.Event()
        processes = []

        async def record_process(*args, **kwargs):
            process = await spawn(*args, **kwargs)
            processes.append(process)
            started.set()
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", record_process)
        task = asyncio.create_task(
            git_service.run_git("-c", "alias.recipe-wait=!sleep 60", "recipe-wait", cwd=tmp_path)
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=5)
            assert processes[0].returncode is not None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_recipe_snapshot_retains_code_without_changing_head_or_index(self, git_service, tmp_path):
        await git_service.run_git("init", cwd=tmp_path)
        await git_service.run_git("config", "user.name", "Recipe test", cwd=tmp_path)
        await git_service.run_git("config", "user.email", "recipe@example.invalid", cwd=tmp_path)
        tracked = tmp_path / "tracked.txt"
        tracked.write_text("original\n")
        (tmp_path / ".gitignore").write_text("ignored.txt\n")
        await git_service.add_all(cwd=tmp_path)
        await git_service.commit("Initial fixture", cwd=tmp_path)
        head = await git_service.rev_parse("HEAD", cwd=tmp_path)
        tracked.write_text("staged\n")
        await git_service.run_git("add", "tracked.txt", cwd=tmp_path)
        tracked.write_text("current unstaged\n")
        (tmp_path / "untracked.txt").write_text("new input\n")
        (tmp_path / "ignored.txt").write_text("not an input\n")
        index = await git_service.run_git("write-tree", cwd=tmp_path)
        before = await git_service.run_git("status", "--porcelain", cwd=tmp_path)

        ref = "refs/codeplane/recipe-inputs/run-one"
        captured = await git_service.capture_worktree_commit(cwd=tmp_path, snapshot_ref=ref)
        assert captured != head
        assert await git_service.rev_parse("HEAD", cwd=tmp_path) == head
        assert await git_service.run_git("write-tree", cwd=tmp_path) == index
        assert await git_service.run_git("status", "--porcelain", cwd=tmp_path) == before
        assert await git_service.run_git("show", f"{captured}:tracked.txt", cwd=tmp_path) == "current unstaged"
        assert await git_service.run_git("show", f"{captured}:untracked.txt", cwd=tmp_path) == "new input"
        assert "ignored.txt" not in await git_service.run_git("ls-tree", "--name-only", captured, cwd=tmp_path)
        tracked.write_text("later edits\n")
        assert await git_service.capture_worktree_commit(cwd=tmp_path, snapshot_ref=ref) == captured
        with pytest.raises(GitError, match="internal reference"):
            await git_service.capture_worktree_commit(cwd=tmp_path, snapshot_ref="refs/heads/main")

    @pytest.mark.asyncio
    async def test_run_git_success(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="output\n")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service._run_git("status", cwd="/repo")
        assert result == "output"

    @pytest.mark.asyncio
    async def test_run_git_strips_whitespace(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="  trimmed  \n")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service._run_git("status", cwd="/repo")
        assert result == "trimmed"

    @pytest.mark.asyncio
    async def test_run_git_failure_raises_git_error(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stderr="fatal: not a repo", returncode=128)
        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            pytest.raises(GitError, match="git status failed"),
        ):
            await git_service._run_git("status", cwd="/repo")

    @pytest.mark.asyncio
    async def test_run_git_error_includes_stderr(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stderr="error detail", returncode=1)
        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            pytest.raises(GitError) as exc_info,
        ):
            await git_service._run_git("push", cwd="/repo")
        assert exc_info.value.stderr == "error detail"

    @pytest.mark.asyncio
    async def test_run_git_executable_not_found(self, git_service: GitService, tmp_path: Path) -> None:
        with (
            patch(
                "asyncio.create_subprocess_exec",
                side_effect=FileNotFoundError(2, "No such file or directory", "git"),
            ),
            pytest.raises(GitError, match="git executable not found"),
        ):
            await git_service._run_git("status", cwd=tmp_path)

    @pytest.mark.asyncio
    async def test_run_git_missing_working_directory(self, git_service: GitService) -> None:
        missing_repo = "/missing/repo"
        with (
            patch(
                "asyncio.create_subprocess_exec",
                side_effect=FileNotFoundError(2, "No such file or directory", missing_repo),
            ),
            pytest.raises(GitError, match="working directory does not exist"),
        ):
            await git_service._run_git("status", cwd=missing_repo)

    @pytest.mark.asyncio
    async def test_run_git_os_error(self, git_service: GitService, tmp_path: Path) -> None:
        with (
            patch("asyncio.create_subprocess_exec", side_effect=OSError("spawn failed")),
            pytest.raises(GitError, match="git failed to start"),
        ):
            await git_service._run_git("status", cwd=tmp_path)

    @pytest.mark.asyncio
    async def test_run_git_sets_terminal_prompt_env(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service._run_git("status", cwd="/repo")
        call_kwargs = mock_exec.call_args
        env = call_kwargs.kwargs.get("env") or call_kwargs[1].get("env")
        assert env["GIT_TERMINAL_PROMPT"] == "0"


# ------------------------------------------------------------------
# validate_repo
# ------------------------------------------------------------------


class TestValidateRepo:
    @pytest.mark.asyncio
    async def test_valid_repo(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout=".git")
        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            patch.object(Path, "is_dir", return_value=True),
        ):
            result = await git_service.validate_repo("/valid/repo")
        assert result is True

    @pytest.mark.asyncio
    async def test_invalid_path_not_dir(self, git_service: GitService) -> None:
        with patch.object(Path, "is_dir", return_value=False):
            result = await git_service.validate_repo("/not/a/dir")
        assert result is False

    @pytest.mark.asyncio
    async def test_not_a_git_repo(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stderr="not a git repo", returncode=128)
        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            patch.object(Path, "is_dir", return_value=True),
        ):
            result = await git_service.validate_repo("/not/git")
        assert result is False


# ------------------------------------------------------------------
# get_default_branch
# ------------------------------------------------------------------


class TestGetDefaultBranch:
    @pytest.mark.asyncio
    async def test_detects_from_symbolic_ref(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="origin/main")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_default_branch("/repo")
        assert result == "main"

    @pytest.mark.asyncio
    async def test_symbolic_ref_without_slash(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="main")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_default_branch("/repo")
        assert result == "main"

    @pytest.mark.asyncio
    async def test_falls_back_to_main(self, git_service: GitService) -> None:
        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                # symbolic-ref fails
                return _mock_subprocess(stderr="not found", returncode=1)
            # rev-parse --verify main succeeds
            return _mock_subprocess(stdout="abc123")

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.get_default_branch("/repo")
        assert result == "main"

    @pytest.mark.asyncio
    async def test_falls_back_to_master(self, git_service: GitService) -> None:
        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if calls[0] <= 2:
                # symbolic-ref and rev-parse main both fail
                return _mock_subprocess(stderr="not found", returncode=1)
            # rev-parse --verify master succeeds
            return _mock_subprocess(stdout="abc123")

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.get_default_branch("/repo")
        assert result == "master"

    @pytest.mark.asyncio
    async def test_falls_back_to_current_branch(self, git_service: GitService) -> None:
        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if calls[0] <= 3:
                # symbolic-ref, main, master all fail
                return _mock_subprocess(stderr="not found", returncode=1)
            # rev-parse --abbrev-ref HEAD
            return _mock_subprocess(stdout="develop")

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.get_default_branch("/repo")
        assert result == "develop"


# ------------------------------------------------------------------
# get_origin_url
# ------------------------------------------------------------------


class TestGetOriginUrl:
    @pytest.mark.asyncio
    async def test_returns_url(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="https://github.com/org/repo.git")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_origin_url("/repo")
        assert result == "https://github.com/org/repo.git"

    @pytest.mark.asyncio
    async def test_returns_none_when_no_remote(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stderr="no remote", returncode=1)
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_origin_url("/repo")
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_for_empty_url(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_origin_url("/repo")
        assert result is None


# ------------------------------------------------------------------
# diff / merge_base / simple delegation methods
# ------------------------------------------------------------------


class TestDiff:
    @pytest.mark.asyncio
    async def test_returns_diff_output(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="diff --git a/f b/f\n+line")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.diff("HEAD~1", cwd="/repo")
        assert "+line" in result


class TestMergeBase:
    @pytest.mark.asyncio
    async def test_returns_merge_base_commit(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="abc1234")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.merge_base("main", "feature", cwd="/repo")
        assert result == "abc1234"


class TestIsMergeInProgress:
    @pytest.mark.asyncio
    async def test_returns_true_when_merge_head_exists(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="deadbeef")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.is_merge_in_progress(cwd="/repo")
        assert result is True

    @pytest.mark.asyncio
    async def test_returns_false_when_no_merge_head(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(returncode=1, stderr="")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.is_merge_in_progress(cwd="/repo")
        assert result is False


class TestIsAncestor:
    @pytest.mark.asyncio
    async def test_returns_true_when_ancestor(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.is_ancestor("abc", "def", cwd="/repo")
        assert result is True

    @pytest.mark.asyncio
    async def test_returns_false_when_not_ancestor(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(returncode=1, stderr="not ancestor")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.is_ancestor("abc", "def", cwd="/repo")
        assert result is False


class TestGetConflictFiles:
    @pytest.mark.asyncio
    async def test_returns_conflict_file_list(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="file1.py\nfile2.py\n")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_conflict_files(cwd="/repo")
        assert result == ["file1.py", "file2.py"]

    @pytest.mark.asyncio
    async def test_returns_empty_on_error(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(returncode=1, stderr="error")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_conflict_files(cwd="/repo")
        assert result == []

    @pytest.mark.asyncio
    async def test_filters_empty_lines(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="file1.py\n\n  \nfile2.py\n")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_conflict_files(cwd="/repo")
        assert result == ["file1.py", "file2.py"]


# ------------------------------------------------------------------
# Merge operations
# ------------------------------------------------------------------


class TestMergeOperations:
    @pytest.mark.asyncio
    async def test_checkout(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.checkout("feature", cwd="/repo")
        assert "checkout" in str(mock_exec.call_args)

    @pytest.mark.asyncio
    async def test_merge_ff_only(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.merge_ff_only("feature", cwd="/repo")
        args = mock_exec.call_args[0]
        assert "--ff-only" in args

    @pytest.mark.asyncio
    async def test_merge_with_message(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.merge("feature", cwd="/repo", message="merge msg")
        args = mock_exec.call_args[0]
        assert "-m" in args
        assert "merge msg" in args

    @pytest.mark.asyncio
    async def test_merge_without_message(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.merge("feature", cwd="/repo")
        args = mock_exec.call_args[0]
        assert "-m" not in args

    @pytest.mark.asyncio
    async def test_merge_abort_suppresses_error(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(returncode=1, stderr="no merge")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            # Should not raise
            await git_service.merge_abort(cwd="/repo")

    @pytest.mark.asyncio
    async def test_cherry_pick(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.cherry_pick("abc..def", cwd="/repo")
        args = mock_exec.call_args[0]
        assert "cherry-pick" in args
        assert "-x" in args

    @pytest.mark.asyncio
    async def test_cherry_pick_abort_suppresses_error(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(returncode=1, stderr="no cherry-pick")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            await git_service.cherry_pick_abort(cwd="/repo")


# ------------------------------------------------------------------
# Commit / stash / push operations
# ------------------------------------------------------------------


class TestCommitOperations:
    @pytest.mark.asyncio
    async def test_add_all(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.add_all(cwd="/repo")
        args = mock_exec.call_args[0]
        assert "add" in args and "-A" in args

    @pytest.mark.asyncio
    async def test_commit_basic(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.commit("msg", cwd="/repo")
        args = mock_exec.call_args[0]
        assert "commit" in args and "-m" in args

    @pytest.mark.asyncio
    async def test_commit_allow_empty(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.commit("msg", cwd="/repo", allow_empty=True)
        args = mock_exec.call_args[0]
        assert "--allow-empty" in args

    @pytest.mark.asyncio
    async def test_auto_commit_when_dirty(self, git_service: GitService) -> None:
        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                # status --porcelain: dirty
                return _mock_subprocess(stdout="M file.py")
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.auto_commit(cwd="/repo")
        assert result is True

    @pytest.mark.asyncio
    async def test_auto_commit_when_clean(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.auto_commit(cwd="/repo")
        assert result is False

    @pytest.mark.asyncio
    async def test_stash_when_dirty(self, git_service: GitService) -> None:
        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                return _mock_subprocess(stdout="M file.py")
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.stash(cwd="/repo")
        assert result is True

    @pytest.mark.asyncio
    async def test_stash_when_clean(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.stash(cwd="/repo")
        assert result is False

    @pytest.mark.asyncio
    async def test_stash_pop_suppresses_error(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(returncode=1, stderr="no stash")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            await git_service.stash_pop(cwd="/repo")

    @pytest.mark.asyncio
    async def test_push(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.push("feature", cwd="/repo")
        args = mock_exec.call_args[0]
        assert "push" in args and "origin" in args

    @pytest.mark.asyncio
    async def test_push_force(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.push("feature", cwd="/repo", force=True)
        args = mock_exec.call_args[0]
        assert "--force-with-lease" in args


# ------------------------------------------------------------------
# Worktree operations
# ------------------------------------------------------------------


class TestHasActiveWorktree:
    def test_no_worktrees_dir(self, git_service: GitService, tmp_path: Path) -> None:
        result = git_service.has_active_worktree(str(tmp_path))
        assert result is False

    def test_empty_worktrees_dir(self, git_service: GitService, tmp_path: Path) -> None:
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        result = git_service.has_active_worktree(str(tmp_path))
        assert result is False

    def test_has_worktree(self, git_service: GitService, tmp_path: Path) -> None:
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        (wt_dir / "job-1").mkdir()
        result = git_service.has_active_worktree(str(tmp_path))
        assert result is True


class TestGetActiveWorktreeCount:
    def test_no_worktrees_dir(self, git_service: GitService, tmp_path: Path) -> None:
        result = git_service.get_active_worktree_count(str(tmp_path))
        assert result == 0

    def test_counts_directories_only(self, git_service: GitService, tmp_path: Path) -> None:
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        (wt_dir / "job-1").mkdir()
        (wt_dir / "job-2").mkdir()
        (wt_dir / "not-a-dir.txt").touch()
        result = git_service.get_active_worktree_count(str(tmp_path))
        assert result == 2


class TestCreateWorktree:
    @pytest.mark.asyncio
    async def test_create_worktree_success(self, git_service: GitService, tmp_path: Path) -> None:
        """End-to-end worktree creation with auto-generated branch."""
        calls = []

        async def mock_exec(*args, **kwargs):
            calls.append(args)
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            wt_path, branch = await git_service.create_worktree(str(tmp_path), "job-1", "main")

        assert branch == "cpl/job-1"
        assert "job-1" in wt_path

    @pytest.mark.asyncio
    async def test_create_worktree_custom_branch(self, git_service: GitService, tmp_path: Path) -> None:
        async def mock_exec(*args, **kwargs):
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            wt_path, branch = await git_service.create_worktree(str(tmp_path), "job-1", "main", branch="custom-branch")

        assert branch == "custom-branch"

    @pytest.mark.asyncio
    async def test_create_worktree_git_failure(self, git_service: GitService, tmp_path: Path) -> None:
        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if "worktree" in args and "add" in args:
                return _mock_subprocess(stderr="already exists", returncode=128)
            return _mock_subprocess()

        with (
            patch("asyncio.create_subprocess_exec", side_effect=mock_exec),
            pytest.raises(GitError, match="Failed to create secondary worktree"),
        ):
            await git_service.create_worktree(str(tmp_path), "job-1", "main")


class TestResolveRef:
    @pytest.mark.asyncio
    async def test_resolves_local_ref(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="abc123")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service._resolve_ref("/repo", "main")
        assert result == "main"

    @pytest.mark.asyncio
    async def test_falls_back_to_remote_ref(self, git_service: GitService) -> None:
        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                # Local ref fails
                return _mock_subprocess(stderr="not found", returncode=1)
            # Remote ref succeeds
            return _mock_subprocess(stdout="abc123")

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service._resolve_ref("/repo", "main")
        assert result == "origin/main"

    @pytest.mark.asyncio
    async def test_raises_when_both_fail(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stderr="not found", returncode=1)
        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            pytest.raises(GitError, match="Cannot resolve ref"),
        ):
            await git_service._resolve_ref("/repo", "nonexistent")


class TestReattachWorktree:
    @pytest.mark.asyncio
    async def test_reattach_existing_path_returns_immediately(self, git_service: GitService, tmp_path: Path) -> None:
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        wt_path = wt_dir / "job-1"
        wt_path.mkdir()
        result = await git_service.reattach_worktree(str(tmp_path), "job-1", "feature")
        assert result == str(wt_path)

    @pytest.mark.asyncio
    async def test_reattach_creates_worktree(self, git_service: GitService, tmp_path: Path) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.reattach_worktree(str(tmp_path), "job-1", "feature")
        assert "job-1" in result

    @pytest.mark.asyncio
    async def test_reattach_failure_raises(self, git_service: GitService, tmp_path: Path) -> None:
        mock_proc = _mock_subprocess(stderr="branch gone", returncode=128)
        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            pytest.raises(GitError, match="Failed to reattach worktree"),
        ):
            await git_service.reattach_worktree(str(tmp_path), "job-1", "gone-branch")


class TestRemoveWorktree:
    @pytest.mark.asyncio
    async def test_remove_nonexistent_path_is_noop(self, git_service: GitService) -> None:
        await git_service.remove_worktree("/repo", "/repo/.codeplane-worktrees/nope")

    @pytest.mark.asyncio
    async def test_remove_path_outside_worktrees_dir(self, git_service: GitService, tmp_path: Path) -> None:
        """Paths outside the worktrees directory are rejected for safety."""
        outside = tmp_path / "outside"
        outside.mkdir()
        with patch("asyncio.create_subprocess_exec") as mock_exec:
            await git_service.remove_worktree(str(tmp_path), str(outside))
        # Should not have called any git commands
        mock_exec.assert_not_called()

    @pytest.mark.asyncio
    async def test_remove_worktree_success(self, git_service: GitService, tmp_path: Path) -> None:
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        wt_path = wt_dir / "job-1"
        wt_path.mkdir()

        calls = []

        async def mock_exec(*args, **kwargs):
            calls.append(args)
            if "rev-parse" in args and "--abbrev-ref" in args:
                return _mock_subprocess(stdout="cpl/job-1")
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            await git_service.remove_worktree(str(tmp_path), str(wt_path))

    @pytest.mark.asyncio
    async def test_remove_worktree_skips_protected_branches(self, git_service: GitService, tmp_path: Path) -> None:
        """Should not delete main/master/HEAD branches."""
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        wt_path = wt_dir / "job-1"
        wt_path.mkdir()

        calls = []

        async def mock_exec(*args, **kwargs):
            calls.append(args)
            if "rev-parse" in args and "--abbrev-ref" in args:
                return _mock_subprocess(stdout="main")
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            await git_service.remove_worktree(str(tmp_path), str(wt_path))

        # branch -D should NOT have been called for main
        branch_delete_calls = [c for c in calls if "branch" in c and "-D" in c]
        assert len(branch_delete_calls) == 0

    @pytest.mark.asyncio
    async def test_remove_worktree_fallback_to_rmtree(self, git_service: GitService, tmp_path: Path) -> None:
        """When git worktree remove fails, falls back to shutil.rmtree."""
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        wt_path = wt_dir / "job-1"
        wt_path.mkdir()

        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if "rev-parse" in args:
                return _mock_subprocess(stdout="cpl/job-1")
            if "worktree" in args and "remove" in args:
                return _mock_subprocess(stderr="locked", returncode=1)
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec), patch("shutil.rmtree"):
            await git_service.remove_worktree(str(tmp_path), str(wt_path))


class TestCleanupWorktrees:
    @pytest.mark.asyncio
    async def test_cleanup_no_worktrees_dir(self, git_service: GitService, tmp_path: Path) -> None:
        result = await git_service.cleanup_worktrees(str(tmp_path))
        assert result == 0

    @pytest.mark.asyncio
    async def test_cleanup_removes_all(self, git_service: GitService, tmp_path: Path) -> None:
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        (wt_dir / "job-1").mkdir()
        (wt_dir / "job-2").mkdir()

        async def mock_exec(*args, **kwargs):
            if "rev-parse" in args and "--abbrev-ref" in args:
                return _mock_subprocess(stdout="cpl/job-x")
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.cleanup_worktrees(str(tmp_path))

        assert result == 2

    @pytest.mark.asyncio
    async def test_cleanup_skips_kept_worktrees(self, git_service: GitService, tmp_path: Path) -> None:
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        (wt_dir / "done").mkdir()
        (wt_dir / "running").mkdir()

        with patch.object(git_service, "remove_worktree", new=AsyncMock()) as remove:
            result = await git_service.cleanup_worktrees(str(tmp_path), keep=[str(wt_dir / "running")])

        assert result == 1
        remove.assert_awaited_once_with(str(tmp_path), str(wt_dir / "done"))
        assert git_service.worktree_cleanup_candidates(str(tmp_path), keep=[str(wt_dir / "running")]) == [
            str(wt_dir / "done")
        ]

    @pytest.mark.asyncio
    async def test_cleanup_keeps_worktree_of_preparing_job_by_name(
        self, git_service: GitService, tmp_path: Path
    ) -> None:
        import subprocess

        repo = tmp_path / "repo"
        repo.mkdir()
        for cmd in (
            ["git", "init", "-b", "main"],
            ["git", "config", "user.email", "t@example.com"],
            ["git", "config", "user.name", "t"],
            ["git", "commit", "--allow-empty", "-m", "init"],
        ):
            subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
        wt_root = repo / ".codeplane-worktrees"
        for name in ("Preparing-Job", "stale-job"):
            subprocess.run(
                ["git", "worktree", "add", "-b", f"cpl/{name}", str(wt_root / name)],
                cwd=repo,
                check=True,
                capture_output=True,
            )

        # A preparing job has no saved worktree_path yet; only its name protects it.
        names = ["preparing-job"] if os.name == "nt" else ["Preparing-Job"]
        removed = await git_service.cleanup_worktrees(str(repo), keep=[], keep_names=names)

        assert removed == 1
        assert (wt_root / "Preparing-Job").is_dir()
        assert not (wt_root / "stale-job").exists()

    @pytest.mark.asyncio
    async def test_cleanup_skips_symlinks(self, git_service: GitService, tmp_path: Path) -> None:
        import os
        import subprocess

        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        real_dir = tmp_path / "real"
        real_dir.mkdir()
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(wt_dir / "symlink"), str(real_dir)],
                check=True,
                capture_output=True,
            )
        else:
            (wt_dir / "symlink").symlink_to(real_dir, target_is_directory=True)
        (wt_dir / "job-1").mkdir()

        async def mock_exec(*args, **kwargs):
            if "rev-parse" in args:
                return _mock_subprocess(stdout="cpl/job-1")
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.cleanup_worktrees(str(tmp_path))

        # Only the real directory should be removed, symlink skipped
        assert result == 1


# ------------------------------------------------------------------
# clone_repo
# ------------------------------------------------------------------


# ------------------------------------------------------------------
# init_repo
# ------------------------------------------------------------------


class TestInitRepo:
    @pytest.mark.asyncio
    async def test_init_creates_directory_and_repo(self, git_service: GitService, tmp_path: Path) -> None:
        target = tmp_path / "new-project"
        calls: list[tuple[str, ...]] = []

        async def mock_exec(*args, **kwargs):
            calls.append(args)
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.init_repo(str(target))

        assert result == str(target)
        assert target.is_dir()
        # Should have called git init, then git commit --allow-empty
        git_args = [c[1:] for c in calls if c[0] == "git"]
        assert ("init",) in git_args
        assert ("commit", "--allow-empty", "-m", "Initial commit") in git_args

    @pytest.mark.asyncio
    async def test_init_existing_directory(self, git_service: GitService, tmp_path: Path) -> None:
        target = tmp_path / "existing"
        target.mkdir()
        (target / "README.md").write_text("# Hello\n")

        async def mock_exec(*args, **kwargs):
            return _mock_subprocess()

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.init_repo(str(target))

        assert result == str(target)

    @pytest.mark.asyncio
    async def test_init_failure_raises_git_error(self, git_service: GitService, tmp_path: Path) -> None:
        target = tmp_path / "fail-project"
        mock_proc = _mock_subprocess(stderr="permission denied", returncode=128)
        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            pytest.raises(GitError),
        ):
            await git_service.init_repo(str(target))


# ------------------------------------------------------------------
# clone_repo
# ------------------------------------------------------------------


class TestCloneRepo:
    @pytest.mark.asyncio
    async def test_clone_success(self, git_service: GitService, tmp_path: Path) -> None:
        target = tmp_path / "cloned"
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.clone_repo("https://example.com/repo.git", str(target))
        assert result == str(target)

    @pytest.mark.asyncio
    async def test_clone_failure(self, git_service: GitService, tmp_path: Path) -> None:
        target = tmp_path / "cloned"
        mock_proc = _mock_subprocess(stderr="auth failed", returncode=128)
        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            pytest.raises(GitError, match="git clone failed"),
        ):
            await git_service.clone_repo("https://example.com/repo.git", str(target))

    @pytest.mark.asyncio
    async def test_clone_git_not_found(self, git_service: GitService, tmp_path: Path) -> None:
        target = tmp_path / "cloned"
        with (
            patch(
                "asyncio.create_subprocess_exec",
                side_effect=FileNotFoundError(2, "No such file or directory", "git"),
            ),
            pytest.raises(GitError, match="git executable not found"),
        ):
            await git_service.clone_repo("https://example.com/repo.git", str(target))


# ------------------------------------------------------------------
# list_branches / list_worktree_names
# ------------------------------------------------------------------


class TestListBranches:
    @pytest.mark.asyncio
    async def test_lists_local_and_remote_branches(self, git_service: GitService) -> None:
        calls = [0]

        async def mock_exec(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 1:
                # Local branches
                return _mock_subprocess(stdout="main\nfeature\n")
            # Remote branches
            return _mock_subprocess(stdout="origin/main\norigin/develop\n")

        with patch("asyncio.create_subprocess_exec", side_effect=mock_exec):
            result = await git_service.list_branches("/repo")

        assert "main" in result
        assert "feature" in result
        assert "develop" in result
        assert "origin/main" in result
        assert "origin/develop" in result

    @pytest.mark.asyncio
    async def test_handles_git_errors_gracefully(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(returncode=1, stderr="error")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.list_branches("/repo")
        assert result == set()


class TestListWorktreeNames:
    def test_no_worktrees_dir(self, git_service: GitService, tmp_path: Path) -> None:
        result = git_service.list_worktree_names(str(tmp_path))
        assert result == set()

    def test_returns_directory_names(self, git_service: GitService, tmp_path: Path) -> None:
        wt_dir = tmp_path / ".codeplane-worktrees"
        wt_dir.mkdir()
        (wt_dir / "job-1").mkdir()
        (wt_dir / "job-2").mkdir()
        (wt_dir / "not-dir.txt").touch()
        result = git_service.list_worktree_names(str(tmp_path))
        assert result == {"job-1", "job-2"}


# ------------------------------------------------------------------
# GitError
# ------------------------------------------------------------------


class TestGitError:
    def test_git_error_stores_stderr(self) -> None:
        err = GitError("failed", stderr="detail")
        assert str(err) == "failed"
        assert err.stderr == "detail"

    def test_git_error_default_stderr(self) -> None:
        err = GitError("failed")
        assert err.stderr == ""


# ------------------------------------------------------------------
# Other methods
# ------------------------------------------------------------------


class TestAddIntentToAdd:
    @pytest.mark.asyncio
    async def test_suppresses_error(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(returncode=1, stderr="error")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            # Should not raise
            await git_service.add_intent_to_add(cwd="/repo")


class TestRevParse:
    @pytest.mark.asyncio
    async def test_resolves_ref(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="abc123def456")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.rev_parse("HEAD", cwd="/repo")
        assert result == "abc123def456"


class TestUpdateRef:
    @pytest.mark.asyncio
    async def test_updates_ref(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc) as mock_exec:
            await git_service.update_ref("refs/heads/main", "abc123", cwd="/repo")
        args = mock_exec.call_args[0]
        assert "update-ref" in args


class TestGetCurrentBranch:
    @pytest.mark.asyncio
    async def test_returns_branch_name(self, git_service: GitService) -> None:
        mock_proc = _mock_subprocess(stdout="feature-branch")
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await git_service.get_current_branch(cwd="/repo")
        assert result == "feature-branch"
