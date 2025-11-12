"""Example usage of GitHub Actions provider."""

from anyenv.code_execution.github_actions_provider import GitHubActionsProvider


REPO_URL = "https://github.com/your-username/execution-repo.git"
GITHUB_TOKEN = "ghp_your_token_here"  # Personal Access Token
OWNER = "your-username"
REPO = "execution-repo"


async def main():
    """Example usage of GitHub Actions execution provider."""
    # Configuration - you'll need to set these up

    # Simple Python code execution
    code = """
import sys
import os
print(f"Python version: {sys.version}")
print(f"Current directory: {os.getcwd()}")
print("Hello from GitHub Actions!")

# Some computation
result = sum(range(100))
print(f"Sum of 0-99: {result}")
"""

    # Example with dependencies
    code_with_deps = """
import requests
import json

# Make a simple API call
response = requests.get("https://api.github.com/repos/python/cpython")
data = response.json()
print(f"Python repo stars: {data['stargazers_count']}")
"""

    async with GitHubActionsProvider(
        repo_url=REPO_URL,
        github_token=GITHUB_TOKEN,
        owner=OWNER,
        repo=REPO,
        dependencies=["requests"],  # For second example
    ) as provider:
        print("Executing simple Python code...")
        result1 = await provider.execute(code)
        print(f"Success: {result1.success}")
        print(f"Duration: {result1.duration:.2f}s")
        print(f"Output: {result1.stdout}")

        print("\nExecuting code with dependencies...")
        result2 = await provider.execute(code_with_deps)
        print(f"Success: {result2.success}")
        print(f"Duration: {result2.duration:.2f}s")
        print(f"Output: {result2.stdout}")

        print("\nExecuting shell command...")
        result3 = await provider.execute_command(
            "ls -la && echo 'Current user:' && whoami"
        )
        print(f"Success: {result3.success}")
        print(f"Output: {result3.stdout}")


if __name__ == "__main__":
    # Setup instructions
    print("GitHub Actions Provider Example")
    print("=" * 40)
    print()
    print("Before running this example, you need to:")
    print("1. Create a dedicated GitHub repository for executions")
    print("2. Generate a Personal Access Token with 'repo' and 'actions:write' scopes")
    print("3. Update the configuration variables in this script")
    print()
    print("Repository setup:")
    print("- Can be private or public")
    print("- Should be dedicated for executions only")
    print("- Will contain temporary workflow files")
    print()

    # Uncomment to run the example
    # asyncio.run(main())
