"""파일을 고칠 때마다 도는 코드 모양 검사 훅."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness import edit_hook as eh

HOOK = Path(eh.__file__).resolve()


def test_edited_files_from_claude_and_codex_inputs():
    assert eh.edited_files({"tool_input": {"file_path": "/r/ml/a.py", "content": "x"}}) == ["/r/ml/a.py"]
    patch = "*** Begin Patch\n*** Update File: ml/a.py\n@@\n-x\n+y\n*** Add File: libs/b.py\n+z\n*** End Patch\n"
    assert eh.edited_files({"tool_input": {"input": patch}}) == ["ml/a.py", "libs/b.py"]
    assert eh.edited_files({"tool_input": {"command": "*** Update File: a.py\n*** Move to: web/store/b.py\n"}}) == [
        "a.py", "web/store/b.py"]
    assert eh.edited_files({}) == []


def test_check_folder_picks_longest_and_skips_others():
    assert eh.check_folder("web/recommendation_api/x/y.py") == "web/recommendation_api"
    assert eh.check_folder("ml/rec_model/a.py") == "ml"
    assert eh.check_folder("docs/a.py") is None and eh.check_folder("web/monitoring/a.py") is None


def test_file_problems_only_for_that_file_and_only_new_or_worse():
    baseline = {"a.py|C901|f": [12], "b.py|C901|g": [20]}
    assert eh.file_problems(baseline, {"a.py|C901|f": [12], "b.py|C901|g": [30]}, "a.py") == []
    assert "12에서 15로" in eh.file_problems(baseline, {"a.py|C901|f": [15]}, "a.py")[0]
    assert "0건에서 1건" in eh.file_problems({}, {"a.py|PLR0913|h": [7]}, "a.py")[0]


def _run(payload: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True,
                          encoding="utf-8", check=False, timeout=120)


def test_hook_never_blocks_on_bad_input_or_non_python(tmp_path):
    assert _run({}).returncode == 0
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    assert _run({"cwd": str(tmp_path), "tool_input": {"file_path": "a.txt"}}).returncode == 0
    bad = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True, check=False)
    assert bad.returncode == 0


@pytest.mark.skipif(eh._ruff() is None, reason="ruff 또는 uvx가 없다")
def test_hook_reports_new_complex_function_and_passes_frozen_one(tmp_path):
    repo = tmp_path / "team"
    (repo / "ml").mkdir(parents=True)
    (repo / "harness" / "baselines").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    many = "def f(a, b, c, d, e, g, h, i):\n    return a\n"  # 인자 8개(기준 5개)
    target = repo / "ml" / "m.py"
    target.write_text(many, encoding="utf-8")
    out = _run({"cwd": str(repo), "tool_input": {"file_path": str(target)}})
    assert out.returncode == 2 and "PLR0913" in out.stderr and "m.py" in out.stderr
    (repo / "harness" / "baselines" / "ml.json").write_text(json.dumps({"m.py|PLR0913|f": [8]}), encoding="utf-8")
    assert _run({"cwd": str(repo), "tool_input": {"file_path": str(target)}}).returncode == 0
