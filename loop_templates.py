"""Zero-Human-Gate Autonomous LOOP & Role installer for LoopForge.

Installs a 4-stage disciplined engineering pipeline into any LoopForge project:
  1. [Agent]  autopilot-planner   : Reads codebase + docs/AI_PROJECT_MEMORY.md -> .autopilot/task_plan.md
  2. [Agent]  autopilot-coder     : Implements code + unit tests with self-healing AgentLoopPolicy
  3. [Script] hard_verify_gate    : Deterministic build/test gate (onFailure="reject" -> implement)
  4. [Agent]  autopilot-reviewer  : Independent adversarial diff review + updates docs/AI_PROJECT_MEMORY.md
                                    + merges verified commit cleanly onto target integration branch
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from loopforge_client import LoopForgeClient


HARD_VERIFY_SHELL_SCRIPT = r"""#!/usr/bin/env bash
set -euo pipefail

echo "=== [Autopilot Hard Verification Gate] Checking repository: $(pwd) ==="

# 1. Reject unresolved merge conflict markers in tracked files
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  if git grep -n '^<<<<<<< ' -- . ':!.autopilot/*' 2>/dev/null; then
    echo "FAIL: Unresolved git merge conflict markers detected!" >&2
    exit 1
  fi
fi

# 2. Custom project/epic verification hook takes top priority if present
if [ -f ".autopilot/verify.sh" ]; then
  echo "Running custom .autopilot/verify.sh ..."
  bash .autopilot/verify.sh
  echo "=== [PASS] Custom .autopilot/verify.sh succeeded ==="
  exit 0
fi

RAN_ANY=0

# 3. Auto-detect C/C++ CMake + CTest (e.g. STM32 PLC firmware core tests)
if [ -f "CMakeLists.txt" ] && command -v cmake >/dev/null 2>&1; then
  echo "Detected CMakeLists.txt -> Building & running CTest..."
  cmake -B build_autopilot_verify
  cmake --build build_autopilot_verify --parallel
  ctest --test-dir build_autopilot_verify --output-on-failure
  rm -rf build_autopilot_verify
  RAN_ANY=1
fi

# 4. Auto-detect Go
if [ -f "go.mod" ] && command -v go >/dev/null 2>&1; then
  echo "Detected go.mod -> Running go test ./..."
  go test ./...
  RAN_ANY=1
fi

