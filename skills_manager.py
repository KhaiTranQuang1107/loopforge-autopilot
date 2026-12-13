"""Live Skill Discovery, Cross-OS Sync (Windows <-> WSL2), and Zero-Upload Local Reference Path Manager.

Handles:
  1. Real-time discovery of user-installed and plugin skills for BOTH Claude Code (`claude`)
     and Antigravity (`agy`) across Linux/macOS/WSL2 and mounted Windows profiles (`/mnt/c/Users/*`).
  2. Automatic non-destructive symlink/mirror sync from Windows skill directories into WSL2 so
     CLI agents running inside WSL2 immediately pick up skills installed in Windows IDEs.
  3. Zero-upload local reference path resolution (`C:\\Docs\\Spec` <-> `/mnt/c/Docs/Spec`),
     fast metadata inspection, and structured manifest generation for heavy documents/datasets.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def is_wsl() -> bool:
    """Return True when running inside WSL2 Linux."""
    if os.name != "posix":
        return False
    try:
        rel = platform.uname().release.lower()
        return "microsoft" in rel or "wsl" in rel
    except Exception:
        return False


def resolve_local_path(raw_path: str) -> Path:
    """Resolve a user-supplied Windows or POSIX local path without copying data.

    Supports paths copied via Windows Explorer 'Copy as path' (with quotes),
    `C:\\foo\\bar` inside WSL2 (`/mnt/c/foo/bar`), and `~/...` expansion.
    """
    cleaned = raw_path.strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("Đường dẫn trống.")

    # Windows drive path like C:\foo\bar or D:/datasheets/spec.pdf while running on POSIX/WSL
    m_win = re.match(r"^([a-zA-Z]):[\\/](.*)$", cleaned)
    if m_win and os.name == "posix":
        drive = m_win.group(1).lower()
        rest = m_win.group(2).replace("\\", "/")
        return Path(f"/mnt/{drive}/{rest}")

    # WSL /mnt/c/foo/bar while running on native Windows Python
    m_wsl = re.match(r"^/mnt/([a-zA-Z])/(.*)$", cleaned)
    if m_wsl and os.name == "nt":
        drive = m_wsl.group(1).upper()
        rest = m_wsl.group(2).replace("/", "\\")
        return Path(f"{drive}:\\{rest}")

    return Path(os.path.expanduser(cleaned)).resolve()


def parse_reference_paths(raw_input: Any) -> List[str]:
    """Normalize newline- or semicolon-separated reference paths from UI/API."""
    if isinstance(raw_input, list):
        items = [str(x) for x in raw_input]
    elif isinstance(raw_input, str):
        items = re.split(r"[\r\n;]+", raw_input)
    else:
        items = []
    out: List[str] = []
    seen = set()
    for it in items:
        s = it.strip().strip('"').strip("'")
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _human_size(num_bytes: int) -> str:
    val = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num_bytes} B"


def inspect_reference_paths(raw_paths: Any) -> Dict[str, Any]:
    """Validate local files/folders on disk without uploading or copying them."""
    paths = parse_reference_paths(raw_paths)
    results: List[Dict[str, Any]] = []
    total_bytes = 0
    all_valid = True

    skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", "build", "dist", "target"}

    for raw in paths:
        try:
            resolved = resolve_local_path(raw)
        except Exception as exc:
            all_valid = False
            results.append({"input": raw, "resolved": "", "exists": False, "error": str(exc)})
            continue

        if not resolved.exists():
            all_valid = False
            results.append(
                {
                    "input": raw,
                    "resolved": str(resolved),
                    "exists": False,
                    "error": "Không tìm thấy file hoặc thư mục này trên máy.",
                }
            )
            continue

        if resolved.is_file():
            sz = resolved.stat().st_size
            total_bytes += sz
            results.append(
                {
                    "input": raw,
                    "resolved": str(resolved),
                    "exists": True,
                    "kind": "file",
                    "fileCount": 1,
                    "sizeBytes": sz,
                    "sizeHuman": _human_size(sz),
                    "sampleFiles": [resolved.name],
                }
            )
        else:
            f_count = 0
            dir_bytes = 0
            samples: List[str] = []
            truncated = False
            for root, dirs, files in os.walk(resolved):
                dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
                for fn in sorted(files):
                    if fn.startswith("."):
                        continue
                    f_count += 1
                    fp = Path(root) / fn
                    try:
                        dir_bytes += fp.stat().st_size
                    except OSError:
                        pass
                    if len(samples) < 12:
                        try:
                            samples.append(str(fp.relative_to(resolved)))
                        except ValueError:
                            samples.append(fn)
                    if f_count >= 5000:
                        truncated = True
                        break
                if truncated:
                    break
            total_bytes += dir_bytes
            results.append(
                {
                    "input": raw,
                    "resolved": str(resolved),
                    "exists": True,
                    "kind": "directory",
                    "fileCount": f_count,
                    "truncatedCount": truncated,
                    "sizeBytes": dir_bytes,
                    "sizeHuman": _human_size(dir_bytes),
                    "sampleFiles": samples,
                }
            )

    return {
        "items": results,
        "allValid": all_valid,
        "totalCount": len(results),
        "totalSizeHuman": _human_size(total_bytes),
    }


def build_reference_context_and_dirs(raw_paths: Any) -> Tuple[str, List[str]]:
    """Build a prompt-ready Reference Manifest + list of `--add-dir` workspace directories.

    Small text specs (`.md`, `.txt`, `.csv`, `.json`, `.yaml`, `.h`) get direct excerpts;
    large/binary/PDF/CAD/dataset files stay zero-copy on disk with exact paths so CLI agents
    (`claude` / `agy`) inspect them directly via Read/Grep/Bash tools without HTTP upload!
    """
    paths = parse_reference_paths(raw_paths)
    if not paths:
        return "", []

    text_exts = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".ini", ".h", ".hpp"}
    add_dirs: List[str] = []
    sections: List[str] = [
        "=== TÀI LIỆU & THƯ MỤC THAM KHẢO CỤC BỘ TRÊN MÁY (ZERO-UPLOAD DIRECT ACCESS) ===",
        "Người dùng đã gắn trực tiếp các đường dẫn tài liệu/dữ liệu gốc dưới đây trên ổ đĩa máy chủ.",
        "Bạn có quyền dùng công cụ Read / Glob / Grep / Bash (hoặc python3) để đọc trực tiếp toàn bộ nội dung chi tiết khi cần:",
    ]

    budget_chars = 9000
    used_chars = 0

    for raw in paths:
        try:
            resolved = resolve_local_path(raw)
        except Exception:
            continue
        if not resolved.exists():
            sections.append(f"- [CẢNH BÁO KHÔNG TÌM THẤY]: `{raw}` -> `{resolved}`")
            continue

        parent_dir = str(resolved if resolved.is_dir() else resolved.parent)
        if parent_dir not in add_dirs:
            add_dirs.append(parent_dir)

        if resolved.is_file():
            sz = resolved.stat().st_size
            sections.append(f"\n### 📄 File tham khảo: `{resolved}` ({_human_size(sz)})")
            if resolved.suffix.lower() in text_exts and used_chars < budget_chars:
                try:
                    snippet = resolved.read_text(encoding="utf-8", errors="replace")[:2500]
                    used_chars += len(snippet)
                    sections.append(f"```\n{snippet}\n```")
                except OSError:
                    pass
            else:
                sections.append(
                    f"*(File dung lượng lớn hoặc định dạng `{resolved.suffix}` — hãy đọc trực tiếp tại đường dẫn `{resolved}`)*"
                )
        else:
            # Directory manifest
            files_listed: List[str] = []
            excerpt_candidates: List[Path] = []
            for root, dirs, files in os.walk(resolved):
                dirs[:] = sorted(
                    d for d in dirs if d not in {".git", "node_modules", "__pycache__", "build"} and not d.startswith(".")
                )
                rel_r = Path(root).relative_to(resolved)
                if len(rel_r.parts) > 3:
                    continue
                for fn in sorted(files)[:40]:
                    if fn.startswith("."):
                        continue
                    fp = Path(root) / fn
                    rel_f = fp.relative_to(resolved)
                    try:
                        fsz = _human_size(fp.stat().st_size)
                    except OSError:
                        fsz = "?"
                    files_listed.append(f"  - {rel_f} ({fsz})")
                    if fp.suffix.lower() in text_exts and len(excerpt_candidates) < 4:
                        excerpt_candidates.append(fp)
                    if len(files_listed) >= 80:
                        break
                if len(files_listed) >= 80:
                    break

            sections.append(f"\n### 📂 Thư mục tham khảo: `{resolved}`")
            if files_listed:
                sections.append("Danh mục file tiêu biểu:\n" + "\n".join(files_listed))
            for cand in excerpt_candidates:
                if used_chars >= budget_chars:
                    break
                try:
                    snippet = cand.read_text(encoding="utf-8", errors="replace")[:1600]
                    used_chars += len(snippet)
                    sections.append(f"#### Trích đoạn `{cand.relative_to(resolved)}`:\n```\n{snippet}\n```")
                except OSError:
                    pass

    return "\n".join(sections), add_dirs


# ----------------------------------------------------------------------
# Cross-OS Claude Code & Antigravity Skill Discovery + Auto-Sync
# ----------------------------------------------------------------------
def _parse_skill_frontmatter(skill_md: Path) -> Tuple[str, str]:
    """Extract (name, description) from SKILL.md YAML frontmatter or first heading."""
    default_name = skill_md.parent.name
    try:
        txt = skill_md.read_text(encoding="utf-8", errors="replace")[:4000]
    except OSError:
        return default_name, ""

    name = default_name
    desc = ""
    fm = re.match(r"^---\s*\r?\n(.*?)\r?\n---", txt, flags=re.DOTALL)
    if fm:
        block = fm.group(1)
        m_name = re.search(r"^name:\s*(.+)$", block, flags=re.MULTILINE)
        m_desc = re.search(r"^description:\s*(.+)$", block, flags=re.MULTILINE)
        if m_name:
            name = m_name.group(1).strip().strip('"').strip("'")
        if m_desc:
            desc = m_desc.group(1).strip().strip('"').strip("'")

    if not desc:
        for line in txt.splitlines():
            s = line.strip()
            if s and not s.startswith("---") and not s.startswith("#"):
                desc = s[:220]
                break
    return name, desc[:240]


class SkillSyncManager:
    """Discovers and bridges Claude Code & Antigravity skills across Linux/WSL2 and Windows."""

    # Builtin IDE-only skills that are not relevant to external software engineering repos
    _SKIP_BUILTIN = {"swarm_monitor", "swarm_pane", "ui-plugin-navigation", "conversations"}

    def _candidate_roots(self) -> List[Tuple[str, str, Path]]:
        """Return list of (provider, origin_os, directory_path) roots to scan."""
        roots: List[Tuple[str, str, Path]] = []
        home = Path.home()
        local_os = "wsl" if is_wsl() else ("windows" if os.name == "nt" else "linux")

        def add_home_roots(h: Path, os_tag: str) -> None:
            # Claude Code skills & custom commands
            roots.append(("claude", os_tag, h / ".claude" / "skills"))
            roots.append(("claude", os_tag, h / ".claude" / "commands"))
            # Antigravity user skills, CLI skills & plugin skills
            roots.append(("antigravity", os_tag, h / ".gemini" / "skills"))
            roots.append(("antigravity", os_tag, h / ".gemini" / "antigravity" / "skills"))
            roots.append(("antigravity", os_tag, h / ".gemini" / "antigravity-cli" / "skills"))
            plug_root = h / ".gemini" / "config" / "plugins"
            if plug_root.exists():
                try:
                    for pdir in sorted(plug_root.iterdir()):
                        if (pdir / "skills").exists():
                            roots.append(("antigravity-plugin", os_tag, pdir / "skills"))
                except OSError:
                    pass
            builtin_root = h / ".gemini" / "antigravity" / "builtin" / "skills"
            if builtin_root.exists():
                roots.append(("antigravity-builtin", os_tag, builtin_root))

        add_home_roots(home, local_os)

        # When running inside WSL2, also scan mounted Windows user profiles (/mnt/c/Users/*)
        if is_wsl() and Path("/mnt/c/Users").exists():
            skip_users = {"All Users", "Default", "Default User", "Public", "desktop.ini"}
            try:
                for udir in sorted(Path("/mnt/c/Users").iterdir()):
                    if udir.name in skip_users or not udir.is_dir():
                        continue
                    if (udir / ".claude").exists() or (udir / ".gemini").exists():
                        add_home_roots(udir, f"windows:{udir.name}")
            except OSError:
                pass

        return roots

    def discover_skills(self) -> List[Dict[str, Any]]:
        """Scan all Claude & Antigravity skill directories live (zero caching lag)."""
        skills: List[Dict[str, Any]] = []
        seen_ids = set()

        for provider, os_tag, root in self._candidate_roots():
            if not root.exists() or not root.is_dir():
                continue

            # Ignore our own auto-synced mirror folder to prevent duplicate listing
            if root.name == "_autopilot_win_sync":
                continue

            try:
                entries = sorted(root.iterdir())
            except OSError:
                continue

            for entry in entries:
                if entry.name.startswith(".") or entry.name == "_autopilot_win_sync":
                    continue

                if entry.is_dir():
                    skill_md = entry / "SKILL.md"
                    if not skill_md.exists():
                        # Check 1 level deeper (e.g. synced/<skill>/SKILL.md)
                        try:
                            for sub in sorted(entry.iterdir()):
                                if sub.is_dir() and (sub / "SKILL.md").exists():
                                    self._append_skill(skills, seen_ids, provider, os_tag, sub / "SKILL.md")
                        except OSError:
                            pass
                        continue
                    self._append_skill(skills, seen_ids, provider, os_tag, skill_md)
                elif entry.is_file() and entry.suffix.lower() == ".md" and root.name == "commands":
                    name = entry.stem
                    sid = f"{provider}:{name}"
                    if sid not in seen_ids:
                        seen_ids.add(sid)
                        _, desc = _parse_skill_frontmatter(entry)
                        skills.append(
                            {
                                "id": sid,
                                "name": name,
                                "provider": provider,
                                "origin": os_tag,
                                "path": str(entry),
                                "dir": str(entry.parent),
                                "description": desc or f"Claude slash command /{name}",
                                "isBuiltin": False,
                            }
                        )

        return skills

    def _append_skill(
        self,
        skills: List[Dict[str, Any]],
        seen_ids: set,
        provider: str,
        os_tag: str,
        skill_md: Path,
    ) -> None:
        name, desc = _parse_skill_frontmatter(skill_md)
        if provider == "antigravity-builtin" and name in self._SKIP_BUILTIN:
            return
        base_group = "claude" if "claude" in provider else "antigravity"
        sid = f"{base_group}:{name}"
        if sid in seen_ids:
            return
        seen_ids.add(sid)
        skills.append(
            {
                "id": sid,
                "name": name,
                "provider": provider,
                "origin": os_tag,
                "path": str(skill_md),
                "dir": str(skill_md.parent),
                "description": desc,
                "isBuiltin": provider == "antigravity-builtin",
            }
        )

    def sync_cross_os_skills(self) -> Dict[str, Any]:
        """Bridge Windows-installed user/plugin skills into WSL2 ~/.claude/skills & ~/.gemini/skills.

        Ensures `claude` and `agy` running inside WSL2 (including LoopForge's host runner!)
        automatically load custom skills installed by the user on Windows without manual copying.
        """
        skills = self.discover_skills()
        synced_count = 0
        synced_names: List[str] = []

        if is_wsl():
            home = Path.home()
            claude_sync_dir = home / ".claude" / "skills"
            gemini_sync_dir = home / ".gemini" / "skills"
            claude_sync_dir.mkdir(parents=True, exist_ok=True)
            gemini_sync_dir.mkdir(parents=True, exist_ok=True)

            for sk in skills:
                if sk.get("isBuiltin"):
                    continue
                if not str(sk.get("origin", "")).startswith("windows:"):
                    continue
                src_dir = Path(sk["dir"])
                if not src_dir.exists() or not (src_dir / "SKILL.md").exists():
                    continue
                safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", sk["name"]).strip("-")
                if not safe_name:
                    continue

                targets = [claude_sync_dir / safe_name, gemini_sync_dir / safe_name]
                for dst in targets:
                    try:
                        if dst.is_symlink() or not dst.exists():
                            if dst.is_symlink():
                                dst.unlink()
                            dst.symlink_to(src_dir, target_is_directory=True)
                            if sk["name"] not in synced_names:
                                synced_names.append(sk["name"])
                                synced_count += 1
                    except OSError:
                        # Fallback copy if symlink unsupported
                        try:
                            if not dst.exists():
                                shutil.copytree(src_dir, dst)
                                if sk["name"] not in synced_names:
                                    synced_names.append(sk["name"])
                                    synced_count += 1
                        except OSError:
                            pass

        return {
            "skills": skills,
            "total": len(skills),
            "syncedFromWindows": synced_count,
            "syncedNames": synced_names,
        }

    def build_skills_prompt_and_dirs(self, selected_skill_ids: Optional[List[str]] = None) -> Tuple[str, List[str]]:
        """Build prompt guidance + `--add-dir` paths for active user/selected skills."""
        all_skills = self.discover_skills()
        if not all_skills:
            return "", []

        if selected_skill_ids:
            chosen = [s for s in all_skills if s["id"] in selected_skill_ids or s["name"] in selected_skill_ids]
        else:
            # Default: automatically include all non-builtin user & plugin skills!
            chosen = [s for s in all_skills if not s.get("isBuiltin")]

        if not chosen:
            return "", []

        lines = [
            "=== KỸ NĂNG CHUYÊN MÔN ĐÃ CÀI ĐẶT (INSTALLED AI SKILLS — CLAUDE & ANTIGRAVITY) ===",
            "Nếu tác vụ liên quan đến bất kỳ Skill nào dưới đây, hãy dùng công cụ Read đọc file `SKILL.md` tương ứng và tuân thủ hướng dẫn của Skill đó:",
        ]
        dirs: List[str] = []
        for s in chosen[:25]:
            lines.append(f"- **{s['name']}** ({s['provider']}): {s['description']} -> `{s['path']}`")
            if s["dir"] not in dirs:
                dirs.append(s["dir"])
        return "\n".join(lines), dirs
