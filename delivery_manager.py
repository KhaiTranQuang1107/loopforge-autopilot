"""Automated Post-Completion Delivery Manager for GitHub & Google Drive.

When an Epic finishes 100% of its Tasks, automatically:
  1. Commits & pushes `docs/AUTOPILOT_FINAL_REPORT.md` + `docs/AI_PROJECT_MEMORY.md` + verified source
     to GitHub (existing remote OR auto-creating a new GitHub repository).
  2. Packages a clean deliverable `.zip` archive + standalone Markdown Acceptance Report and uploads
     them to the user's Google Drive via any of 4 zero-dependency backends:
       - `apps_script`  : 1-minute personal Google Apps Script Web App Bridge (no GCP billing needed)
       - `local_folder` : Google Drive for Desktop synced folder (`G:\\My Drive\\...` / `/mnt/g/...`)
       - `oauth_refresh`: Direct Google Drive REST API v3 (`client_id`, `client_secret`, `refresh_token`)
       - `rclone`       : `rclone copy` to any configured Drive remote (e.g. `gdrive:LoopForge`)
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from skills_manager import resolve_local_path


GOOGLE_APPS_SCRIPT_TEMPLATE = r"""// Dán đoạn mã này vào https://script.google.com (New Project) -> Bấm Deploy -> New deployment
// Chọn Type: "Web app" | Execute as: "Me" | Who has access: "Anyone" -> Copy Web App URL dán vào Autopilot!
const SECRET_TOKEN = ""; // (Tùy chọn) Đặt mật khẩu bí mật khớp với ô Secret trên Autopilot

function doPost(e) {
  try {
    const body = JSON.parse(e.postData.contents);
    if (SECRET_TOKEN && body.secret !== SECRET_TOKEN) {
      return ContentService.createTextOutput(JSON.stringify({ ok: false, error: "Invalid secret token" }))
        .setMimeType(ContentService.MimeType.JSON);
    }
    let rootFolder;
    if (body.folderId) {
      rootFolder = DriveApp.getFolderById(body.folderId);
    } else {
      const it = DriveApp.getFoldersByName("LoopForge_Autopilot_Deliverables");
      rootFolder = it.hasNext() ? it.next() : DriveApp.createFolder("LoopForge_Autopilot_Deliverables");
    }
    let targetFolder = rootFolder;
    if (body.subFolder) {
      const subIt = rootFolder.getFoldersByName(body.subFolder);
      targetFolder = subIt.hasNext() ? subIt.next() : rootFolder.createFolder(body.subFolder);
    }
    const uploaded = [];
    (body.files || []).forEach(function(f) {
      const bytes = Utilities.base64Decode(f.base64);
      const blob = Utilities.newBlob(bytes, f.mimeType || "application/octet-stream", f.name);
      const created = targetFolder.createFile(blob);
      uploaded.push({ name: f.name, id: created.getId(), url: created.getUrl() });
    });
    return ContentService.createTextOutput(JSON.stringify({
      ok: true,
      folderId: targetFolder.getId(),
      folderUrl: targetFolder.getUrl(),
      files: uploaded
    })).setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: String(err) }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}
"""


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", text.strip()).strip("-")
    return s[:48] or "project"


def extract_drive_folder_id(raw: str) -> str:
    """Accept either a bare Drive Folder ID or a full https://drive.google.com/drive/folders/<ID> URL."""
    s = (raw or "").strip()
    if not s:
        return ""
    m = re.search(r"/folders/([a-zA-Z0-9_-]+)", s)
    if m:
        return m.group(1)
    m_id = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", s)
    if m_id:
        return m_id.group(1)
    return s


def discover_host_github_token(explicit_token: str = "") -> str:
    """Resolve GitHub Personal Access Token from explicit setting, ~/.git-credentials, or `gh` CLI."""
    if explicit_token.strip():
        return explicit_token.strip()

    cred_file = Path.home() / ".git-credentials"
    if cred_file.exists():
        try:
            for line in cred_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if "github.com" in line and "://" in line:
                    parsed = urllib.parse.urlparse(line)
                    if parsed.password:
                        return urllib.parse.unquote(parsed.password)
                    if parsed.username:
                        return urllib.parse.unquote(parsed.username)
        except OSError:
            pass

    try:
        proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=5)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


