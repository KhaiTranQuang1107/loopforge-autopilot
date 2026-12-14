"""Autonomous Epic-to-Delivery Engine built on top of LoopForge.

Implements all 4 core autonomous software engineering mechanisms:
  1. Epic Decomposer         : Surveys repo & decomposes goal into an ordered Task DAG
  2. Hard Verification Gate  : Enforces deterministic build/test scripts in every LOOP run
  3. Auto-Advance & Review   : Zero-touch sequential task dispatcher + circuit breaker
  4. Project Memory & Q&A    : Syncs docs/AI_PROJECT_MEMORY.md + grounded codebase Q&A chat
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from delivery_manager import (
    GOOGLE_APPS_SCRIPT_TEMPLATE,
    create_initialized_github_repo,
    create_project_deliverable_bundle,
    deliver_files_to_gdrive,
    deliver_to_github,
    list_user_github_repos,
    test_gdrive_connection,
    test_github_connection,
)
from loop_templates import ensure_autopilot_workflow
from loopforge_client import LoopForgeAPIError, LoopForgeClient
from skills_manager import (
    SkillSyncManager,
    build_reference_context_and_dirs,
    inspect_reference_paths,
    parse_reference_paths,
)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _find_cli_binary(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    home_bin = Path.home() / ".local" / "bin" / name
    if home_bin.exists():
        return str(home_bin)
    return None


def extract_json_object(raw: str) -> Dict[str, Any]:
    """Robustly extract a JSON object from LLM text or fenced markdown output."""
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1))
        except json.JSONDecodeError:
            pass
    first = text.find("{")
    last = text.rfind("}")
    if first != -1 and last != -1 and last > first:
        candidate = text[first : last + 1]
        return json.loads(candidate)
    raise ValueError("Không trích xuất được JSON hợp lệ từ phản hồi của AI.")


class AutopilotEngine:
    """Persistent multi-epic autonomous orchestrator coupled to LoopForge."""

    def __init__(
        self,
        data_dir: Path,
        loopforge_url: str = "http://127.0.0.1:8090",
        poll_interval_sec: float = 8.0,
        llm_runner: Optional[Callable[[str, Optional[Path], str], str]] = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.repos_dir = self.data_dir / "repos"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.repos_dir.mkdir(parents=True, exist_ok=True)

        self.db_path = self.data_dir / "autopilot.db"
        self._db_lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

        self.client = LoopForgeClient(loopforge_url, cookie_file=self.data_dir / "loopforge_cookies.txt")
        self.skills_mgr = SkillSyncManager()
        self.poll_interval_sec = poll_interval_sec
        self._custom_llm_runner = llm_runner
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None

        self._init_schema()
        self._restore_saved_auth()
        try:
            self.skills_mgr.sync_cross_os_skills(pull_cloud=False, loopforge_client=self.client)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Database Schema & Helpers
    # ------------------------------------------------------------------
    def _init_schema(self) -> None:
        with self._db_lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS epics (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    goal_prompt TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    project_name TEXT NOT NULL DEFAULT '',
                    repo_id TEXT NOT NULL DEFAULT '',
                    repo_name TEXT NOT NULL DEFAULT '',
                    repo_url TEXT NOT NULL DEFAULT '',
                    target_branch TEXT NOT NULL DEFAULT 'main',
                    workflow_id TEXT NOT NULL DEFAULT '',
                    verify_cmd TEXT NOT NULL DEFAULT '',
                    cli_engine TEXT NOT NULL DEFAULT 'auto',
                    status TEXT NOT NULL DEFAULT 'surveying',
                    architecture_summary TEXT NOT NULL DEFAULT '',
                    final_report TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    ref_paths_json TEXT NOT NULL DEFAULT '[]',
                    selected_skills_json TEXT NOT NULL DEFAULT '[]',
                    auto_push_github INTEGER NOT NULL DEFAULT 1,
                    github_target_repo TEXT NOT NULL DEFAULT '',
                    github_private INTEGER NOT NULL DEFAULT 1,
                    auto_upload_gdrive INTEGER NOT NULL DEFAULT 1,
                    github_delivery_url TEXT NOT NULL DEFAULT '',
                    gdrive_delivery_url TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS epic_tasks (
                    id TEXT PRIMARY KEY,
                    epic_id TEXT NOT NULL,
                    seq_num INTEGER NOT NULL,
                    depends_on_json TEXT NOT NULL DEFAULT '[]',
                    title TEXT NOT NULL,
                    specification TEXT NOT NULL,
                    acceptance_criteria TEXT NOT NULL DEFAULT '',
                    verify_cmd TEXT NOT NULL DEFAULT '',
                    issue_id TEXT NOT NULL DEFAULT '',
                    run_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 2,
                    node_summary TEXT NOT NULL DEFAULT '',
                    result_summary TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL DEFAULT '',
                    finished_at TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(epic_id) REFERENCES epics(id)
                );

                CREATE TABLE IF NOT EXISTS epic_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    epic_id TEXT NOT NULL,
                    level TEXT NOT NULL DEFAULT 'info',
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS qa_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    epic_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            # Non-destructive column migration for existing autopilot.db instances
            existing_cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(epics)").fetchall()
            }
            migrations = [
                ("ref_paths_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("selected_skills_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("auto_push_github", "INTEGER NOT NULL DEFAULT 1"),
                ("github_target_repo", "TEXT NOT NULL DEFAULT ''"),
                ("github_private", "INTEGER NOT NULL DEFAULT 1"),
                ("auto_upload_gdrive", "INTEGER NOT NULL DEFAULT 1"),
                ("github_delivery_url", "TEXT NOT NULL DEFAULT ''"),
                ("gdrive_delivery_url", "TEXT NOT NULL DEFAULT ''"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE epics ADD COLUMN {col_name} {col_def}")
            self._conn.commit()

    def _get_setting(self, key: str, default: str = "") -> str:
        with self._db_lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def _set_setting(self, key: str, value: str) -> None:
        with self._db_lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self._conn.commit()

    def _restore_saved_auth(self) -> None:
        base_url = self._get_setting("loopforge_url", self.client.base_url)
        mode = self._get_setting("auth_mode", "")
        if mode == "token":
            tok = self._get_setting("auth_token", "")
            if tok:
                self.client.configure_token(base_url, tok)
        elif mode == "password":
            login = self._get_setting("auth_login", "")
            pwd = self._get_setting("auth_password", "")
            if login and pwd:
                self.client.base_url = base_url.rstrip("/")
                self.client._rebuild_opener()
                self.client._login = login
                self.client._password = pwd
                # Reuse persisted session cookie first to avoid hitting /api/auth/password rate limit!
                st = self.client.auth_status()
                if not st.get("authenticated"):
                    try:
                        self.client.configure_password(base_url, login, pwd)
                    except Exception:
                        pass

    def configure_auth(
        self,
        base_url: str,
        mode: str,
        token: str = "",
        login: str = "",
        password: str = "",
    ) -> Dict[str, Any]:
        clean_url = (base_url or "http://127.0.0.1:8090").rstrip("/")
        if mode == "token":
            self.client.configure_token(clean_url, token)
            status = self.client.auth_status()
            if not status.get("authenticated"):
                raise LoopForgeAPIError(401, status.get("error") or "Token không hợp lệ", "/api/projects")
            self._set_setting("loopforge_url", clean_url)
            self._set_setting("auth_mode", "token")
            self._set_setting("auth_token", token.strip())
            return status

        self.client.configure_password(clean_url, login, password)
        status = self.client.auth_status()
        if not status.get("authenticated"):
            raise LoopForgeAPIError(401, status.get("error") or "Đăng nhập thất bại", "/api/auth/password")
        self._set_setting("loopforge_url", clean_url)
        self._set_setting("auth_mode", "password")
        self._set_setting("auth_login", login.strip())
        self._set_setting("auth_password", password)
        return status

    def log_event(self, epic_id: str, message: str, level: str = "info") -> None:
        with self._db_lock:
            self._conn.execute(
                "INSERT INTO epic_events(epic_id, level, message, created_at) VALUES(?, ?, ?, ?)",
                (epic_id, level, message, _now_iso()),
            )
            self._conn.execute(
                "UPDATE epics SET updated_at = ? WHERE id = ?", (_now_iso(), epic_id)
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Background Scheduler Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._worker_thread and self._worker_thread.is_alive():
            return
        self._stop_event.clear()
        self._worker_thread = threading.Thread(
            target=self._scheduler_loop, name="autopilot-scheduler", daemon=True
        )
        self._worker_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._worker_thread:
            self._worker_thread.join(timeout=5)

    def close(self) -> None:
        self.stop()
        with self._db_lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _scheduler_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick_once()
            except Exception as exc:
                print(f"[Autopilot] Scheduler tick error: {exc}")
            self._stop_event.wait(self.poll_interval_sec)

    # ------------------------------------------------------------------
    # LLM CLI Invocation (Claude Code / Antigravity CLI)
    # ------------------------------------------------------------------
    def _run_ai_cli(
        self,
        prompt: str,
        cwd: Optional[Path] = None,
        engine: str = "auto",
        extra_dirs: Optional[List[str]] = None,
    ) -> str:
        if self._custom_llm_runner is not None:
            return self._custom_llm_runner(prompt, cwd, engine)

        work_dir = str(cwd) if cwd and cwd.exists() else str(self.data_dir)
        order = ["claude", "agy"] if engine in ("auto", "claude") else ["agy", "claude"]
        errors: List[str] = []

        env = os.environ.copy()
        local_bin = str(Path.home() / ".local" / "bin")
        if local_bin not in env.get("PATH", ""):
            env["PATH"] = f"{local_bin}{os.pathsep}{env.get('PATH', '')}"

        dir_flags: List[str] = []
        for d in (extra_dirs or [])[:12]:
            if d and Path(d).exists():
                dir_flags.extend(["--add-dir", str(d)])

        for cli_name in order:
            bin_path = _find_cli_binary(cli_name)
            if not bin_path:
                errors.append(f"{cli_name}: not installed")
                continue
            if cli_name == "claude":
                # Pass prompt via stdin so variadic --add-dir / --allowedTools never swallow it
                # and large repository snapshots never hit Linux MAX_ARG_STRLEN (128 KB).
                cmd = [
                    bin_path,
                    "-p",
                    "--allowedTools",
                    "Read,Glob,Grep",
                    *dir_flags,
                ]
                stdin_payload: Optional[str] = prompt
            else:
                # In agy (pflag), -p/--print takes the prompt directly as its flag argument,
                # so place --mode and --add-dir BEFORE -p <prompt>.
                cmd = [
                    bin_path,
                    "--mode",
                    "plan",
                    *dir_flags,
                    "-p",
                    prompt,
                ]
                stdin_payload = None
            try:
                proc = subprocess.run(
                    cmd,
                    input=stdin_payload,
                    cwd=work_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=420,
                )
                out = (proc.stdout or "").strip()
                if proc.returncode == 0 and out:
                    return out
                # Fallback without --add-dir if an older CLI build rejects the flag
                if dir_flags and "add-dir" in (proc.stderr or ""):
                    fallback_cmd = [x for x in cmd if x != "--add-dir" and x not in (extra_dirs or [])]
                    proc2 = subprocess.run(
                        fallback_cmd,
                        input=stdin_payload,
                        cwd=work_dir,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=420,
                    )
                    out2 = (proc2.stdout or "").strip()
                    if proc2.returncode == 0 and out2:
                        return out2
                errors.append(f"{cli_name} rc={proc.returncode}: {(proc.stderr or out)[:240]}")
            except Exception as exc:
                errors.append(f"{cli_name} exc: {exc}")

        raise RuntimeError("Không gọi được CLI AI (claude/agy): " + " | ".join(errors))

    # ------------------------------------------------------------------
    # Repository Mirror & Codebase Survey
    # ------------------------------------------------------------------
    def _epic_repo_dir(self, epic_id: str) -> Path:
        return self.repos_dir / epic_id

    def _sync_repo_mirror(self, epic_id: str, repo_url: str, branch: str) -> Optional[Path]:
        if not repo_url:
            return None
        local_path = Path(repo_url)
        if local_path.exists() and local_path.is_dir():
            return local_path

        dest = self._epic_repo_dir(epic_id)
        try:
            if not (dest / ".git").exists():
                if dest.exists():
                    shutil.rmtree(dest)
                subprocess.run(
                    ["git", "clone", "--branch", branch, "--single-branch", repo_url, str(dest)],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            else:
                subprocess.run(
                    ["git", "fetch", "origin", branch],
                    cwd=str(dest),
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                subprocess.run(
                    ["git", "reset", "--hard", f"origin/{branch}"],
                    cwd=str(dest),
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            return dest
        except Exception as exc:
            self.log_event(epic_id, f"Lưu ý khi đồng bộ mirror repo ({repo_url}): {exc}", "warn")
            return dest if dest.exists() else None

    @staticmethod
    def _collect_repo_snapshot(repo_dir: Optional[Path]) -> str:
        if not repo_dir or not repo_dir.exists():
            return "(Repository chưa clone trực tiếp ở host; dựa trên mô tả dự án)."

        skip_dirs = {".git", "node_modules", "build", "build_stm32", "__pycache__", ".venv", "dist", "target"}
        tree_lines: List[str] = []
        for root, dirs, files in os.walk(repo_dir):
            dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith("."))
            rel_root = Path(root).relative_to(repo_dir)
            depth = len(rel_root.parts)
            if depth > 3:
                continue
            for f in sorted(files)[:35]:
                if f.startswith("."):
                    continue
                rel_f = rel_root / f if str(rel_root) != "." else Path(f)
                tree_lines.append(str(rel_f))
                if len(tree_lines) >= 180:
                    break
            if len(tree_lines) >= 180:
                break

        key_files = [
            "README.md",
            "docs/AI_PROJECT_MEMORY.md",
            "docs/roadmap.md",
            "docs/architecture.md",
            "CMakeLists.txt",
            "package.json",
            "go.mod",
            "pyproject.toml",
        ]
        excerpts: List[str] = ["### Directory Tree\n```\n" + "\n".join(tree_lines) + "\n```"]
        for kf in key_files:
            p = repo_dir / kf
            if p.exists() and p.is_file():
                try:
                    content = p.read_text(encoding="utf-8", errors="replace")[:3500]
                    excerpts.append(f"### File: `{kf}`\n```\n{content}\n```")
                except OSError:
                    pass
        return "\n\n".join(excerpts)

    def _read_project_memory(self, epic: Dict[str, Any]) -> str:
        repo_dir = self._sync_repo_mirror(epic["id"], epic["repo_url"], epic["target_branch"])
        if repo_dir and (repo_dir / "docs" / "AI_PROJECT_MEMORY.md").exists():
            try:
                return (repo_dir / "docs" / "AI_PROJECT_MEMORY.md").read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                pass
        return ""

    # ------------------------------------------------------------------
    # LoopForge Project & Repository Creation / Binding (Inline UX)
    # ------------------------------------------------------------------
    @staticmethod
    def _ascii_slug(text: str, max_len: int = 44) -> str:
        norm = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
        ascii_only = "".join(ch for ch in norm if not unicodedata.combining(ch))
        slug = re.sub(r"[^a-zA-Z0-9-]+", "-", ascii_only.lower()).strip("-")
        return slug[:max_len] or ("proj-" + uuid.uuid4().hex[:6])

    @classmethod
    def _derive_project_key(cls, name: str, slug: str) -> str:
        parts = [p for p in slug.split("-") if p]
        if len(parts) >= 2:
            key = "".join(p[0].upper() for p in parts[:5])
        else:
            key = re.sub(r"[^A-Z0-9]", "", slug.upper())[:4]
        return (key or "PRJ")[:6]

    def list_github_repos(self) -> List[Dict[str, Any]]:
        tok = self._get_setting("delivery_github_token", "")
        try:
            repos = list_user_github_repos(tok)
            if repos:
                return repos
        except Exception:
            pass
        # Fallback to LoopForge's built-in GitHub credential endpoint if configured there
        try:
            res = self.client.request("GET", "/api/github/repositories?page=1")
            raw_list = res.get("repositories") if isinstance(res, dict) else []
            return [
                {
                    "name": str(r.get("full_name", "")).split("/")[-1],
                    "fullName": r.get("full_name", ""),
                    "cloneUrl": (r.get("html_url", "").rstrip("/") + ".git") if r.get("html_url") else "",
                    "htmlUrl": r.get("html_url", ""),
                    "defaultBranch": r.get("default_branch") or "main",
                    "private": bool(r.get("private")),
                }
                for r in (raw_list or [])
                if isinstance(r, dict) and r.get("html_url")
            ]
        except Exception:
            return []

    def attach_loopforge_repository(
        self,
        project_id: str,
        repo_mode: str,
        repo_url: str = "",
        repo_name: str = "",
        default_branch: str = "main",
        new_github_private: bool = True,
        set_as_default: bool = True,
    ) -> Dict[str, Any]:
        """Bind a repository to an existing LoopForge project (existing URL, GitHub picker, or newly created GitHub repo)."""
        pid = project_id.strip()
        if not pid:
            raise ValueError("Cần chọn Project để gắn Repository.")

        tok = self._get_setting("delivery_github_token", "")
        branch = (default_branch or "main").strip()
        final_url = repo_url.strip()
        final_name = repo_name.strip()

        if repo_mode == "create_github":
            if not final_name:
                raise ValueError("Vui lòng nhập tên Repository mới muốn tạo trên GitHub.")
            created_gh = create_initialized_github_repo(
                repo_name=final_name,
                description=f"LoopForge Autopilot project repository ({pid})",
                private=new_github_private,
                explicit_token=tok,
            )
            final_url = created_gh["cloneUrl"]
            final_name = created_gh["name"]
            branch = created_gh.get("defaultBranch") or branch
        else:
            if not final_url:
                raise ValueError("Vui lòng chọn hoặc nhập đường dẫn Git Repository.")
            if not final_name:
                tail = final_url.rstrip("/").split("/")[-1]
                final_name = re.sub(r"\.git$", "", tail) or f"repo-{pid}"

        created_repo = self.client.create_repository(
            {
                "projectId": pid,
                "name": final_name,
                "repoUrl": final_url,
                "cloneUrl": final_url,
                "defaultBranch": branch,
            }
        )
        new_repo_id = str(created_repo.get("id") or "")

        if set_as_default and new_repo_id:
            try:
                proj = self.client.get_project(pid)
                if isinstance(proj, dict) and proj.get("id"):
                    proj["defaultRepositoryId"] = new_repo_id
                    self.client.upsert_project(proj)
            except Exception:
                pass

        return created_repo

    def create_loopforge_project_with_repo(
        self,
        name: str,
        project_id: str = "",
        project_key: str = "",
        description: str = "",
        repo_mode: str = "existing_github",
        repo_url: str = "",
        repo_name: str = "",
        default_branch: str = "main",
        new_github_private: bool = True,
    ) -> Dict[str, Any]:
        """Create a brand-new Project on LoopForge AND optionally bind/create its Repository in one shot."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Vui lòng nhập Tên dự án mới.")

        existing_ids = {p.get("id") for p in self.client.list_projects()}
        pid = self._ascii_slug(project_id.strip() or clean_name)
        if pid in existing_ids:
            pid = f"{pid[:36]}-{uuid.uuid4().hex[:4]}"
        pkey = (project_key.strip().upper() or self._derive_project_key(clean_name, pid))[:8]

        proj_payload = {
            "id": pid,
            "key": pkey,
            "name": clean_name,
            "description": description.strip(),
            "color": "#6E59F7",
        }
        self.client.upsert_project(proj_payload)

        bound_repo: Optional[Dict[str, Any]] = None
        if repo_mode and repo_mode != "none":
            fallback_repo_name = repo_name.strip() or clean_name
            bound_repo = self.attach_loopforge_repository(
                project_id=pid,
                repo_mode=repo_mode,
                repo_url=repo_url,
                repo_name=fallback_repo_name if repo_mode == "create_github" else repo_name,
                default_branch=default_branch,
                new_github_private=new_github_private,
                set_as_default=True,
            )

        refreshed_proj = self.client.get_project(pid)
        return {"project": refreshed_proj, "repository": bound_repo}

    # ------------------------------------------------------------------
    # Mechanism 1: Create Epic -> Survey Codebase -> Decompose Task DAG
    # ------------------------------------------------------------------
    def create_epic(
        self,
        project_id: str,
        goal_prompt: str,
        title: str = "",
        repo_id: str = "",
        target_branch: str = "main",
        verify_cmd: str = "",
        cli_engine: str = "auto",
        ref_paths: Any = None,
        selected_skills: Optional[List[str]] = None,
        auto_push_github: bool = True,
        github_target_repo: str = "",
        github_private: bool = True,
        auto_upload_gdrive: bool = True,
    ) -> Dict[str, Any]:
        if not project_id or not goal_prompt.strip():
            raise ValueError("Cần chọn Project và nhập đề bài tổng của dự án.")

        projects = {p["id"]: p for p in self.client.list_projects()}
        if project_id not in projects:
            raise ValueError(f"Không tìm thấy Project '{project_id}' trên LoopForge.")
        proj = projects[project_id]

        repos = self.client.list_repositories(project_id)
        chosen_repo: Dict[str, Any] = {}
        if repo_id:
            chosen_repo = next((r for r in repos if r["id"] == repo_id), {})
        elif proj.get("defaultRepositoryId"):
            chosen_repo = next((r for r in repos if r["id"] == proj["defaultRepositoryId"]), {})
        if not chosen_repo and repos:
            chosen_repo = repos[0]

        norm_refs = parse_reference_paths(ref_paths)
        norm_skills = [str(s).strip() for s in (selected_skills or []) if str(s).strip()]

        branch = (target_branch or chosen_repo.get("defaultBranch") or "main").strip()
        epic_id = "epic-" + uuid.uuid4().hex[:10]
        auto_title = title.strip() or goal_prompt.strip().splitlines()[0][:80]
        now = _now_iso()

        with self._db_lock:
            self._conn.execute(
                """
                INSERT INTO epics(
                    id, title, goal_prompt, project_id, project_name,
                    repo_id, repo_name, repo_url, target_branch, workflow_id,
                    verify_cmd, cli_engine, ref_paths_json, selected_skills_json,
                    auto_push_github, github_target_repo, github_private, auto_upload_gdrive,
                    status, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'surveying', ?, ?)
                """,
                (
                    epic_id,
                    auto_title,
                    goal_prompt.strip(),
                    project_id,
                    proj.get("name", project_id),
                    chosen_repo.get("id", ""),
                    chosen_repo.get("name", ""),
                    chosen_repo.get("cloneUrl")
                    or chosen_repo.get("url")
                    or chosen_repo.get("remoteUrl")
                    or chosen_repo.get("localPath")
                    or "",
                    branch,
                    "",
                    verify_cmd.strip(),
                    cli_engine or "auto",
                    json.dumps(norm_refs, ensure_ascii=False),
                    json.dumps(norm_skills, ensure_ascii=False),
                    1 if auto_push_github else 0,
                    github_target_repo.strip(),
                    1 if github_private else 0,
                    1 if auto_upload_gdrive else 0,
                    now,
                    now,
                ),
            )
            self._conn.commit()

        extra_note = f" (kèm {len(norm_refs)} đường dẫn tài liệu cục bộ)" if norm_refs else ""
        self.log_event(
            epic_id,
            f"Khởi tạo Epic tự hành cho project '{proj.get('name', project_id)}' (nhánh '{branch}'){extra_note}. Bắt đầu khảo sát codebase & tách cây Task...",
        )

        threading.Thread(
            target=self._decompose_epic_worker,
            args=(epic_id,),
            name=f"decompose-{epic_id}",
            daemon=True,
        ).start()
        return self.get_epic_detail(epic_id)

    def _decompose_epic_worker(self, epic_id: str) -> None:
        try:
            epic = self._get_epic_row(epic_id)
            if not epic:
                return

            # 0. Sync Claude.ai / local / Windows skills into CLI & LoopForge BEFORE building workflow
            try:
                self.skills_mgr.sync_cross_os_skills(pull_cloud=False, loopforge_client=self.client)
            except Exception:
                pass

            # 1. Install / ensure zero-human-gate Autonomous-Verified-Delivery LOOP
            wf_info = ensure_autopilot_workflow(
                self.client,
                project_id=epic["project_id"],
                target_branch=epic["target_branch"],
            )
            wf_id = wf_info["workflowId"]
            with self._db_lock:
                self._conn.execute("UPDATE epics SET workflow_id = ? WHERE id = ?", (wf_id, epic_id))
                self._conn.commit()
            self.log_event(
                epic_id,
                f"Đã cài đặt & xuất bản LOOP tự hành '{wf_id}' (Planner/Reviewer={wf_info['plannerExecutor']}, Coder={wf_info['coderExecutor']}).",
            )

            # 2. Sync repository mirror & zero-upload reference documents
            repo_dir = self._sync_repo_mirror(epic_id, epic["repo_url"], epic["target_branch"])
            snapshot = self._collect_repo_snapshot(repo_dir)

            ref_paths = json.loads(epic.get("ref_paths_json") or "[]")
            sel_skills = json.loads(epic.get("selected_skills_json") or "[]")
            ref_ctx, ref_dirs = build_reference_context_and_dirs(ref_paths)
            skills_ctx, skill_dirs = self.skills_mgr.build_skills_prompt_and_dirs(sel_skills or None)
            extra_dirs = list(dict.fromkeys(ref_dirs + skill_dirs))

            # 3. Call Architect AI to decompose the Epic into an ordered Task DAG
            decompose_prompt = (
                "Bạn là Principal Software/Firmware Architect điều phối hệ thống AI tự hành.\n"
                "Hãy đọc kỹ cấu trúc codebase thực tế, TÀI LIỆU THAM KHẢO CỤC BỘ (nếu có) và ĐỀ BÀI TỔNG của người dùng, "
                "sau đó chia nhỏ đề bài thành một danh sách các Task kỹ thuật tuần tự, độc lập, có thể biên dịch và "
                "kiểm thử tự động ở cuối MỖI Task (từ 2 đến 10 Task tuỳ độ lớn đề bài; không tạo task rỗng/thừa).\n\n"
                "YÊU CẦU BẮT BUỘC:\n"
                "- Mỗi Task phải giữ repo ở trạng thái BUILD XANH + PASS 100% UNIT TEST sau khi hoàn thành.\n"
                "- `depends_on` là mảng các `seq_num` đứng trước mà Task này phụ thuộc (VD `[1]` hoặc `[1, 2]`).\n"
                "- Chỉ trả về ĐÚNG MỘT JSON OBJECT hợp lệ theo cấu trúc sau (không kèm văn bản ngoài JSON):\n"
                "```json\n"
                "{\n"
                '  "epic_title": "Tiêu đề ngắn gọn tiếng Việt của dự án",\n'
                '  "architecture_summary": "Tóm tắt kiến trúc hiện tại, các bất biến cần bảo toàn và chiến lược triển khai (tiếng Việt)",\n'
                '  "default_verify_command": "Lệnh shell kiểm chứng cứng (VD: cmake -B build && cmake --build build && ctest --test-dir build --output-on-failure)",\n'
                '  "tasks": [\n'
                "    {\n"
                '      "seq_num": 1,\n'
                '      "title": "Tên Task 1 ngắn gọn rõ ràng",\n'
                '      "depends_on": [],\n'
                '      "specification": "Đặc tả chi tiết file cần sửa/thêm, hàm/struct/API, edge cases cần xử lý",\n'
                '      "acceptance_criteria": "Tiêu chí nghiệm thu đo kiểm được bằng test tự động",\n'
                '      "verify_command": "Lệnh shell test riêng cho Task này (để rỗng nếu dùng default_verify_command)"\n'
                "    }\n"
                "  ]\n"
                "}\n"
                "```\n\n"
                f"=== ĐỀ BÀI TỔNG TỪ NGƯỜI DÙNG ===\n{epic['goal_prompt']}\n\n"
                f"=== LỆNH VERIFY NGƯỜI DÙNG GỢI Ý (NẾU CÓ) ===\n{epic['verify_cmd'] or '(Tự động nhận diện theo repo)'}\n\n"
                + (f"{ref_ctx}\n\n" if ref_ctx else "")
                + (f"{skills_ctx}\n\n" if skills_ctx else "")
                + f"=== SNAPSHOT CODEBASE HIỆN TẠI ===\n{snapshot}\n"
            )

            raw_resp = self._run_ai_cli(
                decompose_prompt, cwd=repo_dir, engine=epic["cli_engine"], extra_dirs=extra_dirs
            )
            plan_obj = extract_json_object(raw_resp)

            raw_tasks = plan_obj.get("tasks") or []
            if not isinstance(raw_tasks, list) or not raw_tasks:
                raise ValueError("AI Decomposer trả về danh sách tasks rỗng.")

            arch_summary = str(plan_obj.get("architecture_summary") or "").strip()
            default_verify = epic["verify_cmd"] or str(plan_obj.get("default_verify_command") or "").strip()
            refined_title = str(plan_obj.get("epic_title") or epic["title"]).strip()[:100]

            valid_seqs: List[int] = []
            for idx, item in enumerate(raw_tasks, start=1):
                seq = int(item.get("seq_num") or idx)
                deps = [int(d) for d in (item.get("depends_on") or []) if int(d) in valid_seqs]
                if idx > 1 and not deps:
                    # Default linear chaining so sequential tasks cleanly inherit merged commits
                    deps = [valid_seqs[-1]]
                valid_seqs.append(seq)

                task_id = f"{epic_id}-t{seq:02d}"
                t_title = str(item.get("title") or f"Task {seq}").strip()
                t_spec = str(item.get("specification") or "").strip()
                t_acc = str(item.get("acceptance_criteria") or "").strip()
                t_ver = str(item.get("verify_command") or default_verify).strip()

                # Pre-create corresponding Issue in LoopForge so user sees full backlog immediately
                issue_id = f"ap-{task_id}"
                issue_payload: Dict[str, Any] = {
                    "id": issue_id,
                    "projectId": epic["project_id"],
                    "title": f"[Autopilot #{seq}] {t_title}",
                    "description": self._format_issue_description(
                        epic_goal=epic["goal_prompt"],
                        arch_summary=arch_summary,
                        seq_num=seq,
                        total_tasks=len(raw_tasks),
                        title=t_title,
                        spec=t_spec,
                        acceptance=t_acc,
                        verify_cmd=t_ver,
                        prior_summaries=[],
                        ref_ctx=ref_ctx,
                        skills_ctx=skills_ctx,
                    ),
                    "kind": "requirement",
                    "workflowId": wf_id,
                }
                if epic["repo_id"]:
                    issue_payload["repositoryId"] = epic["repo_id"]

                saved_issue = self.client.upsert_issue(issue_payload)
                real_issue_id = str(saved_issue.get("id") or issue_id)

                with self._db_lock:
                    self._conn.execute(
                        """
                        INSERT INTO epic_tasks(
                            id, epic_id, seq_num, depends_on_json, title,
                            specification, acceptance_criteria, verify_cmd,
                            issue_id, status
                        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                        """,
                        (
                            task_id,
                            epic_id,
                            seq,
                            json.dumps(deps),
                            t_title,
                            t_spec,
                            t_acc,
                            t_ver,
                            real_issue_id,
                        ),
                    )
                    self._conn.commit()

            with self._db_lock:
                self._conn.execute(
                    """
                    UPDATE epics
                    SET title = ?, architecture_summary = ?, verify_cmd = ?, status = 'running', updated_at = ?
                    WHERE id = ?
                    """,
                    (refined_title, arch_summary, default_verify, _now_iso(), epic_id),
                )
                self._conn.commit()

            self.log_event(
                epic_id,
                f"Đã tách thành công {len(raw_tasks)} Task vào LoopForge! Bắt đầu điều phối chạy tự động nối tiếp từ Task #1...",
            )
            self.tick_once()

        except Exception as exc:
            with self._db_lock:
                self._conn.execute(
                    "UPDATE epics SET status = 'blocked', error_message = ?, updated_at = ? WHERE id = ?",
                    (str(exc), _now_iso(), epic_id),
                )
                self._conn.commit()
            self.log_event(epic_id, f"Lỗi ở bước khảo sát/chia Task: {exc}", "error")

    @staticmethod
    def _format_issue_description(
        epic_goal: str,
        arch_summary: str,
        seq_num: int,
        total_tasks: int,
        title: str,
        spec: str,
        acceptance: str,
        verify_cmd: str,
        prior_summaries: List[str],
        ref_ctx: str = "",
        skills_ctx: str = "",
    ) -> str:
        parts = [
            f"# [Autopilot Task {seq_num}/{total_tasks}] {title}",
            "## 1. Bối cảnh Đề bài Tổng & Kiến trúc",
            epic_goal,
        ]
        if arch_summary:
            parts.extend(["\n### Tóm tắt Kiến trúc & Bất biến", arch_summary])
        if ref_ctx:
            parts.extend(["\n## Tài liệu & Thư mục Tham khảo Cục bộ (Đọc trực tiếp trên đĩa)", ref_ctx])
        if skills_ctx:
            parts.extend(["\n## Kỹ năng AI chuyên môn đã cài đặt (Skills)", skills_ctx])
        if prior_summaries:
            parts.append("## 2. Bàn giao Ngữ cảnh từ các Task đã hoàn thành trước đó")
            parts.extend(prior_summaries)
        parts.extend(
            [
                f"## 3. Đặc tả Kỹ thuật của Task #{seq_num} (CHỈ LÀM TRONG PHẠM VI NÀY)",
                spec,
                "## 4. Tiêu chí Nghiệm thu (Definition of Done)",
                acceptance or "- Toàn bộ build & unit test xanh 100%, 0 warning, không phá vỡ tính năng cũ.",
            ]
        )
        if verify_cmd:
            parts.extend(
                [
                    "## 5. Lệnh Cổng Kiểm Chứng Cứng (Hard Verification Gate)",
                    "Planner Agent hãy ghi lệnh này vào `.autopilot/verify.sh` để Script Gate thực thi bắt buộc:",
                    f"```bash\n#!/usr/bin/env bash\nset -euo pipefail\n{verify_cmd}\n```",
                ]
            )
        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Mechanism 3: Continuous Polling, Self-Heal Retry & Auto-Advance
    # ------------------------------------------------------------------
    def tick_once(self) -> None:
        with self._db_lock:
            running_epics = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM epics WHERE status = 'running' ORDER BY created_at ASC"
                ).fetchall()
            ]
        for epic in running_epics:
            self._advance_epic(epic)

    def _advance_epic(self, epic: Dict[str, Any]) -> None:
        epic_id = epic["id"]
        tasks = self._list_tasks(epic_id)
        if not tasks:
            return

        # 1. Inspect currently running tasks against LoopForge Run API
        active_tasks = [t for t in tasks if t["status"] == "running"]
        for t in active_tasks:
            self._refresh_running_task(epic, t)

        # Reload tasks after status updates
        tasks = self._list_tasks(epic_id)
        if any(t["status"] == "running" for t in tasks):
            return  # Wait for current task to finish so next task inherits its merged commits

        # 2. Check if all tasks are completed!
        if all(t["status"] in ("done", "skipped") for t in tasks):
            self._finalize_epic(epic, tasks)
            return

        # 3. Find next eligible pending task whose dependencies are all done
        done_seqs = {t["seq_num"] for t in tasks if t["status"] in ("done", "skipped")}
        next_task: Optional[Dict[str, Any]] = None
        for t in tasks:
            if t["status"] != "pending":
                continue
            deps = json.loads(t["depends_on_json"] or "[]")
            if all(int(d) in done_seqs for d in deps):
                next_task = t
                break

        if next_task is None:
            if any(t["status"] == "failed" for t in tasks):
                with self._db_lock:
                    self._conn.execute(
                        "UPDATE epics SET status = 'blocked', updated_at = ? WHERE id = ?",
                        (_now_iso(), epic_id),
                    )
                    self._conn.commit()
            return

        # 4. Dispatch next_task automatically on LoopForge!
        self._dispatch_task(epic, tasks, next_task)

    def _dispatch_task(
        self,
        epic: Dict[str, Any],
        all_tasks: List[Dict[str, Any]],
        task: Dict[str, Any],
        rerun: bool = False,
    ) -> None:
        epic_id = epic["id"]
        prior_summaries = [
            f"- **Task #{pt['seq_num']} ({pt['title']}):** {pt['result_summary'] or 'Đã hoàn thành & merge.'}"
            for pt in all_tasks
            if pt["status"] == "done" and pt["seq_num"] < task["seq_num"]
        ]

        ref_paths = json.loads(epic.get("ref_paths_json") or "[]")
        sel_skills = json.loads(epic.get("selected_skills_json") or "[]")
        ref_ctx, _ = build_reference_context_and_dirs(ref_paths)
        skills_ctx, _ = self.skills_mgr.build_skills_prompt_and_dirs(sel_skills or None)

        updated_desc = self._format_issue_description(
            epic_goal=epic["goal_prompt"],
            arch_summary=epic["architecture_summary"],
            seq_num=task["seq_num"],
            total_tasks=len(all_tasks),
            title=task["title"],
            spec=task["specification"],
            acceptance=task["acceptance_criteria"],
            verify_cmd=task["verify_cmd"] or epic["verify_cmd"],
            prior_summaries=prior_summaries,
            ref_ctx=ref_ctx,
            skills_ctx=skills_ctx,
        )

        issue_payload: Dict[str, Any] = {
            "id": task["issue_id"],
            "projectId": epic["project_id"],
            "title": f"[Autopilot #{task['seq_num']}] {task['title']}",
            "description": updated_desc,
            "kind": "requirement",
            "workflowId": epic["workflow_id"],
        }
        if epic["repo_id"]:
            issue_payload["repositoryId"] = epic["repo_id"]

        self.client.upsert_issue(issue_payload)
        disp = self.client.dispatch_issue(task["issue_id"], rerun=rerun)
        run_id = ""
        if isinstance(disp, dict):
            run_id = str(disp.get("runId") or (disp.get("run") or {}).get("id") or "")

        attempts = int(task["attempts"]) + 1
        now = _now_iso()
        with self._db_lock:
            self._conn.execute(
                """
                UPDATE epic_tasks
                SET status = 'running', attempts = ?, run_id = COALESCE(NULLIF(?, ''), run_id),
                    started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END,
                    node_summary = 'Đã kích hoạt LOOP trên LoopForge...'
                WHERE id = ?
                """,
                (attempts, run_id, now, task["id"]),
            )
            self._conn.commit()

        self.log_event(
            epic_id,
            f"Tự động kích hoạt Task #{task['seq_num']}/{len(all_tasks)}: '{task['title']}' (lần chạy {attempts}, issue={task['issue_id']}).",
        )

    def _refresh_running_task(self, epic: Dict[str, Any], task: Dict[str, Any]) -> None:
        epic_id = epic["id"]
        run_id = task["run_id"]
        runs = self.client.get_issue_runs(task["issue_id"])
        if runs:
            run_id = str(runs[0].get("id") or run_id)
        if not run_id:
            return

        run = self.client.get_run(run_id)
        run_status = str(run.get("status") or "running")
        nodes = run.get("nodes") or {}
        node_parts: List[str] = []
        if isinstance(nodes, dict):
            for nid in ("plan", "implement", "hard_verify_gate", "review_and_ship"):
                if nid in nodes and isinstance(nodes[nid], dict):
                    nst = nodes[nid].get("status", "pending")
                    rw = nodes[nid].get("reworkCount") or 0
                    extra = f" (rework={rw})" if rw else ""
                    node_parts.append(f"{nid}:{nst}{extra}")
            if not node_parts:
                for nid, nobj in nodes.items():
                    if isinstance(nobj, dict):
                        node_parts.append(f"{nid}:{nobj.get('status', '?')}")

        node_summary = " → ".join(node_parts) if node_parts else f"run:{run_status}"

        with self._db_lock:
            self._conn.execute(
                "UPDATE epic_tasks SET run_id = ?, node_summary = ? WHERE id = ?",
                (run_id, node_summary, task["id"]),
            )
            self._conn.commit()

        if run_status == "succeeded":
            summary = self._harvest_completed_task_summary(epic, task, run)
            with self._db_lock:
                self._conn.execute(
                    """
                    UPDATE epic_tasks
                    SET status = 'done', result_summary = ?, finished_at = ?
                    WHERE id = ?
                    """,
                    (summary, _now_iso(), task["id"]),
                )
                self._conn.commit()
            self.log_event(
                epic_id,
                f"HOÀN THÀNH Task #{task['seq_num']} ('{task['title']}'): {summary}",
            )

        elif run_status in ("failed", "cancelled"):
            err_detail = str(run.get("error") or f"LoopForge run {run_id} {run_status}")[:400]
            if int(task["attempts"]) < int(task["max_attempts"]):
                self.log_event(
                    epic_id,
                    f"Task #{task['seq_num']} thất bại lần {task['attempts']} ({err_detail}) -> Tự động thử phục hồi (Self-Heal Rerun)...",
                    "warn",
                )
                try:
                    self.client.add_issue_comment(
                        task["issue_id"],
                        f"[Autopilot Self-Heal] Lần chạy trước thất bại: {err_detail}. Yêu cầu Planner & Implementer kiểm tra kỹ log lỗi và khắc phục triệt để.",
                    )
                except Exception:
                    pass
                all_tasks = self._list_tasks(epic_id)
                self._dispatch_task(epic, all_tasks, task, rerun=True)
            else:
                with self._db_lock:
                    self._conn.execute(
                        """
                        UPDATE epic_tasks
                        SET status = 'failed', result_summary = ?, finished_at = ?
                        WHERE id = ?
                        """,
                        (f"Thất bại sau {task['attempts']} lần thử: {err_detail}", _now_iso(), task["id"]),
                    )
                    self._conn.execute(
                        "UPDATE epics SET status = 'blocked', error_message = ?, updated_at = ? WHERE id = ?",
                        (f"Task #{task['seq_num']} dừng an toàn (Circuit Breaker): {err_detail}", _now_iso(), epic_id),
                    )
                    self._conn.commit()
                self.log_event(
                    epic_id,
                    f"Circuit Breaker: Task #{task['seq_num']} vẫn lỗi sau {task['attempts']} vòng ({err_detail}). Tạm dừng để bảo vệ dự án.",
                    "error",
                )

    def _harvest_completed_task_summary(
        self, epic: Dict[str, Any], task: Dict[str, Any], run: Dict[str, Any]
    ) -> str:
        repo_dir = self._sync_repo_mirror(epic["id"], epic["repo_url"], epic["target_branch"])
        git_line = ""
        if repo_dir and (repo_dir / ".git").exists():
            try:
                proc = subprocess.run(
                    ["git", "log", "-n", "1", "--oneline"],
                    cwd=str(repo_dir),
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                git_line = (proc.stdout or "").strip()
            except Exception:
                pass
        reworks = run.get("reworkCount") or 0
        base = f"Đã pass Hard Gate & Adversarial Review (reworks={reworks})"
        if git_line:
            base += f" — Commit mới nhất: `{git_line}`"
        return base

    def _finalize_epic(self, epic: Dict[str, Any], tasks: List[Dict[str, Any]]) -> None:
        epic_id = epic["id"]
        self.log_event(epic_id, "Toàn bộ các Task đã hoàn thành 100%! Đang tổng hợp Báo cáo nghiệm thu cuối cùng...")
        repo_dir = self._sync_repo_mirror(epic_id, epic["repo_url"], epic["target_branch"])
        memory_md = self._read_project_memory(epic)
        tasks_digest = "\n".join(
            f"{t['seq_num']}. {t['title']} -> {t['result_summary']}" for t in tasks
        )

        report_prompt = (
            "Bạn là Giám đốc Kỹ thuật tổng kết dự án vừa được hệ thống AI tự hành hoàn thành 100%.\n"
            "Dựa trên Đề bài gốc, Danh sách Task đã hoàn tất và Sổ tay tri thức `docs/AI_PROJECT_MEMORY.md` thực tế, "
            "hãy viết **Báo Cáo Nghiệm Thu Tổng Kết** ngắn gọn, súc tích, rõ ràng bằng tiếng Việt (Markdown) gồm:\n"
            "1. Tổng quan những gì đã hoàn thành\n"
            "2. Kiến trúc & các file/module chính đã xây dựng hoặc cập nhật\n"
            "3. Kết quả kiểm chứng (Build & Test)\n"
            "4. Hướng dẫn sử dụng / bước tiếp theo cho người dùng.\n\n"
            f"=== ĐỀ BÀI GỐC ===\n{epic['goal_prompt']}\n\n"
            f"=== CÁC TASK ĐÃ HOÀN THÀNH ===\n{tasks_digest}\n\n"
            f"=== SỔ TAY TRI THỨC (docs/AI_PROJECT_MEMORY.md) ===\n{memory_md[:6000] or '(Xem chi tiết trong lịch sử commit)'}\n"
        )
        try:
            final_report = self._run_ai_cli(report_prompt, cwd=repo_dir, engine=epic["cli_engine"])
        except Exception:
            final_report = (
                "### Báo cáo hoàn thành tự động\n\n"
                f"Đã hoàn thành trọn vẹn **{len(tasks)}/{len(tasks)} Task**:\n\n{tasks_digest}"
            )

        with self._db_lock:
            self._conn.execute(
                """
                UPDATE epics
                SET status = 'completed', final_report = ?, error_message = '', updated_at = ?
                WHERE id = ?
                """,
                (final_report, _now_iso(), epic_id),
            )
            self._conn.commit()
        self.log_event(epic_id, "Dự án đã hoàn tất trọn vẹn! Sẵn sàng trả lời mọi câu hỏi ở mục Hỏi Đáp (Q&A).")

        # Automatically push to GitHub & upload deliverable bundle to Google Drive if enabled
        want_gh = bool(epic.get("auto_push_github", 1))
        want_gd = bool(epic.get("auto_upload_gdrive", 1))
        if want_gh or want_gd:
            self.deliver_epic(
                epic_id,
                push_github=want_gh,
                upload_gdrive=want_gd,
                quiet_if_unconfigured=True,
            )

    # ------------------------------------------------------------------
    # Post-Completion Auto-Delivery (GitHub & Google Drive) + Settings
    # ------------------------------------------------------------------
    _DELIVERY_KEYS = (
        "github_token",
        "gdrive_mode",
        "gdrive_folder_id",
        "gdrive_webapp_url",
        "gdrive_webapp_secret",
        "gdrive_local_dir",
        "gdrive_rclone_remote",
        "gdrive_client_id",
        "gdrive_client_secret",
        "gdrive_refresh_token",
    )

    def _raw_delivery_settings(self) -> Dict[str, str]:
        return {k: self._get_setting(f"delivery_{k}", "") for k in self._DELIVERY_KEYS}

    def get_delivery_settings(self) -> Dict[str, Any]:
        raw = self._raw_delivery_settings()
        gh_check = test_github_connection(raw.get("github_token", ""))
        return {
            "githubTokenConfigured": bool(raw.get("github_token")) or bool(gh_check.get("ok")),
            "githubAccount": gh_check if gh_check.get("ok") else None,
            "gdriveMode": raw.get("gdrive_mode") or "apps_script",
            "gdriveFolderId": raw.get("gdrive_folder_id", ""),
            "gdriveWebappUrl": raw.get("gdrive_webapp_url", ""),
            "gdriveWebappSecretSet": bool(raw.get("gdrive_webapp_secret")),
            "gdriveLocalDir": raw.get("gdrive_local_dir", ""),
            "gdriveRcloneRemote": raw.get("gdrive_rclone_remote", ""),
            "gdriveClientId": raw.get("gdrive_client_id", ""),
            "gdriveOauthConfigured": bool(
                raw.get("gdrive_client_id")
                and raw.get("gdrive_client_secret")
                and raw.get("gdrive_refresh_token")
            ),
            "appsScriptTemplate": GOOGLE_APPS_SCRIPT_TEMPLATE,
        }

    def save_delivery_settings(self, body: Dict[str, Any]) -> Dict[str, Any]:
        mapping = {
            "githubToken": "github_token",
            "gdriveMode": "gdrive_mode",
            "gdriveFolderId": "gdrive_folder_id",
            "gdriveWebappUrl": "gdrive_webapp_url",
            "gdriveWebappSecret": "gdrive_webapp_secret",
            "gdriveLocalDir": "gdrive_local_dir",
            "gdriveRcloneRemote": "gdrive_rclone_remote",
            "gdriveClientId": "gdrive_client_id",
            "gdriveClientSecret": "gdrive_client_secret",
            "gdriveRefreshToken": "gdrive_refresh_token",
        }
        secret_fields = {"githubToken", "gdriveWebappSecret", "gdriveClientSecret", "gdriveRefreshToken"}
        for ui_key, db_key in mapping.items():
            if ui_key in body:
                val = str(body.get(ui_key) or "").strip()
                # Preserve existing secret if user leaves secret box empty during non-secret update
                if ui_key in secret_fields and val == "":
                    continue
                if val == "__CLEAR__":
                    val = ""
                self._set_setting(f"delivery_{db_key}", val)
        return self.get_delivery_settings()

    def test_delivery(self, target: str) -> Dict[str, Any]:
        raw = self._raw_delivery_settings()
        if target == "github":
            return test_github_connection(raw.get("github_token", ""))
        if target == "gdrive":
            return test_gdrive_connection(raw, self.data_dir / "deliverables" / "_probe")
        raise ValueError(f"Target không hợp lệ: {target}")

    def deliver_epic(
        self,
        epic_id: str,
        push_github: bool = True,
        upload_gdrive: bool = True,
        quiet_if_unconfigured: bool = False,
    ) -> Dict[str, Any]:
        epic = self._get_epic_row(epic_id)
        if not epic:
            raise ValueError("Không tìm thấy Epic.")

        settings = self._raw_delivery_settings()
        repo_dir = self._sync_repo_mirror(epic_id, epic["repo_url"], epic["target_branch"])
        memory_md = self._read_project_memory(epic)
        out_dir = self.data_dir / "deliverables" / epic_id
        zip_path, report_path = create_project_deliverable_bundle(out_dir, epic, repo_dir, memory_md)
        report_md = report_path.read_text(encoding="utf-8")

        results: Dict[str, Any] = {}

        if push_github:
            gh_res = deliver_to_github(
                epic=epic,
                repo_dir=repo_dir,
                report_markdown=report_md,
                settings=settings,
                new_repo_name=epic.get("github_target_repo", ""),
                new_repo_private=bool(epic.get("github_private", 1)),
            )
            results["github"] = gh_res
            if gh_res.get("ok"):
                with self._db_lock:
                    self._conn.execute(
                        "UPDATE epics SET github_delivery_url = ?, updated_at = ? WHERE id = ?",
                        (gh_res.get("url", ""), _now_iso(), epic_id),
                    )
                    self._conn.commit()
                self.log_event(
                    epic_id,
                    f"🐙 Đã tự động đẩy kết quả hoàn chỉnh lên GitHub: {gh_res.get('url')} (commit {gh_res.get('commit')})",
                )
            elif not quiet_if_unconfigured or repo_dir:
                self.log_event(epic_id, f"Lưu ý đẩy GitHub: {gh_res.get('error')}", "warn")

        if upload_gdrive:
            gmode = (settings.get("gdrive_mode") or "").strip()
            has_gd_cfg = bool(
                (gmode == "apps_script" and settings.get("gdrive_webapp_url"))
                or (gmode == "local_folder" and settings.get("gdrive_local_dir"))
                or (gmode == "rclone" and settings.get("gdrive_rclone_remote"))
                or (
                    gmode == "oauth_refresh"
                    and settings.get("gdrive_client_id")
                    and settings.get("gdrive_refresh_token")
                )
            )
            if has_gd_cfg or not quiet_if_unconfigured:
                upload_list: List[ tuple[Path, str] ] = [(report_path, "text/markdown")]
                if zip_path and zip_path.exists():
                    upload_list.append((zip_path, "application/zip"))
                sub_name = f"{epic.get('project_name') or epic['id']}_{epic_id}"
                sub_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", sub_name)
                gd_res = deliver_files_to_gdrive(upload_list, sub_name, settings)
                results["gdrive"] = gd_res
                if gd_res.get("ok"):
                    with self._db_lock:
                        self._conn.execute(
                            "UPDATE epics SET gdrive_delivery_url = ?, updated_at = ? WHERE id = ?",
                            (gd_res.get("url", ""), _now_iso(), epic_id),
                        )
                        self._conn.commit()
                    self.log_event(
                        epic_id,
                        f"☁️ Đã tự động đóng gói (.zip + Báo cáo) và tải lên Google Drive: {gd_res.get('url')}",
                    )
                else:
                    self.log_event(epic_id, f"Lưu ý tải lên Google Drive: {gd_res.get('error')}", "warn")
            else:
                self.log_event(
                    epic_id,
                    "Đã đóng gói sẵn bản bàn giao (.zip + Báo cáo). Vào nút '☁️ GitHub & Drive' để kết nối Drive và tải lên 1 chạm.",
                )

        return {"results": results, "epic": self.get_epic_detail(epic_id)}

    # ------------------------------------------------------------------
    # Mechanism 4: Grounded Project Q&A Chat
    # ------------------------------------------------------------------
    def ask_project_qa(self, epic_id: str, question: str) -> Dict[str, Any]:
        epic = self._get_epic_row(epic_id)
        if not epic:
            raise ValueError("Không tìm thấy Epic.")
        q = question.strip()
        if not q:
            raise ValueError("Câu hỏi không được để trống.")

        with self._db_lock:
            self._conn.execute(
                "INSERT INTO qa_messages(epic_id, role, content, created_at) VALUES(?, 'user', ?, ?)",
                (epic_id, q, _now_iso()),
            )
            self._conn.commit()
            history_rows = self._conn.execute(
                "SELECT role, content FROM qa_messages WHERE epic_id = ? ORDER BY id DESC LIMIT 10",
                (epic_id,),
            ).fetchall()

        history_text = "\n".join(
            f"{r['role'].upper()}: {r['content']}" for r in reversed(history_rows[:-1])
        )
        tasks = self._list_tasks(epic_id)
        tasks_text = "\n".join(
            f"- Task #{t['seq_num']} [{t['status']}]: {t['title']} | {t['result_summary']}"
            for t in tasks
        )
        repo_dir = self._sync_repo_mirror(epic_id, epic["repo_url"], epic["target_branch"])
        memory_md = self._read_project_memory(epic)
        ref_paths = json.loads(epic.get("ref_paths_json") or "[]")
        sel_skills = json.loads(epic.get("selected_skills_json") or "[]")
        ref_ctx, ref_dirs = build_reference_context_and_dirs(ref_paths)
        _, skill_dirs = self.skills_mgr.build_skills_prompt_and_dirs(sel_skills or None)
        extra_dirs = list(dict.fromkeys(ref_dirs + skill_dirs))

        qa_prompt = (
            "Bạn là Kiến trúc sư trưởng phụ trách giải đáp kết quả dự án cho người dùng bằng tiếng Việt.\n"
            "Hãy trả lời chính xác, đi thẳng vào trọng tâm, trích dẫn đúng tên file / hàm / thanh ghi / commit thực tế "
            "trong repository hiện tại (bạn có quyền dùng công cụ Read/Grep/Glob đọc trực tiếp code thật và tài liệu tham khảo nếu cần kiểm chứng).\n\n"
            f"=== ĐỀ BÀI DỰ ÁN ===\n{epic['goal_prompt']}\n\n"
            + (f"{ref_ctx}\n\n" if ref_ctx else "")
            + f"=== TRẠNG THÁI HIỆN TẠI ({epic['status']}) & DANH SÁCH TASK ===\n{tasks_text}\n\n"
            f"=== BÁO CÁO NGHIỆM THU ===\n{epic['final_report'][:3000]}\n\n"
            f"=== SỔ TAY TRI THỨC (docs/AI_PROJECT_MEMORY.md) ===\n{memory_md[:5000]}\n\n"
            f"=== LỊCH SỬ HỎI ĐÁP GẦN ĐÂY ===\n{history_text}\n\n"
            f"=== CÂU HỎI MỚI CỦA NGƯỜI DÙNG ===\n{q}\n"
        )

        answer = self._run_ai_cli(
            qa_prompt, cwd=repo_dir, engine=epic["cli_engine"], extra_dirs=extra_dirs
        )
        now = _now_iso()
        with self._db_lock:
            self._conn.execute(
                "INSERT INTO qa_messages(epic_id, role, content, created_at) VALUES(?, 'assistant', ?, ?)",
                (epic_id, answer, now),
            )
            self._conn.commit()
        return {"role": "assistant", "content": answer, "created_at": now}

    # ------------------------------------------------------------------
    # Manual Controls (Pause / Resume / Retry Blocked) & Queries
    # ------------------------------------------------------------------
    def control_epic(self, epic_id: str, action: str) -> Dict[str, Any]:
        epic = self._get_epic_row(epic_id)
        if not epic:
            raise ValueError("Không tìm thấy Epic.")

        if action == "pause":
            with self._db_lock:
                self._conn.execute(
                    "UPDATE epics SET status = 'paused', updated_at = ? WHERE id = ?",
                    (_now_iso(), epic_id),
                )
                self._conn.commit()
            self.log_event(epic_id, "Đã tạm dừng điều phối tự động theo yêu cầu người dùng.")
        elif action in ("resume", "retry"):
            existing_tasks = self._list_tasks(epic_id)
            if not existing_tasks:
                # Epic failed during initial survey/decomposition before tasks were created -> re-run decomposer!
                with self._db_lock:
                    self._conn.execute(
                        "UPDATE epics SET status = 'surveying', error_message = '', updated_at = ? WHERE id = ?",
                        (_now_iso(), epic_id),
                    )
                    self._conn.commit()
                self.log_event(epic_id, "Khởi chạy lại bước khảo sát codebase & tách cây Task DAG...")
                threading.Thread(
                    target=self._decompose_epic_worker,
                    args=(epic_id,),
                    name=f"decompose-retry-{epic_id}",
                    daemon=True,
                ).start()
                return self.get_epic_detail(epic_id)

            with self._db_lock:
                if action == "retry":
                    self._conn.execute(
                        "UPDATE epic_tasks SET status = 'pending', attempts = 0 WHERE epic_id = ? AND status = 'failed'",
                        (epic_id,),
                    )
                self._conn.execute(
                    "UPDATE epics SET status = 'running', error_message = '', updated_at = ? WHERE id = ?",
                    (_now_iso(), epic_id),
                )
                self._conn.commit()
            self.log_event(epic_id, f"Tiếp tục chạy điều phối tự động ({action}).")
            self.tick_once()
        else:
            raise ValueError(f"Hành động không hỗ trợ: {action}")
        return self.get_epic_detail(epic_id)

    def _get_epic_row(self, epic_id: str) -> Optional[Dict[str, Any]]:
        with self._db_lock:
            row = self._conn.execute("SELECT * FROM epics WHERE id = ?", (epic_id,)).fetchone()
            return dict(row) if row else None

    def _list_tasks(self, epic_id: str) -> List[Dict[str, Any]]:
        with self._db_lock:
            rows = self._conn.execute(
                "SELECT * FROM epic_tasks WHERE epic_id = ? ORDER BY seq_num ASC", (epic_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    def list_epics(self) -> List[Dict[str, Any]]:
        with self._db_lock:
            epics = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM epics ORDER BY created_at DESC"
                ).fetchall()
            ]
            for ep in epics:
                stats = self._conn.execute(
                    """
                    SELECT COUNT(*) AS total,
                           SUM(CASE WHEN status IN ('done', 'skipped') THEN 1 ELSE 0 END) AS done_cnt,
                           SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS run_cnt
                    FROM epic_tasks WHERE epic_id = ?
                    """,
                    (ep["id"],),
                ).fetchone()
                ep["total_tasks"] = int(stats["total"] or 0)
                ep["done_tasks"] = int(stats["done_cnt"] or 0)
                ep["running_tasks"] = int(stats["run_cnt"] or 0)
            return epics

    def get_epic_detail(self, epic_id: str) -> Dict[str, Any]:
        epic = self._get_epic_row(epic_id)
        if not epic:
            raise KeyError(f"Epic {epic_id} not found")
        tasks = self._list_tasks(epic_id)
        with self._db_lock:
            events = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM epic_events WHERE epic_id = ? ORDER BY id DESC LIMIT 80",
                    (epic_id,),
                ).fetchall()
            ]
            qa = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM qa_messages WHERE epic_id = ? ORDER BY id ASC",
                    (epic_id,),
                ).fetchall()
            ]
        memory_md = ""
        repo_dir = self._epic_repo_dir(epic_id)
        if (repo_dir / "docs" / "AI_PROJECT_MEMORY.md").exists():
            try:
                memory_md = (repo_dir / "docs" / "AI_PROJECT_MEMORY.md").read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                pass
        epic["tasks"] = tasks
        epic["events"] = events
        epic["qa_messages"] = qa
        epic["project_memory"] = memory_md
        epic["loopforge_url"] = self.client.base_url
        return epic
