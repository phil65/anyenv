"""ACP-based execution environment using client capabilities."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, Self

from anyenv.code_execution.base import ExecutionEnvironment
from anyenv.code_execution.models import ExecutionResult


if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from contextlib import AbstractAsyncContextManager
    from types import TracebackType

    from fsspec.asyn import AsyncFileSystem
    from llmling_agent_server.acp_server.session import ACPSession

    from anyenv.code_execution.models import ServerInfo
    from anyenv.process_manager import ProcessManagerProtocol


class ACPExecutionEnvironment(ExecutionEnvironment):
    """Execution environment that delegates to ACP client capabilities.

    Uses the ACP client's filesystem, process management, and code execution
    capabilities to provide a sandboxed execution environment.
    """

    def __init__(
        self,
        session: ACPSession,
        lifespan_handler: AbstractAsyncContextManager[ServerInfo] | None = None,
        dependencies: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize ACP execution environment.

        Args:
            session: Active ACP session with client capabilities
            lifespan_handler: Optional async context manager for tool server
            dependencies: Optional list of dependencies (handled by client)
            **kwargs: Additional keyword arguments
        """
        super().__init__(
            lifespan_handler=lifespan_handler,
            dependencies=dependencies,
            **kwargs,
        )
        self.session = session

    async def __aenter__(self) -> Self:
        """Setup environment using ACP client capabilities."""
        # Check if client supports required capabilities
        if not self.session.client_capabilities.terminal:
            msg = "ACP client does not support terminal operations"
            raise RuntimeError(msg)

        # Start tool server if provided
        await super().__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Cleanup using parent implementation."""
        await super().__aexit__(exc_type, exc_val, exc_tb)

    def get_fs(self) -> AsyncFileSystem:
        """Return ACP filesystem instance."""
        return self.session.fs

    @property
    def process_manager(self) -> ProcessManagerProtocol:
        """Get ACP process manager for terminal operations."""
        if self._process_manager is None:
            # Import here to avoid circular imports
            from llmling_agent_server.acp_server.acp_process_manager import (
                ACPProcessManager,
            )

            self._process_manager = ACPProcessManager(self.session)
        return self._process_manager

    async def execute(self, code: str) -> ExecutionResult:
        """Execute code using ACP client capabilities.

        This implementation uses the terminal capability to execute Python code.
        Future versions could support dedicated code execution capabilities.

        Args:
            code: Python code to execute

        Returns:
            ExecutionResult with output and metadata
        """
        try:
            # Create a temporary Python script and execute it
            import uuid

            script_id = str(uuid.uuid4())[:8]
            script_name = f"temp_script_{script_id}.py"

            # Write code to temporary file using ACP filesystem
            # TODO: make async
            self.session.fs.write_text(script_name, code)

            # Execute using ACP terminal
            create_response = await self.session.requests.create_terminal(
                command="python",
                args=[script_name],
                cwd=None,
                env={},
                output_byte_limit=1048576,  # 1MB limit
            )

            terminal_id = create_response.terminal_id

            # Wait for completion
            exit_result = await self.session.requests.wait_for_terminal_exit(terminal_id)

            # Get output
            output_response = await self.session.requests.terminal_output(terminal_id)

            # Release terminal
            await self.session.requests.release_terminal(terminal_id)

            # Cleanup temporary file
            with contextlib.suppress(Exception):
                await self.session.fs._rm(script_name)  # noqa: SLF001

            # Return execution result
            exit_code = exit_result.exit_code or 0
            return ExecutionResult(
                output=output_response.output or "",
                success=exit_code == 0,
                exit_code=exit_code,
                error=None if exit_code == 0 else f"Process exited with code {exit_code}",
            )

        except Exception as e:  # noqa: BLE001
            return ExecutionResult(
                output="",
                success=False,
                exit_code=1,
                error=f"Error executing code via ACP: {e}",
            )

    async def execute_stream(self, code: str) -> AsyncIterator[str]:
        """Execute code and stream output line by line.

        Uses ACP terminal streaming capabilities for real-time output.

        Args:
            code: Python code to execute

        Yields:
            Lines of output as they are produced

        Raises:
            NotImplementedError: If ACP client doesn't support streaming
        """
        # For now, fall back to non-streaming execution
        # Real streaming would require terminal output polling or ACP streaming protocol
        msg = "ACP execution environment streaming not yet implemented"
        raise NotImplementedError(msg)
        yield  # Make this a generator

    async def execute_command(self, command: str) -> ExecutionResult:
        """Execute a terminal command using ACP terminal capabilities.

        Args:
            command: Terminal command to execute (e.g., "ls -la", "pip install pandas")

        Returns:
            ExecutionResult with command output and metadata
        """
        try:
            # Split command into command + args
            parts = command.split()
            if not parts:
                return ExecutionResult(
                    output="",
                    success=False,
                    exit_code=1,
                    error="Empty command provided",
                )

            cmd = parts[0]
            args = parts[1:] if len(parts) > 1 else []

            # Execute using ACP terminal
            create_response = await self.session.requests.create_terminal(
                command=cmd,
                args=args,
                cwd=None,
                env={},
                output_byte_limit=1048576,  # 1MB limit
            )

            terminal_id = create_response.terminal_id

            # Wait for completion
            exit_result = await self.session.requests.wait_for_terminal_exit(terminal_id)

            # Get output
            output_response = await self.session.requests.terminal_output(terminal_id)

            # Release terminal
            await self.session.requests.release_terminal(terminal_id)

            # Return execution result
            exit_code = exit_result.exit_code or 0
            return ExecutionResult(
                output=output_response.output or "",
                success=exit_code == 0,
                exit_code=exit_code,
                error=None if exit_code == 0 else f"Command exited with code {exit_code}",
            )

        except Exception as e:  # noqa: BLE001
            return ExecutionResult(
                output="",
                success=False,
                exit_code=1,
                error=f"Error executing command via ACP: {e}",
            )

    async def execute_command_stream(self, command: str) -> AsyncIterator[str]:
        """Execute a terminal command and stream output line by line.

        Args:
            command: Terminal command to execute

        Yields:
            Lines of output as they are produced

        Raises:
            NotImplementedError: If ACP client doesn't support command streaming
        """
        # For now, fall back to non-streaming execution
        # Real streaming would require terminal output polling or enhanced ACP protocol
        msg = "ACP command streaming not yet implemented"
        raise NotImplementedError(msg)
        yield  # Make this a generator
