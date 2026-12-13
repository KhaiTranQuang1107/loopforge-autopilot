# 🚀 LoopForge Autopilot — Autonomous Epic-to-Delivery Layer

> **Give ONE high-level project goal → AI surveys your real codebase, decomposes it into a sequential Task DAG, implements & passes deterministic build/test gates, performs adversarial code review, auto-advances from Task 1 to Task N without human prompting, and answers grounded Q&A when 100% done.**

**LoopForge Autopilot** là lớp điều phối Kỹ sư AI Tự hành A → Z chạy trực tiếp bên trên nền tảng [**Tencent/LoopForge**](https://github.com/Tencent/LoopForge). Không cần cài thêm thư viện ngoài (`Zero external pip dependencies` — thuần Python 3.10+ Standard Library + SQLite WAL).

---

## ✨ Kiến trúc 4 Cơ chế Tự hành (4 Core Autonomous Mechanisms)

```mermaid
flowchart LR
    Goal["1. Đề bài tổng (1 Prompt)"] --> Decomp["Epic Decomposer<br/>Khảo sát Repo thật & Tách cây Task DAG"]
    Decomp --> Loop["LoopForge Zero-Gate LOOP<br/>Plan -> Code -> Hard Test Gate -> Adversarial Review"]
    Loop -->|"Exit != 0 (Tự sửa)"| Loop
    Loop -->|"Task k Pass & Merge"| Next["Auto-Advance Daemon<br/>Bàn giao ngữ cảnh -> Kích hoạt Task k+1"]
    Next -->|"Còn Task"| Loop
    Next -->|"Hoàn tất 100% Task"| QA["AI_PROJECT_MEMORY.md<br/>+ Báo cáo Nghiệm thu & Chat Hỏi Đáp"]
```

1. **Epic Decomposer (Tự khảo sát & Tách cây Task DAG):**
   Đồng bộ mã nguồn thực tế của dự án, đọc cấu trúc thư mục & tài liệu kiến trúc để chia đề bài lớn thành chuỗi `Task #1..#N` theo thứ tự phụ thuộc (`depends_on`), đồng thời tự tạo toàn bộ Requirements trên LoopForge.
2. **Zero-Human-Gate Verified LOOP (Cổng Kiểm Chứng Cứng):**
   Tự động cài đặt và xuất bản workflow `Autonomous-Verified-Delivery` gồm 4 chặng:
   * `1. Architect`: Lập kế hoạch `.autopilot/task_plan.md` từ codebase + bộ nhớ dự án.
   * `2. Implementer`: Viết code sản xuất + Unit Test đầy đủ.
   * `3. Hard Script Gate`: Chạy biên dịch & kiểm thử thực tế (`CMake/CTest`, `Go`, `Rust`, `Node/npm`, `Pytest/Unittest`, hoặc `.autopilot/verify.sh`). Nếu mã thoát `!= 0`, tự động `rejectTo: "implement"` (`targeted_fix`) ép AI đọc log lỗi tự sửa.
   * `4. Adversarial Reviewer`: Phiên AI độc lập kiểm định chéo `git diff`, đúc kết tri thức vào `docs/AI_PROJECT_MEMORY.md` và merge sạch lên nhánh đích.
3. **Zero-Touch Auto-Advance & Circuit Breaker (Tự chuyển tiếp & Cầu dao an toàn):**
   Trình điều phối nền theo dõi LoopForge mỗi 8 giây. Ngay khi `Task k` hoàn tất, hệ thống tự trích xuất commit/kết quả để bàn giao ngữ cảnh sang `Task k+1` và chạy tiếp mà không cần con người can thiệp. Nếu một Task lỗi lặp lại quá ngưỡng tự phục hồi (`Self-Heal Rerun`), cầu dao an toàn sẽ tạm dừng Epic để bảo vệ mã nguồn.
4. **Project Memory, Auto-Delivery (GitHub + Google Drive) & Grounded Q&A:**
   Khi hoàn thành 100% các Task, hệ thống tự tổng hợp **Báo cáo Nghiệm thu Tổng kết**, tự động đẩy code + báo cáo lên **GitHub**, đóng gói `.zip` tải lên **Google Drive** của bạn, và mở khung chat **Hỏi Đáp Dự Án** truy vấn trực tiếp trên mã nguồn thật.

### 🆕 Điểm nổi bật bản v1.1
* **🧩 Tự động Nhận diện & Đồng bộ Skills (Claude Code & Antigravity):** Quét trực tiếp `~/.claude/skills` và `~/.gemini/.../skills` trên cả Windows lẫn WSL2 (tự bắc cầu symlink sang WSL2 CLI mà không cần khởi động lại web).
* **📚 Trỏ trực tiếp Tài liệu / Thư mục nặng trên máy (Zero-Upload):** Dán thẳng đường dẫn ổ cứng (`D:\Datasheets\...` hoặc `/home/...`), tự động dịch chéo đường dẫn Windows ↔ WSL2 và cấp quyền `--add-dir` để AI đọc tài liệu hàng GB ngay tại chỗ với 0 byte upload.
* **🐙 + ☁️ Tự động Bàn giao GitHub & Google Drive:** Hỗ trợ đẩy tự động vào repo GitHub hiện có (hoặc tự tạo repo mới) và tải gói `.zip` + Báo cáo nghiệm thu lên Google Drive qua 4 chế độ (Google Apps Script 45 giây, Google Drive Desktop Folder, REST API OAuth2, hoặc `rclone`).

---

## 🛠️ Yêu cầu hệ thống (Prerequisites)

* **Python 3.10+** (không cần `pip install` bất kỳ gói thứ ba nào).
* **Git** đã cài trên máy chạy server.
* Một instance [**LoopForge**](https://github.com/Tencent/LoopForge) đang chạy (mặc định tại `http://127.0.0.1:8090`) kèm `agentflow-runner` đã kết nối.
* Ít nhất 1 AI CLI đã đăng nhập trên máy host để phục vụ bước Khảo sát chia Task & Chat Q&A:
  * **Claude Code CLI** (`claude`) hoặc **Antigravity CLI** (`agy`).

---

## ⚡ Cài đặt & Chạy nhanh (Quick Start)

### Cách 1: Chạy trực tiếp (Linux / WSL2 / macOS)

```bash
git clone https://github.com/KhaiTranQuang1107/loopforge-autopilot.git
cd loopforge-autopilot
chmod +x start.sh
./start.sh
```

### Cách 2: Chạy trên Windows

```bat
git clone https://github.com/KhaiTranQuang1107/loopforge-autopilot.git
cd loopforge-autopilot
start.bat
```

### Cách 3: Cài làm dịch vụ chạy nền tự động `systemd` (Linux / WSL2 Ubuntu)

```bash
python3 deploy_wsl.py
```

Sau khi khởi chạy, mở trình duyệt tại: 👉 **http://localhost:8095**

---

## 📖 Hướng dẫn sử dụng nhanh trên Giao diện Web

1. Bấm **Kết nối LoopForge** ở góc phải trên cùng → Đăng nhập bằng **Tài khoản / Mật khẩu LoopForge** hoặc dán **Personal Access Key (`afp_...`)** tạo trong `LoopForge -> Settings -> Access keys`.
2. Bấm **+ Giao Đề Bài Dự Án Mới** → Chọn Project & Repository từ LoopForge → Nhập **Đề bài tổng** → Bấm **🚀 Khởi Chạy Tự Hành A → Z**.
3. Theo dõi tiến độ tự động trên **Tab 1 (Cây Task DAG)**, đọc sổ tay kiến trúc trên **Tab 2 (`AI_PROJECT_MEMORY.md`)**, và đặt câu hỏi nghiệm thu tại **Tab 3 (Hỏi Đáp Kết Quả Dự Án)**.

---

## 🧪 Kiểm thử tự động (Automated End-to-End Tests)

Bộ test tích hợp sẵn Mock LoopForge Server kiểm tra toàn trình cả 4 cơ chế và Circuit Breaker:

```bash
python3 -m unittest discover -s tests -v
```

---

## 📂 Cấu trúc thư mục

```text
├── autopilot_engine.py   # Bộ máy phân rã DAG, Auto-Advance Daemon, Self-Heal & Grounded Q&A
├── loop_templates.py     # Trình cài đặt 3 Role & Zero-Gate Hard Verification LOOP vào LoopForge
├── loopforge_client.py   # Thread-safe LoopForge REST Client (Cookie Session & Bearer Token)
├── server.py             # HTTP/REST API Server (cổng mặc định 8095)
├── deploy_wsl.py         # Trình cài đặt systemd user service tự động trên Linux/WSL2
├── static/               # Giao diện Web Dark-Mode (HTML/CSS/JS thuần, không phụ thuộc CDN)
└── tests/                # Bộ kiểm thử End-to-End (unittest)
```

## 📄 Giấy phép (License)

Phát hành theo giấy phép [MIT License](./LICENSE).
