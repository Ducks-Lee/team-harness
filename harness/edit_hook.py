"""파일을 고칠 때마다 도는 코드 모양 검사(에이전트 훅). push 직전 검사와 같은 판정을 고친 파일 하나에만 한다.

Claude Code PostToolUse(Edit|Write|MultiEdit)와 Codex PostToolUse(apply_patch)가 부른다. 훅 입력(JSON)을 표준 입력으로 받는다.
  - 고친 .py 파일이 검사 폴더(local_plan.RUFF_FOLDERS) 안이면 ruff로 코드 모양(복잡도·분기·중첩·인자·길이)과,
    폴더에 계층 규칙이 있으면 금지 import를 센다.
  - 코드 모양은 팀 저장소 harness/baselines의 기존 위반 목록과 비교해 새 위반이나 악화만 알린다(ruff_baseline.compare).
  - 알릴 것이 있으면 이유를 표준 오류에 쓰고 종료 코드 2로 끝난다. 두 도구 모두 이 내용을 에이전트에게 돌려준다.
  - 하네스나 ruff가 없거나 오류가 나면 조용히 0으로 끝나 작업을 막지 않는다. Docker를 쓰지 않는다.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent)) if str(Path(__file__).resolve().parent.parent) not in sys.path else None

from harness.local_plan import RUFF_FOLDERS
from harness.ruff_baseline import (
    LAYER_RULES,
    SHAPE_RULES,
    baseline_name,
    compare,
    has_layer_rule,
    summarize,
)

_PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update) File: (.+)$|^\*\*\* Move to: (.+)$", re.MULTILINE)
TIMEOUT_SECONDS = 20


# ---- 판단 (외부 호출 없음) ----

def edited_files(payload: dict) -> list[str]:
    """훅 입력에서 고친 파일 경로를 꺼낸다. Claude Code는 file_path, Codex apply_patch는 패치 본문의 파일 머리."""
    tool_input = payload.get("tool_input") or {}
    found = []
    if isinstance(tool_input, dict) and isinstance(tool_input.get("file_path"), str):
        found.append(tool_input["file_path"])
    texts = [v for v in (tool_input.values() if isinstance(tool_input, dict) else [tool_input]) if isinstance(v, str)]
    for text in texts:
        for m in _PATCH_FILE.finditer(text):
            found.append((m.group(1) or m.group(2)).strip())
    return list(dict.fromkeys(found))


def check_folder(rel_path: str) -> str | None:
    """파일이 든 검사 폴더(가장 긴 것). 검사 대상이 아니면 None."""
    hits = [f for f in RUFF_FOLDERS if rel_path.startswith(f + "/")]
    return max(hits, key=len) if hits else None


def file_problems(baseline: dict[str, list[int]], current: dict[str, list[int]], rel_in_folder: str) -> list[str]:
    """이 파일의 항목만 기존 목록과 비교한다."""
    def mine(table):
        return {k: v for k, v in table.items() if k.split("|", 1)[0] == rel_in_folder}
    return compare(mine(baseline), mine(current))


def message(rel_path: str, problems: list[str]) -> str:
    return (f"[하네스] {rel_path}의 코드 모양이 기준보다 나빠졌다. push 직전 검사에서도 실패하므로 지금 고친다.\n"
            + "\n".join(f"  - {p}" for p in problems)
            + "\n  함수를 나누거나 분기·중첩·인자를 줄인다. 검사 끄기 주석(noqa)은 세지 않는다.")


# ---- 외부 연결 ----

RUFF_VERSION = "0.17.7"  # 검사 이미지(docker/data/Dockerfile)와 같은 판으로 센다


def _ruff() -> list[str] | None:
    import shutil
    if shutil.which("uvx"):
        return ["uvx", f"ruff@{RUFF_VERSION}"]
    if shutil.which("ruff"):
        return ["ruff"]
    return None


def run_ruff_file(folder: Path, rel: str, rules: tuple[str, ...]) -> list[dict] | None:
    ruff = _ruff()
    if not ruff:
        return None
    proc = subprocess.run([*ruff, "check", "--select", ",".join(rules), "--preview", "--ignore-noqa",
                           "--output-format", "json", "--exit-zero", "--no-cache", "--", rel],
                          cwd=folder, capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
                          check=False)
    if proc.returncode != 0:
        return None
    found = json.loads(proc.stdout or "[]")
    return None if any(not item.get("code") for item in found) else found  # 문법 오류면 판정하지 않는다


def team_root(start: Path) -> Path | None:
    proc = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                          encoding="utf-8", check=False)
    return Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None


def is_ignored(root: Path, rel_path: str) -> bool:
    try:
        out = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", rel_path], capture_output=True, timeout=10,
                             check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0


def check_file(path: Path) -> list[str]:
    """고친 파일 하나를 검사해 알릴 문장 목록을 돌려준다. 판정할 수 없으면 빈 목록."""
    if path.suffix != ".py" or not path.is_file():
        return []
    root = team_root(path.parent)
    if root is None:
        return []
    rel_path = path.resolve().relative_to(root.resolve()).as_posix()
    if is_ignored(root, rel_path):  # push 검사도 git이 무시하는 파일은 보지 않는다
        return []
    folder_name = check_folder(rel_path)
    if folder_name is None:
        return []
    folder = root / folder_name
    rel = rel_path[len(folder_name) + 1:]
    config = folder / "ruff.toml"
    layered = config.is_file() and has_layer_rule(config.read_text(encoding="utf-8"))
    found = run_ruff_file(folder, rel, SHAPE_RULES + (LAYER_RULES if layered else ()))
    if found is None:
        return []
    problems = [f"계층 위반 {rel_path}:{i['location']['row']} {i['message']}" for i in found if i["code"] in LAYER_RULES]
    base_path = root / "harness" / "baselines" / baseline_name(folder, root)
    baseline = json.loads(base_path.read_text(encoding="utf-8")) if base_path.is_file() else {}
    current = summarize(found, folder, lambda p: p.read_text(encoding="utf-8"))
    return problems + file_problems(baseline, current, rel)


def main() -> int:
    try:
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        payload = json.loads(sys.stdin.read() or "{}")
        cwd = Path(payload.get("cwd") or ".")
        lines = []
        for name in edited_files(payload):
            path = Path(name) if Path(name).is_absolute() else cwd / name
            problems = check_file(path)
            if problems:
                lines.append(message(str(path), problems))
        if lines:
            print("\n".join(lines), file=sys.stderr)
            return 2
    except Exception:  # noqa: BLE001 - 훅 오류로 에이전트 작업을 막지 않는다
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