# 5. Auto-detect Rust
if [ -f "Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  echo "Detected Cargo.toml -> Running cargo test..."
  cargo test
  RAN_ANY=1
fi

# 6. Auto-detect Node.js
if [ -f "package.json" ] && command -v npm >/dev/null 2>&1; then
  if node -e 'const p=require("./package.json"); process.exit(p.scripts && p.scripts.test && !p.scripts.test.includes("no test specified") ? 0 : 1)' 2>/dev/null; then
    echo "Detected package.json test script -> Running npm test..."
    npm test
    RAN_ANY=1
  fi
  if node -e 'const p=require("./package.json"); process.exit(p.scripts && p.scripts.build ? 0 : 1)' 2>/dev/null; then
    echo "Detected package.json build script -> Running npm run build..."
    npm run build
    RAN_ANY=1
  fi
fi

# 7. Auto-detect Python pytest / unittest
if { [ -f "pytest.ini" ] || [ -f "pyproject.toml" ] || [ -d "tests" ]; } && command -v python3 >/dev/null 2>&1; then
  if ls tests/test_*.py test_*.py >/dev/null 2>&1; then
    if command -v pytest >/dev/null 2>&1; then
      echo "Detected Python tests -> Running pytest..."
      pytest -q
      RAN_ANY=1
    else
      echo "Detected Python tests -> Running python3 -m unittest..."
      python3 -m unittest discover -v
      RAN_ANY=1
    fi
  fi
fi

if [ "$RAN_ANY" -eq 0 ]; then
  echo "No standard build system auto-detected; verifying git status & syntax..."
  if command -v python3 >/dev/null 2>&1; then
    for pyf in $(find . -maxdepth 3 -name '*.py' -not -path './.*'); do
      python3 -m py_compile "$pyf"
    done
  fi
fi

echo "=== [PASS] Hard Verification Gate passed cleanly ==="
"""


def _slug(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9-]+", "-", text.strip().lower()).strip("-")
    return s[:32] or "default"


def _pick_executors(
    existing_agents: List[Dict[str, Any]],
    executors: List[Dict[str, Any]],
    preferred_planner: str = "",
    preferred_coder: str = "",
) -> Tuple[str, str]:
    """Choose working executorIds already configured in LoopForge."""
    project_execs = [a.get("executorId", "") for a in existing_agents if a.get("executorId")]
    catalog_execs = [e.get("id", "") for e in executors if e.get("id") and e.get("kind") != "mock"]
    all_known = [x for x in (project_execs + catalog_execs) if x]

    def find_match(pref: str, fallbacks: List[str]) -> str:
        if pref and pref in all_known:
            return pref
        for fb in fallbacks:
            for k in all_known:
                if fb in k.lower():
                    return k
        return all_known[0] if all_known else (pref or "claude-code")

    planner_exec = find_match(preferred_planner, ["agy", "claude", "codex", "codebuddy"])
    coder_exec = find_match(preferred_coder, ["claude", "agy", "codex", "codebuddy"])
    return planner_exec, coder_exec


def _pick_sandbox(existing_workflows: List[Dict[str, Any]], project_id: str) -> Tuple[str, bool]:
    """Inherit the working sandboxProfileId from the project's existing workflows."""
    for wf in existing_workflows:
        if wf.get("projectId") == project_id and wf.get("sandboxProfileId"):
            return wf["sandboxProfileId"], False
    for wf in existing_workflows:
        if wf.get("sandboxProfileId"):
            return wf["sandboxProfileId"], False
    return "generic-docker", False


def ensure_autopilot_workflow(
    client: LoopForgeClient,
    project_id: str,
    target_branch: str = "main",
    preferred_planner_exec: str = "",
    preferred_coder_exec: str = "",
    bound_skill_ids: List[str] | None = None,
) -> Dict[str, Any]:
    """Create or update the zero-human-gate Autonomous-Verified-Delivery LOOP in LoopForge."""
    slug = _slug(project_id)
    wf_id = f"wf-autopilot-{slug}"
    planner_id = f"ag-autopilot-planner-{slug}"
    coder_id = f"ag-autopilot-coder-{slug}"
    reviewer_id = f"ag-autopilot-reviewer-{slug}"

    existing_agents = client.list_agents(project_id)
    existing_wfs = client.list_workflows(project_id)
    executors = client.list_executors()
    if bound_skill_ids is None:
        lf_skills = client.list_skills(project_id)
        bound_skill_ids = [
            s["id"]
            for s in lf_skills
            if s.get("id") and (s.get("shared") or s.get("projectId") == project_id)
        ][:20]

    planner_exec, coder_exec = _pick_executors(
        existing_agents, executors, preferred_planner_exec, preferred_coder_exec
    )
    sandbox_id, auto_sandbox = _pick_sandbox(existing_wfs, project_id)

    agent_versions = {a["id"]: int(a.get("version") or 1) for a in existing_agents if "id" in a}

    # 1. Role: Planner & Spec Architect
    planner_agent = {
        "id": planner_id,
        "name": "Autopilot Architect & Planner",
        "version": agent_versions.get(planner_id, 1),
        "projectId": project_id,
        "executorId": planner_exec,
        "description": "Khảo sát codebase + docs/AI_PROJECT_MEMORY.md và lập kế hoạch kỹ thuật chi tiết cho Task.",
        "prompt": (
            "You are the Lead Software/Firmware Architect in a zero-human-intervention autonomous pipeline.\n"
            "1. Read `docs/AI_PROJECT_MEMORY.md` (if present) and relevant repository docs/code to understand "
            "existing invariants, naming conventions, memory budgets, and prior completed tasks.\n"
            "2. If the Issue lists Local Reference Paths on the host machine or Installed AI `SKILL.md` files, "
            "read them directly from disk (`Read` / `Grep` / `Bash`) to honor all domain specs and skills.\n"
            "3. Analyze the current Issue / Task requirement carefully. Stay strictly within this Task's scope.\n"
            "4. Sync with the latest target branch (`git fetch origin` and ensure your working tree builds cleanly on top of latest `"
            + target_branch
            + "` if needed).\n"
            "5. If the Issue specifies a custom verification command, write it into `.autopilot/verify.sh` (`chmod +x`).\n"
            "6. Create `.autopilot/task_plan.md` containing:\n"
            "   - Exact files to create/modify and why\n"
            "   - Data structures, edge cases, and architectural invariants to preserve\n"
            "   - Concrete unit/integration test cases to add or update\n"
            "   - Exact verification commands that must pass with 0 errors/warnings.\n"
            "Do NOT leave open questions for a human — make clean engineering decisions consistent with the codebase."
        ),
        "rules": [],
        "skills": list(bound_skill_ids or []),
        "mcpServers": [],
        "loop": {
            "enabled": True,
            "maxIterations": 2,
            "exitCondition": "all_gates_pass",
            "onExhausted": "fail",
        },
        "verification": [
            {
                "id": "plan-file-exists",
                "name": "Verify .autopilot/task_plan.md exists",
                "mode": "command",
                "executionScope": "repositories",
                "commands": ["test -s .autopilot/task_plan.md"],
                "required": True,
                "onFailure": "loop",
            }
        ],
    }

    # 2. Role: Autonomous Implementer
    coder_agent = {
        "id": coder_id,
        "name": "Autopilot Implementer",
        "version": agent_versions.get(coder_id, 1),
        "projectId": project_id,
        "executorId": coder_exec,
        "description": "Viết code chuẩn sản xuất + unit test đầy đủ và tự sửa lỗi biên dịch/test.",
        "prompt": (
            "You are a Senior Systems & Application Engineer in an autonomous delivery pipeline.\n"
            "1. Read `.autopilot/task_plan.md` and `docs/AI_PROJECT_MEMORY.md`.\n"
            "2. If you are invoked on a rework/rejection cycle, read the failure logs or reviewer findings "
            "carefully and fix EVERY reported root cause.\n"
            "3. Implement the complete feature/fix cleanly with production-grade error handling, zero placeholders, "
            "and zero regressions.\n"
            "4. Write or update thorough automated tests covering normal flows, boundary values, and error paths.\n"
            "5. Run the project's build & test suite yourself in the terminal and fix all compiler warnings/test "
            "failures BEFORE finishing your turn."
        ),
        "rules": [],
        "skills": list(bound_skill_ids or []),
        "mcpServers": [],
        "loop": {
            "enabled": True,
            "maxIterations": 4,
            "exitCondition": "executor_success",
            "onExhausted": "fail",
        },
        "verification": [],
    }

    # 3. Role: Adversarial Reviewer, Memory Distiller & Branch Integrator
    reviewer_agent = {
        "id": reviewer_id,
        "name": "Autopilot Adversarial Reviewer & Shipper",
        "version": agent_versions.get(reviewer_id, 1),
        "projectId": project_id,
        "executorId": planner_exec,
        "description": "Review phản biện độc lập, cập nhật docs/AI_PROJECT_MEMORY.md và tích hợp code đã kiểm chứng.",
        "prompt": (
            "You are an Independent Adversarial Code Reviewer and Release Integrator.\n"
            "You run in a separate session from the Implementer. Never rubber-stamp incomplete work.\n\n"
            "STEP 1 — ADVERSARIAL AUDIT:\n"
            "- Inspect `git status` and `git diff` against the Issue specification and `.autopilot/task_plan.md`.\n"
            "- Verify all requirements are implemented (no TODO stubs, no broken invariants, no skipped tests, "
            "no security/memory bugs).\n"
            "- Re-run the test suite if anything looks suspicious.\n"
            "- If ANY requirement is missing or buggy:\n"
            "  Write detailed actionable findings into `.autopilot/review_findings.md`, write `REJECTED` into "
            "`.autopilot/review_verdict.txt`, and exit so the pipeline bounces back to the Implementer.\n\n"
            "STEP 2 — PROJECT MEMORY DISTILLATION (only when 100% of checks pass):\n"
            "- Create or append to `docs/AI_PROJECT_MEMORY.md` a concise structured section for this completed Task:\n"
            "  `## [Completed Task] <Task Title>`\n"
            "  - Summary of what was built & architectural choices\n"
            "  - Key files/functions/APIs added or modified\n"
            "  - Verification commands & test results\n"
            "  - Notes/constraints for subsequent tasks.\n\n"
            "STEP 3 — CLEAN GIT COMMIT & INTEGRATION:\n"
            "- Remove temporary scratch files `.autopilot/task_plan.md` and `.autopilot/review_findings.md` "
            "(keep `.autopilot/review_verdict.txt` with `APPROVED` outside git commit or gitignored, or write it after push).\n"
            "- Stage and commit all source, test, and `docs/AI_PROJECT_MEMORY.md` changes with a clear commit message.\n"
            "- Push the current work branch to `origin`, AND also push/fast-forward merge the verified commit onto "
            "`origin/" + target_branch + "` (`git fetch origin " + target_branch + "` -> rebase if needed -> "
            "`git push origin HEAD:" + target_branch + "`) so the next sequential task in the Epic builds directly on your verified code!\n"
            "- Finally, write `APPROVED` into `.autopilot/review_verdict.txt`."
        ),
        "rules": [],
        "skills": list(bound_skill_ids or []),
        "mcpServers": [],
        "loop": {
            "enabled": False,
            "maxIterations": 1,
            "exitCondition": "all_gates_pass",
            "onExhausted": "fail",
        },
        "verification": [
            {
                "id": "review-approved-gate",
                "name": "Adversarial Reviewer Verdict == APPROVED",
                "mode": "command",
                "executionScope": "repositories",
                "commands": [
                    "grep -q '^APPROVED' .autopilot/review_verdict.txt && rm -rf .autopilot"
                ],
                "required": True,
                "onFailure": "reject",
            }
        ],
    }

    client.upsert_agent(planner_agent)
    client.upsert_agent(coder_agent)
    client.upsert_agent(reviewer_agent)

    current_wf = client.get_workflow(wf_id)
    wf_payload: Dict[str, Any] = {
        "id": wf_id,
        "name": "Autonomous-Verified-Delivery (Zero Human Gate)",
        "projectId": project_id,
        "version": int(current_wf.get("version") or 1) if current_wf else 1,
        "revision": int(current_wf.get("revision") or 0) if current_wf else 0,
        "status": "draft",
        "tags": ["autopilot", "autonomous", "verified"],
        "description": (
            "LOOP tự hành 4 chặng không cần người canh: "
            "Plan -> Implement -> Hard Script Build/Test Gate -> Adversarial Review + Memory + Merge."
        ),
        "nodes": [
            {
                "id": "plan",
                "name": "1. Khảo sát & Lập kế hoạch",
                "type": "agent",
                "metricStage": "clarification",
                "agentId": planner_id,
                "maxAttempts": 2,
                "maxReworks": 1,
                "position": {"x": 80, "y": 180},
            },
            {
                "id": "implement",
                "name": "2. Viết Code & Unit Test",
                "type": "agent",
                "metricStage": "development",
                "agentId": coder_id,
                "maxAttempts": 2,
                "maxReworks": 4,
                "position": {"x": 380, "y": 180},
            },
            {
                "id": "hard_verify_gate",
                "name": "3. Cổng Build & Test Cứng",
                "type": "script",
                "metricStage": "testing",
                "executionScope": "repositories",
                "scriptLanguage": "shell",
                "script": HARD_VERIFY_SHELL_SCRIPT,
                "onFailure": "reject",
                "rejectTo": "implement",
                "retryStrategy": "targeted_fix",
                "maxAttempts": 1,
                "maxReworks": 3,
                "position": {"x": 680, "y": 180},
            },
            {
                "id": "review_and_ship",
                "name": "4. Review Phản Biện & Lưu Tri Thức",
                "type": "agent",
                "metricStage": "testing",
                "agentId": reviewer_id,
                "onFailure": "reject",
                "rejectTo": "implement",
                "retryStrategy": "targeted_fix",
                "maxAttempts": 2,
                "maxReworks": 2,
                "position": {"x": 980, "y": 180},
            },
        ],
        "edges": [
            {"id": "e-plan-impl", "source": "plan", "target": "implement", "when": "success"},
            {"id": "e-impl-gate", "source": "implement", "target": "hard_verify_gate", "when": "success"},
            {"id": "e-gate-rev", "source": "hard_verify_gate", "target": "review_and_ship", "when": "success"},
        ],
    }
    if auto_sandbox:
        wf_payload["autoSelectSandbox"] = True
    else:
        wf_payload["sandboxProfileId"] = sandbox_id

    saved_wf = client.upsert_workflow(wf_payload)
    published_wf = client.publish_workflow(wf_id)
    return {
        "workflowId": wf_id,
        "plannerExecutor": planner_exec,
        "coderExecutor": coder_exec,
        "sandboxProfileId": sandbox_id,
        "workflow": published_wf or saved_wf,
    }