def _github_api(method: str, path: str, token: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "loopforge-autopilot-delivery",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def test_github_connection(explicit_token: str = "") -> Dict[str, Any]:
    """Verify GitHub credentials and return authenticated GitHub account info."""
    tok = discover_host_github_token(explicit_token)
    if not tok:
        return {
            "ok": False,
            "error": "Chưa tìm thấy GitHub Token (hãy nhập PAT ghp_... hoặc cấu hình ~/.git-credentials).",
        }
    try:
        user = _github_api("GET", "/user", tok)
        return {
            "ok": True,
            "login": user.get("login", ""),
            "name": user.get("name") or user.get("login", ""),
            "htmlUrl": user.get("html_url", ""),
            "source": "configured_token" if explicit_token.strip() else "host_git_credentials",
        }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"GitHub API HTTP {exc.code}: {exc.reason}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def list_user_github_repos(explicit_token: str = "") -> List[Dict[str, Any]]:
    """Return up to 100 recent GitHub repositories accessible to the authenticated user."""
    tok = discover_host_github_token(explicit_token)
    if not tok:
        return []
    req = urllib.request.Request(
        "https://api.github.com/user/repos?per_page=100&sort=updated&affiliation=owner,collaborator,organization_member",
        method="GET",
        headers={
            "Authorization": f"Bearer {tok}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "loopforge-autopilot-delivery",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        items = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not isinstance(items, list):
        return []
    return [
        {
            "name": r.get("name", ""),
            "fullName": r.get("full_name", ""),
            "cloneUrl": r.get("clone_url", ""),
            "htmlUrl": r.get("html_url", ""),
            "defaultBranch": r.get("default_branch") or "main",
            "private": bool(r.get("private")),
        }
        for r in items
        if isinstance(r, dict) and r.get("clone_url")
    ]


def create_initialized_github_repo(
    repo_name: str,
    description: str = "",
    private: bool = True,
    explicit_token: str = "",
) -> Dict[str, Any]:
    """Create (or fetch existing) GitHub repository initialized with a `main` branch (`auto_init=True`)."""
    tok = discover_host_github_token(explicit_token)
    if not tok:
        raise ValueError("Chưa cấu hình GitHub Token để tạo repository mới trên GitHub.")
    clean_name = _slugify(repo_name)
    user = _github_api("GET", "/user", tok)
    login = user["login"]
    try:
        rinfo = _github_api("GET", f"/repos/{login}/{clean_name}", tok)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        rinfo = _github_api(
            "POST",
            "/user/repos",
            tok,
            {
                "name": clean_name,
                "description": (description or f"Created via LoopForge Autopilot: {clean_name}")[:240],
                "private": bool(private),
                "auto_init": True,
            },
        )
    return {
        "name": rinfo.get("name") or clean_name,
        "fullName": rinfo.get("full_name") or f"{login}/{clean_name}",
        "cloneUrl": rinfo.get("clone_url") or f"https://github.com/{login}/{clean_name}.git",
        "htmlUrl": rinfo.get("html_url") or f"https://github.com/{login}/{clean_name}",
        "defaultBranch": rinfo.get("default_branch") or "main",
        "private": bool(rinfo.get("private", private)),
    }


def create_project_deliverable_bundle(
    out_dir: Path,
    epic: Dict[str, Any],
    repo_dir: Optional[Path],
    memory_md: str,
) -> Tuple[Optional[Path], Path]:
    """Create (<slug>_Source.zip, <slug>_BAO_CAO_NGHIEM_THU.md) inside `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = _slugify(epic.get("project_name") or epic.get("title") or epic["id"])
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M")

    report_path = out_dir / f"{slug}_{stamp}_BAO_CAO_NGHIEM_THU.md"
    report_content = (
        f"# Báo Cáo Nghiệm Thu Dự Án Tự Hành — {epic.get('title', '')}\n\n"
        f"- **Dự án:** {epic.get('project_name') or epic.get('project_id')}\n"
        f"- **Nhánh tích hợp:** `{epic.get('target_branch', 'main')}`\n"
        f"- **Thời gian hoàn thành:** {dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
        f"## 1. Đề bài gốc\n\n{epic.get('goal_prompt', '')}\n\n"
        f"## 2. Tổng kết Nghiệm thu\n\n{epic.get('final_report', '')}\n\n"
    )
    if memory_md:
        report_content += f"---\n\n## 3. Sổ tay Tri thức Kiến trúc (`docs/AI_PROJECT_MEMORY.md`)\n\n{memory_md}\n"
    report_path.write_text(report_content, encoding="utf-8")

    zip_path: Optional[Path] = None
    if repo_dir and repo_dir.exists():
        zip_path = out_dir / f"{slug}_{stamp}_Source.zip"
        skip_dirs = {
            ".git",
            "node_modules",
            "__pycache__",
            ".venv",
            "venv",
            "build",
            "build_stm32",
            "dist",
            "target",
            ".autopilot",
        }
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("AUTOPILOT_FINAL_REPORT.md", report_content)
            for root, dirs, files in os.walk(repo_dir):
                dirs[:] = [d for d in dirs if d not in skip_dirs]
                for fn in files:
                    if fn.endswith((".pyc", ".pyo", ".o", ".obj")):
                        continue
                    fp = Path(root) / fn
                    try:
                        # Skip single huge build binary > 45 MB to keep Drive upload nimble
                        if fp.stat().st_size > 45 * 1024 * 1024:
                            continue
                        arcname = str(fp.relative_to(repo_dir)).replace("\\", "/")
                        zf.write(fp, arcname=arcname)
                    except OSError:
                        pass

    return zip_path, report_path


def deliver_to_github(
    epic: Dict[str, Any],
    repo_dir: Optional[Path],
    report_markdown: str,
    settings: Dict[str, str],
    new_repo_name: str = "",
    new_repo_private: bool = True,
) -> Dict[str, Any]:
    """Commit final report & push verified repository branch to GitHub."""
    if not repo_dir or not repo_dir.exists():
        return {"ok": False, "error": "Không tìm thấy thư mục mã nguồn local để đẩy lên GitHub."}

    token = discover_host_github_token(settings.get("github_token", ""))
    branch = epic.get("target_branch") or "main"

    def run_git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-c", f"safe.directory={repo_dir}", *args],
            cwd=str(repo_dir),
            check=check,
            capture_output=True,
            text=True,
            timeout=90,
        )

    try:
        if not (repo_dir / ".git").exists():
            run_git("init", "-b", branch)

        # Ensure git author is set locally so automated report commit never fails
        name_chk = run_git("config", "user.name", check=False)
        if not (name_chk.stdout or "").strip():
            run_git("config", "user.name", "LoopForge Autopilot")
            run_git("config", "user.email", "autopilot@users.noreply.github.com")

        # Write final acceptance report into docs/AUTOPILOT_FINAL_REPORT.md
        docs_dir = repo_dir / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        (docs_dir / "AUTOPILOT_FINAL_REPORT.md").write_text(report_markdown, encoding="utf-8")

        run_git("add", "docs/AUTOPILOT_FINAL_REPORT.md")
        if (docs_dir / "AI_PROJECT_MEMORY.md").exists():
            run_git("add", "docs/AI_PROJECT_MEMORY.md")

        st = run_git("status", "--porcelain")
        if (st.stdout or "").strip():
            run_git(
                "commit",
                "-m",
                f"docs(autopilot): add final acceptance report for '{epic.get('title', epic['id'])}' [skip ci]",
            )

        target_remote_url = ""
        web_url = ""

        # Create or attach target GitHub repo if user requested a specific new repo OR no remote exists
        rem_proc = run_git("remote", "get-url", "origin", check=False)
        existing_origin = (rem_proc.stdout or "").strip() if rem_proc.returncode == 0 else ""

        if new_repo_name.strip() or not existing_origin or not existing_origin.startswith(("http://", "https://", "git@")):
            if not token:
                return {
                    "ok": False,
                    "error": "Cần cấu hình GitHub Token để tạo hoặc đẩy repository mới lên GitHub.",
                }
            user = _github_api("GET", "/user", token)
            login = user["login"]
            rname = _slugify(new_repo_name.strip() or epic.get("project_name") or epic.get("title") or epic["id"])
            try:
                rinfo = _github_api("GET", f"/repos/{login}/{rname}", token)
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
                rinfo = _github_api(
                    "POST",
                    "/user/repos",
                    token,
                    {
                        "name": rname,
                        "description": f"[LoopForge Autopilot] {epic.get('title', '')}"[:240],
                        "private": bool(new_repo_private),
                    },
                )
            target_remote_url = f"https://github.com/{login}/{rname}.git"
            web_url = rinfo.get("html_url") or f"https://github.com/{login}/{rname}"
            if existing_origin:
                run_git("remote", "set-url", "origin", target_remote_url)
            else:
                run_git("remote", "add", "origin", target_remote_url)
        else:
            target_remote_url = existing_origin
            web_url = re.sub(r"\.git$", "", existing_origin)
            if web_url.startswith("git@github.com:"):
                web_url = "https://github.com/" + web_url[len("git@github.com:") :]

        # Push cleanly using either explicit Bearer Basic header (never saved to .git/config!) or credential store
        if token and target_remote_url.startswith("https://github.com/"):
            basic = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
            run_git(
                "-c",
                f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}",
                "push",
                "-u",
                "origin",
                f"HEAD:{branch}",
            )
        else:
            run_git("-c", "credential.helper=store", "push", "-u", "origin", f"HEAD:{branch}")

        sha = (run_git("rev-parse", "--short", "HEAD").stdout or "").strip()
        tree_url = f"{web_url}/tree/{branch}" if web_url.startswith("http") else web_url
        return {"ok": True, "url": tree_url, "repoUrl": web_url, "commit": sha}
    except subprocess.CalledProcessError as exc:
        err_txt = (exc.stderr or exc.stdout or str(exc)).strip()[:400]
        return {"ok": False, "error": f"Git push lỗi: {err_txt}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ----------------------------------------------------------------------
# Google Drive Multi-Backend Uploader
# ----------------------------------------------------------------------
def _oauth_refresh_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    form = urllib.parse.urlencode(
        {
            "client_id": client_id.strip(),
            "client_secret": client_secret.strip(),
            "refresh_token": refresh_token.strip(),
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=form,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        obj = json.loads(resp.read().decode("utf-8"))
        return str(obj["access_token"])


def _drive_rest_create_folder(access_token: str, name: str, parent_id: str = "") -> Tuple[str, str]:
    meta: Dict[str, Any] = {
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
    }
    if parent_id:
        meta["parents"] = [parent_id]
    req = urllib.request.Request(
        "https://www.googleapis.com/drive/v3/files?fields=id,webViewLink",
        data=json.dumps(meta).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        obj = json.loads(resp.read().decode("utf-8"))
        fid = obj["id"]
        return fid, obj.get("webViewLink") or f"https://drive.google.com/drive/folders/{fid}"


def _drive_rest_upload_file(
    access_token: str, file_path: Path, mime_type: str, parent_id: str
) -> Dict[str, str]:
    boundary = "autopilot_" + uuid.uuid4().hex
    meta = {"name": file_path.name, "parents": [parent_id] if parent_id else []}
    meta_bytes = json.dumps(meta).encode("utf-8")
    file_bytes = file_path.read_bytes()

    body = (
        f"--{boundary}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8") + meta_bytes + (
        f"\r\n--{boundary}\r\n"
        f"Content-Type: {mime_type}\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name,webViewLink",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def deliver_files_to_gdrive(
    files: List[Tuple[Path, str]],
    subfolder_name: str,
    settings: Dict[str, str],
) -> Dict[str, Any]:
    """Upload list of (file_path, mime_type) into Google Drive using configured mode."""
    mode = (settings.get("gdrive_mode") or "").strip()
    folder_id = extract_drive_folder_id(settings.get("gdrive_folder_id") or "")

    if not mode or mode == "disabled":
        return {
            "ok": False,
            "error": "Chưa cấu hình Google Drive (vào nút '☁️ GitHub & Drive' trên thanh công cụ để thiết lập).",
        }

    # Mode 1: Google Apps Script Personal Web App Bridge
    if mode == "apps_script":
        webhook_url = (settings.get("gdrive_webapp_url") or "").strip()
        if not webhook_url:
            return {"ok": False, "error": "Thiếu Web App URL của Google Apps Script."}
        encoded_files = []
        for fp, mtype in files:
            if fp and fp.exists():
                encoded_files.append(
                    {
                        "name": fp.name,
                        "mimeType": mtype,
                        "base64": base64.b64encode(fp.read_bytes()).decode("ascii"),
                    }
                )
        payload = json.dumps(
            {
                "secret": (settings.get("gdrive_webapp_secret") or "").strip(),
                "folderId": folder_id,
                "subFolder": subfolder_name,
                "files": encoded_files,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    res = json.loads(raw)
                except json.JSONDecodeError:
                    if "doPost" in raw:
                        return {
                            "ok": False,
                            "error": (
                                "Google báo 'Không tìm thấy hàm doPost': Bạn cần bấm Ctrl+A xóa SẠCH dòng "
                                "'function myFunction() {' cũ trong Apps Script, dán lại mã, bấm Lưu (Ctrl+S) "
                                "rồi chọn Triển khai -> Tùy chọn triển khai mới (New deployment) lấy link mới!"
                            ),
                        }
                    if "accounts.google.com" in raw or "Sign in" in raw or "Đăng nhập" in raw:
                        return {
                            "ok": False,
                            "error": (
                                "Web App đang chặn quyền truy cập: Khi bấm Triển khai (Deploy), ở mục "
                                "'Ai có quyền truy cập (Who has access)' bạn phải chọn 'Bất kỳ ai (Anyone)'."
                            ),
                        }
                    snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw)).strip()[:220]
                    return {"ok": False, "error": f"Apps Script không trả về JSON: {snippet}"}
                if not res.get("ok"):
                    return {"ok": False, "error": res.get("error") or "Apps Script trả về lỗi."}
                return {
                    "ok": True,
                    "mode": "apps_script",
                    "url": res.get("folderUrl") or "",
                    "files": res.get("files") or [],
                }
        except Exception as exc:
            return {"ok": False, "error": f"Lỗi gọi Google Apps Script Bridge: {exc}"}

    # Mode 2: Local Google Drive for Desktop Synced Folder
    if mode == "local_folder":
        raw_dir = (settings.get("gdrive_local_dir") or "").strip()
        if not raw_dir:
            return {"ok": False, "error": "Chưa nhập đường dẫn thư mục đồng bộ Google Drive trên máy."}
        try:
            base_dir = resolve_local_path(raw_dir)
            target_dir = base_dir / subfolder_name
            target_dir.mkdir(parents=True, exist_ok=True)
            copied: List[str] = []
            for fp, _ in files:
                if fp and fp.exists():
                    dst = target_dir / fp.name
                    shutil.copy2(fp, dst)
                    copied.append(str(dst))
            drive_url = f"https://drive.google.com/drive/folders/{folder_id}" if folder_id else str(target_dir)
            return {
                "ok": True,
                "mode": "local_folder",
                "url": drive_url,
                "localPath": str(target_dir),
                "copiedFiles": copied,
            }
        except Exception as exc:
            return {"ok": False, "error": f"Lỗi ghi vào thư mục Google Drive: {exc}"}

    # Mode 3: Direct Google Drive REST API v3 (OAuth2 Refresh Token)
    if mode == "oauth_refresh":
        cid = settings.get("gdrive_client_id") or ""
        csec = settings.get("gdrive_client_secret") or ""
        rtok = settings.get("gdrive_refresh_token") or ""
        if not (cid and csec and rtok):
            return {
                "ok": False,
                "error": "Thiếu Client ID, Client Secret hoặc Refresh Token cho Google Drive API.",
            }
        try:
            atok = _oauth_refresh_access_token(cid, csec, rtok)
            sub_id, sub_url = _drive_rest_create_folder(atok, subfolder_name, parent_id=folder_id)
            uploaded = []
            for fp, mtype in files:
                if fp and fp.exists():
                    uploaded.append(_drive_rest_upload_file(atok, fp, mtype, sub_id))
            return {"ok": True, "mode": "oauth_refresh", "url": sub_url, "files": uploaded}
        except Exception as exc:
            return {"ok": False, "error": f"Google Drive REST API lỗi: {exc}"}

    # Mode 4: rclone CLI remote (e.g. gdrive:LoopForge_Deliverables)
    if mode == "rclone":
        remote = (settings.get("gdrive_rclone_remote") or "").strip().rstrip("/")
        if not remote:
            return {"ok": False, "error": "Chưa nhập tên rclone remote (VD: gdrive:LoopForge_Autopilot)."}
        target_remote = f"{remote}/{subfolder_name}"
        try:
            for fp, _ in files:
                if fp and fp.exists():
                    subprocess.run(
                        ["rclone", "copy", str(fp), target_remote],
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=120,
                    )
            link_proc = subprocess.run(
                ["rclone", "link", target_remote],
                capture_output=True,
                text=True,
                timeout=20,
            )
            url = (link_proc.stdout or "").strip() if link_proc.returncode == 0 else target_remote
            return {"ok": True, "mode": "rclone", "url": url}
        except Exception as exc:
            return {"ok": False, "error": f"rclone upload lỗi: {exc}"}

    return {"ok": False, "error": f"Chế độ Google Drive không hợp lệ: {mode}"}


def test_gdrive_connection(settings: Dict[str, str], temp_dir: Path) -> Dict[str, Any]:
    """Upload a tiny verification note to confirm Google Drive configuration works end-to-end."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    probe = temp_dir / "AUTOPILOT_DRIVE_TEST.md"
    probe.write_text(
        f"# LoopForge Autopilot Drive Connection Test\nKết nối thành công lúc {dt.datetime.now().isoformat()}\n",
        encoding="utf-8",
    )
    return deliver_files_to_gdrive(
        files=[(probe, "text/markdown")],
        subfolder_name="_Autopilot_Connection_Test",
        settings=settings,
    )
