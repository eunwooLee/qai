"""Hermes 연동 브리지. 실행 방법은 README.md 참고.

- hermes_session_agent.stream_agent: app_server 가 쓰는 정식 엔진(세션 엔드포인트).
- hermes_agent: 공용 헬퍼(_done/_headers/스테이지 표 등)와 구 /v1/runs 경로. 세션 쪽이 import 한다.
- fine_progress.router: SQL 세부 진행(fine) 수신 라우터 + 답변 카드 아티팩트 레지스트리.
"""
