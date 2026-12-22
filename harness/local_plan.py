"""push 직전 검사의 범위 정하기(판단만, 외부 호출 없음).

바뀐 파일 목록을 받아 무엇을 돌릴지 정한다.
  - 코드 모양·계층 검사 폴더, ML 동작 보존 검사, 폴더 테스트 묶음, 검증 절차 파일
  - 팀 저장소의 하네스 자료(harness/)나 PR 확인 워크플로가 바뀌면 모든 검사를 돈다.
  - 규칙 문서(팀 맥락, AGENTS.md·CLAUDE.md, .agents/rules/)만 바뀌면 규칙 파일 검사만 돈다. 코드 동작에 영향이 없다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

RUFF_FOLDERS = ("web/recommendation_api", "web/store", "web/cartsite", "data-pipeline", "ml", "mlops", "libs", "scripts", "infra")
_ALL = re.compile(r"^(harness/|\.github/workflows/)")
# 규칙 문서: 범위 판단에서 뺀다. 규칙 파일 검사(rules_check)는 하네스 검사 단계에서 늘 돈다.
_RULE_DOC = re.compile(r"(^|/)(AGENTS|CLAUDE)\.md$|^harness/context\.md$|^\.agents/rules/")
# ML 동작 보존 검사가 불러오는 팀 코드 폴더(검사기를 실제로 돌려 불러온 모듈의 폴더를 모은 것)
_ML = re.compile(r"^(ml|data-pipeline|libs)/")
# 추천 API 시험은 ml, data-pipeline, libs의 코드와 web/monitoring의 경보 규칙을 읽는다.
_REC = re.compile(r"^(web/recommendation_api|web/monitoring|data-pipeline|ml|libs)/")
_DATA = re.compile(r"^(data-pipeline|ml|mlops|libs|scripts)/")
_STORE = re.compile(r"^(web/(store|cartsite|static|templates|tests)/|web/(manage\.py|requirements\.txt|compose\.ya?ml)$)")
_VERIFY_PLAN = re.compile(r"^verification/[^/]+/plan\.json$")
GROUPS = ("recommendation_api", "data", "store")


@dataclass
class Scope:
    ruff_folders: list[str] = field(default_factory=list)
    ml: bool = False
    groups: list[str] = field(default_factory=list)
    verify_plans: list[str] = field(default_factory=list)
    run_all: bool = False
    rule_docs: list[str] = field(default_factory=list)  # 규칙 문서만 바뀌었을 때 그 목록(규칙 파일 검사만 돈다)

    def notes(self) -> list[str]:
        """사람에게 보여 줄 범위 설명."""
        lines = []
        if self.run_all:
            lines.append("팀 저장소의 하네스 자료나 워크플로가 바뀌어 모든 검사를 돈다")
        if self.rule_docs:
            lines.append("규칙 문서만 바뀌어 규칙 파일 검사만 돈다: " + ", ".join(self.rule_docs[:5]))
        lines.append("코드 모양·계층 검사 폴더: " + (", ".join(self.ruff_folders) or "없음"))
        lines.append("ML 동작 보존 검사: " + ("돌림" if self.ml else "건너뜀"))
        lines.append("폴더 테스트 묶음: " + (", ".join(self.groups) or "없음"))
        if self.verify_plans:
            lines.append("검증 절차 파일: " + ", ".join(self.verify_plans))
        return lines


def _has(changed: list[str], pattern: re.Pattern) -> bool:
    return any(pattern.search(path) for path in changed)


def decide_scope(changed: list[str]) -> Scope:
    docs = [p for p in changed if _RULE_DOC.search(p)]
    if docs and len(docs) == len(changed):  # 규칙 문서만 바뀌었을 때만. 다른 파일이 섞이면 지금처럼 판단한다
        changed = []
    else:
        docs = []
    run_all = _has(changed, _ALL)
    ruff = [f for f in RUFF_FOLDERS if run_all or any(p.startswith(f + "/") for p in changed)]
    groups = []
    if run_all or _has(changed, _REC):
        groups.append("recommendation_api")
    if run_all or _has(changed, _DATA):
        groups.append("data")
    if run_all or _has(changed, _STORE):
        groups.append("store")
    plans = sorted(p for p in changed if _VERIFY_PLAN.search(p))
    return Scope(ruff_folders=ruff, ml=run_all or _has(changed, _ML), groups=groups, verify_plans=plans, run_all=run_all,
                 rule_docs=docs)


# ---- 통과 기록의 열쇠 ----

def record_key(head: str, merge_base: str, harness_version: str, clean: bool) -> dict:
    return {"head": head, "merge_base": merge_base, "harness_version": harness_version, "clean": bool(clean)}


def find_reusable(records: list[dict], key: dict) -> dict | None:
    """같은 열쇠의 통과 기록을 찾는다. 작업 폴더가 깨끗하지 않았던 기록과, 지금 깨끗하지 않은 경우는 쓰지 않는다.
    열쇠: 마지막 커밋, 기준 브랜치와의 갈림점, 하네스 판, 작업 폴더가 깨끗한지(그리고 품질 변경 여부)."""
    if not key.get("clean"):
        return None
    # 하네스 저장소 자체에 커밋하지 않은 변경이 있으면 판 이름만으로 내용을 가릴 수 없다.
    version = str(key.get("harness_version", ""))
    if version.endswith("-dirty") or "+nocommit" in version or "+unknown" in version:
        return None
    for rec in records:
        if all(rec.get(k) == v for k, v in key.items()) and rec.get("clean") is True:
            return rec
    return None
