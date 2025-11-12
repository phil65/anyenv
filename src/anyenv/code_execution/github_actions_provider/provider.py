"""GitHub Actions code execution provider."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING
from uuid import uuid4
import zipfile

import git
import git.exc
import httpx
import yaml

from anyenv.code_execution.base import ExecutionEnvironment
from anyenv.code_execution.models import ExecutionResult


if TYPE_CHECKING:
    from types import TracebackType


class GitHubActionsProvider(ExecutionEnvironment):
    """Code execution using GitHub Actions with push triggers."""

    def __init__(
        self,
        repo_url: str,
        github_token: str,
        owner: str,
        repo: str,
        branch: str = "main",
        **kwargs,
    ):
        """Initialize GitHub Actions provider.

        Args:
            repo_url: Git repository URL for dedicated execution repo
            github_token: GitHub token with repo and actions permissions
            owner: GitHub repository owner/organization
            repo: GitHub repository name
            branch: Branch to use for executions
            kwargs: Additional keyword arguments
        """
        super().__init__(**kwargs)
        self.repo_url = repo_url
        self.github_token = github_token
        self.owner = owner
        self.repo = repo
        self.branch = branch
        self.local_repo_path: Path | None = None
        self.git_repo: git.Repo | None = None
        self.api_client: httpx.AsyncClient | None = None

    async def __aenter__(self):
        """Setup local repository and API client."""
        await super().__aenter__()

        # Setup API client
        self.api_client = httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={
                "Authorization": f"Bearer {self.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30.0,
        )

        # Setup local repository
        await self._setup_local_repo()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ):
        """Cleanup resources."""
        if self.api_client:
            await self.api_client.aclose()
        await super().__aexit__(exc_type, exc_val, exc_tb)

    async def _setup_local_repo(self) -> None:
        """Clone or update local repository."""
        self.local_repo_path = Path(tempfile.mkdtemp(prefix="github_actions_exec_"))

        try:
            # Clone the repository
            self.git_repo = git.Repo.clone_from(
                self.repo_url,
                self.local_repo_path,
                branch=self.branch,
            )
        except git.exc.GitCommandError:
            # Repository might not exist yet or be empty
            self.git_repo = git.Repo.init(self.local_repo_path)
            origin = self.git_repo.create_remote("origin", self.repo_url)

            # Create initial commit if needed
            if not list(self.git_repo.iter_commits()):
                readme_path = self.local_repo_path / "README.md"
                readme_path.write_text(
                    "# Code Execution Repository\n\nAutomated executions via GitHub Actions.\n"  # noqa: E501
                )
                self.git_repo.index.add(["README.md"])
                self.git_repo.index.commit("Initial commit")
                origin.push(refspec=f"{self.branch}:{self.branch}")

    async def execute(self, code: str) -> ExecutionResult:
        """Execute code using GitHub Actions."""
        execution_id = uuid4().hex[:8]
        workflow_name = f"exec-{execution_id}"

        try:
            # 1. Generate workflow with embedded code
            workflow_content = self._generate_workflow(code, execution_id)

            # 2. Commit and push workflow (triggers automatically)
            commit_sha = await self._commit_workflow(workflow_name, workflow_content)

            # 3. Find workflow run by commit SHA
            run_id = await self._find_run_by_commit(commit_sha, max_wait=60)

            # 4. Wait for completion and get results
            return await self._wait_for_completion(run_id)

        finally:
            # Cleanup workflow file
            await self._cleanup_workflow(workflow_name)

    async def execute_command(self, command: str) -> ExecutionResult:
        """Execute a shell command using GitHub Actions."""
        # Wrap command in shell execution
        shell_code = f"""
import subprocess
import sys

try:
    result = subprocess.run({command!r}, shell=True, capture_output=True, text=True, timeout=300)
    print("STDOUT:", result.stdout)
    print("STDERR:", result.stderr)
    print("RETURN_CODE:", result.returncode)
    sys.exit(result.returncode)
except subprocess.TimeoutExpired:
    print("ERROR: Command timed out")
    sys.exit(124)
except Exception as e:
    print(f"ERROR: {{e}}")
    sys.exit(1)
"""  # noqa: E501
        return await self.execute(shell_code)

    def _generate_workflow(self, code: str, execution_id: str) -> str:
        """Generate GitHub Actions workflow YAML."""
        # Escape code for YAML
        escaped_code = json.dumps(code)

        workflow = {
            "name": f"Code Execution {execution_id}",
            "on": {"push": {"paths": [f".github/workflows/exec-{execution_id}.yml"]}},
            "jobs": {
                "execute": {
                    "runs-on": "ubuntu-latest",
                    "steps": [
                        {
                            "name": "Setup Python",
                            "uses": "actions/setup-python@v4",
                            "with": {"python-version": "3.11"},
                        },
                        {
                            "name": "Install dependencies",
                            "run": self._generate_deps_install_script(),
                        },
                        {
                            "name": "Execute Code",
                            "run": f"python -c {escaped_code}",
                            "env": {"EXECUTION_ID": execution_id},
                        },
                        {
                            "name": "Save Results",
                            "if": "always()",
                            "run": """
