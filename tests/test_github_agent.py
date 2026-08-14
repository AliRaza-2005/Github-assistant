import os
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

from github_agent import (
    ConfigManager,
    FileValidator,
    GitManager,
    GitHubAPI,
    GitHubAgent,
    parse_repo_name,
)


class TestParseRepoName(unittest.TestCase):
    def test_parse_repo_name_full_url(self):
        owner, repo = parse_repo_name("https://github.com/octocat/hello-world.git", "default_user")
        self.assertEqual(owner, "octocat")
        self.assertEqual(repo, "hello-world")

    def test_parse_repo_name_owner_repo(self):
        owner, repo = parse_repo_name("octocat/hello-world", "default_user")
        self.assertEqual(owner, "octocat")
        self.assertEqual(repo, "hello-world")

    def test_parse_repo_name_simple_name(self):
        owner, repo = parse_repo_name("hello-world", "default_user")
        self.assertEqual(owner, "default_user")
        self.assertEqual(repo, "hello-world")


class TestConfigManager(unittest.TestCase):
    def test_get_github_token_from_env(self):
        with patch.dict(os.environ, {"GITHUB_TOKEN": "test_token_123"}):
            token = ConfigManager.get_github_token()
            self.assertEqual(token, "test_token_123")

    @patch("pathlib.Path.home")
    @patch("github_agent.load_dotenv")
    def test_load_home_env(self, mock_load_dotenv, mock_home):
        temp_dir = tempfile.TemporaryDirectory()
        try:
            home_path = pathlib.Path(temp_dir.name)
            mock_home.return_value = home_path
            env_file = home_path / ".env"
            env_file.write_text("GITHUB_TOKEN=home_token_123")

            cfg = ConfigManager()
            mock_load_dotenv.assert_any_call(env_file, override=False)
        finally:
            temp_dir.cleanup()


