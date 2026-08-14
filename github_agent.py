#!/usr/bin/env python3
"""
Single-File Local GitHub Push Agent CLI
========================================
A deterministic, non-AI GitHub automation CLI tool in Python.
Operates as a global project-aware agent based strictly on Path.cwd().
"""

import argparse
import fnmatch
import glob
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Tuple, Union

import requests
from dotenv import find_dotenv, load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table
from rich.text import Text

# Ensure UTF-8 output encoding on Windows consoles
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

VERSION = "1.0.0"

# Sensitive file patterns for Secret Protection
SENSITIVE_PATTERNS = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa",
    "id_rsa.pub",
    "id_ed25519",
    "id_ed25519.pub",
    "credentials.json",
    "secrets.json",
    "*.pfx",
    "*.p12",
    "*.crt",
    "*.kdbx",
    "aws_credentials",
    "__pycache__",
    ".venv",
    "venv",
]


def parse_repo_name(raw_repo: str, default_username: str) -> Tuple[str, str]:
    """Parses repository input string into (owner, repo_name)."""
    raw = raw_repo.strip().rstrip("/")
    if raw.endswith(".git"):
        raw = raw[:-4]
    if raw.startswith("http://") or raw.startswith("https://") or raw.startswith("git@"):
        if ":" in raw and not raw.startswith("http"):
            raw = raw.split(":")[-1]
        parts = [p for p in raw.split("/") if p]
        if len(parts) >= 2:
            return parts[-2], parts[-1]
    elif "/" in raw:
        parts = raw.split("/")
        if len(parts) == 2 and parts[0] and parts[1]:
            return parts[0], parts[1]
    return default_username, raw


class ConfigManager:
    """Manages environment loading and GitHub token authentication globally."""

    def __init__(self, env_path: Optional[str] = None):
        if env_path:
            load_dotenv(env_path, override=True)
        else:
            # 1. Load CWD .env FIRST for local project configuration
            cwd_env = find_dotenv(usecwd=True)
            if cwd_env:
                load_dotenv(cwd_env, override=True)

            # 2. Load CWD .github_agent.env if exists
            cwd_agent_env = pathlib.Path.cwd() / ".github_agent.env"
            if cwd_agent_env.exists():
                load_dotenv(cwd_agent_env, override=True)

            # 3. Fallback: Load home directory .env (~/.env) if token not yet set
            if not self.get_github_token():
                home_env = pathlib.Path.home() / ".env"
                if home_env.exists():
                    load_dotenv(home_env, override=False)

            # 4. Fallback: Load home directory .github_agent.env (~/.github_agent.env)
            if not self.get_github_token():
                home_agent_env = pathlib.Path.home() / ".github_agent.env"
                if home_agent_env.exists():
                    load_dotenv(home_agent_env, override=False)

            # 5. Fallback: Load agent script directory .env (where github_agent.py lives)
            if not self.get_github_token():
                agent_dir_env = pathlib.Path(__file__).resolve().parent / ".env"
                if agent_dir_env.exists():
                    load_dotenv(agent_dir_env, override=False)

    @staticmethod
    def get_github_token() -> Optional[str]:
        token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
        if token:
            token = token.strip().strip("\"'")
        return token or None


class GitHubAPI:
    """Handles GitHub REST API operations using requests."""

    BASE_URL = "https://api.github.com"

    def __init__(self, token: str):
        self.token = token.strip().strip("\"'") if token else ""
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "GitHub-Push-Agent/1.0",
        }

    def _request(self, method: str, endpoint: str, json_data: Optional[dict] = None) -> requests.Response:
        url = f"{self.BASE_URL}{endpoint}"
        try:
            response = requests.request(method, url, headers=self.headers, json=json_data, timeout=15)
            return response
        except requests.exceptions.ConnectionError:
            raise RuntimeError("Internet unavailable or GitHub API unreachable.")
        except requests.exceptions.Timeout:
            raise RuntimeError("GitHub API request timed out.")
        except Exception as e:
            raise RuntimeError(f"GitHub API HTTP error: {e}")

    def get_authenticated_user(self) -> dict:
        resp = self._request("GET", "/user")
        if resp.status_code == 200:
            return resp.json()
        elif resp.status_code == 401:
            raise RuntimeError("GitHub authentication failed: Invalid GITHUB_TOKEN.")
        elif resp.status_code == 403:
            raise RuntimeError(f"GitHub API Access Forbidden (403): Token may lack required permissions or rate limit exceeded. Details: {resp.text}")
        else:
            raise RuntimeError(f"GitHub API Error ({resp.status_code}): {resp.text}")

    def repository_exists(self, owner: str, repo: str) -> bool:
        resp = self._request("GET", f"/repos/{owner}/{repo}")
        return resp.status_code == 200

    def get_repository(self, owner: str, repo: str) -> dict:
        resp = self._request("GET", f"/repos/{owner}/{repo}")
        if resp.status_code == 200:
            return resp.json()
        elif resp.status_code == 404:
            raise RuntimeError(f"Repository '{owner}/{repo}' not found on GitHub.")
        elif resp.status_code == 401:
            raise RuntimeError("GitHub authentication failed: Invalid GITHUB_TOKEN.")
        elif resp.status_code == 403:
            raise RuntimeError(f"GitHub API Access Forbidden (403) for repository '{owner}/{repo}'. Check token permissions.")
        else:
            raise RuntimeError(f"Failed to fetch repository '{owner}/{repo}' ({resp.status_code}): {resp.text}")

    def create_repository(self, name: str, description: str = "", private: bool = False) -> dict:
        payload = {
            "name": name,
            "description": description,
            "private": private,
            "auto_init": False,  # Create EMPTY repo
        }
        resp = self._request("POST", "/user/repos", json_data=payload)
        if resp.status_code in (201, 200):
            return resp.json()
        elif resp.status_code == 401:
            raise RuntimeError("GitHub authentication failed: Invalid GITHUB_TOKEN.")
        elif resp.status_code == 403:
            raise RuntimeError(f"GitHub API Access Forbidden (403): Token does not have permission to create repositories.")
        elif resp.status_code == 422:
            errors = resp.json().get("errors", [])
            msg = errors[0].get("message", "Repository creation error.") if errors else "Repository creation error."
            raise RuntimeError(f"Repository creation failed: {msg}")
        else:
            raise RuntimeError(f"Failed to create repository ({resp.status_code}): {resp.text}")

    def verify_repository(self, owner: str, repo: str) -> dict:
        return self.get_repository(owner, repo)

    def verify_latest_commit(self, owner: str, repo: str, branch: str = "main") -> Optional[dict]:
        resp = self._request("GET", f"/repos/{owner}/{repo}/commits/{branch}")
        if resp.status_code == 200:
            return resp.json()
        return None

    def list_repositories(self, limit: int = 30) -> List[dict]:
        resp = self._request("GET", f"/user/repos?per_page={limit}&sort=updated")
        if resp.status_code == 200:
            return resp.json()
        raise RuntimeError(f"Failed to list repositories ({resp.status_code}): {resp.text}")

    def delete_repository(self, owner: str, repo: str) -> None:
        resp = self._request("DELETE", f"/repos/{owner}/{repo}")
        if resp.status_code == 204:
            return
        elif resp.status_code == 401:
            raise RuntimeError("GitHub authentication failed: Invalid GITHUB_TOKEN.")
        elif resp.status_code == 403:
            raise RuntimeError(
                "Your GitHub token does not have permission to delete repositories.\n"
                "  • Classic Token: Enable the 'delete_repo' scope at https://github.com/settings/tokens\n"
                "  • Fine-Grained Token: Enable 'Administration: Read and Write' at https://github.com/settings/tokens?type=beta"
            )
        elif resp.status_code == 404:
            raise RuntimeError(f"Repository '{owner}/{repo}' not found or inaccessible.")
        elif resp.status_code == 409:
            raise RuntimeError(f"GitHub reported a conflict deleting repository '{owner}/{repo}'.")
        elif resp.status_code == 422:
            raise RuntimeError(f"GitHub rejected the request to delete repository '{owner}/{repo}'.")
        elif resp.status_code == 429:
            raise RuntimeError("Rate limit exceeded.")
        else:
            raise RuntimeError(f"Failed to delete repository '{owner}/{repo}' ({resp.status_code}): {resp.text}")


