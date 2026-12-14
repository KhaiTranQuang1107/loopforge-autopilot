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

import json
import os
import platform
import re
import shutil
import subprocess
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
    """Discovers and bridges Claude.ai Cloud, Claude Code, Antigravity & LoopForge skills."""

    # Builtin IDE-only skills not relevant to autonomous repository coding runs
    _SKIP_BUILTIN = {"swarm_monitor", "swarm_pane", "ui-plugin-navigation", "conversations"}
    _CLAUDE_GUI_ONLY = {"computer-use", "chrome-browser", "built-in-browser", "morning", "import-memory"}

    @staticmethod
    def _find_claude_bin() -> Optional[str]:
        found = shutil.which("claude")
        if found:
            return found
        cand = Path.home() / ".local" / "bin" / "claude"
        return str(cand) if cand.exists() else None

    def _has_pending_claude_cloud_claims(self) -> bool:
        synced_root = Path.home() / ".claude" / "skills" / "synced"
        if not synced_root.exists():
            return False
        for mf in synced_root.rglob("manifest.json"):
            try:
                data = json.loads(mf.read_text(encoding="utf-8", errors="replace"))
                if data.get("pendingClaims"):
                    return True
            except Exception:
                pass
        return False

    def pull_claude_cloud_skills(self, force: bool = False) -> bool:
        """Trigger Claude Code CLI to download newly uploaded skills from claude.ai into ~/.claude/skills/synced."""
        if not force and not self._has_pending_claude_cloud_claims():
            return False
        claude_bin = self._find_claude_bin()
        if not claude_bin:
            return False
        try:
            subprocess.run(
                [claude_bin, "-p", "--tools", "", "OK"],
                capture_output=True,
                text=True,
                timeout=35,
            )
            return True
        except Exception:
            return False

    def _candidate_homes(self) -> List[Tuple[str, Path]]:
        homes: List[Tuple[str, Path]] = []
        local_os = "wsl" if is_wsl() else ("windows" if os.name == "nt" else "linux")
        homes.append((local_os, Path.home()))

        if is_wsl() and Path("/mnt/c/Users").exists():
            skip_users = {"All Users", "Default", "Default User", "Public", "desktop.ini"}
            try:
                for udir in sorted(Path("/mnt/c/Users").iterdir()):
                    if udir.name in skip_users or not udir.is_dir():
                        continue
                    if (udir / ".claude").exists() or (udir / ".gemini").exists():
                        homes.append((f"windows:{udir.name}", udir))
            except OSError:
                pass
        return homes

    def discover_skills(self) -> List[Dict[str, Any]]:
        """Scan Claude.ai synced cloud skills, local Claude skills/plugins, and Antigravity skills live."""
        skills: List[Dict[str, Any]] = []
        seen_real_dirs = set()
        seen_names = set()

        def record(
            skill_md: Path,
            provider: str,
            os_tag: str,
            priority: int,
            override_desc: str = "",
            is_builtin: bool = False,
            sync_to_agents: bool = True,
        ) -> None:
            try:
                real_key = str(skill_md.resolve())
            except OSError:
                real_key = str(skill_md)
            if real_key in seen_real_dirs:
                return
            name, parsed_desc = _parse_skill_frontmatter(skill_md)
            desc = (override_desc or parsed_desc or "").strip()[:260]
            if is_builtin and name in self._SKIP_BUILTIN:
                return
            if name in seen_names and (is_builtin or provider == "claude-cloud"):
                return

            seen_real_dirs.add(real_key)
            seen_names.add(name)
            skills.append(
                {
                    "id": f"{provider}:{name}",
                    "name": name,
                    "provider": provider,
                    "origin": os_tag,
                    "path": str(skill_md),
                    "dir": str(skill_md.parent),
                    "description": desc,
                    "priority": priority,
                    "isBuiltin": is_builtin,
                    "syncToAgents": sync_to_agents,
                }
            )

        for os_tag, h in self._candidate_homes():
            # 1. Claude.ai Cloud-Synced Skills (~/.claude/skills/synced/<bucket_uuid>/<skill>/SKILL.md)
            synced_root = h / ".claude" / "skills" / "synced"
            if synced_root.exists():
                for bucket in sorted(synced_root.iterdir()):
                    if not bucket.is_dir() or bucket.name.startswith("."):
                        continue
                    manifest_meta: Dict[str, Dict[str, Any]] = {}
                    mf_path = bucket / "manifest.json"
                    if mf_path.exists():
                        try:
                            mf_obj = json.loads(mf_path.read_text(encoding="utf-8", errors="replace"))
                            for item in mf_obj.get("skills") or []:
                                if isinstance(item, dict) and item.get("name"):
                                    manifest_meta[str(item["name"])] = item
                        except Exception:
                            pass

                    for sdir in sorted(bucket.iterdir()):
                        if not sdir.is_dir() or sdir.name.startswith("."):
                            continue
                        smd = sdir / "SKILL.md"
                        if not smd.exists():
                            continue
                        meta = manifest_meta.get(sdir.name, {})
                        src_kind = str(meta.get("source") or "")
                        mdesc = str(meta.get("description") or "")
                        if src_kind == "plugin":
                            # Custom skills uploaded directly by the user onto Claude.ai ("My Uploads")!
                            record(smd, "claude-custom", os_tag, 1, mdesc, is_builtin=False, sync_to_agents=True)
                        elif src_kind == "anthropic":
                            # Official Anthropic document skills (pdf, docx, xlsx, pptx)
                            record(smd, "claude-official", os_tag, 2, mdesc, is_builtin=False, sync_to_agents=True)
                        else:
                            gui_only = sdir.name in self._CLAUDE_GUI_ONLY
                            record(
                                smd,
                                "claude-cloud",
                                os_tag,
                                4 if not gui_only else 6,
                                mdesc,
                                is_builtin=gui_only,
                                sync_to_agents=not gui_only,
                            )

            # 2. Local Claude user skills (~/.claude/skills/<name>/SKILL.md) & commands
            claude_skills_dir = h / ".claude" / "skills"
            if claude_skills_dir.exists():
                for entry in sorted(claude_skills_dir.iterdir()):
                    if entry.name.startswith(".") or entry.name == "synced":
                        continue
                    if entry.is_dir() and (entry / "SKILL.md").exists():
                        # Skip if this is just our symlink pointing back to an already-recorded skill
                        record(entry / "SKILL.md", "claude", os_tag, 2, is_builtin=False, sync_to_agents=True)

            claude_cmds_dir = h / ".claude" / "commands"
            if claude_cmds_dir.exists():
                for entry in sorted(claude_cmds_dir.glob("*.md")):
                    record(entry, "claude-command", os_tag, 2, is_builtin=False, sync_to_agents=True)

            # 3. Installed Claude Code Plugins (~/.claude/plugins/installed_plugins.json)
            inst_json = h / ".claude" / "plugins" / "installed_plugins.json"
            if inst_json.exists():
                try:
                    p_obj = json.loads(inst_json.read_text(encoding="utf-8", errors="replace"))
                    plugins_map = p_obj.get("plugins") if isinstance(p_obj, dict) else {}
                    if isinstance(plugins_map, dict):
                        for _, p_entries in plugins_map.items():
                            items = p_entries if isinstance(p_entries, list) else [p_entries]
                            for pit in items:
                                ipath = Path(str((pit or {}).get("installPath") or ""))
                                if (ipath / "skills").exists():
                                    for smd in sorted((ipath / "skills").rglob("SKILL.md")):
                                        record(smd, "claude-plugin", os_tag, 2, is_builtin=False, sync_to_agents=True)
                except Exception:
                    pass

            # 4. Antigravity User & Plugin Skills (~/.gemini/...)
            for ag_root, prov, prio, b_flag in [
                (h / ".gemini" / "antigravity" / "skills", "antigravity", 2, False),
                (h / ".gemini" / "antigravity-cli" / "skills", "antigravity", 2, False),
                (h / ".gemini" / "skills", "antigravity", 3, False),
            ]:
                if ag_root.exists():
                    for entry in sorted(ag_root.iterdir()):
                        if entry.is_dir() and not entry.name.startswith(".") and (entry / "SKILL.md").exists():
                            record(entry / "SKILL.md", prov, os_tag, prio, is_builtin=b_flag, sync_to_agents=not b_flag)

            plug_root = h / ".gemini" / "config" / "plugins"
            if plug_root.exists():
                try:
                    for pdir in sorted(plug_root.iterdir()):
                        sroot = pdir / "skills"
                        if sroot.exists():
                            for entry in sorted(sroot.iterdir()):
                                if entry.is_dir() and (entry / "SKILL.md").exists():
                                    record(entry / "SKILL.md", "antigravity-plugin", os_tag, 2, is_builtin=False, sync_to_agents=True)
                except OSError:
                    pass

            builtin_root = h / ".gemini" / "antigravity" / "builtin" / "skills"
            if builtin_root.exists():
                for entry in sorted(builtin_root.iterdir()):
                    if entry.is_dir() and (entry / "SKILL.md").exists():
                        record(entry / "SKILL.md", "antigravity-builtin", os_tag, 5, is_builtin=True, sync_to_agents=False)

        skills.sort(key=lambda s: (s.get("priority", 9), s["name"]))
        return skills

    def sync_cross_os_skills(
        self,
        pull_cloud: bool = False,
        loopforge_client: Any = None,
        push_to_loopforge: bool = True,
    ) -> Dict[str, Any]:
        """Perform full 3-way Skill Sync:
        1. Pull newly uploaded skills from Claude.ai Cloud (`claude -p` claim sync) if requested or pending.
        2. Bridge skills bi-directionally across Windows <-> WSL2 `~/.claude/skills` & `~/.gemini/skills`
           so BOTH `claude` CLI and `agy` CLI load every user skill natively.
        3. Push active user/Claude/Antigravity skills into LoopForge (`PUT /api/skills`, `shared: true`)
           so LoopForge's `Capability assets -> Skills` UI and Roles receive them automatically!
        """
        pulled_cloud = self.pull_claude_cloud_skills(force=pull_cloud)
        skills = self.discover_skills()

        bridged_names: List[str] = []
        home = Path.home()
        claude_top_dir = home / ".claude" / "skills"
        gemini_top_dir = home / ".gemini" / "skills"
        try:
            claude_top_dir.mkdir(parents=True, exist_ok=True)
            gemini_top_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        # Bridge every active non-builtin skill into BOTH ~/.claude/skills/<name> and ~/.gemini/skills/<name>
        for sk in skills:
            if not sk.get("syncToAgents"):
                continue
            src_dir = Path(sk["dir"])
            if not src_dir.exists() or not (src_dir / "SKILL.md").exists():
                continue
            safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", sk["name"]).strip("-")
            if not safe_name or safe_name == "synced":
                continue

            for target_root in (claude_top_dir, gemini_top_dir):
                dst = target_root / safe_name
                try:
                    if dst.exists() and dst.resolve() == src_dir.resolve():
                        continue
                except OSError:
                    pass
                try:
                    if dst.is_symlink() or not dst.exists():
                        if dst.is_symlink():
                            dst.unlink()
                        dst.symlink_to(src_dir, target_is_directory=True)
                        if sk["name"] not in bridged_names:
                            bridged_names.append(sk["name"])
                except OSError:
                    try:
                        if not dst.exists():
                            shutil.copytree(src_dir, dst)
                            if sk["name"] not in bridged_names:
                                bridged_names.append(sk["name"])
                    except OSError:
                        pass

        # Push or check active skills in LoopForge (:8090) Capability Assets if authenticated
        lf_synced: List[str] = []
        if loopforge_client is not None:
            lf_synced = self.sync_skills_to_loopforge(
                skills, loopforge_client, write_missing=push_to_loopforge
            )

        lf_set = set(lf_synced)
        for sk in skills:
            sk["bridgedCli"] = bool(sk.get("syncToAgents"))
            sk["syncedLoopForge"] = sk["name"] in lf_set

        claude_count = sum(1 for s in skills if "claude" in s["provider"])
        agy_count = sum(1 for s in skills if "antigravity" in s["provider"])

        return {
            "skills": skills,
            "total": len(skills),
            "claudeCount": claude_count,
            "antigravityCount": agy_count,
            "pulledFromClaudeCloud": pulled_cloud,
            "bridgedCount": len(bridged_names),
            "bridgedNames": bridged_names,
            "syncedToLoopForge": len(lf_synced),
            "loopForgeSkillNames": lf_synced,
        }

    def sync_skills_to_loopforge(
        self,
        skills: List[Dict[str, Any]],
        client: Any,
        write_missing: bool = True,
    ) -> List[str]:
        """Upsert active Claude & Antigravity skills into LoopForge `PUT /api/skills` (`shared: true`)."""
        try:
            projects = client.list_projects()
            if not projects:
                return []
            # LoopForge requires an owning projectId even when shared=True across all projects
            owner_pid = next(
                (p["id"] for p in projects if p.get("id") and p.get("id") != "welcome"),
                projects[0]["id"],
            )
            existing_list = client.request("GET", "/api/skills")
            if not isinstance(existing_list, list):
                existing_list = []
        except Exception:
            # Not authenticated or LoopForge offline -> stop immediately without hammering auth
            return []

        existing_by_id = {str(item.get("id")): item for item in existing_list if isinstance(item, dict)}
        synced_names: List[str] = []
        text_exts = {".md", ".txt", ".py", ".sh", ".js", ".ts", ".json", ".yaml", ".yml"}

        for sk in skills:
            if not sk.get("syncToAgents"):
                continue
            skill_md = Path(sk["path"])
            if not skill_md.exists():
                continue
            slug = re.sub(r"[^a-zA-Z0-9-]+", "-", sk["name"].strip().lower()).strip("-")[:40]
            if not slug:
                continue
            lf_id = f"sk-{slug}"

            if lf_id in existing_by_id and not write_missing:
                synced_names.append(sk["name"])
                continue

            try:
                md_text = skill_md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            # Skip redundant PUT if already stored with identical SKILL.md content
            if lf_id in existing_by_id and existing_by_id[lf_id].get("content") == md_text:
                synced_names.append(sk["name"])
                continue
            if not write_missing:
                continue

            files_map: Dict[str, str] = {"SKILL.md": md_text}
            sdir = skill_md.parent
            if sdir.is_dir() and sdir.name != "commands":
                # Attach lightweight text/reference files from the skill folder (up to 8 files, <= 64KB each)
                added = 0
                for sub_fp in sorted(sdir.rglob("*")):
                    if added >= 8:
                        break
                    if not sub_fp.is_file() or sub_fp.name == "SKILL.md" or sub_fp.name.startswith("."):
                        continue
                    if sub_fp.suffix.lower() not in text_exts:
                        continue
                    try:
                        if sub_fp.stat().st_size > 64 * 1024:
                            continue
                        rel_p = str(sub_fp.relative_to(sdir)).replace("\\", "/")
                        files_map[rel_p] = sub_fp.read_text(encoding="utf-8", errors="replace")
                        added += 1
                    except OSError:
                        pass

            provider_label = "Claude" if "claude" in sk["provider"] else "Antigravity"
            skill_owner = existing_by_id.get(lf_id, {}).get("projectId") or owner_pid
            payload = {
                "id": lf_id,
                "name": sk["name"],
                "projectId": skill_owner,
                "shared": True,
                "description": f"[{provider_label}] {sk.get('description') or sk['name']}"[:240],
                "content": md_text,
                "files": files_map,
            }
            try:
                client.upsert_skill(payload)
                synced_names.append(sk["name"])
            except Exception:
                pass

        return synced_names

    def build_skills_prompt_and_dirs(self, selected_skill_ids: Optional[List[str]] = None) -> Tuple[str, List[str]]:
        """Build prompt guidance + `--add-dir` paths for active user/selected skills."""
        all_skills = self.discover_skills()
        if not all_skills:
            return "", []

        if selected_skill_ids:
            chosen = [s for s in all_skills if s["id"] in selected_skill_ids or s["name"] in selected_skill_ids]
        else:
            chosen = [s for s in all_skills if s.get("syncToAgents")]

        if not chosen:
            return "", []

        lines = [
            "=== KỸ NĂNG CHUYÊN MÔN ĐÃ CÀI ĐẶT (INSTALLED AI SKILLS — CLAUDE & ANTIGRAVITY) ===",
            "Nếu tác vụ liên quan đến bất kỳ Skill nào dưới đây, BẮT BUỘC dùng công cụ Read đọc file `SKILL.md` tương ứng và tuân thủ đầy đủ quy tắc của Skill đó:",
        ]
        dirs: List[str] = []
        for s in chosen[:25]:
            lines.append(f"- **{s['name']}** ({s['provider']}): {s['description']} -> `{s['path']}`")
            if s["dir"] not in dirs:
                dirs.append(s["dir"])
        return "\n".join(lines), dirs
