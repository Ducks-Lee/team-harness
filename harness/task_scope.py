"""사람 브랜치의 역할 폴더 검사에 쓰는 태스크 '고칠 폴더' 찾기.

push 직전 검사(local_check)와 PR 확인 워크플로(scope_check.py pr)가 같이 쓴다.
  1. 브랜치 이름에서 태스크 번호(프로젝트 식별자-숫자, 예: MLO01T5R-12)를 찾는다.
  2. 없으면 커밋 메시지(PR이면 PR 제목도)에서 찾는다.
  3. 찾은 태스크마다 Plane 설명의 '고칠 폴더' 칸을 읽어 합친다. Plane은 읽기만 한다.
계층: 번호 찾기와 판정 입력 만들기는 순수 함수, Plane 호출은 PlaneClient(가짜로 바꿔 끼울 수 있음)에만 있다.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

ENV_KEYS = ("PLANE_BASE_URL", "PLANE_WORKSPACE", "PLANE_PROJECT_ID", "PLANE_PROJECT_IDENTIFIER")


# ---- 판단 ----

def find_refs(texts, identifier: str) -> list[str]:
    """글 목록에서 '<식별자>-<숫자>' 꼴의 태스크 번호를 순서대로, 겹치지 않게 찾는다(대소문자 무시)."""
    if not identifier:
        return []
    pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(identifier)}-(\d+)(?![0-9])", re.IGNORECASE)
    out: list[str] = []
    for text in texts:
        for m in pattern.finditer(text or ""):
            ref = f"{identifier.upper()}-{int(m.group(1))}"
            if ref not in out:
                out.append(ref)
    return out


def refs_by_priority(branch: str, messages, identifier: str) -> list[str]:
    """브랜치 이름에서 먼저 찾고, 없을 때만 커밋 메시지(와 PR 제목)에서 찾는다."""
    return find_refs([branch], identifier) or find_refs(messages, identifier)


@dataclass
class TaskScope:
    refs: list[str] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)
    plane_problem: str = ""  # Plane을 읽지 못한 이유(읽었거나 읽을 필요가 없으면 빈 값)


@dataclass
class PlaneConfig:
    base_url: str
    workspace: str
    project_id: str
    identifier: str
    api_key: str


def config_from(env: dict, team=None, api_key: str = "") -> tuple[PlaneConfig | None, str]:
    """환경 변수를 먼저 보고, 비면 Hermes 팀 설정(team)에서 채운다. (설정, 못 만든 이유)."""
    values = {
        "PLANE_BASE_URL": env.get("PLANE_BASE_URL") or getattr(team, "plane_base_url", ""),
        "PLANE_WORKSPACE": env.get("PLANE_WORKSPACE") or env.get("PLANE_WORKSPACE_SLUG") or getattr(team, "workspace", ""),
        "PLANE_PROJECT_ID": env.get("PLANE_PROJECT_ID") or getattr(team, "project_id", ""),
        "PLANE_PROJECT_IDENTIFIER": env.get("PLANE_PROJECT_IDENTIFIER") or getattr(team, "project_identifier", ""),
    }
    key = env.get("PLANE_API_KEY") or api_key
    missing = [k for k, v in values.items() if not v] + ([] if key else ["PLANE_API_KEY"])
    if missing:
        return None, f"Plane 설정이 없다({', '.join(missing)})"
    return PlaneConfig(values["PLANE_BASE_URL"], values["PLANE_WORKSPACE"], values["PLANE_PROJECT_ID"],
                       values["PLANE_PROJECT_IDENTIFIER"], key), ""


def folders_of(description_html: str) -> list[str]:
    from harness.hermes_flow.domain import parse_sections, scope_of
    return list(scope_of(parse_sections(description_html)))


# ---- 흐름(Plane 읽기) ----

def resolve(branch: str, messages, cfg: PlaneConfig | None, why_no_cfg: str, client_factory=None) -> TaskScope:
    """태스크 번호를 찾고 Plane에서 '고칠 폴더'를 읽는다. 실패하면 폴더 없이 이유만 남긴다."""
    if cfg is None:
        return TaskScope(plane_problem=why_no_cfg)
    refs = refs_by_priority(branch, messages, cfg.identifier)
    if not refs:
        return TaskScope()
    if client_factory is None:
        from harness.hermes_flow.plane import PlaneClient
        client_factory = PlaneClient
    folders: list[str] = []
    try:
        client = client_factory(cfg.base_url, cfg.workspace, cfg.project_id, cfg.identifier, cfg.api_key, timeout=15)
        for ref in refs:
            for path in folders_of(client.item(ref).description_html):
                if path not in folders:
                    folders.append(path)
    except Exception as err:  # noqa: BLE001 - Plane 오류는 역할 폴더만 허용으로 떨어뜨린다
        return TaskScope(refs=refs, plane_problem=f"Plane에서 태스크({', '.join(refs)})를 읽지 못했다: {err}")
    return TaskScope(refs=refs, folders=folders)


def local_config() -> tuple[PlaneConfig | None, str]:
    """담당자 PC: 환경 변수, 없으면 Hermes 태스크 흐름 설정과 Hermes .env의 키."""
    from harness.hermes_flow import settings
    team = None
    key = settings.plane_api_key()
    if not all(os.environ.get(k) for k in ENV_KEYS):
        try:
            team = settings.load_settings().team
        except (OSError, ValueError, KeyError):  # 설정이 없으면 환경 변수만으로 판단한다
            team = None
    return config_from(dict(os.environ), team, key)