echo "EXECUTION_COMPLETE"
echo "Exit code: $?"
echo "Execution finished at $(date)"
""",
                        },
                    ],
                }
            },
        }

        return yaml.dump(workflow, default_flow_style=False)

    def _generate_deps_install_script(self) -> str:
        """Generate dependency installation script."""
        if not self.dependencies:
            return "echo 'No dependencies to install'"

        deps = " ".join(self.dependencies)
        return f"pip install {deps}"

    async def _commit_workflow(self, workflow_name: str, content: str) -> str:
        """Commit workflow file and return commit SHA."""
        if not self.git_repo or not self.local_repo_path:
            msg = "Git repository not initialized"
            raise RuntimeError(msg)

        # Ensure .github/workflows directory exists
        workflows_dir = self.local_repo_path / ".github" / "workflows"
        workflows_dir.mkdir(parents=True, exist_ok=True)

        # Write workflow file
        workflow_path = workflows_dir / f"{workflow_name}.yml"
        workflow_path.write_text(content)

        # Git operations
        self.git_repo.index.add([f".github/workflows/{workflow_name}.yml"])
        commit = self.git_repo.index.commit(f"execution: {workflow_name}")

        # Push to trigger workflow
        self.git_repo.remote().push()

        return commit.hexsha

    async def _find_run_by_commit(self, commit_sha: str, max_wait: int = 60) -> str:
        """Find workflow run by commit SHA with polling."""
        if not self.api_client:
            msg = "API client not initialized"
            raise RuntimeError(msg)

        for _ in range(max_wait // 5):
            try:
                response = await self.api_client.get(
                    f"/repos/{self.owner}/{self.repo}/actions/runs",
                    params={"head_sha": commit_sha, "per_page": 10},
                )
                response.raise_for_status()
                data = response.json()

                if data["workflow_runs"]:
                    return str(data["workflow_runs"][0]["id"])

            except Exception:  # noqa: BLE001
                pass  # Continue polling

            await asyncio.sleep(5)

        msg = f"Could not find workflow run for commit {commit_sha}"
        raise RuntimeError(msg)

    async def _wait_for_completion(self, run_id: str) -> ExecutionResult:
        """Wait for workflow completion and parse results."""
        if not self.api_client:
            msg = "API client not initialized"
            raise RuntimeError(msg)

        import time

        start_time = time.time()

        # Poll for completion
        while True:
            response = await self.api_client.get(
                f"/repos/{self.owner}/{self.repo}/actions/runs/{run_id}"
            )
            response.raise_for_status()
            data = response.json()

            status = data["status"]
            conclusion = data.get("conclusion")

            if status == "completed":
                break

            await asyncio.sleep(10)

            # Timeout after 10 minutes
            if time.time() - start_time > 600:  # noqa: PLR2004
                msg = "Workflow execution timed out"
                raise RuntimeError(msg)

        # Download and parse logs
        logs_response = await self.api_client.get(
            f"/repos/{self.owner}/{self.repo}/actions/runs/{run_id}/logs"
        )
        logs_response.raise_for_status()

        # Parse results from logs
        duration = time.time() - start_time
        success = conclusion == "success"
        stdout, stderr, result = self._parse_logs(logs_response.content)

        return ExecutionResult(
            result=result,
            duration=duration,
            success=success,
            error=None if success else "Workflow failed",
            error_type=None if success else "WorkflowError",
            stdout=stdout,
            stderr=stderr,
        )

    def _parse_logs(self, logs_content: bytes) -> tuple[str, str, str]:
        """Parse execution results from workflow logs ZIP."""
        stdout_lines = []
        stderr_lines = []
        result = None

        try:
            with zipfile.ZipFile(io.BytesIO(logs_content)) as zf:
                for filename in zf.namelist():
                    if "execute/Execute Code" in filename:
                        content = zf.read(filename).decode("utf-8")
                        # Simple parsing - in practice you'd want more robust parsing
                        for line in content.split("\n"):
                            if line.strip():
                                stdout_lines.append(line)  # noqa: PERF401

        except Exception:  # noqa: BLE001
            stderr_lines.append("Failed to parse workflow logs")

        stdout = "\n".join(stdout_lines)
        stderr = "\n".join(stderr_lines)
        result = stdout  # Simple case - return stdout as result

        return stdout, stderr, result

    async def _cleanup_workflow(self, workflow_name: str) -> None:
        """Remove workflow file and commit."""
        if not self.git_repo or not self.local_repo_path:
            return

        try:
            workflow_path = f".github/workflows/{workflow_name}.yml"
            file_path = self.local_repo_path / workflow_path

            if file_path.exists():
                file_path.unlink()
                self.git_repo.index.add([workflow_path])  # Stage deletion
                self.git_repo.index.commit(f"cleanup: remove {workflow_name}")
                self.git_repo.remote().push()

        except Exception:  # noqa: BLE001
            pass  # Best effort cleanup
