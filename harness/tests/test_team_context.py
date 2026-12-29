"""대화 기록 수집(harness/team_context) 시험. Node판(PM 저장소 tools/team-context)과 결과가 같은지도 본다."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from harness.team_context import app, files
from harness.team_context import domain as d
from harness.team_context.jsjson import js_number, parse, stringify
from harness.team_context.redact import redact_jsonl, redact_string

FIXTURES = Path(__file__).parent / "fixtures" / "team_context"
NODE_TOOL = Path(os.environ.get("TEAM_CONTEXT_NODE_DIR", "C:/encore_project/final_project/tools/team-context"))
REPO = "C:/team/repo"
HOUR_MS = 3600_000


def test_redaction_matches_node_output_byte_for_byte():
    """고정 입력을 Node판 redactJsonl로 가린 결과(expected.jsonl)와 바이트까지 같아야 한다."""
    got = redact_jsonl(files.read_text(FIXTURES / "input.jsonl"))
    expected = files.read_text(FIXTURES / "expected.jsonl")
    assert got == expected
    assert files.sha256(got) == files.sha256(expected)


def test_redact_string_rules():
    s = redact_string("API_KEY=abcd1234efgh5678 kim@example.com 192.168.0.7 127.0.0.1 password=${DB_PASSWORD}")
    assert "abcd1234" not in s and "<이메일>" in s and "<내부IP>" in s and "127.0.0.1" in s and "${DB_PASSWORD}" in s
    assert redact_string('"inputTokens": 123456789') == '"inputTokens": 123456789'
    assert redact_string("TOKEN=ab12cd34ef56") == "TOKEN=***"


def test_js_numbers_and_key_order():
    assert [js_number(x) for x in (1.0, 1e21, 1e-7, 0.1, -0.0, 1e20, 123e-20, 5e-324)] == [
        "1", "1e+21", "1e-7", "0.1", "0", "100000000000000000000", "1.23e-18", "5e-324"]
    assert stringify(parse('{"b":1,"2":2,"a":[1.50,{}],"1":null}')) == '{"1":null,"2":2,"b":1,"a":[1.5,{}]}'
    assert stringify({"s": {"a": 1}, "e": []}, indent=1) == '{\n "s": {\n  "a": 1\n },\n "e": []\n}'


def _session(path: Path, lines, age_ms: float, now_ms: float):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
    t = (now_ms - age_ms) / 1000
    os.utime(path, (t, t))


def _user(text, cwd="C:\\team\\repo"):
    return {"type": "user", "cwd": cwd, "message": {"content": text}}


def _make_sessions(root: Path, now_ms: float) -> dict:
    claude, codex = root / "claude", root / "codex"
    mine = claude / d.claude_folder_name(REPO)
    _session(mine / "s1.jsonl", [_user("접속 192.168.0.7 확인 token=abcdefgh1234")], 3 * HOUR_MS, now_ms)
    _session(mine / "s2.jsonl", [_user("아직 진행 중")], 10 * 60_000, now_ms)
    _session(claude / d.claude_folder_name("C:/other") / "o.jsonl", [_user("다른 프로젝트", "C:\\other")], 3 * HOUR_MS, now_ms)
    _session(Path(str(mine) + "-x") / "x.jsonl", [_user("비슷한 이름", "C:\\team\\repo-x")], 3 * HOUR_MS, now_ms)
    day = codex / "2026" / "12" / "15"
    _session(day / "rollout-a.jsonl", [{"type": "session_meta", "payload": {"id": "cx1", "cwd": "C:\\team\\repo\\ml"}}],
             3 * HOUR_MS, now_ms)
    _session(day / "rollout-b.jsonl", [{"type": "session_meta", "payload": {"id": "cx2", "cwd": "C:\\elsewhere"}}],
             3 * HOUR_MS, now_ms)
    _session(day / "rollout-c.jsonl", [{"type": "session_meta", "payload": {"cwd": "\\\\?\\C:\\team\\repo"}}],
             3 * HOUR_MS, now_ms)
    return {"member": "kim", "repoPaths": [REPO], "claudeProjectsDir": str(claude), "codexSessionsDir": str(codex),
            "archiveDir": str(root / "archive"), "minIdleMinutes": 120}


def test_collect_picks_project_sessions_redacts_skips_and_updates(tmp_path):
    now = int(time.time() * 1000)
    cfg = _make_sessions(tmp_path, now)
    assert app.collect(cfg, files, now, "pc1") == {"new": 3, "updated": 0, "skipped": 0, "notIdle": 1}
    saved = (tmp_path / "archive" / "kim" / "claude" / "s1.jsonl").read_text(encoding="utf-8")
    assert "192.168" not in saved and "<내부IP>" in saved and "abcdefgh1234" not in saved
    assert (tmp_path / "archive" / "kim" / "codex" / "rollout-c.jsonl").is_file()  # 세션 번호가 없으면 파일 이름
    assert app.collect(cfg, files, now, "pc1") == {"new": 0, "updated": 0, "skipped": 3, "notIdle": 1}
    mine = Path(cfg["claudeProjectsDir"]) / d.claude_folder_name(REPO)
    _session(mine / "s1.jsonl", [_user("접속 192.168.0.7 확인 token=abcdefgh1234"), _user("이어서")], 3 * HOUR_MS, now)
    assert app.collect(cfg, files, now, "pc1") == {"new": 0, "updated": 1, "skipped": 2, "notIdle": 1}
    m = json.loads((tmp_path / "archive" / "kim" / "manifest-pc1.json").read_text(encoding="utf-8"))
    assert m["sessions"]["kim/claude/s1.jsonl"]["status"] == "updated"


def test_normalize_repo_url_matches_https_ssh_and_credentials():
    same = ["https://github.com/Team/Repo.git", "git@github.com:team/repo.git",
            "https://user:secret@github.com/team/repo/", "http://github.com/team/repo"]
    assert {d.normalize_repo_url(u) for u in same} == {"github.com/team/repo"}
    assert d.is_team_repo_url("git@github.com:team/repo.git", ["https://github.com/Team/Repo"])
    assert not d.is_team_repo_url("https://github.com/team/repo-x", ["https://github.com/team/repo"])
    assert not d.is_team_repo_url(None, ["https://github.com/team/repo"])


def test_collect_picks_team_repo_sessions_outside_set_folders(tmp_path):
    """작업 트리나 다른 위치에 받은 사본에서 연 대화도 원격 주소가 팀 저장소면 모은다."""
    now = int(time.time() * 1000)
    cfg = _make_sessions(tmp_path, now)
    team, worktree, other = tmp_path / "team", tmp_path / "wt-llm", tmp_path / "private"
    for folder, url in ((team, "https://github.com/team/repo.git"), (worktree, "git@github.com:team/repo.git"),
                        (other, "https://github.com/me/private.git")):
        folder.mkdir()
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", url], check=True)
    cfg["repoPaths"] = [str(team)]
    claude, codex = Path(cfg["claudeProjectsDir"]), Path(cfg["codexSessionsDir"]) / "2026" / "12" / "16"
    _session(claude / d.claude_folder_name(worktree) / "w.jsonl", [_user("작업 트리", str(worktree))], 3 * HOUR_MS, now)
    _session(claude / d.claude_folder_name(other) / "p.jsonl", [_user("개인 저장소", str(other))], 3 * HOUR_MS, now)
    _session(codex / "rollout-w.jsonl", [{"type": "session_meta", "payload": {"id": "cw", "cwd": str(worktree)}}],
             3 * HOUR_MS, now)
    gone = {"id": "cg", "cwd": "C:/removed-worktree", "git": {"repository_url": "https://github.com/team/repo"}}
    _session(codex / "rollout-g.jsonl", [{"type": "session_meta", "payload": gone}], 3 * HOUR_MS, now)
    priv = {"id": "cp", "cwd": "C:/x", "git": {"repository_url": "https://github.com/me/private"}}
    _session(codex / "rollout-p.jsonl", [{"type": "session_meta", "payload": priv}], 3 * HOUR_MS, now)
    # 대화에 개인 저장소 주소가 적혀 있으면, 그 폴더에 지금 팀 저장소 사본이 있어도 모으지 않는다.
    moved = {"id": "cm", "cwd": str(worktree), "git": {"repository_url": "https://github.com/me/private"}}
    _session(codex / "rollout-m.jsonl", [{"type": "session_meta", "payload": moved}], 3 * HOUR_MS, now)
    # 첫 파일에 작업 폴더가 없어도 폴더 전체를 버리지 않는다.
    late = claude / d.claude_folder_name(tmp_path / "wt-late")
    (tmp_path / "wt-late").mkdir()
    subprocess.run(["git", "init", "-q", str(tmp_path / "wt-late")], check=True)
    subprocess.run(["git", "-C", str(tmp_path / "wt-late"), "remote", "add", "origin", "https://github.com/team/repo"],
                   check=True)
    _session(late / "a-empty.jsonl", [{"type": "summary"}], 3 * HOUR_MS, now)
    _session(late / "b.jsonl", [_user("늦게 보임", str(tmp_path / "wt-late"))], 3 * HOUR_MS, now)
    # 예전 동의로 켠 설정(범위 표시 없음)은 설정한 폴더 안만 모은다.
    assert app.collect(cfg, files, now, "pc1")["new"] == 0
    cfg["scope"] = d.SCOPE_TEAM_REPO
    assert app.collect(cfg, files, now, "pc1")["new"] == 4  # 작업 폴더가 적히지 않은 파일은 예전처럼 모으지 않는다
    saved = {p.relative_to(tmp_path / "archive").as_posix() for p in (tmp_path / "archive").rglob("*.jsonl")}
    assert saved == {"kim/claude/w.jsonl", "kim/codex/cw.jsonl", "kim/codex/cg.jsonl",
                     "kim/claude/b.jsonl"}


def _hermes_db(path: Path, now_ms: float):
    con = sqlite3.connect(path)
    con.execute("create table sessions (id text primary key, source text, started_at real, last_activity_at real)")
    con.execute("create table messages (id integer primary key autoincrement, session_id text, role text, content text,"
                " tool_name text, tool_calls text, timestamp real, active integer)")
    old = (now_ms - 3 * HOUR_MS) / 1000
    for sid, source, at in (("h-talk", "discord", old), ("h-cron", "cron", old), ("h-live", "discord", now_ms / 1000)):
        con.execute("insert into sessions values (?, ?, ?, ?)", (sid, source, at, at))
        con.execute("insert into messages (session_id, role, content, timestamp, active) values (?, 'user', ?, ?, 1)",
                    (sid, f"{sid} 접속 192.168.0.7", at))
    con.execute("insert into messages (session_id, role, content, timestamp, active) values ('h-talk', 'user', '되감음', ?, 0)",
                (old,))
    con.execute("insert into messages (session_id, role, content, tool_name, timestamp, active) "
                "values ('h-talk', 'tool', ?, 'read_file', ?, 1)", ("x" * 9000, old))
    con.commit()
    con.close()


def test_collect_hermes_talks_and_extra_account_folders_only_with_team_repo_scope(tmp_path):
    now = int(time.time() * 1000)
    cfg = _make_sessions(tmp_path, now)
    home = tmp_path / "home"
    cfg["homeDir"] = str(home)
    extra = home / ".codex-2" / "sessions" / "2026" / "12" / "20"
    _session(extra / "rollout-x.jsonl", [{"type": "session_meta", "payload": {"id": "cx1", "cwd": "C:\\team\\repo"}}],
             3 * HOUR_MS, now)  # 기본 계정의 cx1과 같은 번호
    claude2 = home / ".claude-2" / "projects" / d.claude_folder_name(REPO)
    _session(claude2 / "s1.jsonl", [_user("추가 계정에서 이어 함")], 3 * HOUR_MS, now)
    hermes = tmp_path / "hermes"
    hermes.mkdir()
    _hermes_db(hermes / "state.db", now)
    # 예전 동의(범위 표시 없음, 또는 작업 트리까지만 동의한 값)로 켠 설정은 추가 계정 폴더와 Hermes 대화를 모으지 않는다.
    assert app.collect(cfg, files, now, "pc1", hermes_home=hermes)["new"] == 3
    cfg["scope"] = d.SCOPE_TEAM_REPO_V1
    assert app.collect(cfg, files, now, "pc1", hermes_home=hermes)["new"] == 0
    cfg["scope"] = d.SCOPE_TEAM_REPO
    r = app.collect(cfg, files, now, "pc1", hermes_home=hermes)
    assert r["new"] == 3 and r["notIdle"] == 2  # 진행 중인 Claude 대화 하나와 Hermes 대화 하나
    saved = {p.relative_to(tmp_path / "archive").as_posix() for p in (tmp_path / "archive").rglob("*.jsonl")}
    assert {"kim/codex/codex-2_cx1.jsonl", "kim/claude/claude-2_s1.jsonl", "kim/hermes/h-talk.jsonl"} <= saved
    assert "kim/hermes/h-cron.jsonl" not in saved and "kim/codex/cx1.jsonl" in saved
    talk = (tmp_path / "archive" / "kim" / "hermes" / "h-talk.jsonl").read_text(encoding="utf-8")
    assert "192.168" not in talk and "되감음" not in talk and len(talk) < 6000 and '"type":"hermes"' in talk
    assert files.hermes_sessions(hermes / "missing.db", ("discord",)) == []
    assert files.account_folders(home, ".codex") == [".codex-2"]


def test_hermes_jsonl_unpacks_json_so_keys_are_redacted_and_keeps_exit_code():
    tool = json.dumps({"output": "x" * 9000, "exit_code": 2, "user_id": 1234567890, "cookie": "abcdefghijkl"})
    calls = json.dumps([{"function": {"name": "terminal", "arguments": json.dumps({"command": "ls"})}}])
    text = d.hermes_jsonl([{"role": "tool", "content": tool, "tool_name": "terminal"},
                           {"role": "assistant", "content": "", "tool_calls": calls},
                           {"role": "user", "content": "{깨진 글"}])
    rows = [json.loads(x) for x in redact_jsonl(text).splitlines()]
    assert rows[0]["content"]["exit_code"] == 2 and len(rows[0]["content"]["output"]) == d.HERMES_TOOL_TEXT + 1
    assert "1234567890" not in json.dumps(rows) and "abcdefghijkl" not in json.dumps(rows)
    assert rows[1]["tool_calls"][0]["function"]["name"] == "terminal" and rows[2]["content"] == "{깨진 글"


def test_collect_skips_hermes_session_it_could_not_read(tmp_path, monkeypatch):
    now = int(time.time() * 1000)
    cfg = {**_make_sessions(tmp_path, now), "scope": d.SCOPE_TEAM_REPO, "homeDir": str(tmp_path / "nohome")}
    hermes = tmp_path / "hermes"
    hermes.mkdir()
    _hermes_db(hermes / "state.db", now)
    app.collect(cfg, files, now, "pc1", hermes_home=hermes)
    before = (tmp_path / "archive" / "kim" / "hermes" / "h-talk.jsonl").read_text(encoding="utf-8")
    monkeypatch.setattr(files, "hermes_messages", lambda db, sid: None)  # 봇이 쓰는 중이라 잠긴 경우
    with sqlite3.connect(hermes / "state.db") as con:
        con.execute("insert into messages (session_id, role, content, timestamp, active) values ('h-talk', 'user', 'x', 0, 1)")
    r = app.collect(cfg, files, now, "pc1", hermes_home=hermes)
    assert r["updated"] == 0 and (tmp_path / "archive" / "kim" / "hermes" / "h-talk.jsonl").read_text(encoding="utf-8") == before


def test_consent_enable_disable_and_collect_only_when_enabled(tmp_path):
    class FakeScheduler:
        def __init__(self):
            self.calls = []

        def register(self, at, command):
            self.calls.append(("register", at, tuple(command)))
            return True, ""

        def remove(self):
            self.calls.append(("remove",))
            return True, ""

    base, archive, sched = tmp_path / "home", tmp_path / "share", FakeScheduler()
    assert app.run_collect(base, None)[1][0].startswith("대화 기록 수집이 꺼져")  # 기본은 꺼짐
    assert app.status(base)[0] == "꺼짐"
    rc, lines = app.enable(base, "kim", [REPO], str(archive), "18:00", lambda t: True, sched, ["py", "cli.py", "collect"])
    assert rc == 1 and "보관 폴더가 없다" in lines[0] and not sched.calls
    archive.mkdir()
    shown = []
    rc, lines = app.enable(base, "kim", [REPO], str(archive), "18:00", lambda t: shown.append(t) or False, sched, ["x"])
    assert rc == 1 and "동의하지 않아" in lines[0] and not sched.calls
    assert "모으는 것" in shown[0] and "가리는 것" in shown[0] and "repo" in shown[0] and "disable" in shown[0]
    rc, _ = app.enable(base, "kim", [REPO], str(archive), "18:00", lambda t: True, sched, ["py", "cli.py", "collect"])
    assert rc == 0 and sched.calls == [("register", "18:00", ("py", "cli.py", "collect"))]
    assert app.load_config(base)["enabled"] is True
    assert app.status(base) == ("켜짐", "켜짐, 보관 폴더 있음, 마지막 모은 시각 아직 없음")
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"running": {"T-2": {"phase": "human", "path": "C:/secret/path", "started_at": "s"},
                                             "T-1": {"phase": "starting"}}}), encoding="utf-8")
    rc, lines = app.run_collect(base, state)
    assert rc == 0 and "새 대화 0개" in lines[0]
    snaps = list((archive / "kim").glob("hermes-flow-*.json"))
    snap = json.loads(snaps[0].read_text(encoding="utf-8"))
    assert [t["phase"] for t in snap["tasks"]] == ["starting", "human"] and "secret" not in snaps[0].read_text(encoding="utf-8")
    assert "마지막 모은 시각 20" in app.status(base)[1]
    assert app.disable(base, sched)[0] == 0 and ("remove",) in sched.calls
    assert app.load_config(base)["enabled"] is False and app.status(base)[0] == "꺼짐"


def test_lock_blocks_second_run(tmp_path):
    release = files.acquire_lock(tmp_path / "collect.lock")
    assert release is not None and files.acquire_lock(tmp_path / "collect.lock") is None
    release()
    assert files.acquire_lock(tmp_path / "collect.lock") is not None


NODE_SCRIPT = """
import { collect } from "file:///{tool}/src/app/collect.js";
import { withDefaults } from "file:///{tool}/src/app/config.js";
import * as files from "file:///{tool}/src/infra/files.js";
const cfg = withDefaults(JSON.parse(process.argv[2]));
console.log(JSON.stringify(await collect(cfg, files, Number(process.argv[3]), "pc1")));
"""


@pytest.mark.skipif(not shutil.which("node") or not (NODE_TOOL / "src" / "app" / "collect.js").is_file(),
                    reason="Node나 PM 저장소의 Node판 도구가 없다")
def test_collect_matches_node_collect(tmp_path):
    """같은 대화 폴더를 Node판과 이 판으로 각각 모아 보관 파일과 목록이 같은지 본다."""
    now = int(time.time() * 1000)
    cfg = _make_sessions(tmp_path, now)
    shutil.copy(FIXTURES / "input.jsonl", Path(cfg["claudeProjectsDir"]) / d.claude_folder_name(REPO) / "tricky.jsonl")
    tricky = Path(cfg["claudeProjectsDir"]) / d.claude_folder_name(REPO) / "tricky.jsonl"
    text = tricky.read_text(encoding="utf-8")
    tricky.write_text(json.dumps(_user("시작")) + "\n" + text, encoding="utf-8", newline="")
    t = (now - 3 * HOUR_MS) / 1000
    os.utime(tricky, (t, t))
    script = tmp_path / "run.mjs"
    script.write_text(NODE_SCRIPT.replace("{tool}", NODE_TOOL.as_posix()), encoding="utf-8")
    node_cfg = {**cfg, "archiveDir": str(tmp_path / "node"), "stateDir": str(tmp_path / "st")}
    out = subprocess.run(["node", str(script), json.dumps(node_cfg), str(now)], capture_output=True, text=True,
                         encoding="utf-8", check=True)
    py_cfg = {**cfg, "archiveDir": str(tmp_path / "py")}
    assert json.loads(out.stdout) == app.collect(py_cfg, files, now, "pc1")
    node_files = sorted(p.relative_to(tmp_path / "node").as_posix() for p in (tmp_path / "node").rglob("*.jsonl"))
    py_files = sorted(p.relative_to(tmp_path / "py").as_posix() for p in (tmp_path / "py").rglob("*.jsonl"))
    assert node_files == py_files and len(node_files) == 4
    for rel in node_files:
        assert (tmp_path / "node" / rel).read_bytes() == (tmp_path / "py" / rel).read_bytes(), rel
    node_m = json.loads((tmp_path / "node" / "kim" / "manifest-pc1.json").read_text(encoding="utf-8"))
    py_m = json.loads((tmp_path / "py" / "kim" / "manifest-pc1.json").read_text(encoding="utf-8"))
    assert node_m == py_m


def _skill_home(tmp_path: Path, old: str, new: str) -> Path:
    import hashlib
    home = tmp_path / "hermes"
    blobs = home / ".curator_backups" / "blobs"
    blobs.mkdir(parents=True)
    digests = []
    for text in (old, new):
        h = hashlib.sha256(text.encode()).hexdigest()
        (blobs / h).write_text(text, encoding="utf-8", newline="")
        digests.append(h)
    path = str(home / "skills" / "tdd" / "SKILL.md")
    row = {"id": "e1", "ts": "2026-12-21T08:34:36+00:00", "actor": "curator", "action": "patch", "skill": "tdd",
           "before": [{"path": path, "sha256": digests[0]}], "after": [{"path": path, "sha256": digests[1]}]}
    (home / "skills").mkdir()
    (home / "skills" / ".curator_ledger.jsonl").write_text(json.dumps(row) + "\n{깨진 줄\n", encoding="utf-8")
    return home


def test_skill_changes_diff_ignores_line_endings_and_missing_blob():
    blobs = {"a": "x\r\ny\r\n", "b": "x\ny\nz\n"}
    entry = {"id": "1", "actor": "curator", "skill": "s", "before": [{"path": "C:\\h\\s\\SKILL.md", "sha256": "a"}],
             "after": [{"path": "C:\\h\\s\\SKILL.md", "sha256": "b"}]}
    out = d.skill_changes([entry], blobs.get, 0)["changes"][0]
    assert out["file"] == "SKILL.md" and "+z" in out["diff"] and "-x" not in out["diff"]
    gone = d.skill_changes([{**entry, "after": [{"path": "C:\\h\\s\\SKILL.md", "sha256": "없음"}]}], blobs.get, 0)
    assert gone["changes"][0]["diff"] == ""


def test_collect_uploads_redacted_skill_changes(tmp_path):
    home = _skill_home(tmp_path, "규칙\n", "규칙\n새 규칙 token=ghp_" + "a" * 36 + "\n")
    base, archive = tmp_path / "base", tmp_path / "share"
    archive.mkdir()
    app.save_config(base, {"enabled": True, "member": "kim", "repoPaths": [str(tmp_path / "none")],
                           "archiveDir": str(archive), "claudeProjectsDir": str(tmp_path / "c"),
                           "codexSessionsDir": str(tmp_path / "x")})
    rc, _ = app.run_collect(base, None, hermes_home=home)
    assert rc == 0
    [path] = (archive / "kim").glob("hermes-skills-*.json")
    text = path.read_text(encoding="utf-8")
    change = json.loads(text)["changes"][0]
    assert change["skill"] == "tdd" and "+새 규칙" in change["diff"] and "ghp_" not in text
    assert json.loads((base / "collect-last.json").read_text(encoding="utf-8"))["skillChanges"] == 1


def test_skill_changes_skips_user_and_malformed_rows_and_marks_deleted_files():
    blobs = {"a": "x\n", "b": "x\ny"}
    rows = [{"actor": "user", "skill": "s", "after": [{"path": "/h/s/A.md", "sha256": "a"}]},  # 사람이 직접 고침
            {"actor": "agent", "skill": "s", "before": [None, "x"], "after": None},  # 모양이 틀림
            "깨진 행",
            {"actor": "agent", "skill": "s", "before": [{"path": "/h/s/OLD.md", "sha256": "a"}],
             "after": [{"path": "/h/s/SKILL.md", "sha256": "b"}]}]
    out = d.skill_changes(rows, blobs.get, 0)["changes"]
    assert [(c["file"], c["kind"]) for c in out] == [("OLD.md", "삭제"), ("SKILL.md", "추가")]
    assert "-x" in out[0]["diff"] and "\\ No newline at end of file" in out[1]["diff"]


def test_skill_upload_redacts_names_and_stops_when_disabled_mid_run(tmp_path, monkeypatch):
    home = _skill_home(tmp_path, "a\n", "b\n")
    ledger = home / "skills" / ".curator_ledger.jsonl"
    ledger.write_text(ledger.read_text(encoding="utf-8").replace("SKILL.md", "kim@example.com.md"), encoding="utf-8")
    base, archive = tmp_path / "base", tmp_path / "share"
    archive.mkdir()
    cfg = {"enabled": True, "member": "kim", "repoPaths": [str(tmp_path / "none")], "archiveDir": str(archive),
           "claudeProjectsDir": str(tmp_path / "c"), "codexSessionsDir": str(tmp_path / "x")}
    assert app.write_skill_changes(cfg, home, 0, "pc") == 1
    assert "kim@example.com" not in next((archive / "kim").glob("hermes-skills-*.json")).read_text(encoding="utf-8")
    shutil.rmtree(archive / "kim")
    app.save_config(base, cfg)
    real = app.collect

    def collect_then_disable(*a, **k):
        app.save_config(base, {**cfg, "enabled": False})
        return real(*a, **k)

    monkeypatch.setattr(app, "collect", collect_then_disable)
    assert app.run_collect(base, None, hermes_home=home)[0] == 0
    assert not list(archive.glob("kim/hermes-skills-*.json"))


def test_scheduler_reads_console_output_in_utf8_mode():
    """Python UTF-8 모드에서도 schtasks 출력(콘솔 코드 페이지)을 읽어 오류 없이 결과를 돌려준다."""
    import subprocess
    import sys

    import pytest

    if sys.platform != "win32":
        pytest.skip("Windows 작업 스케줄러 전용")
    code = ("import sys;sys.path.insert(0, sys.argv[1]);"
            "from harness.team_context.scheduler import WindowsScheduler;"
            "ok, text = WindowsScheduler()._run(['/Query', '/TN', 'team-context-no-such-task']);"
            "print(ok, bool(text))")
    from pathlib import Path
    root = str(Path(__file__).resolve().parents[2])
    out = subprocess.run([sys.executable, "-X", "utf8", "-c", code, root], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=60, check=False)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False True"
