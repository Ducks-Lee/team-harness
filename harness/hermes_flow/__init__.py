"""담당자 PC의 Hermes가 태스크를 고르고, 시작하고, 승인받아 올리는 흐름.

계층
  domain.py    판단(후보 고르기, 정렬, 동시 처리, 명령 해석, 예약 충돌, PR 본문). 외부 호출 없음
  flow.py      한 작업의 흐름 조립(후보 알림, 시작, 검수 요청, 승인 뒤 push·PR, 병합 정리, 자동 시작, 공용 기록)
  plane.py     Plane REST 호출
  gitops.py    git·gh·미리 검사 호출
  store.py     이 PC의 상태 파일(진행 중 태스크, 자동 시작)
  settings.py  팀 설정 파일과 개인 설정 읽기
  cli.py       명령줄 입구(Hermes와 예약 작업이 부른다)
  install.py   Hermes 설정(.env, SOUL.md, Plane 연결, 예약 작업) 한 번에 하기
"""
