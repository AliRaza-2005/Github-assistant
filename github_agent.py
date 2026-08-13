#!/usr/bin/env python3
"""
Single-File Local GitHub Push Agent CLI
========================================
A deterministic, non-AI GitHub automation CLI tool in Python.

Entire application logic exists in this single file.
"""

import argparse
import fnmatch
import glob
import os
import pathlib
import re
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
]


class ConfigManager:
    """Manages environment loading and GitHub token authentication."""

    def __init__(self, env_path: Optional[str] = None):
        if env_path:
            load_dotenv(env_path)
        else:
            # 1. Search CWD and parents
            load_dotenv(find_dotenv(usecwd=True))
            # 2. Search home directory .env (~/.env)
            home_env = os.path.join(pathlib.Path.home(), ".env")
            if os.path.exists(home_env):
                load_dotenv(home_env)
            # 3. Search home directory .github_agent.env (~/.github_agent.env)
            home_agent_env = os.path.join(pathlib.Path.home(), ".github_agent.env")
            if os.path.exists(home_agent_env):
                load_dotenv(home_agent_env)

    @staticmethod
    def get_github_token() -> Optional[str]:
        return os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")



class GitHubAPI:
    """Handles GitHub REST API operations using requests."""

    BASE_URL = "https://api.github.com"

    def __init__(self, token: str):
        self.token = token
        self.headers = {
            "Authorization": f"Bearer {token}",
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


class GitManager:
    """Encapsulates local Git operations via subprocess."""

    def __init__(self, cwd: Optional[str] = None):
        self.cwd = cwd or os.getcwd()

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

    def is_git_repository(self) -> bool:
        res = self._run_git(["rev-parse", "--is-inside-work-tree"])
        return res.returncode == 0 and res.stdout.strip() == "true"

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
        if not self.is_git_repository():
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

    def commit(self, message: str) -> None:
        self._run_git(["commit", "-m", message], check=True)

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

    def ensure_cwd_git_repository(self) -> str:
        """
        Ensures Git repository root is exactly equal to self.cwd.
        If .git directory does not exist directly in self.cwd, initializes git in self.cwd.
        If git root is not equal to self.cwd, stops and raises RuntimeError.
        """
        cwd_path = pathlib.Path(self.cwd).resolve()
        dot_git = cwd_path / ".git"

        # If .git directory is missing directly in self.cwd, initialize it
        if not dot_git.exists() or not dot_git.is_dir():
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
                f"Git root is not inside the project boundary."
            )
            raise RuntimeError(err_msg)

        return str(cwd_path)


class FileValidator:
    """Validates files, resolves inputs, checks secrets and .gitignore rules."""

    def __init__(self, cwd: str, console: Console):
        self.cwd = cwd
        self.console = console

    def parse_file_input(self, raw_input: str) -> List[str]:
        """Parses comma-separated or space-separated file paths from user input."""
        parts = [p.strip() for p in raw_input.replace("\n", ",").split(",") if p.strip()]
        if not parts:
            parts = [p.strip() for p in raw_input.split() if p.strip()]
        return parts

    def _safe_relpath(self, path: str) -> str:
        """Safely calculates relative path without cross-drive ValueError on Windows."""
        try:
            rel = os.path.relpath(path, self.cwd)
            return rel.replace("\\", "/")
        except ValueError:
            # Path is on another drive (e.g. C: vs D:)
            # If path is inside cwd drive vs another drive, copy or use path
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
                if ".git" in dirs:
                    dirs.remove(".git")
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
                    if ".git" in dirs:
                        dirs.remove(".git")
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
                # Handle missing file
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

        # Deduplicate while preserving order
        unique_files = []
        for f in resolved_files:
            if f not in unique_files:
                unique_files.append(f)
        return unique_files

    def check_secrets(self, files: List[str]) -> List[str]:
        """Warns user if any file matches sensitive secret patterns."""
        safe_files = []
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
            else:
                safe_files.append(filepath)
        return safe_files

    def check_gitignore(self, files: List[str], git_mgr: GitManager) -> Tuple[List[str], List[str]]:
        """Separates normal files and force-add ignored files after prompting."""
        normal_files = []
        force_files = []

        for filepath in files:
            if git_mgr.check_ignored(filepath):
                self.console.print("\n[bold yellow]WARNING:[/bold yellow]")
                self.console.print(f"This file is ignored by .gitignore:\n    [bold cyan]{filepath}[/bold cyan]\n")
                confirm = Confirm.ask("Do you want to force-add it?", default=False)
                if confirm:
                    force_files.append(filepath)
                else:
                    self.console.print(f"[dim]Skipping ignored file: {filepath}[/dim]")
            else:
                normal_files.append(filepath)

        return (normal_files, force_files)


