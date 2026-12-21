"""PM PC의 중앙 Hermes가 하는 팀 운영 일(설계안 7.2–7.4절).

Hermes 예약 작업(`hermes cron create --script ...`)이 부르는 명령 모음이다. 출력이 비면 Hermes가 아무것도 보내지 않는다.

계층
  domain.py    판단과 문구(브리핑, 기한 독려, 사전 점검, 태스크 초안, 규칙 PR, 하네스 받기). 외부 호출 없음
  app.py       한 작업의 흐름 조립(읽기 → 판단 → 기록)
  infra.py     Plane·gh·git·파일 호출과 이 도구의 기록 파일
  wbs.py       WBS 엑셀(xlsx)·마크다운 표 읽기
  cli.py       명령줄 입구
  hermes_jobs.py  Hermes scripts 폴더에 둘 짧은 실행 파일과 예약 작업 등록 명령 만들기
"""