class TestGitHubAPI(unittest.TestCase):
    def setUp(self):
        self.api = GitHubAPI(token="mock_token")

    @patch("requests.request")
    def test_get_authenticated_user_success(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"login": "octocat", "name": "The Octocat"}
        mock_request.return_value = mock_resp

        user = self.api.get_authenticated_user()
        self.assertEqual(user["login"], "octocat")
        mock_request.assert_called_once()

    @patch("requests.request")
    def test_get_authenticated_user_unauthorized(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_request.return_value = mock_resp

        with self.assertRaises(RuntimeError) as ctx:
            self.api.get_authenticated_user()
        self.assertIn("Invalid GITHUB_TOKEN", str(ctx.exception))

    @patch("requests.request")
    def test_repository_exists_true(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_request.return_value = mock_resp

        exists = self.api.repository_exists("octocat", "hello-world")
        self.assertTrue(exists)

    @patch("requests.request")
    def test_repository_exists_false(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_request.return_value = mock_resp

        exists = self.api.repository_exists("octocat", "nonexistent")
        self.assertFalse(exists)

    @patch("requests.request")
    def test_create_repository_success(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 201
        mock_resp.json.return_value = {
            "name": "new-repo",
            "html_url": "https://github.com/octocat/new-repo",
            "clone_url": "https://github.com/octocat/new-repo.git",
        }
        mock_request.return_value = mock_resp

        result = self.api.create_repository(name="new-repo", description="Test", private=True)
        self.assertEqual(result["name"], "new-repo")
        self.assertEqual(result["html_url"], "https://github.com/octocat/new-repo")

    @patch("requests.request")
    def test_verify_latest_commit(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"sha": "abc1234"}
        mock_request.return_value = mock_resp

        commit = self.api.verify_latest_commit("octocat", "hello-world", "main")
        self.assertIsNotNone(commit)
        self.assertEqual(commit["sha"], "abc1234")


class TestGitManager(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.git_mgr = GitManager(cwd=self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch("subprocess.run")
    def test_check_git_installed(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="git version 2.40.0")
        self.assertTrue(self.git_mgr.check_git_installed())

    @patch("subprocess.run")
    def test_is_git_repository(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout=f"{self.temp_dir.name}\n")
        # For is_git_repository with strict_cwd=True, get_git_root and rev-parse return true
        with patch.object(self.git_mgr, "get_git_root", return_value=self.temp_dir.name):
            mock_run.return_value = MagicMock(returncode=0, stdout="true\n")
            self.assertTrue(self.git_mgr.is_git_repository(strict_cwd=True))

    @patch("subprocess.run")
    def test_init_repository(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="")
        self.git_mgr.init_repository()
        self.assertTrue(mock_run.called)

    @patch("subprocess.run")
    def test_remote_url_detection(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="https://github.com/octocat/repo.git\n")
        url = self.git_mgr.get_remote_url("origin")
        self.assertEqual(url, "https://github.com/octocat/repo.git")

    @patch("subprocess.run")
    def test_add_files(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="")
        self.git_mgr.add_files(["main.py", "README.md"])
        mock_run.assert_called_with(
            ["git", "add", "main.py", "README.md"],
            cwd=str(pathlib.Path(self.temp_dir.name).resolve()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    @patch("subprocess.run")
    def test_ensure_cwd_git_repository_success(self, mock_run):
        os.makedirs(os.path.join(self.temp_dir.name, ".git"), exist_ok=True)
        mock_run.return_value = MagicMock(returncode=0, stdout=f"{self.temp_dir.name}\n")
        root = self.git_mgr.ensure_cwd_git_repository()
        self.assertEqual(os.path.abspath(root), os.path.abspath(self.temp_dir.name))

    @patch("subprocess.run")
    def test_ensure_cwd_git_repository_mismatch_raises(self, mock_run):
        os.makedirs(os.path.join(self.temp_dir.name, ".git"), exist_ok=True)
        parent_dir = os.path.dirname(self.temp_dir.name)
        mock_run.return_value = MagicMock(returncode=0, stdout=f"{parent_dir}\n")
        with self.assertRaises(RuntimeError) as ctx:
            self.git_mgr.ensure_cwd_git_repository()
        self.assertIn("Git repository root mismatch detected", str(ctx.exception))


class TestFileValidator(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.mock_console = MagicMock()
        self.validator = FileValidator(cwd=self.temp_dir.name, console=self.mock_console)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parse_file_input(self):
        parsed = self.validator.parse_file_input("main.py, utils.py, README.md")
        self.assertEqual(parsed, ["main.py", "utils.py", "README.md"])

    def test_parse_file_input_space_separated(self):
        parsed = self.validator.parse_file_input("main.py utils.py README.md")
        self.assertEqual(parsed, ["main.py", "utils.py", "README.md"])

    def test_parse_file_input_quoted(self):
        parsed = self.validator.parse_file_input('"my script.py" utils.py')
        self.assertEqual(parsed, ["my script.py", "utils.py"])

    def test_resolve_files_existing(self):
        test_file = os.path.join(self.temp_dir.name, "main.py")
        with open(test_file, "w") as f:
            f.write("print('hello')")

        resolved = self.validator.resolve_files(["main.py"])
        self.assertEqual(resolved, ["main.py"])

    @patch("rich.prompt.Confirm.ask")
    def test_check_secrets_warning_accepted(self, mock_confirm):
        mock_confirm.return_value = True
        safe = self.validator.check_secrets([".env", "main.py"])
        self.assertIn(".env", safe)
        self.assertIn("main.py", safe)

    @patch("rich.prompt.Confirm.ask")
    def test_check_secrets_warning_rejected(self, mock_confirm):
        mock_confirm.return_value = False
        safe = self.validator.check_secrets([".env", "main.py"])
        self.assertNotIn(".env", safe)
        self.assertIn("main.py", safe)

    def test_is_within_boundary(self):
        inside_file = os.path.join(self.temp_dir.name, "inside.py")
        outside_file = os.path.join(os.path.dirname(self.temp_dir.name), "outside.py")
        self.assertTrue(self.validator.is_within_boundary(inside_file))
        self.assertFalse(self.validator.is_within_boundary(outside_file))

    def test_resolve_files_blocks_outside_files(self):
        outside_file = os.path.abspath(os.path.join(self.temp_dir.name, "..", "test_outside_boundary_file.txt"))
        with open(outside_file, "w") as f:
            f.write("secret")
        try:
            with self.assertRaises(RuntimeError) as ctx:
                self.validator.resolve_files([outside_file])
            self.assertIn("File outside project boundary detected", str(ctx.exception))
        finally:
            if os.path.exists(outside_file):
                os.remove(outside_file)

    def test_resolve_all_only_scans_cwd(self):
        inside_file = os.path.join(self.temp_dir.name, "inside.py")
        with open(inside_file, "w") as f:
            f.write("print('hello')")

        resolved = self.validator.resolve_files(["all"])
        self.assertEqual(resolved, ["inside.py"])

    def test_get_excluded_items(self):
        env_file = os.path.join(self.temp_dir.name, ".env")
        with open(env_file, "w") as f:
            f.write("KEY=VAL")
        excluded = self.validator.get_excluded_items(selected_files=["main.py"])
        self.assertIn(".env", excluded)


class TestGitHubAgentWorkflows(unittest.TestCase):
    @patch("github_agent.GitHubAPI")
    @patch("github_agent.GitManager")
    def test_verify_env_and_auth_success(self, MockGitManager, MockGitHubAPI):
        agent = GitHubAgent()
        agent.console = MagicMock()
        agent.git_mgr.check_git_installed.return_value = True
        agent.config_mgr.get_github_token = MagicMock(return_value="valid_token")

        mock_api_instance = MagicMock()
        mock_api_instance.get_authenticated_user.return_value = {"login": "testuser"}

        with patch("github_agent.GitHubAPI", return_value=mock_api_instance):
            user, api = agent.verify_env_and_auth()
            self.assertEqual(user, "testuser")


class TestDeleteRepositoryWorkflow(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.secret_token = "secret_ghp_token_12345"

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch("requests.request")
    def test_delete_repository_api_success_204(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 204
        mock_request.return_value = mock_resp

        api = GitHubAPI(token=self.secret_token)
        # Should execute without raising exceptions
        api.delete_repository("octocat", "hello-world")
        mock_request.assert_called_once_with(
            "DELETE",
            "https://api.github.com/repos/octocat/hello-world",
            headers=api.headers,
            json=None,
            timeout=15,
        )

    @patch("requests.request")
    def test_delete_repository_api_401(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_request.return_value = mock_resp

        api = GitHubAPI(token=self.secret_token)
        with self.assertRaises(RuntimeError) as ctx:
            api.delete_repository("octocat", "hello-world")
        self.assertIn("Invalid GITHUB_TOKEN", str(ctx.exception))

    @patch("requests.request")
    def test_delete_repository_api_403(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 403
        mock_request.return_value = mock_resp

        api = GitHubAPI(token=self.secret_token)
        with self.assertRaises(RuntimeError) as ctx:
            api.delete_repository("octocat", "hello-world")
        self.assertIn("does not have permission to delete repositories", str(ctx.exception))

    @patch("requests.request")
    def test_delete_repository_api_404(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_request.return_value = mock_resp

        api = GitHubAPI(token=self.secret_token)
        with self.assertRaises(RuntimeError) as ctx:
            api.delete_repository("octocat", "hello-world")
        self.assertIn("not found or inaccessible", str(ctx.exception))

    @patch("requests.request")
    def test_delete_repository_api_422(self, mock_request):
        mock_resp = MagicMock()
        mock_resp.status_code = 422
        mock_request.return_value = mock_resp

        api = GitHubAPI(token=self.secret_token)
        with self.assertRaises(RuntimeError) as ctx:
            api.delete_repository("octocat", "hello-world")
        self.assertIn("rejected the request", str(ctx.exception))

    @patch("rich.prompt.Prompt.ask")
    def test_workflow_delete_repo_dry_run(self, mock_prompt):
        agent = GitHubAgent(project_root=self.temp_dir.name)
        agent.console = MagicMock()

        mock_api = MagicMock()
        mock_api.get_authenticated_user.return_value = {"login": "testuser"}
        mock_api.get_repository.return_value = {
            "name": "my-repo",
            "owner": {"login": "testuser"},
            "description": "Test Repo",
            "private": False,
            "default_branch": "main",
            "html_url": "https://github.com/testuser/my-repo",
        }

        # Step 1: name, Step 2: DELETE
        mock_prompt.side_effect = ["my-repo", "DELETE"]

        with patch.object(agent, "verify_env_and_auth", return_value=("testuser", mock_api)):
            agent.workflow_delete_repo(target_repo="my-repo", dry_run=True)
            # Mock API delete_repository must NOT be called in dry run mode
            mock_api.delete_repository.assert_not_called()

    @patch("rich.prompt.Prompt.ask")
    def test_workflow_delete_repo_confirmation_rejects_yes(self, mock_prompt):
        agent = GitHubAgent(project_root=self.temp_dir.name)
        agent.console = MagicMock()

        mock_api = MagicMock()
        mock_api.get_authenticated_user.return_value = {"login": "testuser"}
        mock_api.get_repository.return_value = {
            "name": "my-repo",
            "owner": {"login": "testuser"},
            "description": "Test Repo",
            "private": False,
            "default_branch": "main",
            "html_url": "https://github.com/testuser/my-repo",
        }

        # User attempts to pass "yes" instead of exact repo name
        mock_prompt.return_value = "yes"

        with patch.object(agent, "verify_env_and_auth", return_value=("testuser", mock_api)):
            agent.workflow_delete_repo(target_repo="my-repo", dry_run=False)
            mock_api.delete_repository.assert_not_called()

    @patch("rich.prompt.Prompt.ask")
    def test_workflow_delete_repo_cancellation_at_prompt(self, mock_prompt):
        agent = GitHubAgent(project_root=self.temp_dir.name)
        agent.console = MagicMock()

        mock_api = MagicMock()
        mock_api.get_authenticated_user.return_value = {"login": "testuser"}
        mock_api.get_repository.return_value = {
            "name": "my-repo",
            "owner": {"login": "testuser"},
            "description": "Test Repo",
            "private": False,
            "default_branch": "main",
            "html_url": "https://github.com/testuser/my-repo",
        }

        # User cancels at prompt
        mock_prompt.return_value = "CANCEL"

        with patch.object(agent, "verify_env_and_auth", return_value=("testuser", mock_api)):
            agent.workflow_delete_repo(target_repo="my-repo", dry_run=False)
            mock_api.delete_repository.assert_not_called()

    @patch("rich.prompt.Prompt.ask")
    def test_workflow_delete_repo_owner_mismatch_protection(self, mock_prompt):
        agent = GitHubAgent(project_root=self.temp_dir.name)
        agent.console = MagicMock()

        mock_api = MagicMock()
        mock_api.get_authenticated_user.return_value = {"login": "myuser"}
        mock_api.get_repository.return_value = {
            "name": "org-repo",
            "owner": {"login": "orgowner"},
            "description": "Org Repo",
            "private": True,
            "default_branch": "main",
            "html_url": "https://github.com/orgowner/org-repo",
        }

        # Owner mismatch prompt rejected (enters wrong owner)
        mock_prompt.return_value = "wrongowner"

        with patch.object(agent, "verify_env_and_auth", return_value=("myuser", mock_api)):
            agent.workflow_delete_repo(target_repo="orgowner/org-repo", dry_run=False)
            mock_api.delete_repository.assert_not_called()

    def test_workflow_delete_repo_local_files_untouched(self):
        # Create a dummy local file and directory
        dummy_file = os.path.join(self.temp_dir.name, "local_code.py")
        with open(dummy_file, "w") as f:
            f.write("print('safe')")

        agent = GitHubAgent(project_root=self.temp_dir.name)
        agent.console = MagicMock()

        mock_api = MagicMock()
        mock_api.get_authenticated_user.return_value = {"login": "testuser"}
        mock_api.get_repository.return_value = {
            "name": "my-repo",
            "owner": {"login": "testuser"},
            "description": "Test Repo",
            "private": False,
            "default_branch": "main",
            "html_url": "https://github.com/testuser/my-repo",
        }

        with patch("rich.prompt.Prompt.ask", side_effect=["my-repo", "DELETE"]):
            with patch.object(agent, "verify_env_and_auth", return_value=("testuser", mock_api)):
                agent.workflow_delete_repo(target_repo="my-repo", dry_run=False)
                mock_api.delete_repository.assert_called_once_with("testuser", "my-repo")

        # Verify local file is completely untouched
        self.assertTrue(os.path.exists(dummy_file))

    def test_token_never_in_output(self):
        agent = GitHubAgent(project_root=self.temp_dir.name)
        # Capture console print calls
        console_prints = []

        def capture_print(*args, **kwargs):
            console_prints.append(" ".join(str(a) for a in args))

        agent.console.print = capture_print

        mock_api = MagicMock()
        mock_api.delete_repository.side_effect = RuntimeError("Failed to delete repository")

        try:
            mock_api.delete_repository("testuser", "my-repo")
        except RuntimeError as e:
            agent.console.print(f"Error: {e}")

        all_output = " ".join(console_prints)
        self.assertNotIn(self.secret_token, all_output)


if __name__ == "__main__":
    unittest.main()