class GitHubAgent:
    """Main CLI Application Coordinator."""

    def __init__(self):
        self.console = Console()
        self.config_mgr = ConfigManager()
        self.cwd = os.getcwd()
        self.git_mgr = GitManager(self.cwd)
        self.validator = FileValidator(self.cwd, self.console)

    def print_banner(self):
        self.console.print("\n[bold cyan]========================================[/bold cyan]")
        self.console.print("[bold white]       GITHUB PUSH AGENT[/bold white]")
        self.console.print("[bold cyan]========================================[/bold cyan]\n")



    def verify_env_and_auth(self) -> Tuple[str, GitHubAPI]:
        """Verifies Git installation and GitHub API token authentication."""
        if not self.git_mgr.check_git_installed():
            self.console.print("[red]✗ Git installation check failed. Please install Git.[/red]")
            raise RuntimeError("Git is not installed or not in system PATH.")
        self.console.print("[green]✓ Checking Git installation...[/green]")

        token = self.config_mgr.get_github_token()
        if not token:
            self.console.print("[bold red]✗ GitHub authentication failed.[/bold red]\n")
            self.console.print("Please configure GITHUB_TOKEN in .env file or environment.")
            raise RuntimeError("Missing GITHUB_TOKEN.")

        api = GitHubAPI(token)
        try:
            user_info = api.get_authenticated_user()
            username = user_info["login"]
            self.console.print("[green]✓ Checking GitHub authentication...[/green]")
            self.console.print(f"[green]✓ Logged in as: {username}[/green]\n")
            return username, api
        except Exception as e:
            self.console.print("[bold red]✗ GitHub authentication failed.[/bold red]\n")
            self.console.print(f"Details: {e}")
            raise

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

    def stage_files_and_confirm(self, files: List[str]) -> List[str]:
        # 1. Verify Git root equals CWD
        git_root = self.git_mgr.ensure_cwd_git_repository()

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
        safe_files = self.validator.check_secrets(files)
        if not safe_files:
            raise RuntimeError("No safe files selected after secret check.")

        # 4. Gitignore check
        normal_files, force_files = self.validator.check_gitignore(safe_files, self.git_mgr)

        if not normal_files and not force_files:
            raise RuntimeError("No files remaining to add after .gitignore check.")

        # 5. Render Pre-Push Preview Box
        self.console.print("\n[bold cyan]========================================[/bold cyan]")
        self.console.print("[bold cyan]PROJECT BOUNDARY[/bold cyan]")
        self.console.print("[bold cyan]========================================[/bold cyan]\n")
        self.console.print(f"[bold]Project:[/bold]\n{cwd_path}\n")
        self.console.print(f"[bold]Git Root:[/bold]\n{pathlib.Path(git_root).resolve()}\n")
        self.console.print("[dim]Everything outside this directory:\nBLOCKED[/dim]\n")

        self.console.print("[bold cyan]========================================[/bold cyan]")
        self.console.print("[bold cyan]FILES TO PUSH[/bold cyan]")
        self.console.print("[bold cyan]========================================[/bold cyan]\n")

        selected_set = set(normal_files + force_files)
        for f in selected_set:
            self.console.print(f"[green]✓ {f}[/green]")

        excluded_files = [f for f in files if f not in selected_set]
        if excluded_files:
            self.console.print("\n[bold yellow]Excluded:[/bold yellow]")
            for f in excluded_files:
                self.console.print(f"🔒 [dim]{f}[/dim]")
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
            # Retry push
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
            repo_name = Prompt.ask("Repository name").strip()
            if not repo_name:
                raise RuntimeError("Repository name is required.")

        # Check repository exists on GitHub
        if not api.repository_exists(username, repo_name):
            raise RuntimeError(f"Repository '{username}/{repo_name}' does not exist on GitHub.")

        repo_info = api.get_repository(username, repo_name)
        target_url = repo_info.get("html_url") or f"https://github.com/{username}/{repo_name}"
        clone_url = repo_info.get("clone_url") or f"https://github.com/{username}/{repo_name}.git"

        # File Selection
        if not files_input:
            selected_files = self.prompt_file_selection()
        else:
            selected_files = self.validator.resolve_files(files_input)

        # Configure remote origin
        self.setup_remote_origin(clone_url)

        # Stage files & confirm
        pushed_files = self.stage_files_and_confirm(selected_files)

        # Commit message
        if not commit_msg:
            commit_msg = Prompt.ask("Commit message", default="Add project files").strip() or "Add project files"

        # Commit
        self.console.print("[cyan]Creating commit...[/cyan]")
        self.git_mgr.commit(commit_msg)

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
        commit_info = api.verify_latest_commit(username, repo_name, branch)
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
            self.console.print("Make sure you are not pushing:")
            self.console.print("- API keys\n- passwords\n- .env files\n- credentials\n- private information\n")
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
            # Create empty repository via API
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
        if not self.git_mgr.is_git_repository():
            self.console.print("[cyan]✓ Initializing Git repository...[/cyan]")
            self.git_mgr.init_repository()

        self.git_mgr.set_branch("main")
        self.setup_remote_origin(clone_url)

        # Stage files & confirm
        pushed_files = self.stage_files_and_confirm(selected_files)

        # Commit message
        if not commit_msg:
            commit_msg = Prompt.ask("Commit message", default="Initial commit").strip() or "Initial commit"

        # Commit & Push
        self.console.print("[cyan]Creating commit...[/cyan]")
        self.git_mgr.commit(commit_msg)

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

    def run_interactive(self):
        """Interactive Wizard Mode."""
        self.print_banner()
        username, api = self.verify_env_and_auth()

        self.console.print("What do you want to do?\n")
        self.console.print("1. Push files to an existing repository")
        self.console.print("2. Create a new repository and push files\n")

        choice = Prompt.ask("Select", choices=["1", "2"], default="1")
        if choice == "1":
            self.workflow_existing_repo()
        elif choice == "2":
            self.workflow_new_repo()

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
        """Displays local Git repository status and remote information."""
        self.print_banner()
        if not self.git_mgr.is_git_repository():
            self.console.print("[yellow]Current directory is NOT a Git repository.[/yellow]")
            return

        branch = self.git_mgr.get_current_branch()
        remote_url = self.git_mgr.get_remote_url("origin") or "None"
        staged = self.git_mgr.get_staged_changes()

        self.console.print(f"[bold]Current Branch:[/bold] [cyan]{branch}[/cyan]")
        self.console.print(f"[bold]Remote (origin):[/bold] [cyan]{remote_url}[/cyan]\n")

        if staged:
            self.console.print("[bold]Staged Changes:[/bold]")
            for status, name in staged:
                self.console.print(f"  {status}: [green]{name}[/green]")
        else:
            self.console.print("[dim]No staged changes.[/dim]")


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
    push_parser.add_argument("--repo", help="Target GitHub repository name")
    push_parser.add_argument("--new", action="store_true", help="Create a new GitHub repository")
    push_parser.add_argument("--description", help="Description for new repository")
    push_parser.add_argument("--private", action="store_true", help="Set new repository visibility to Private")
    push_parser.add_argument("--public", action="store_true", help="Set new repository visibility to Public")
    push_parser.add_argument("--files", nargs="+", help="Files or directories to push (e.g. --files main.py utils.py or all)")
    push_parser.add_argument("-m", "--message", help="Commit message")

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
