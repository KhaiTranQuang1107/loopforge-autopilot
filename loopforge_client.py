"""Thread-safe REST client for Tencent LoopForge (http://127.0.0.1:8090).

Supports both official LoopForge authentication modes:
  1. Personal Access Token: Authorization: Bearer afp_<token>
  2. Local Account Login  : POST /api/auth/password -> HttpOnly session cookie
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional


class LoopForgeAPIError(RuntimeError):
    """Raised when LoopForge returns an HTTP error response."""

    def __init__(self, status: int, message: str, path: str = "") -> None:
        super().__init__(f"LoopForge HTTP {status} ({path}): {message}")
        self.status = status
        self.message = message
        self.path = path


class LoopForgeClient:
    """Official REST API client for a self-hosted LoopForge instance."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8090",
        cookie_file: Optional[Path] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token: str = ""
        self._login: str = ""
        self._password: str = ""
        self._lock = threading.RLock()
        self._cookie_file = cookie_file
        if cookie_file is not None:
            self._cookie_jar: http.cookiejar.CookieJar = http.cookiejar.MozillaCookieJar(str(cookie_file))
            if cookie_file.exists():
                try:
                    self._cookie_jar.load(ignore_discard=True, ignore_expires=True)
                except Exception:
                    pass
        else:
            self._cookie_jar = http.cookiejar.CookieJar()
        self._rebuild_opener()

    def _save_cookies(self) -> None:
        if self._cookie_file is not None and isinstance(self._cookie_jar, http.cookiejar.MozillaCookieJar):
            try:
                self._cookie_jar.save(ignore_discard=True, ignore_expires=True)
                os.chmod(self._cookie_file, 0o600)
            except Exception:
                pass

    def _rebuild_opener(self) -> None:
        host = urllib.parse.urlparse(self.base_url).hostname or ""
        handlers: List[Any] = [urllib.request.HTTPCookieProcessor(self._cookie_jar)]
        if host in ("127.0.0.1", "localhost", "::1"):
            handlers.insert(0, urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    def configure_token(self, base_url: str, token: str) -> None:
        with self._lock:
            if base_url:
                self.base_url = base_url.rstrip("/")
                self._rebuild_opener()
            self._token = token.strip()
            self._login = ""
            self._password = ""
            self._cookie_jar.clear()

    def configure_password(self, base_url: str, login: str, password: str) -> Dict[str, Any]:
        with self._lock:
            if base_url:
                self.base_url = base_url.rstrip("/")
                self._rebuild_opener()
            self._token = ""
            self._login = login.strip()
            self._password = password
            self._cookie_jar.clear()
            return self._login_with_password()

    def _login_with_password(self) -> Dict[str, Any]:
        payload = json.dumps({"login": self._login, "password": self._password}).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/auth/password",
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Origin": self.base_url,
            },
        )
        try:
            with self._opener.open(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                self._save_cookies()
                return json.loads(raw) if raw.strip() else {"ok": True}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            msg = self._extract_error(body) or exc.reason
            raise LoopForgeAPIError(exc.code, msg, "/api/auth/password") from exc

    @staticmethod
    def _extract_error(raw: str) -> str:
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and "error" in obj:
                return str(obj["error"])
        except Exception:
            pass
        return raw.strip()[:400]

    def request(
        self,
        method: str,
        path: str,
        body: Optional[Any] = None,
        timeout: int = 30,
        _retry_auth: bool = True,
    ) -> Any:
        url = f"{self.base_url}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers: Dict[str, str] = {
            "Accept": "application/json",
            "Origin": self.base_url,
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        with self._lock:
            if self._token:
                headers["Authorization"] = f"Bearer {self._token}"
            req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
            try:
                with self._opener.open(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    if not raw.strip():
                        return {}
                    return json.loads(raw)
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 401 and _retry_auth and self._login and self._password:
                    self._login_with_password()
                    return self.request(method, path, body=body, timeout=timeout, _retry_auth=False)
                msg = self._extract_error(err_body) or str(exc.reason)
                raise LoopForgeAPIError(exc.code, msg, path) from exc
            except urllib.error.URLError as exc:
                raise LoopForgeAPIError(503, f"Không kết nối được LoopForge ({exc.reason})", path) from exc

    # --- Health & Auth check ---
    def health(self) -> Dict[str, Any]:
        return self.request("GET", "/api/health", timeout=8)

    def auth_status(self) -> Dict[str, Any]:
        """Verify both server reachability and authenticated API access."""
        try:
            health = self.health()
            projects = self.list_projects()
            return {
                "reachable": True,
                "authenticated": True,
                "baseUrl": self.base_url,
                "projectCount": len(projects),
                "authMode": "token" if self._token else ("cookie" if self._login else "open"),
                "health": health,
            }
        except LoopForgeAPIError as exc:
            return {
                "reachable": exc.status != 503,
                "authenticated": False,
                "baseUrl": self.base_url,
                "error": exc.message,
                "status": exc.status,
            }

    # --- Catalog & Projects ---
    def list_projects(self) -> List[Dict[str, Any]]:
        res = self.request("GET", "/api/projects")
        return res if isinstance(res, list) else []

    def get_project(self, project_id: str) -> Dict[str, Any]:
        return self.request("GET", f"/api/projects/{urllib.parse.quote(project_id)}")

    def upsert_project(self, project: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("PUT", "/api/projects", body=project)

    def list_repositories(self, project_id: str = "") -> List[Dict[str, Any]]:
        res = self.request("GET", "/api/repositories")
        repos = res if isinstance(res, list) else []
        if project_id:
            repos = [r for r in repos if r.get("projectId") == project_id]
        return repos

    def create_repository(self, repo: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("POST", "/api/repositories", body=repo)

    def list_workflows(self, project_id: str = "") -> List[Dict[str, Any]]:
        res = self.request("GET", "/api/workflows")
        wfs = res if isinstance(res, list) else []
        if project_id:
            wfs = [w for w in wfs if w.get("projectId") in ("", None, project_id)]
        return wfs

    def get_workflow(self, wf_id: str) -> Optional[Dict[str, Any]]:
        try:
            return self.request("GET", f"/api/workflows/{urllib.parse.quote(wf_id)}")
        except LoopForgeAPIError as exc:
            if exc.status == 404:
                return None
            raise

    def upsert_workflow(self, wf: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("PUT", "/api/workflows", body=wf)

    def publish_workflow(self, wf_id: str) -> Dict[str, Any]:
        return self.request("POST", f"/api/workflows/{urllib.parse.quote(wf_id)}/publish")

    def list_agents(self, project_id: str = "") -> List[Dict[str, Any]]:
        res = self.request("GET", "/api/agents")
        agents = res if isinstance(res, list) else []
        if project_id:
            agents = [a for a in agents if a.get("projectId") in ("", None, project_id)]
        return agents

    def upsert_agent(self, agent: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("PUT", "/api/agents", body=agent)

    def list_skills(self, project_id: str = "") -> List[Dict[str, Any]]:
        try:
            q = f"?projectId={urllib.parse.quote(project_id)}" if project_id else ""
            res = self.request("GET", f"/api/skills{q}")
            return res if isinstance(res, list) else []
        except LoopForgeAPIError:
            return []

    def upsert_skill(self, skill: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("PUT", "/api/skills", body=skill)

    def list_executors(self) -> List[Dict[str, Any]]:
        try:
            res = self.request("GET", "/api/executors")
            return res if isinstance(res, list) else []
        except LoopForgeAPIError:
            return []

    # --- Issues & Runs ---
    def list_issues(self, project_id: str) -> List[Dict[str, Any]]:
        q = urllib.parse.urlencode({"projectId": project_id})
        res = self.request("GET", f"/api/issues?{q}")
        return res if isinstance(res, list) else res.get("items", [])

    def get_issue(self, issue_id: str) -> Dict[str, Any]:
        return self.request("GET", f"/api/issues/{urllib.parse.quote(issue_id)}")

    def upsert_issue(self, issue: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("PUT", "/api/issues", body=issue)

    def add_issue_comment(self, issue_id: str, comment_body: str) -> Dict[str, Any]:
        return self.request(
            "POST",
            f"/api/issues/{urllib.parse.quote(issue_id)}/comments",
            body={"body": comment_body},
        )

    def dispatch_issue(self, issue_id: str, rerun: bool = False) -> Dict[str, Any]:
        return self.request(
            "POST",
            f"/api/issues/{urllib.parse.quote(issue_id)}/dispatch",
            body={"rerun": rerun},
        )

    def get_issue_runs(self, issue_id: str) -> List[Dict[str, Any]]:
        res = self.request("GET", f"/api/issues/{urllib.parse.quote(issue_id)}/runs")
        return res if isinstance(res, list) else []

    def get_run(self, run_id: str) -> Dict[str, Any]:
        return self.request("GET", f"/api/runs/{urllib.parse.quote(run_id)}")

    def get_run_logs(self, run_id: str) -> Any:
        try:
            return self.request("GET", f"/api/runs/{urllib.parse.quote(run_id)}/logs")
        except LoopForgeAPIError:
            return []
