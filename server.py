"""HTTP Server & REST API for LoopForge Autopilot (default port 8095)."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Tuple
from urllib.parse import parse_qs, urlparse

from autopilot_engine import AutopilotEngine
from loop_templates import ensure_autopilot_workflow
from loopforge_client import LoopForgeAPIError
from skills_manager import inspect_reference_paths

ROOT_DIR = Path(__file__).resolve().parent
STATIC_DIR = ROOT_DIR / "static"


class AutopilotHTTPHandler(BaseHTTPRequestHandler):
    engine: AutopilotEngine

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep console output concise
        pass

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def _serve_static(self, rel_path: str) -> None:
        if not rel_path or rel_path == "/":
            rel_path = "index.html"
        target = (STATIC_DIR / rel_path.lstrip("/")).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        ctype, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        try:
            if path == "/api/status":
                st = self.engine.client.auth_status()
                self._send_json(HTTPStatus.OK, st)
                return

            if path == "/api/loopforge/projects":
                projects = self.engine.client.list_projects()
                self._send_json(HTTPStatus.OK, {"projects": projects})
                return

            if path == "/api/loopforge/repositories":
                pid = (qs.get("projectId") or [""])[0]
                repos = self.engine.client.list_repositories(pid)
                self._send_json(HTTPStatus.OK, {"repositories": repos})
                return

            if path == "/api/github/repos":
                self._send_json(HTTPStatus.OK, {"repositories": self.engine.list_github_repos()})
                return

            if path == "/api/epics":
                self._send_json(HTTPStatus.OK, {"epics": self.engine.list_epics()})
                return

            if path == "/api/skills":
                self._send_json(
                    HTTPStatus.OK,
                    self.engine.skills_mgr.sync_cross_os_skills(
                        pull_cloud=False,
                        loopforge_client=self.engine.client,
                        push_to_loopforge=True,
                    ),
                )
                return

            if path == "/api/delivery/settings":
                self._send_json(HTTPStatus.OK, self.engine.get_delivery_settings())
                return

            m = re.fullmatch(r"/api/epics/([a-zA-Z0-9_-]+)", path)
            if m:
                detail = self.engine.get_epic_detail(m.group(1))
                self._send_json(HTTPStatus.OK, detail)
                return

            if path.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint {path}"})
                return

            self._serve_static(path)

        except KeyError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except LoopForgeAPIError as exc:
            self._send_json(exc.status if 400 <= exc.status < 600 else 502, {"error": exc.message})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()

            if path == "/api/auth":
                res = self.engine.configure_auth(
                    base_url=str(body.get("baseUrl") or ""),
                    mode=str(body.get("mode") or "password"),
                    token=str(body.get("token") or ""),
                    login=str(body.get("login") or ""),
                    password=str(body.get("password") or ""),
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/loopforge/install-loop":
                pid = str(body.get("projectId") or "").strip()
                branch = str(body.get("targetBranch") or "main").strip()
                info = ensure_autopilot_workflow(self.engine.client, pid, target_branch=branch)
                self._send_json(HTTPStatus.OK, info)
                return

            if path == "/api/loopforge/projects":
                created_proj = self.engine.create_loopforge_project_with_repo(
                    name=str(body.get("name") or ""),
                    project_id=str(body.get("projectId") or ""),
                    project_key=str(body.get("projectKey") or ""),
                    description=str(body.get("description") or ""),
                    repo_mode=str(body.get("repoMode") or "existing_github"),
                    repo_url=str(body.get("repoUrl") or ""),
                    repo_name=str(body.get("repoName") or ""),
                    default_branch=str(body.get("defaultBranch") or "main"),
                    new_github_private=bool(body.get("newGithubPrivate", True)),
                )
                self._send_json(HTTPStatus.CREATED, created_proj)
                return

            if path == "/api/loopforge/repositories":
                created_repo = self.engine.attach_loopforge_repository(
                    project_id=str(body.get("projectId") or ""),
                    repo_mode=str(body.get("repoMode") or "existing_github"),
                    repo_url=str(body.get("repoUrl") or ""),
                    repo_name=str(body.get("repoName") or ""),
                    default_branch=str(body.get("defaultBranch") or "main"),
                    new_github_private=bool(body.get("newGithubPrivate", True)),
                    set_as_default=bool(body.get("setAsDefault", True)),
                )
                self._send_json(HTTPStatus.CREATED, created_repo)
                return

            if path == "/api/epics":
                created = self.engine.create_epic(
                    project_id=str(body.get("projectId") or ""),
                    goal_prompt=str(body.get("goalPrompt") or ""),
                    title=str(body.get("title") or ""),
                    repo_id=str(body.get("repoId") or ""),
                    target_branch=str(body.get("targetBranch") or "main"),
                    verify_cmd=str(body.get("verifyCmd") or ""),
                    cli_engine=str(body.get("cliEngine") or "auto"),
                    ref_paths=body.get("refPaths"),
                    selected_skills=body.get("selectedSkills") if isinstance(body.get("selectedSkills"), list) else None,
                    auto_push_github=bool(body.get("autoPushGithub", True)),
                    github_target_repo=str(body.get("githubTargetRepo") or ""),
                    github_private=bool(body.get("githubPrivate", True)),
                    auto_upload_gdrive=bool(body.get("autoUploadGdrive", True)),
                )
                self._send_json(HTTPStatus.CREATED, created)
                return

            if path == "/api/skills/sync":
                pull_cloud = bool(body.get("pullCloud", True))
                self._send_json(
                    HTTPStatus.OK,
                    self.engine.skills_mgr.sync_cross_os_skills(
                        pull_cloud=pull_cloud, loopforge_client=self.engine.client
                    ),
                )
                return

            if path == "/api/fs/inspect":
                self._send_json(HTTPStatus.OK, inspect_reference_paths(body.get("paths")))
                return

            if path == "/api/delivery/settings":
                self._send_json(HTTPStatus.OK, self.engine.save_delivery_settings(body))
                return

            if path == "/api/delivery/test":
                target = str(body.get("target") or "").strip()
                self._send_json(HTTPStatus.OK, self.engine.test_delivery(target))
                return

            m_deliv = re.fullmatch(r"/api/epics/([a-zA-Z0-9_-]+)/deliver", path)
            if m_deliv:
                res = self.engine.deliver_epic(
                    m_deliv.group(1),
                    push_github=bool(body.get("pushGithub", True)),
                    upload_gdrive=bool(body.get("uploadGdrive", True)),
                    quiet_if_unconfigured=False,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            m_ctrl = re.fullmatch(r"/api/epics/([a-zA-Z0-9_-]+)/control", path)
            if m_ctrl:
                updated = self.engine.control_epic(m_ctrl.group(1), str(body.get("action") or ""))
                self._send_json(HTTPStatus.OK, updated)
                return

            m_ask = re.fullmatch(r"/api/epics/([a-zA-Z0-9_-]+)/ask", path)
            if m_ask:
                ans = self.engine.ask_project_qa(m_ask.group(1), str(body.get("question") or ""))
                self._send_json(HTTPStatus.OK, ans)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown POST endpoint {path}"})

        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except LoopForgeAPIError as exc:
            self._send_json(exc.status if 400 <= exc.status < 600 else 502, {"error": exc.message})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def create_server(
    host: str = "0.0.0.0",
    port: int = 8095,
    data_dir: Path | None = None,
    loopforge_url: str = "http://127.0.0.1:8090",
) -> Tuple[ThreadingHTTPServer, AutopilotEngine]:
    ddir = data_dir or Path(os.environ.get("AUTOPILOT_DATA_DIR", str(ROOT_DIR / "data")))
    engine = AutopilotEngine(data_dir=ddir, loopforge_url=loopforge_url)
    engine.start()

    class BoundHandler(AutopilotHTTPHandler):
        pass

    BoundHandler.engine = engine
    httpd = ThreadingHTTPServer((host, port), BoundHandler)
    return httpd, engine


def main() -> None:
    parser = argparse.ArgumentParser(description="LoopForge Autopilot Autonomous Epic Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("AUTOPILOT_PORT", "8095")))
    parser.add_argument(
        "--loopforge-url",
        default=os.environ.get("LOOPFORGE_URL", "http://127.0.0.1:8090"),
    )
    parser.add_argument("--data-dir", default="")
    args = parser.parse_args()

    ddir = Path(args.data_dir) if args.data_dir else None
    httpd, engine = create_server(
        host=args.host,
        port=args.port,
        data_dir=ddir,
        loopforge_url=args.loopforge_url,
    )
    print(f"LoopForge Autopilot listening on http://{args.host}:{args.port} -> LoopForge {engine.client.base_url}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        httpd.server_close()


if __name__ == "__main__":
    main()
