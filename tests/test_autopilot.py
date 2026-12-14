"""End-to-end automated tests for LoopForge Autopilot (all 4 autonomous mechanisms)."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from autopilot_engine import AutopilotEngine
from loop_templates import ensure_autopilot_workflow


class MockLoopForgeState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.valid_token = "afp_test_token_123"
        self.valid_login = "khai"
        self.valid_password = "secret"
        self.projects = [
            {
                "id": "stm32-fx3u-taegwang",
                "key": "SFUT",
                "name": "STM32_FX3U_TAEGWANG",
                "defaultRepositoryId": "repo-stm32",
            }
        ]
        self.repositories = [
            {
                "id": "repo-stm32",
                "projectId": "stm32-fx3u-taegwang",
                "name": "STM32_FX3U_TaeGwang",
                "url": "",
                "defaultBranch": "main",
            }
        ]
        self.executors = [
            {"id": "claude-code", "kind": "cli"},
            {"id": "agy-cli", "kind": "cli"},
        ]
        self.skills: Dict[str, Dict[str, Any]] = {}
        self.agents: Dict[str, Dict[str, Any]] = {}
        self.workflows: Dict[str, Dict[str, Any]] = {
            "wf-existing": {
                "id": "wf-existing",
                "projectId": "stm32-fx3u-taegwang",
                "sandboxProfileId": "host-sandbox",
            }
        }
        self.issues: Dict[str, Dict[str, Any]] = {}
        self.comments: Dict[str, List[str]] = {}
        self.runs: Dict[str, Dict[str, Any]] = {}
        self.issue_runs: Dict[str, List[str]] = {}
        self.run_seq = 0


def make_mock_handler(mock: MockLoopForgeState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def _send(self, code: int, body: Any, headers: Dict[str, str] | None = None) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if headers:
                for k, v in headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _is_authed(self) -> bool:
            auth = self.headers.get("Authorization", "")
            cookie = self.headers.get("Cookie", "")
            if auth == f"Bearer {mock.valid_token}":
                return True
            if "lf_session=valid_cookie" in cookie:
                return True
            return False

        def _read_json(self) -> Dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            p = parsed.path
            if p == "/api/health":
                self._send(200, {"ok": True})
                return
            if not self._is_authed():
                self._send(401, {"error": "authentication required"})
                return

            with mock.lock:
                if p == "/api/projects":
                    self._send(200, mock.projects)
                elif p.startswith("/api/projects/"):
                    pid = p.split("/")[3]
                    found = next((x for x in mock.projects if x["id"] == pid), None)
                    if found:
                        self._send(200, found)
                    else:
                        self._send(404, {"error": "project not found"})
                elif p == "/api/repositories":
                    self._send(200, mock.repositories)
                elif p == "/api/agents":
                    self._send(200, list(mock.agents.values()))
                elif p == "/api/skills":
                    self._send(200, list(mock.skills.values()))
                elif p == "/api/workflows":
                    self._send(200, list(mock.workflows.values()))
                elif p.startswith("/api/workflows/"):
                    wf_id = p.split("/")[-1]
                    if wf_id in mock.workflows:
                        self._send(200, mock.workflows[wf_id])
                    else:
                        self._send(404, {"error": "not found"})
                elif p == "/api/executors":
                    self._send(200, mock.executors)
                elif p.startswith("/api/issues/") and p.endswith("/runs"):
                    iid = p.split("/")[3]
                    rids = mock.issue_runs.get(iid, [])
                    self._send(200, [mock.runs[r] for r in reversed(rids)])
                elif p.startswith("/api/runs/"):
                    rid = p.split("/")[3]
                    self._send(200, mock.runs[rid])
                else:
                    self._send(404, {"error": p})

        def do_PUT(self) -> None:
            if not self._is_authed():
                self._send(401, {"error": "authentication required"})
                return
            body = self._read_json()
            p = urlparse(self.path).path
            with mock.lock:
                if p == "/api/agents":
                    mock.agents[body["id"]] = body
                    self._send(200, body)
                elif p == "/api/skills":
                    mock.skills[body["id"]] = body
                    self._send(200, body)
                elif p == "/api/workflows":
                    mock.workflows[body["id"]] = body
                    self._send(200, body)
                elif p == "/api/issues":
                    mock.issues[body["id"]] = body
                    self._send(200, body)
                elif p == "/api/projects":
                    idx = next((i for i, x in enumerate(mock.projects) if x["id"] == body["id"]), -1)
                    if idx >= 0:
                        mock.projects[idx] = body
                    else:
                        mock.projects.append(body)
                    self._send(200, body)
                else:
                    self._send(404, {"error": p})

        def do_POST(self) -> None:
            p = urlparse(self.path).path
            body = self._read_json()
            if p == "/api/auth/password":
                if body.get("login") == mock.valid_login and body.get("password") == mock.valid_password:
                    self._send(200, {"ok": True}, {"Set-Cookie": "lf_session=valid_cookie; Path=/; HttpOnly"})
                else:
                    self._send(401, {"error": "invalid credentials"})
                return

            if not self._is_authed():
                self._send(401, {"error": "authentication required"})
                return

            with mock.lock:
                if p.startswith("/api/workflows/") and p.endswith("/publish"):
                    wf_id = p.split("/")[3]
                    mock.workflows[wf_id]["status"] = "published"
                    self._send(200, mock.workflows[wf_id])
                elif p.startswith("/api/issues/") and p.endswith("/dispatch"):
                    iid = p.split("/")[3]
                    mock.run_seq += 1
                    rid = f"run-{mock.run_seq:03d}"
                    run_obj = {
                        "id": rid,
                        "issueId": iid,
                        "status": "running",
                        "reworkCount": 0,
                        "nodes": {
                            "plan": {"status": "succeeded"},
                            "implement": {"status": "running"},
                        },
                    }
                    mock.runs[rid] = run_obj
                    mock.issue_runs.setdefault(iid, []).append(rid)
                    self._send(200, {"runId": rid, "run": run_obj})
                elif p.startswith("/api/issues/") and p.endswith("/comments"):
                    iid = p.split("/")[3]
                    mock.comments.setdefault(iid, []).append(body.get("body", ""))
                    self._send(200, {"ok": True})
                elif p == "/api/repositories":
                    rid = body.get("id") or f"repo-{len(mock.repositories) + 1}"
                    repo_obj = {
                        "id": rid,
                        "projectId": body["projectId"],
                        "name": body["name"],
                        "cloneUrl": body.get("cloneUrl") or body.get("repoUrl") or "",
                        "url": body.get("repoUrl") or body.get("cloneUrl") or "",
                        "defaultBranch": body.get("defaultBranch") or "main",
                    }
                    mock.repositories.append(repo_obj)
                    self._send(200, repo_obj)
                else:
                    self._send(404, {"error": p})

    return Handler


class AutopilotEndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.mock_lf = MockLoopForgeState()
        self.lf_server = ThreadingHTTPServer(("127.0.0.1", 0), make_mock_handler(self.mock_lf))
        self.lf_port = self.lf_server.server_address[1]
        self.lf_url = f"http://127.0.0.1:{self.lf_port}"
        self.lf_thread = threading.Thread(target=self.lf_server.serve_forever, daemon=True)
        self.lf_thread.start()

        self.engine: AutopilotEngine | None = None

    def tearDown(self) -> None:
        if self.engine is not None:
            self.engine.close()
        self.lf_server.shutdown()
        self.lf_server.server_close()
        self.tmpdir.cleanup()

    def test_full_4_mechanisms_autonomous_pipeline(self) -> None:
        def fake_llm(prompt: str, cwd: Path | None, engine: str) -> str:
            if "tasks" in prompt and "epic_title" in prompt:
                return json.dumps(
                    {
                        "epic_title": "Triển khai ZRN/DZRN FNC 156 cho PLC STM32",
                        "architecture_summary": "Firmware dùng plc_interp.c và timer pulse Y0/Y2.",
                        "default_verify_command": "ctest --output-on-failure",
                        "tasks": [
                            {
                                "seq_num": 1,
                                "title": "Giải mã opcode ZRN/DZRN trong plc_interp.c",
                                "depends_on": [],
                                "specification": "Thêm handler FNC 156 và kiểm tra toán hạng S1, S2, S3, D.",
                                "acceptance_criteria": "Pass bộ test decode opcode.",
                                "verify_command": "",
                            },
                            {
                                "seq_num": 2,
                                "title": "Điều khiển giảm tốc DOG switch và ngắt dừng xung",
                                "depends_on": [1],
                                "specification": "Chuyển từ tốc độ S1 xuống S2 khi gặp cảm biến S3 và dừng khi nhả.",
                                "acceptance_criteria": "Xung dừng chính xác, cờ M8029 bật.",
                                "verify_command": "",
                            },
                            {
                                "seq_num": 3,
                                "title": "Tích hợp thanh ghi D8140 và kiểm thử toàn trình",
                                "depends_on": [2],
                                "specification": "Reset thanh ghi vị trí D8140=0 khi ZRN hoàn tất.",
                                "acceptance_criteria": "100% CTest pass.",
                                "verify_command": "",
                            },
                        ],
                    },
                    ensure_ascii=False,
                )
            if "Báo Cáo Nghiệm Thu Tổng Kết" in prompt:
                return "## Báo cáo nghiệm thu\nĐã hoàn thành đầy đủ lệnh ZRN/DZRN FNC 156 với 100% CTest xanh."
            return "Hàm `plc_exec_zrn()` nằm trong `firmware/core/plc_interp.c` và reset `D8140 = 0` khi gặp sườn xuống DOG."

        engine = AutopilotEngine(
            data_dir=Path(self.tmpdir.name),
            loopforge_url=self.lf_url,
            poll_interval_sec=60.0,
            llm_runner=fake_llm,
        )
        self.engine = engine

        # 1. Test Password Cookie Auth + Token Auth
        st_pwd = engine.configure_auth(self.lf_url, mode="password", login="khai", password="secret")
        self.assertTrue(st_pwd["authenticated"])
        st_tok = engine.configure_auth(self.lf_url, mode="token", token="afp_test_token_123")
        self.assertTrue(st_tok["authenticated"])

        # 2. Create Epic -> Decomposes into 3 Tasks + Installs Zero-Gate Verified LOOP + Auto-dispatches Task #1
        created = engine.create_epic(
            project_id="stm32-fx3u-taegwang",
            goal_prompt="Bổ sung lệnh về gốc ZRN/DZRN FNC 156 đầy đủ cho board PLC STM32.",
        )
        epic_id = created["id"]

        for _ in range(40):
            detail = engine.get_epic_detail(epic_id)
            if detail["status"] == "running" and detail["tasks"] and detail["tasks"][0]["status"] == "running":
                break
            time.sleep(0.05)

        detail = engine.get_epic_detail(epic_id)
        self.assertEqual(detail["status"], "running")
        self.assertEqual(len(detail["tasks"]), 3)

        # Verify Mechanism 2: Zero-gate workflow has hard_verify_gate with onFailure="reject" -> "implement"
        wf_id = detail["workflow_id"]
        wf = self.mock_lf.workflows[wf_id]
        self.assertEqual(wf["status"], "published")
        node_types = [n["type"] for n in wf["nodes"]]
        self.assertNotIn("approval", node_types)
        gate_node = next(n for n in wf["nodes"] if n["id"] == "hard_verify_gate")
        self.assertEqual(gate_node["onFailure"], "reject")
        self.assertEqual(gate_node["rejectTo"], "implement")

        # Verify Task #1 is running on LoopForge
        t1 = detail["tasks"][0]
        self.assertEqual(t1["status"], "running")
        self.assertEqual(t1["attempts"], 1)

        # 3. Complete Task #1 -> tick_once() must automatically dispatch Task #2 with Task #1 handoff context!
        with self.mock_lf.lock:
            self.mock_lf.runs[t1["run_id"]]["status"] = "succeeded"

        engine.tick_once()
        detail = engine.get_epic_detail(epic_id)
        self.assertEqual(detail["tasks"][0]["status"], "done")
        self.assertEqual(detail["tasks"][1]["status"], "running")

        # Verify Task #2 Issue description received handoff context from Task #1
        t2_issue = self.mock_lf.issues[detail["tasks"][1]["issue_id"]]
        self.assertIn("Bàn giao Ngữ cảnh", t2_issue["description"])
        self.assertIn("Task #1", t2_issue["description"])

        # 4. Simulate transient failure on Task #2 -> Autopilot must self-heal rerun automatically!
        t2_first_run = detail["tasks"][1]["run_id"]
        with self.mock_lf.lock:
            self.mock_lf.runs[t2_first_run]["status"] = "failed"
            self.mock_lf.runs[t2_first_run]["error"] = "unit test edge case timeout"

        engine.tick_once()
        detail = engine.get_epic_detail(epic_id)
        self.assertEqual(detail["tasks"][1]["status"], "running")
        self.assertEqual(detail["tasks"][1]["attempts"], 2)
        self.assertNotEqual(detail["tasks"][1]["run_id"], t2_first_run)

        # Now Task #2 succeeds on attempt 2 -> Task #3 auto-dispatches
        with self.mock_lf.lock:
            self.mock_lf.runs[detail["tasks"][1]["run_id"]]["status"] = "succeeded"
        engine.tick_once()
        detail = engine.get_epic_detail(epic_id)
        self.assertEqual(detail["tasks"][1]["status"], "done")
        self.assertEqual(detail["tasks"][2]["status"], "running")

        # Task #3 succeeds -> Epic automatically finalizes to 'completed' with Executive Report!
        with self.mock_lf.lock:
            self.mock_lf.runs[detail["tasks"][2]["run_id"]]["status"] = "succeeded"
        engine.tick_once()
        detail = engine.get_epic_detail(epic_id)
        self.assertEqual(detail["status"], "completed")
        self.assertIn("Báo cáo nghiệm thu", detail["final_report"])

        # 5. Test Mechanism 4: Grounded Project Q&A Chat after completion
        ans = engine.ask_project_qa(epic_id, "Lệnh ZRN nằm ở file nào và xử lý thanh ghi D8140 ra sao?")
        self.assertEqual(ans["role"], "assistant")
        self.assertIn("plc_exec_zrn", ans["content"])
        detail_after_qa = engine.get_epic_detail(epic_id)
        self.assertEqual(len(detail_after_qa["qa_messages"]), 2)

    def test_circuit_breaker_halts_safely_on_repeated_task_failure(self) -> None:
        def fake_llm(prompt: str, cwd: Path | None, engine: str) -> str:
            return json.dumps(
                {
                    "epic_title": "Test Circuit Breaker",
                    "architecture_summary": "Test summary",
                    "default_verify_command": "false",
                    "tasks": [
                        {
                            "seq_num": 1,
                            "title": "Task gây lỗi liên tiếp",
                            "depends_on": [],
                            "specification": "Spec 1",
                            "acceptance_criteria": "Pass",
                            "verify_command": "",
                        },
                        {
                            "seq_num": 2,
                            "title": "Task 2 không được chạy khi Task 1 gãy",
                            "depends_on": [1],
                            "specification": "Spec 2",
                            "acceptance_criteria": "Pass",
                            "verify_command": "",
                        },
                    ],
                }
            )

        engine = AutopilotEngine(
            data_dir=Path(self.tmpdir.name),
            loopforge_url=self.lf_url,
            poll_interval_sec=60.0,
            llm_runner=fake_llm,
        )
        self.engine = engine
        engine.configure_auth(self.lf_url, mode="token", token="afp_test_token_123")
        created = engine.create_epic(project_id="stm32-fx3u-taegwang", goal_prompt="Kiểm tra cầu dao an toàn")
        epic_id = created["id"]

        for _ in range(40):
            d = engine.get_epic_detail(epic_id)
            if d["status"] == "running" and d["tasks"] and d["tasks"][0]["status"] == "running":
                break
            time.sleep(0.05)

        # Attempt 1 fails -> auto self-heal attempt 2
        d = engine.get_epic_detail(epic_id)
        with self.mock_lf.lock:
            self.mock_lf.runs[d["tasks"][0]["run_id"]]["status"] = "failed"
        engine.tick_once()

        # Attempt 2 fails -> circuit breaker trips -> Epic becomes 'blocked', Task 2 stays 'pending'
        d = engine.get_epic_detail(epic_id)
        self.assertEqual(d["tasks"][0]["attempts"], 2)
        with self.mock_lf.lock:
            self.mock_lf.runs[d["tasks"][0]["run_id"]]["status"] = "failed"
        engine.tick_once()

        d = engine.get_epic_detail(epic_id)
        self.assertEqual(d["status"], "blocked")
        self.assertEqual(d["tasks"][0]["status"], "failed")
        self.assertEqual(d["tasks"][1]["status"], "pending")

    def test_v11_zero_upload_ref_paths_and_auto_gdrive_delivery(self) -> None:
        from skills_manager import inspect_reference_paths

        # Create a local reference folder with a technical datasheet excerpt (zero-upload)
        ref_dir = Path(self.tmpdir.name) / "local_datasheets"
        ref_dir.mkdir(parents=True, exist_ok=True)
        (ref_dir / "fx3u_register_spec.md").write_text(
            "Thanh ghi D8140 lưu tọa độ xung Y0 32-bit, reset về 0 khi hoàn thành ZRN.",
            encoding="utf-8",
        )
        drive_sync_dir = Path(self.tmpdir.name) / "mock_google_drive"

        inspected = inspect_reference_paths(str(ref_dir))
        self.assertTrue(inspected["allValid"])
        self.assertEqual(inspected["items"][0]["fileCount"], 1)

        seen_prompts: List[str] = []

        def fake_llm(prompt: str, cwd: Path | None, engine: str) -> str:
            seen_prompts.append(prompt)
            if "tasks" in prompt and "epic_title" in prompt:
                return json.dumps(
                    {
                        "epic_title": "Test Reference Docs & Auto Drive Upload",
                        "architecture_summary": "Đã đọc fx3u_register_spec.md từ đĩa cứng.",
                        "default_verify_command": "true",
                        "tasks": [
                            {
                                "seq_num": 1,
                                "title": "Cập nhật xử lý D8140 theo tài liệu máy",
                                "depends_on": [],
                                "specification": "Xử lý D8140",
                                "acceptance_criteria": "Pass",
                                "verify_command": "",
                            }
                        ],
                    }
                )
            return "## Báo cáo nghiệm thu hoàn chỉnh\nĐã đối chiếu đúng tài liệu D8140."

        engine = AutopilotEngine(
            data_dir=Path(self.tmpdir.name) / "engine_data",
            loopforge_url=self.lf_url,
            poll_interval_sec=60.0,
            llm_runner=fake_llm,
        )
        self.engine = engine
        engine.configure_auth(self.lf_url, mode="token", token="afp_test_token_123")
        engine.save_delivery_settings(
            {
                "gdriveMode": "local_folder",
                "gdriveLocalDir": str(drive_sync_dir),
            }
        )

        # Create a dummy local source repo so deliverable .zip is packaged too
        local_src = Path(self.tmpdir.name) / "sample_repo"
        local_src.mkdir()
        (local_src / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
        self.mock_lf.repositories[0]["url"] = str(local_src)

        created = engine.create_epic(
            project_id="stm32-fx3u-taegwang",
            goal_prompt="Làm theo tài liệu fx3u_register_spec.md",
            ref_paths=[str(ref_dir)],
            auto_push_github=False,
            auto_upload_gdrive=True,
        )
        epic_id = created["id"]

        for _ in range(40):
            d = engine.get_epic_detail(epic_id)
            if d["status"] == "running" and d["tasks"] and d["tasks"][0]["status"] == "running":
                break
            time.sleep(0.05)

        # Confirm zero-upload local reference content was injected into Decomposer & LoopForge Issue!
        self.assertTrue(any("D8140" in p and "ZERO-UPLOAD" in p for p in seen_prompts))
        d = engine.get_epic_detail(epic_id)
        issue_desc = self.mock_lf.issues[d["tasks"][0]["issue_id"]]["description"]
        self.assertIn("fx3u_register_spec.md", issue_desc)

        # Finish Task #1 -> Epic completes and automatically uploads .zip + Report to Google Drive!
        with self.mock_lf.lock:
            self.mock_lf.runs[d["tasks"][0]["run_id"]]["status"] = "succeeded"
        engine.tick_once()

        d = engine.get_epic_detail(epic_id)
        self.assertEqual(d["status"], "completed")
        self.assertTrue(bool(d["gdrive_delivery_url"]))
        uploaded_files = list(drive_sync_dir.rglob("*"))
        self.assertTrue(any(f.suffix == ".zip" for f in uploaded_files))
        self.assertTrue(any(f.name.endswith("BAO_CAO_NGHIEM_THU.md") for f in uploaded_files))

    def test_create_loopforge_project_and_attach_repository(self) -> None:
        engine = AutopilotEngine(
            data_dir=Path(self.tmpdir.name) / "proj_test",
            loopforge_url=self.lf_url,
            poll_interval_sec=60.0,
        )
        self.engine = engine
        engine.configure_auth(self.lf_url, mode="token", token="afp_test_token_123")

        res = engine.create_loopforge_project_with_repo(
            name="Điều khiển Servo 6 Bậc",
            description="Dự án điều khiển robot 6 trục",
            repo_mode="custom_url",
            repo_url="https://github.com/example/servo-6dof.git",
            default_branch="main",
        )
        proj = res["project"]
        repo = res["repository"]
        self.assertEqual(proj["id"], "dieu-khien-servo-6-bac")
        self.assertEqual(proj["key"], "DKS6B")
        self.assertEqual(repo["name"], "servo-6dof")
        self.assertEqual(proj["defaultRepositoryId"], repo["id"])


if __name__ == "__main__":
    unittest.main()
