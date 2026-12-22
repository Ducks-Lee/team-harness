"""팀 설정 파일(team.json)과 이 PC의 개인 설정 읽기.

team.json은 PM이 만들어 팀원에게 준다. 비밀값은 넣지 않는다(틀: harness/templates/team.example.json).
개인 설정(<Hermes 폴더>/team_flow/settings.json)은 설치 스크립트가 만든다: 내 GitHub 로그인, team.json 위치,
팀 저장소 폴더, 태스크별 작업 폴더를 둘 곳.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_LABELS = {"agent": "에이전트 처리"}
DEFAULT_STATES = {"started": "In Progress", "done": "Done"}


def hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env)
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "hermes"
    return Path.home() / ".hermes"


def flow_home() -> Path:
    return hermes_home() / "team_flow"


@dataclass
class Member:
    login: str
    name: str
    discord_id: str
    channel_id: str
    plane_user_id: str
    coder: str = "claude"  # 코딩 에이전트: claude 또는 codex


@dataclass
class Team:
    plane_base_url: str
    workspace: str
    project_id: str
    project_identifier: str
    base_branch: str
    planner_discord_id: str
    members: dict[str, Member]
    labels: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_LABELS))
    states: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_STATES))


@dataclass
class Settings:
    me: str
    team: Team
    team_repo: Path
    worktree_root: Path
    role_folders: tuple[str, ...] = ()

    @property
    def member(self) -> Member:
        return self.team.members[self.me]


def team_problems(data: dict) -> list[str]:
    """team.json 형식 점검(판단). 비면 쓸 수 있다."""
    problems = []
    plane = data.get("plane") or {}
    for key in ("base_url", "workspace", "project_id", "project_identifier"):
        if not plane.get(key):
            problems.append(f"plane.{key}가 비었다")
    if not (data.get("planner") or {}).get("discord_id"):
        problems.append("planner.discord_id가 비었다")
    members = data.get("members") or {}
    if not members:
        problems.append("members가 비었다")
    for login, m in members.items():
        for key in ("name", "discord_id", "channel_id", "plane_user_id"):
            if not (m or {}).get(key):
                problems.append(f"members.{login}.{key}가 비었다")
        if (m or {}).get("coder", "claude") not in ("claude", "codex"):
            problems.append(f"members.{login}.coder는 claude 또는 codex다")
    for text in json.dumps(data, ensure_ascii=False).lower().split('"'):
        if text.startswith(("plane_api_", "ghp_", "gho_", "github_pat_")):
            problems.append("팀 설정 파일에 비밀값으로 보이는 값이 있다. 비밀값은 환경 변수로만 넣는다")
            break
    return problems


def parse_team(data: dict) -> Team:
    plane = data["plane"]
    members = {login: Member(login, m["name"], str(m["discord_id"]), str(m["channel_id"]), m["plane_user_id"],
                             m.get("coder", "claude"))
               for login, m in data["members"].items()}
    return Team(plane_base_url=plane["base_url"], workspace=plane["workspace"], project_id=plane["project_id"],
                project_identifier=plane["project_identifier"], base_branch=data.get("base_branch", "dev"),
                planner_discord_id=str(data["planner"]["discord_id"]), members=members,
                labels={**DEFAULT_LABELS, **(data.get("labels") or {})},
                states={**DEFAULT_STATES, **(data.get("states") or {})})


def load_team(path: Path) -> Team:
    data = json.loads(path.read_text(encoding="utf-8"))
    problems = team_problems(data)
    if problems:
        raise ValueError("팀 설정 파일 문제: " + "; ".join(problems))
    return parse_team(data)


def load_settings(home: Path | None = None) -> Settings:
    path = (home or flow_home()) / "settings.json"
    if not path.is_file():
        raise FileNotFoundError(f"개인 설정이 없다: {path}. 설치 스크립트(harness/hermes_flow/install.py)를 먼저 실행한다")
    raw = json.loads(path.read_text(encoding="utf-8"))
    team = load_team(Path(raw["team_file"]))
    if raw["me"] not in team.members:
        raise ValueError(f"팀 설정 파일 members에 {raw['me']}가 없다")
    return Settings(me=raw["me"], team=team, team_repo=Path(raw["team_repo"]),
                    worktree_root=Path(raw["worktree_root"]), role_folders=load_role_folders(raw["me"]))


def load_role_folders(login: str) -> tuple[str, ...]:
    """하네스 harness/roles.json에서 이 계정이 맡은 역할의 폴더(공용 폴더 포함)."""
    from harness.agent_check import ROLES_FILE, role_scopes
    folders, why = role_scopes(login, json.loads(ROLES_FILE.read_text(encoding="utf-8")))
    if why:
        raise ValueError(why)
    return tuple(dict.fromkeys(folders))


def _env_value(name: str) -> str:
    """환경 변수 값. 예약 작업처럼 사용자 환경 변수가 안 보이는 곳을 위해 Hermes .env도 본다."""
    key = os.environ.get(name, "")
    if key:
        return key
    env_file = hermes_home() / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def plane_api_key() -> str:
    return _env_value("PLANE_API_KEY")


def discord_token() -> str:
    """담당자 봇 토큰. 자동 시작 스레드를 만들 때만 쓴다. 출력하거나 파일에 쓰지 않는다."""
    token = _env_value("DISCORD_BOT_TOKEN")
    if not token:
        raise RuntimeError("Hermes .env에 DISCORD_BOT_TOKEN이 없습니다")
    return token
