# Single-File Local GitHub Push Agent

A production-quality, deterministic GitHub automation CLI tool in Python. It handles all local Git operations and GitHub REST API interactions automatically without requiring manual typing of `git init`, `git add`, `git commit`, `git remote`, or `git push`.

> [!NOTE]
> **Architecture Guarantee**: This tool is **100% deterministic** and uses **ZERO AI or LLM models** (No OpenAI, LangChain, Gemini, etc.). The entire application logic resides inside **a single Python source file (`github_agent.py`)**.

---

## Features

- **Single Python File Architecture**: All CLI, API, Git, file validation, security, and workflow logic live inside `github_agent.py`.
- **Two Complete Workflows**:
  1. **Existing Repository**: Detects existing GitHub repos, validates files, initializes Git if needed, configures remotes, stages, commits, and pushes.
  2. **New Repository**: Creates an empty public or private GitHub repository via GitHub REST API and pushes selected files.
- **Selective File Staging**: Choose exact files (`main.py`), comma-separated paths (`main.py, utils.py`), relative directory trees (`src/`), or `all`. Never automatically uses `git add .` unless explicitly requested.
- **Secret Protection**: Scans selected files against sensitive patterns (`.env`, `*.pem`, `*.key`, `id_rsa`, `credentials.json`, `secrets.json`) and forces user confirmation before staging.
- **Gitignore Compliance**: Detects ignored files via `.gitignore` and requires explicit confirmation before force-adding.
- **Force-Push Protection**: Prevents accidental history overwrite on remote rejection. Provides interactive resolution options (Pull & Merge, Rebase, or Cancel).
- **Public Repo Warning**: Displays explicit warning and confirmation before creating public repositories.
- **Installable CLI**: Direct invocation via `github-agent` command after `pip install -e .`.

---

## Requirements

- **Python 3.11+**
- **Git CLI** installed and available in PATH
- **GitHub Personal Access Token (PAT)**

---

## Installation & Setup

### 1. Clone or Download Project
```bash
cd github-agent
```

### 2. Configure GitHub Token
Create a `.env` file in your project directory (or copy from `.env.example`):

```bash
cp .env.example .env
```

Add your GitHub Personal Access Token (`GITHUB_TOKEN`):
```env
GITHUB_TOKEN=ghp_your_personal_access_token_here
```

> **Token Permissions Needed:**
> - `repo` (Full control of private repositories & public repositories)

### 3. Install Package (Editable Mode)
```bash
pip install -e .
```

---

## Usage

### Interactive Wizard (Default)
Launch the agent from your project directory:

```bash
github-agent
```
or
```bash
python github_agent.py
```

#### Example Interactive Flow:
```
========================================
       GITHUB PUSH AGENT
========================================

✓ Checking Git installation...
✓ Checking GitHub authentication...
✓ Logged in as: octocat

What do you want to do?

1. Push files to an existing repository
2. Create a new repository and push files

Select: 2
Repository name: hand-tracking-ai
Repository description: Real-time hand tracking using OpenCV
Visibility:
1. Public
2. Private
Select: 2
✓ Repository will be PRIVATE

Which files do you want to push?
> main.py, utils.py, requirements.txt

✓ Validating files...
✓ Creating empty repository...
✓ Initializing Git...
✓ Configuring remote...
✓ Staging files...
✓ Creating commit...
✓ Pushing to GitHub...

========================================
          PUSH SUCCESSFUL
========================================
Repository: https://github.com/octocat/hand-tracking-ai
Branch: main
Commit: Initial commit
Files pushed:
- main.py
- utils.py
- requirements.txt
Status: SUCCESS
```

---

## Subcommands & Direct CLI Mode

### Verify Authentication
```bash
github-agent auth
```

### List Your GitHub Repositories
```bash
github-agent repos
```

### Check Local Git Status
```bash
github-agent status
```

### Direct CLI Push (Non-Interactive / Scripting)

**Push to Existing Repository:**
```bash
github-agent push --repo hand-tracking --files main.py requirements.txt README.md -m "Update core features"
```

**Create New Private Repository & Push:**
```bash
github-agent push \
  --new \
  --repo hand-tracking-ai \
  --description "Real-time hand tracking" \
  --private \
  --files main.py utils.py requirements.txt
```

---

## Testing

Run unit tests with Python's built-in `unittest` module:

```bash
python -m unittest discover -s tests
```

Tests use mocked HTTP requests and subprocesses so no actual GitHub repositories are created or modified during test runs.

---

## Security Guidelines

- **Never Commit `.env` Files**: `.env` is listed in `.gitignore` by default and flagged by the secret protection engine if accidentally selected.
- **PAT Security**: Keep your GitHub Personal Access Token confidential and never commit it to source control.