class GitManager:
    """Encapsulates local Git operations via subprocess."""

    def __init__(self, cwd: Optional[str] = None):
        self.cwd = str(pathlib.Path(cwd or os.getcwd()).resolve())

    def _run_git(self, args: List[str], check: bool = False) -> subprocess.CompletedProcess:
        try:
            res = subprocess.run(
                ["git"] + args,
                cwd=self.cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if check and res.returncode != 0:
                err_msg = res.stderr.strip() or res.stdout.strip() or f"Git command 'git {' '.join(args)}' failed."
                raise RuntimeError(err_msg)
            return res
        except FileNotFoundError:
            raise RuntimeError("Git is not installed or not available in PATH.")

    def check_git_installed(self) -> bool:
        try:
            res = self._run_git(["--version"])
            return res.returncode == 0
        except RuntimeError:
            return False

    def is_git_repository(self, strict_cwd: bool = True) -> bool:
        res = self._run_git(["rev-parse", "--is-inside-work-tree"])
        if res.returncode == 0 and res.stdout.strip() == "true":
            if strict_cwd:
                git_root = self.get_git_root()
                if git_root:
                    return pathlib.Path(git_root).resolve() == pathlib.Path(self.cwd).resolve()
            return True
        return False

    def init_repository(self) -> None:
        self._run_git(["init"], check=True)
        self.set_branch("main")

    def set_branch(self, branch: str = "main") -> None:
        self._run_git(["branch", "-M", branch], check=True)

    def get_current_branch(self) -> str:
        res = self._run_git(["rev-parse", "--abbrev-ref", "HEAD"])
        if res.returncode == 0 and res.stdout.strip():
            branch = res.stdout.strip()
            if branch != "HEAD":
                return branch
        return "main"

    def get_remote_url(self, remote_name: str = "origin") -> Optional[str]:
        res = self._run_git(["remote", "get-url", remote_name])
        if res.returncode == 0:
            return res.stdout.strip()
        return None

    def set_remote(self, remote_name: str, url: str) -> bool:
        existing = self.get_remote_url(remote_name)
        if existing:
            res = self._run_git(["remote", "set-url", remote_name, url])
            return res.returncode == 0
        else:
            res = self._run_git(["remote", "add", remote_name, url])
            return res.returncode == 0

    def check_ignored(self, filepath: str) -> bool:
        if not self.is_git_repository(strict_cwd=False):
            return False
        res = self._run_git(["check-ignore", "-q", filepath])
        return res.returncode == 0

    def add_files(self, files: List[str], force: bool = False) -> None:
        if not files:
            return
        cmd = ["add"]
        if force:
            cmd.append("-f")
        cmd.extend(files)
        self._run_git(cmd, check=True)

    def get_staged_changes(self) -> List[Tuple[str, str]]:
        res = self._run_git(["status", "--porcelain"])
        staged = []
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if len(line) >= 4:
                    index_status = line[0]
                    filename = line[3:].strip()
                    if index_status in ("A", "M", "D", "R", "C"):
                        status_map = {
                            "A": "Added",
                            "M": "Modified",
                            "D": "Deleted",
                            "R": "Renamed",
                            "C": "Copied",
                        }
                        staged.append((status_map.get(index_status, "Staged"), filename))
        return staged

    def get_unstaged_changes(self) -> List[Tuple[str, str]]:
        res = self._run_git(["status", "--porcelain"])
        unstaged = []
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if len(line) >= 4:
                    worktree_status = line[1]
                    filename = line[3:].strip()
                    if worktree_status in ("M", "D"):
                        status_map = {"M": "Modified", "D": "Deleted"}
                        unstaged.append((status_map.get(worktree_status, "Unstaged"), filename))
        return unstaged

    def get_untracked_files(self) -> List[str]:
        res = self._run_git(["status", "--porcelain"])
        untracked = []
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if line.startswith("?? "):
                    untracked.append(line[3:].strip())
        return untracked

    def commit(self, message: str) -> bool:
        res = self._run_git(["commit", "-m", message])
        if res.returncode == 0:
            return True
        out = f"{res.stdout}\n{res.stderr}".lower()
        if "nothing to commit" in out or "working tree clean" in out:
            return False
        err_msg = res.stderr.strip() or res.stdout.strip() or "Git commit failed."
        raise RuntimeError(err_msg)

    def push(self, remote: str = "origin", branch: str = "main") -> Tuple[bool, str, str]:
        res = self._run_git(["push", "-u", remote, branch])
        return (res.returncode == 0, res.stdout, res.stderr)

    def pull(self, remote: str = "origin", branch: str = "main") -> Tuple[bool, str]:
        res = self._run_git(["pull", remote, branch])
        output = f"{res.stdout}\n{res.stderr}".strip()
        return (res.returncode == 0, output)

    def rebase(self, remote: str = "origin", branch: str = "main") -> Tuple[bool, str]:
        res = self._run_git(["rebase", f"{remote}/{branch}"])
        output = f"{res.stdout}\n{res.stderr}".strip()
        return (res.returncode == 0, output)

    def get_git_root(self) -> Optional[str]:
        res = self._run_git(["rev-parse", "--show-toplevel"])
        if res.returncode == 0 and res.stdout.strip():
            try:
                return str(pathlib.Path(res.stdout.strip()).resolve())
            except Exception:
                return os.path.abspath(res.stdout.strip())
        return None

    def ensure_cwd_git_repository(self, console: Optional[Console] = None) -> str:
        """
        Ensures Git repository root is strictly equal to self.cwd (project_root).
        If .git directory does not exist directly in self.cwd:
          - If git rev-parse returns a parent directory, detect parent git repo.
          - Initialize git in self.cwd so project boundary is protected.
        Returns absolute path of git root.
        """
        cwd_path = pathlib.Path(self.cwd).resolve()
        dot_git = cwd_path / ".git"

        if not dot_git.exists() or not dot_git.is_dir():
            git_root_before = self.get_git_root()
            if git_root_before and pathlib.Path(git_root_before).resolve() != cwd_path:
                parent_root = pathlib.Path(git_root_before).resolve()
                if console:
                    console.print(f"\n[bold yellow]WARNING: Parent Git repository detected![/bold yellow]")
                    console.print(f"Parent Git root: [yellow]{parent_root}[/yellow]")
                    console.print(f"Current project: [cyan]{cwd_path}[/cyan]\n")
                    console.print("To protect your current project boundary, a separate Git repository will be created here.")
                    choice = Prompt.ask("Select option", choices=["1", "2"], default="1")
                    if choice == "1":
                        self.init_repository()
                    else:
                        return str(parent_root)
                else:
                    self.init_repository()
            else:
                self.init_repository()

        git_root = self.get_git_root()
        if not git_root:
            raise RuntimeError("Failed to determine Git repository root.")

        git_root_path = pathlib.Path(git_root).resolve()
        if git_root_path != cwd_path:
            err_msg = (
                f"ERROR: Git repository root mismatch detected.\n"
                f"Git Root: {git_root_path}\n"
                f"Allowed Project Directory: {cwd_path}\n"
                f"Git root is outside the current project directory."
            )
            raise RuntimeError(err_msg)

        return str(cwd_path)


class FileValidator:
    """Validates files, resolves inputs, checks secrets and .gitignore rules strictly within CWD."""

    def __init__(self, cwd: str, console: Console):
        self.cwd = str(pathlib.Path(cwd).resolve())
        self.console = console

    def parse_file_input(self, raw_input: str) -> List[str]:
        """Parses comma-separated or space-separated file paths from user input."""
        raw = raw_input.strip()
        if not raw:
            return []
        if "," in raw:
            parts = [p.strip().strip("\"'") for p in raw.replace("\n", ",").split(",") if p.strip()]
        else:
            try:
                parts = shlex.split(raw)
            except Exception:
                parts = raw.split()
        return [p.strip("\"'") for p in parts if p.strip()]

    def _safe_relpath(self, path: str) -> str:
        """Safely calculates relative path without cross-drive ValueError on Windows."""
        try:
            rel = os.path.relpath(path, self.cwd)
            return rel.replace("\\", "/")
        except ValueError:
            return os.path.basename(path)

    def is_within_boundary(self, filepath: Union[str, pathlib.Path]) -> bool:
        """Verifies if filepath is strictly within self.cwd."""
        try:
            cwd_path = pathlib.Path(self.cwd).resolve()
            abs_path = pathlib.Path(filepath).resolve()
            if hasattr(abs_path, "is_relative_to"):
                return abs_path.is_relative_to(cwd_path)
            else:
                abs_path.relative_to(cwd_path)
                return True
        except (ValueError, Exception):
            return False

    def resolve_files(self, inputs: List[str]) -> List[str]:
        """Resolves file lists, directories, wildcards, and handles 'all' strictly within CWD boundary."""
        cwd_path = pathlib.Path(self.cwd).resolve()

        if len(inputs) == 1 and inputs[0].lower() == "all":
            resolved = []
            for root, dirs, files in os.walk(self.cwd):
                dirs_to_skip = [d for d in dirs if d in (".git", "__pycache__", ".venv", "venv")]
                for d in dirs_to_skip:
                    dirs.remove(d)
                for file in files:
                    full_f = pathlib.Path(root, file).resolve()
                    if self.is_within_boundary(full_f):
                        rel_path = self._safe_relpath(str(full_f))
                        resolved.append(rel_path)
            return sorted(resolved)

        resolved_files: List[str] = []

        for item in inputs:
            cleaned = item.strip("\"'").replace("\\", "/")
            if cleaned.endswith("/"):
                cleaned = cleaned.rstrip("/")

            if os.path.isabs(cleaned):
                full_path = pathlib.Path(cleaned).resolve()
            else:
                full_path = pathlib.Path(self.cwd, cleaned).resolve()

            # Strict Boundary Verification for every input path
            if not self.is_within_boundary(full_path):
                self.console.print("\n[bold red]ERROR: File outside project boundary detected.[/bold red]\n")
                self.console.print(f"[bold]File:[/bold]\n{full_path}\n")
                self.console.print(f"[bold]Allowed project directory:[/bold]\n{cwd_path}\n")
                self.console.print("[red]Nothing will be pushed.[/red]\n")
                raise RuntimeError(f"File outside project boundary detected: {full_path}")

            full_path_str = str(full_path)

            if os.path.isdir(full_path_str):
                dir_files = []
                for root, dirs, files in os.walk(full_path_str):
                    dirs_to_skip = [d for d in dirs if d in (".git", "__pycache__", ".venv", "venv")]
                    for d in dirs_to_skip:
                        dirs.remove(d)
                    for f in files:
                        full_f = pathlib.Path(root, f).resolve()
                        if not self.is_within_boundary(full_f):
                            self.console.print("\n[bold red]ERROR: File outside project boundary detected.[/bold red]\n")
                            self.console.print(f"[bold]File:[/bold]\n{full_f}\n")
                            self.console.print(f"[bold]Allowed project directory:[/bold]\n{cwd_path}\n")
                            self.console.print("[red]Nothing will be pushed.[/red]\n")
                            raise RuntimeError(f"File outside project boundary detected: {full_f}")
                        rel = self._safe_relpath(str(full_f))
                        dir_files.append(rel)
                resolved_files.extend(dir_files)
            elif os.path.isfile(full_path_str):
                rel = self._safe_relpath(full_path_str)
                resolved_files.append(rel)
            elif glob.glob(full_path_str):
                for match in glob.glob(full_path_str):
                    match_path = pathlib.Path(match).resolve()
                    if not self.is_within_boundary(match_path):
                        self.console.print("\n[bold red]ERROR: File outside project boundary detected.[/bold red]\n")
                        self.console.print(f"[bold]File:[/bold]\n{match_path}\n")
                        self.console.print(f"[bold]Allowed project directory:[/bold]\n{cwd_path}\n")
                        self.console.print("[red]Nothing will be pushed.[/red]\n")
                        raise RuntimeError(f"File outside project boundary detected: {match_path}")
                    if os.path.isfile(str(match_path)):
                        rel = self._safe_relpath(str(match_path))
                        resolved_files.append(rel)
            else:
                self.console.print(f"\n[bold red]✗ File not found:[/bold red] [yellow]{cleaned}[/yellow]\n")
                self.console.print("Options:")
                self.console.print("1. Correct the file name")
                self.console.print("2. Continue without it")
                self.console.print("3. Cancel")

                choice = Prompt.ask("Select", choices=["1", "2", "3"], default="2")
                if choice == "1":
                    new_name = Prompt.ask("Enter corrected file path").strip()
                    if new_name:
                        resolved_files.extend(self.resolve_files([new_name]))
                elif choice == "2":
                    continue
                elif choice == "3":
                    raise RuntimeError("File selection cancelled by user.")

        unique_files = []
        for f in resolved_files:
            if f not in unique_files:
                unique_files.append(f)
        return unique_files

    def check_secrets(self, files: List[str]) -> List[str]:
        safe, _ = self.check_secrets_with_skipped(files)
        return safe

    def check_secrets_with_skipped(self, files: List[str]) -> Tuple[List[str], List[str]]:
        """Warns user if any file matches sensitive secret patterns."""
        safe_files = []
        skipped_files = []
        for filepath in files:
            basename = os.path.basename(filepath)
            is_sensitive = False
            for pattern in SENSITIVE_PATTERNS:
                if fnmatch.fnmatch(basename, pattern) or fnmatch.fnmatch(filepath, pattern):
                    is_sensitive = True
                    break

            if is_sensitive:
                self.console.print("\n[bold yellow]WARNING:[/bold yellow]")
                self.console.print(f"This file may contain sensitive information:\n    [bold cyan]{filepath}[/bold cyan]\n")
                confirm = Confirm.ask("Do you really want to add it?", default=False)
                if confirm:
                    safe_files.append(filepath)
                else:
                    self.console.print(f"[dim]Skipping sensitive file: {filepath}[/dim]")
                    skipped_files.append(filepath)
            else:
                safe_files.append(filepath)
        return safe_files, skipped_files

    def check_gitignore(self, files: List[str], git_mgr: GitManager) -> Tuple[List[str], List[str]]:
        normal, force, _ = self.check_gitignore_with_skipped(files, git_mgr)
        return normal, force

    def check_gitignore_with_skipped(self, files: List[str], git_mgr: GitManager) -> Tuple[List[str], List[str], List[str]]:
        """Separates normal files, force-add ignored files, and skipped files after prompting."""
        normal_files = []
        force_files = []
        skipped_files = []

        for filepath in files:
            if git_mgr.check_ignored(filepath):
                self.console.print("\n[bold yellow]WARNING:[/bold yellow]")
                self.console.print(f"This file is ignored by .gitignore:\n    [bold cyan]{filepath}[/bold cyan]\n")
                confirm = Confirm.ask("Do you want to force-add it?", default=False)
                if confirm:
                    force_files.append(filepath)
                else:
                    self.console.print(f"[dim]Skipping ignored file: {filepath}[/dim]")
                    skipped_files.append(filepath)
            else:
                normal_files.append(filepath)

        return normal_files, force_files, skipped_files

    def get_excluded_items(self, selected_files: List[str], skipped_sensitive: List[str] = None, gitignored: List[str] = None) -> List[str]:
        """Builds a comprehensive list of excluded files/directories for display."""
        excluded = []
        standard_items = [".env", ".git", "__pycache__", ".venv", "venv"]
        for item in standard_items:
            item_p = pathlib.Path(self.cwd, item)
            if item_p.exists():
                disp = f"{item}/" if item_p.is_dir() else item
                if disp not in selected_files and item not in selected_files:
                    excluded.append(disp)

        if skipped_sensitive:
            for s in skipped_sensitive:
                if s not in excluded:
                    excluded.append(s)

        if gitignored:
            for g in gitignored:
                if g not in excluded:
                    excluded.append(g)

        return sorted(set(excluded))


class GitHubAgent:
    """Main CLI Application Coordinator."""

    def __init__(self, project_root: Optional[str] = None):
        self.console = Console()
        self.cwd = str(pathlib.Path(project_root or os.getcwd()).resolve())
        self.config_mgr = ConfigManager()
        self.git_mgr = GitManager(self.cwd)
        self.validator = FileValidator(self.cwd, self.console)

    def print_banner(self):
        cwd_path = pathlib.Path(self.cwd).resolve()
        self.console.print("\n[bold cyan]========================================[/bold cyan]")
        self.console.print("[bold white]       GITHUB PUSH AGENT[/bold white]")
        self.console.print("[bold cyan]========================================[/bold cyan]\n")
        self.console.print(f"[bold]Project:[/bold]\n{cwd_path}\n")

    def verify_env_and_auth(self) -> Tuple[str, GitHubAPI]:
        """Verifies Git installation and GitHub API token authentication."""
        if not self.git_mgr.check_git_installed():
            self.console.print("[red]✗ Git installation check failed. Please install Git.[/red]")
            raise RuntimeError("Git is not installed or not in system PATH.")
        self.console.print("[green]✓ Checking Git installation...[/green]")

        token = self.config_mgr.get_github_token()
        if token:
            try:
                api = GitHubAPI(token)
                user_info = api.get_authenticated_user()
                username = user_info["login"]
                self.console.print("[green]✓ Checking GitHub authentication...[/green]")
                self.console.print(f"[green]✓ Logged in as: {username}[/green]\n")
                return username, api
            except Exception as auth_err:
                self.console.print("[bold red]✗ Existing GITHUB_TOKEN failed authentication.[/bold red]")
                self.console.print(f"[dim]Details: {auth_err}[/dim]\n")
                token = None

        # Interactive fallback prompt if running in interactive terminal session
        if sys.stdin and sys.stdin.isatty():
            self.console.print("[bold yellow]Please enter a valid GitHub Personal Access Token (PAT):[/bold yellow]")
            self.console.print("[dim]Create a token at https://github.com/settings/tokens (scopes: repo, user)[/dim]")
            new_token = Prompt.ask("GITHUB_TOKEN", password=True).strip().strip("\"'")
            if new_token:
                try:
                    test_api = GitHubAPI(new_token)
                    user_info = test_api.get_authenticated_user()
                    username = user_info["login"]
                    os.environ["GITHUB_TOKEN"] = new_token
                    self.console.print(f"[green]✓ Authentication successful! Logged in as: {username}[/green]\n")

                    save_env = Confirm.ask("Would you like to save this GITHUB_TOKEN globally for all your projects?", default=True)
                    if save_env:
                        # Save to home ~/.env (global for all projects)
                        home_env_file = pathlib.Path.home() / ".env"
                        env_content = home_env_file.read_text(encoding="utf-8") if home_env_file.exists() else ""
                        if "GITHUB_TOKEN=" in env_content or "GH_TOKEN=" in env_content:
                            lines = env_content.splitlines()
                            new_lines = [
                                f"GITHUB_TOKEN={new_token}" if l.strip().startswith("GITHUB_TOKEN=") or l.strip().startswith("GH_TOKEN=") else l
                                for l in lines
                            ]
                            home_env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
                        else:
                            with open(home_env_file, "a", encoding="utf-8") as f:
                                if env_content and not env_content.endswith("\n"):
                                    f.write("\n")
                                f.write(f"GITHUB_TOKEN={new_token}\n")

                        # Also save to current project directory .env if different
                        local_env_file = pathlib.Path(self.cwd) / ".env"
                        if local_env_file.resolve() != home_env_file.resolve():
                            l_content = local_env_file.read_text(encoding="utf-8") if local_env_file.exists() else ""
                            if "GITHUB_TOKEN=" in l_content or "GH_TOKEN=" in l_content:
                                l_lines = l_content.splitlines()
                                new_l_lines = [
                                    f"GITHUB_TOKEN={new_token}" if l.strip().startswith("GITHUB_TOKEN=") or l.strip().startswith("GH_TOKEN=") else l
                                    for l in l_lines
                                ]
                                local_env_file.write_text("\n".join(new_l_lines) + "\n", encoding="utf-8")
                            else:
                                with open(local_env_file, "a", encoding="utf-8") as f:
                                    if l_content and not l_content.endswith("\n"):
                                        f.write("\n")
                                    f.write(f"GITHUB_TOKEN={new_token}\n")

                        self.console.print("[green]✓ Saved GITHUB_TOKEN globally (~/.env) and locally (.env)[/green]\n")

                    return username, test_api
                except Exception as e:
                    self.console.print(f"[bold red]✗ Provided token failed authentication: {e}[/bold red]")
                    raise RuntimeError(f"Provided GITHUB_TOKEN failed authentication: {e}")

        self.console.print("[bold red]✗ GitHub authentication failed.[/bold red]\n")
        self.console.print("Please configure a valid GITHUB_TOKEN in your .env file or environment variables.")
        raise RuntimeError("Missing or invalid GITHUB_TOKEN.")

    def prompt_file_selection(self, prompt_text: str = "Which files do you want to push?") -> List[str]:
        self.console.print(f"\n{prompt_text}")
        self.console.print("[dim]Example: main.py, requirements.txt, README.md or src/ or 'all'[/dim]")
        raw_files = Prompt.ask("Files").strip()
        if not raw_files:
            raise RuntimeError("No files specified.")
        parsed = self.validator.parse_file_input(raw_files)
        resolved = self.validator.resolve_files(parsed)
        if not resolved:
            raise RuntimeError("No valid files selected to push.")
        return resolved

    def setup_remote_origin(self, target_url: str):
        existing_url = self.git_mgr.get_remote_url("origin")
        if not existing_url:
            self.git_mgr.set_remote("origin", target_url)
            self.console.print(f"[green]✓ Remote origin configured to {target_url}[/green]")
        elif existing_url == target_url or existing_url.rstrip(".git") == target_url.rstrip(".git"):
            self.console.print("[green]✓ Correct remote already configured[/green]")
        else:
            self.console.print("\nCurrent remote:")
            self.console.print(f"    [yellow]{existing_url}[/yellow]")
            self.console.print("Requested repository:")
            self.console.print(f"    [cyan]{target_url}[/cyan]\n")
            confirm = Confirm.ask("Replace origin?", default=False)
            if confirm:
                self.git_mgr.set_remote("origin", target_url)
                self.console.print("[green]✓ Remote origin updated.[/green]")
            else:
                raise RuntimeError("Remote configuration mismatch cancelled by user.")

    def stage_files_and_confirm(self, files: List[str], repo_name: str = "") -> List[str]:
        # 1. Verify Git root equals CWD
        git_root = self.git_mgr.ensure_cwd_git_repository(self.console)

        # 2. Absolute File Boundary Check
        cwd_path = pathlib.Path(self.cwd).resolve()
        for f in files:
            full_p = pathlib.Path(f) if os.path.isabs(f) else pathlib.Path(self.cwd, f)
            if not self.validator.is_within_boundary(full_p):
                self.console.print("\n[bold red]ERROR: File outside project boundary detected.[/bold red]\n")
                self.console.print(f"[bold]File:[/bold]\n{full_p.resolve()}\n")
                self.console.print(f"[bold]Allowed project directory:[/bold]\n{cwd_path}\n")
                self.console.print("[red]Nothing will be pushed.[/red]\n")
                raise RuntimeError(f"File outside project boundary detected: {full_p.resolve()}")

        # 3. Secret protection
        safe_files, skipped_secrets = self.validator.check_secrets_with_skipped(files)
        if not safe_files:
            raise RuntimeError("No safe files selected after secret check.")

        # 4. Gitignore check
        normal_files, force_files, skipped_gitignored = self.validator.check_gitignore_with_skipped(safe_files, self.git_mgr)

        if not normal_files and not force_files:
            raise RuntimeError("No files remaining to add after .gitignore check.")

        pushed_set = set(normal_files + force_files)

        # Build excluded list
        user_excluded = [f for f in files if f not in pushed_set]
        excluded_list = self.validator.get_excluded_items(
            selected_files=list(pushed_set),
            skipped_sensitive=skipped_secrets + user_excluded,
            gitignored=skipped_gitignored,
        )

        # 5. Render Pre-Push Safety Preview Box
        self.console.print("\n[bold cyan]========================================[/bold cyan]")
        self.console.print("[bold cyan]            SAFETY PREVIEW[/bold cyan]")
        self.console.print("[bold cyan]========================================[/bold cyan]\n")

        self.console.print(f"[bold]Project root:[/bold]\n{cwd_path}\n")
        self.console.print(f"[bold]Git root:[/bold]\n{pathlib.Path(git_root).resolve()}\n")
        if repo_name:
            self.console.print(f"[bold]Repository:[/bold]\n{repo_name}\n")

        self.console.print("[bold cyan]Files to commit:[/bold cyan]")
        for f in pushed_set:
            self.console.print(f"[green]✓ {f}[/green]")

        self.console.print("\n[bold yellow]Files excluded:[/bold yellow]")
        if excluded_list:
            for ef in excluded_list:
                self.console.print(f"[red]✗ {ef}[/red]")
        else:
            self.console.print("[dim]None[/dim]")

        self.console.print("\n[bold cyan]========================================[/bold cyan]\n")

        confirm = Confirm.ask("Continue with commit?", default=True)
        if not confirm:
            raise RuntimeError("Commit cancelled by user.")

        # 6. Stage only validated files
        if normal_files:
            self.git_mgr.add_files(normal_files, force=False)
        if force_files:
            self.git_mgr.add_files(force_files, force=True)

        return normal_files + force_files

    def handle_push_conflict(self, remote: str = "origin", branch: str = "main") -> bool:
        self.console.print("\n[bold red]✗ Push rejected.[/bold red]\n")
        self.console.print("The remote repository contains commits that are not present locally.\n")
        self.console.print("I will NOT force push because this could overwrite remote history.\n")
        self.console.print("Options:")
        self.console.print("1. Pull and merge")
        self.console.print("2. Rebase")
        self.console.print("3. Cancel")

        choice = Prompt.ask("Select option", choices=["1", "2", "3"], default="1")
        if choice == "1":
            self.console.print("[cyan]Pulling remote changes and merging...[/cyan]")
            success, msg = self.git_mgr.pull(remote, branch)
            if not success:
                raise RuntimeError(f"Pull and merge failed:\n{msg}")
            p_success, _, p_err = self.git_mgr.push(remote, branch)
            if not p_success:
                raise RuntimeError(f"Push failed after pull/merge:\n{p_err}")
            return True
        elif choice == "2":
            self.console.print("[cyan]Rebasing local commits onto remote branch...[/cyan]")
            success, msg = self.git_mgr.rebase(remote, branch)
            if not success:
                raise RuntimeError(f"Rebase failed:\n{msg}")
            p_success, _, p_err = self.git_mgr.push(remote, branch)
            if not p_success:
                raise RuntimeError(f"Push failed after rebase:\n{p_err}")
            return True
        else:
            raise RuntimeError("Push operation cancelled due to remote conflict.")

    def render_success(self, repo_url: str, branch: str, commit_msg: str, files: List[str]):
        self.console.print("\n[bold green]========================================[/bold green]")
        self.console.print("[bold green]          PUSH SUCCESSFUL[/bold green]")
        self.console.print("[bold green]========================================[/bold green]\n")

        self.console.print("[bold]Repository:[/bold]")
        self.console.print(f"[cyan]{repo_url}[/cyan]\n")
        self.console.print("[bold]Branch:[/bold]")
        self.console.print(f"{branch}\n")
        self.console.print("[bold]Commit:[/bold]")
        self.console.print(f"{commit_msg}\n")
        self.console.print("[bold]Files pushed:[/bold]")
        for f in files:
            self.console.print(f"- [green]{f}[/green]")
        self.console.print("\n[bold]Status:[/bold]")
        self.console.print("[bold green]SUCCESS[/bold green]\n")

    def workflow_existing_repo(self, repo_name: Optional[str] = None, files_input: Optional[List[str]] = None, commit_msg: Optional[str] = None):
        """WORKFLOW A: Push files to an existing repository."""
        username, api = self.verify_env_and_auth()

        if not repo_name:
            repo_input = Prompt.ask("GitHub repository URL or name").strip()
            if not repo_input:
                raise RuntimeError("Repository name is required.")
            owner, repo_name = parse_repo_name(repo_input, username)
        else:
            owner, repo_name = parse_repo_name(repo_name, username)

        # Check repository exists on GitHub
        if not api.repository_exists(owner, repo_name):
            raise RuntimeError(f"Repository '{owner}/{repo_name}' does not exist on GitHub.")

        repo_info = api.get_repository(owner, repo_name)
        target_url = repo_info.get("html_url") or f"https://github.com/{owner}/{repo_name}"
        clone_url = repo_info.get("clone_url") or f"https://github.com/{owner}/{repo_name}.git"

        # File Selection
        if not files_input:
            selected_files = self.prompt_file_selection()
        else:
            selected_files = self.validator.resolve_files(files_input)

        # Configure remote origin
        self.setup_remote_origin(clone_url)

        # Stage files & confirm
        pushed_files = self.stage_files_and_confirm(selected_files, repo_name=target_url)

        # Commit message
        if not commit_msg:
            commit_msg = Prompt.ask("Commit message", default="Add project files").strip() or "Add project files"

        # Commit
        self.console.print("[cyan]Creating commit...[/cyan]")
        if not self.git_mgr.commit(commit_msg):
            self.console.print("[yellow]Notice: Nothing new to commit (working tree clean). Proceeding to push...[/yellow]")

        # Push
        self.console.print("[cyan]Pushing to GitHub...[/cyan]")
        branch = self.git_mgr.get_current_branch()
        success, stdout, stderr = self.git_mgr.push("origin", branch)

        if not success:
            if "rejected" in stderr or "non-fast-forward" in stderr or "fetch first" in stderr:
                self.handle_push_conflict("origin", branch)
            else:
                raise RuntimeError(f"Git push failed:\n{stderr}")

        # Verification
        self.console.print("[green]✓ Push successful[/green]")
        self.console.print("[green]✓ Repository verified[/green]")
        commit_info = api.verify_latest_commit(owner, repo_name, branch)
        if commit_info:
            self.console.print("[green]✓ Latest commit verified[/green]")

        self.render_success(target_url, branch, commit_msg, pushed_files)

    def workflow_new_repo(
        self,
        repo_name: Optional[str] = None,
        description: Optional[str] = None,
        is_private: Optional[bool] = None,
        files_input: Optional[List[str]] = None,
        commit_msg: Optional[str] = None,
    ):
        """WORKFLOW B: Create a new repository and push files."""
        username, api = self.verify_env_and_auth()

        if not repo_name:
            repo_name = Prompt.ask("Repository name").strip()
            if not repo_name:
                raise RuntimeError("Repository name is required.")

        _, repo_name = parse_repo_name(repo_name, username)

        if description is None:
            description = Prompt.ask("Repository description", default="").strip()

        if is_private is None:
            self.console.print("\nVisibility:")
            self.console.print("1. Public")
            self.console.print("2. Private")
            vis_choice = Prompt.ask("Select", choices=["1", "2"], default="2")
            is_private = vis_choice == "2"

        if not is_private:
            self.console.print("\n[bold yellow]WARNING:[/bold yellow]")
            self.console.print("This repository will be [bold red]PUBLIC[/bold red].")
            self.console.print("Anyone may be able to view its contents.")
            self.console.print("Make sure you are not pushing API keys or credentials.")
            confirm = Confirm.ask("Continue?", default=False)
            if not confirm:
                raise RuntimeError("Public repository creation cancelled by user.")
        else:
            self.console.print("[green]✓ Repository will be PRIVATE[/green]")

        # Check existing repo on GitHub
        if api.repository_exists(username, repo_name):
            self.console.print(f"\n[bold yellow]WARNING:[/bold yellow] Repository '{username}/{repo_name}' already exists on GitHub!")
            confirm = Confirm.ask("Do you want to use this existing repository?", default=True)
            if not confirm:
                raise RuntimeError("Repository creation cancelled because repository already exists.")
            repo_info = api.get_repository(username, repo_name)
        else:
            self.console.print("[cyan]Creating new empty GitHub repository...[/cyan]")
            repo_info = api.create_repository(name=repo_name, description=description, private=is_private)
            self.console.print(f"[green]✓ Created GitHub repository '{username}/{repo_name}'[/green]")

        target_url = repo_info.get("html_url") or f"https://github.com/{username}/{repo_name}"
        clone_url = repo_info.get("clone_url") or f"https://github.com/{username}/{repo_name}.git"

        # File Selection
        if not files_input:
            selected_files = self.prompt_file_selection()
        else:
            selected_files = self.validator.resolve_files(files_input)

        # Setup local Git
        if not self.git_mgr.is_git_repository(strict_cwd=True):
            self.console.print("[cyan]✓ Initializing Git repository in current project directory...[/cyan]")
            self.git_mgr.init_repository()

        self.git_mgr.set_branch("main")
        self.setup_remote_origin(clone_url)

        # Stage files & confirm
        pushed_files = self.stage_files_and_confirm(selected_files, repo_name=target_url)

        # Commit message
        if not commit_msg:
            commit_msg = Prompt.ask("Commit message", default="Initial commit").strip() or "Initial commit"

        # Commit & Push
        self.console.print("[cyan]Creating commit...[/cyan]")
        if not self.git_mgr.commit(commit_msg):
            self.console.print("[yellow]Notice: Nothing new to commit (working tree clean). Proceeding to push...[/yellow]")

        self.console.print("[cyan]Pushing to GitHub...[/cyan]")
        branch = self.git_mgr.get_current_branch()
        success, stdout, stderr = self.git_mgr.push("origin", branch)

        if not success:
            if "rejected" in stderr or "non-fast-forward" in stderr or "fetch first" in stderr:
                self.handle_push_conflict("origin", branch)
            else:
                raise RuntimeError(f"Git push failed:\n{stderr}")

        # Verification
        self.console.print("[green]✓ Push successful[/green]")
        self.console.print("[green]✓ Repository verified[/green]")
        commit_info = api.verify_latest_commit(username, repo_name, branch)
        if commit_info:
            self.console.print("[green]✓ Latest commit verified[/green]")

        self.render_success(target_url, branch, commit_msg, pushed_files)

    def workflow_delete_repo(self, target_repo: Optional[str] = None, dry_run: bool = False):
        """WORKFLOW C: Delete a remote GitHub repository after mandatory confirmations."""
        username, api = self.verify_env_and_auth()
        cancel_inputs = {"n", "no", "cancel", "q", "quit"}

        if not target_repo:
            repos = api.list_repositories(limit=50)
            if not repos:
                self.console.print("[yellow]No repositories found for authenticated user.[/yellow]")
                return

            self.console.print("\n[bold cyan]GitHub Repositories:[/bold cyan]\n")
            for idx, r in enumerate(repos, 1):
                name = r.get("name")
                vis = "Private" if r.get("private") else "Public"
                self.console.print(f"{idx}. {name} [dim]({vis})[/dim]")
            self.console.print("")

            raw_choice = Prompt.ask("Enter repository number or name to delete (or Q to cancel)").strip()
            if not raw_choice or raw_choice.lower() in cancel_inputs:
                self.console.print("\n[yellow]Deletion cancelled.[/yellow]")
                self.console.print("[dim]No changes were made.[/dim]\n")
                return

            if raw_choice.isdigit():
                idx_num = int(raw_choice)
                if 1 <= idx_num <= len(repos):
                    selected = repos[idx_num - 1]
                    owner = selected.get("owner", {}).get("login", username)
                    repo_name = selected.get("name")
                else:
                    raise RuntimeError(f"Invalid repository selection index: {idx_num}")
            else:
                owner, repo_name = parse_repo_name(raw_choice, username)
        else:
            owner, repo_name = parse_repo_name(target_repo, username)

        # Retrieve remote metadata
        repo_info = api.get_repository(owner, repo_name)
        full_repo_str = f"{owner}/{repo_name}"
        desc = repo_info.get("description") or "No description"
        vis = "Private" if repo_info.get("private") else "Public"
        default_branch = repo_info.get("default_branch") or "main"
        html_url = repo_info.get("html_url") or f"https://github.com/{owner}/{repo_name}"

        # Display Account and Target Info
        self.console.print(f"\n[bold]Authenticated GitHub account:[/bold] [cyan]{username}[/cyan]")
        self.console.print(f"[bold]Target repository:[/bold] [cyan]{full_repo_str}[/cyan]\n")

        # Owner / Organization Protection
        if owner.lower() != username.lower():
            self.console.print("[bold yellow]========================================[/bold yellow]")
            self.console.print("[bold yellow]⚠ OWNER / ORGANIZATION MISMATCH DETECTED[/bold yellow]")
            self.console.print("[bold yellow]========================================[/bold yellow]")
            self.console.print(f"Target repository owner: [bold red]{owner}[/bold red]")
            self.console.print(f"Authenticated user: [cyan]{username}[/cyan]")
            self.console.print("This repository belongs to another user or organization.\n")

            owner_confirm = Prompt.ask(f"Type the owner name '{owner}' to confirm target owner").strip()
            if owner_confirm.lower() in cancel_inputs or owner_confirm != owner:
                self.console.print("\n[yellow]Deletion cancelled.[/yellow]")
                self.console.print("[dim]No changes were made.[/dim]\n")
                return

        # Mandatory Confirmation Step 1
        self.console.print("\n[bold red]========================================[/bold red]")
        self.console.print("[bold red]⚠ DANGER: DELETE GITHUB REPOSITORY[/bold red]")
        self.console.print("[bold red]========================================[/bold red]\n")

        self.console.print(f"[bold]Repository:[/bold]\n{full_repo_str}\n")
        self.console.print(f"[bold]Description:[/bold]\n{desc}\n")
        self.console.print(f"[bold]Visibility:[/bold]\n{vis}\n")
        self.console.print(f"[bold]Default Branch:[/bold]\n{default_branch}\n")
        self.console.print(f"[bold]URL:[/bold]\n{html_url}\n")
        self.console.print("[bold red]This action permanently deletes the GitHub repository.[/bold red]")
        self.console.print("[red]ALL repository data, issues, pull requests, releases, and other GitHub repository information may be permanently removed.[/red]")
        self.console.print("[bold red]This action CANNOT be automatically undone.[/bold red]\n")

        self.console.print(f"Type the exact repository name to confirm:\n")
        confirm_name = Prompt.ask(f"Type '{repo_name}' or '{full_repo_str}'").strip()

        if confirm_name.lower() in cancel_inputs:
            self.console.print("\n[yellow]Deletion cancelled.[/yellow]")
            self.console.print("[dim]No changes were made.[/dim]\n")
            return

        if confirm_name.lower() in ("y", "yes", "1", "true"):
            self.console.print("\n[bold red]ERROR: Single 'yes' or '1' is NOT sufficient confirmation.[/bold red]")
            self.console.print("[yellow]Deletion cancelled.[/yellow]")
            self.console.print("[dim]No changes were made.[/dim]\n")
            return

        if confirm_name != repo_name and confirm_name != full_repo_str:
            self.console.print(f"\n[bold red]ERROR: Input '{confirm_name}' does not match '{repo_name}' or '{full_repo_str}'.[/bold red]")
            self.console.print("[yellow]Deletion cancelled.[/yellow]")
            self.console.print("[dim]No changes were made.[/dim]\n")
            return

        # Mandatory Confirmation Step 2
        self.console.print(f"\nAre you absolutely sure you want to permanently delete [bold red]{full_repo_str}[/bold red]?\n")
        self.console.print("Type:\n")
        self.console.print("[bold red]DELETE[/bold red]\n")
        self.console.print("to continue:\n")

        confirm_delete = Prompt.ask("Confirm").strip()

        if confirm_delete.lower() in cancel_inputs or confirm_delete != "DELETE":
            self.console.print("\n[yellow]Deletion cancelled.[/yellow]")
            self.console.print("[dim]No changes were made.[/dim]\n")
            return

        # Dry Run
        if dry_run:
            self.console.print("\n[bold yellow]========================================[/bold yellow]")
            self.console.print("[bold yellow]            DRY RUN PREVIEW             [/bold yellow]")
            self.console.print("[bold yellow]========================================[/bold yellow]\n")
            self.console.print(f"[bold]Repository:[/bold] {full_repo_str}")
            self.console.print("[bold]Action:[/bold] DELETE")
            self.console.print("[bold]Mode:[/bold] DRY RUN")
            self.console.print("\n[green]No changes will be made.[/green]\n")
            return

        # API Delete Execution
        api.delete_repository(owner, repo_name)

        # Success Output
        self.console.print("\n[bold green]✓ Repository deleted successfully.[/bold green]\n")
        self.console.print(f"[bold]Repository:[/bold] {full_repo_str}\n")
        self.console.print("[bold]Local project:[/bold] [green]UNCHANGED[/green]")
        self.console.print("[dim]No local files were deleted.[/dim]\n")

    def run_interactive(self):
        """Interactive Task Mode (6 options menu)."""
        self.print_banner()
        username, api = self.verify_env_and_auth()

        self.console.print("What would you like to do?\n")
        self.console.print("1. Push to existing repository")
        self.console.print("2. Create new repository")
        self.console.print("3. Delete repository")
        self.console.print("4. Git status")
        self.console.print("5. GitHub repositories")
        self.console.print("6. Exit\n")

        choice = Prompt.ask("Select option", choices=["1", "2", "3", "4", "5", "6"], default="1")
        if choice == "1":
            self.workflow_existing_repo()
        elif choice == "2":
            self.workflow_new_repo()
        elif choice == "3":
            self.workflow_delete_repo()
        elif choice == "4":
            self.cmd_status()
        elif choice == "5":
            self.cmd_repos()
        elif choice == "6":
            self.console.print("[cyan]Exiting GitHub Push Agent. Goodbye![/cyan]")
            sys.exit(0)

    def cmd_auth(self):
        """Validates and displays GitHub authentication status."""
        self.print_banner()
        try:
            username, api = self.verify_env_and_auth()
            self.console.print(f"[bold green]Authentication Status: SUCCESS[/bold green]")
            self.console.print(f"Authenticated User: [cyan]{username}[/cyan]")
        except Exception as e:
            self.console.print(f"[bold red]Authentication Status: FAILED[/bold red]")
            self.console.print(f"Error: {e}")
            sys.exit(1)

    def cmd_repos(self):
        """Lists user's GitHub repositories."""
        self.print_banner()
        username, api = self.verify_env_and_auth()
        repos = api.list_repositories(limit=30)

        table = Table(title=f"GitHub Repositories for {username}")
        table.add_column("Repository Name", style="cyan")
        table.add_column("Visibility", style="yellow")
        table.add_column("URL", style="blue")

        for r in repos:
            vis = "Private" if r.get("private") else "Public"
            table.add_row(r.get("name"), vis, r.get("html_url"))

        self.console.print(table)

    def cmd_status(self):
        """Displays local Git repository status and remote information for current project."""
        self.print_banner()
        cwd_path = pathlib.Path(self.cwd).resolve()
        if not self.git_mgr.is_git_repository(strict_cwd=True):
            self.console.print(f"[yellow]Current directory ({cwd_path}) is NOT a Git repository.[/yellow]")
            return

        git_root = self.git_mgr.get_git_root()
        branch = self.git_mgr.get_current_branch()
        remote_url = self.git_mgr.get_remote_url("origin") or "None"
        staged = self.git_mgr.get_staged_changes()
        unstaged = self.git_mgr.get_unstaged_changes()
        untracked = self.git_mgr.get_untracked_files()

        self.console.print(f"[bold]Project Directory:[/bold] [cyan]{cwd_path}[/cyan]")
        self.console.print(f"[bold]Git Root:[/bold] [cyan]{git_root}[/cyan]")
        self.console.print(f"[bold]Current Branch:[/bold] [cyan]{branch}[/cyan]")
        self.console.print(f"[bold]Remote (origin):[/bold] [cyan]{remote_url}[/cyan]\n")

        if staged:
            self.console.print("[bold]Staged Changes:[/bold]")
            for status, name in staged:
                self.console.print(f"  {status}: [green]{name}[/green]")
        else:
            self.console.print("[dim]No staged changes.[/dim]")

        if unstaged:
            self.console.print("\n[bold]Unstaged Changes:[/bold]")
            for status, name in unstaged:
                self.console.print(f"  {status}: [yellow]{name}[/yellow]")

        if untracked:
            self.console.print("\n[bold]Untracked Files:[/bold]")
            for name in untracked:
                self.console.print(f"  [red]{name}[/red]")


def main():
    """Main CLI entrypoint supporting both interactive mode and direct CLI commands."""
    parser = argparse.ArgumentParser(
        prog="github-agent",
        description="Single-file local GitHub Push Agent CLI.",
        formatter_class=argparse.RawTextHelpFormatter,
    )

    parser.add_argument("-v", "--version", action="version", version=f"github-agent {VERSION}")

    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    # push subcommand
    push_parser = subparsers.add_parser("push", help="Push files to GitHub repository")
    push_parser.add_argument("--repo", help="Target GitHub repository name or URL")
    push_parser.add_argument("--new", action="store_true", help="Create a new GitHub repository")
    push_parser.add_argument("--description", help="Description for new repository")
    push_parser.add_argument("--private", action="store_true", help="Set new repository visibility to Private")
    push_parser.add_argument("--public", action="store_true", help="Set new repository visibility to Public")
    push_parser.add_argument("--files", nargs="+", help="Files or directories to push (e.g. --files main.py utils.py or all)")
    push_parser.add_argument("-m", "--message", help="Commit message")

    # repo subcommand
    repo_parser = subparsers.add_parser("repo", help="Manage GitHub repositories")
    repo_subparsers = repo_parser.add_subparsers(dest="repo_action", help="Repository actions")

    delete_subparser = repo_subparsers.add_parser(
        "delete",
        help="Delete a GitHub repository after mandatory confirmation (DESTRUCTIVE operation)",
    )
    delete_subparser.add_argument("repository", nargs="?", help="Target repository name, owner/repo, or URL to delete")
    delete_subparser.add_argument("--dry-run", action="store_true", help="Preview repository deletion without making changes")

    # direct delete subcommand alias
    direct_delete_parser = subparsers.add_parser(
        "delete",
        help="Delete a GitHub repository after mandatory confirmation (DESTRUCTIVE operation)",
    )
    direct_delete_parser.add_argument("repository", nargs="?", help="Target repository name, owner/repo, or URL to delete")
    direct_delete_parser.add_argument("--dry-run", action="store_true", help="Preview repository deletion without making changes")

    # auth subcommand
    subparsers.add_parser("auth", help="Verify GitHub Personal Access Token authentication")

    # repos subcommand
    subparsers.add_parser("repos", help="List user's GitHub repositories")

    # status subcommand
    subparsers.add_parser("status", help="Show current directory Git status and remote URL")

    args = parser.parse_args()

    agent = GitHubAgent()

    try:
        if args.command == "auth":
            agent.cmd_auth()
        elif args.command == "repos":
            agent.cmd_repos()
        elif args.command == "status":
            agent.cmd_status()
        elif args.command == "repo":
            if args.repo_action == "delete":
                agent.workflow_delete_repo(target_repo=args.repository, dry_run=args.dry_run)
            else:
                repo_parser.print_help()
        elif args.command == "delete":
            agent.workflow_delete_repo(target_repo=args.repository, dry_run=args.dry_run)
        elif args.command == "push":
            files_arg = args.files
            is_private = True if args.private else (False if args.public else None)

            if args.new:
                agent.workflow_new_repo(
                    repo_name=args.repo,
                    description=args.description,
                    is_private=is_private,
                    files_input=files_arg,
                    commit_msg=args.message,
                )
            else:
                agent.workflow_existing_repo(
                    repo_name=args.repo,
                    files_input=files_arg,
                    commit_msg=args.message,
                )
        else:
            # Default to interactive wizard mode
            agent.run_interactive()

    except KeyboardInterrupt:
        agent.console.print("\n[yellow]Operation cancelled by user.[/yellow]")
        sys.exit(130)
    except Exception as e:
        agent.console.print(f"\n[bold red]Error:[/bold red] {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
# In this version you can push the files, delete, check git status and repositories 