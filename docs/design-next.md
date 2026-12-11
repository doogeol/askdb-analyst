# 다음 반복 설계 (Fable 검토, 2026-12-11)

설계자 보고의 요약본. 근거 경로는 askdb/ 기준.

1. 비밀값 누출(재현): 밑줄 낀 키 이름, 따옴표 없는 YAML, URL userinfo, CSV 셀이 그대로 적재됨.
   부분 문자열 컬럼 필터가 token_count·businessname·president 를 지움. → 값만 [REDACTED], 표 데이터도 검사, keep_columns/drop_columns.
2. 도구 결과·대화 이력 무제한(측정): 도구 결과 10MB 가능. → 약 60KB 바이트 예산, max_rows 1000, spill 상한, 질문 간에는 요약만 전달.
3. 검수 정의가 다른 데이터를 가리킴(재현): 파일 추가 시 테이블 이름 재배정, 오타 override 무시, 없는 조인 삽입, sql 없는 지표로 sync 중단.
4. 객체 하나가 sync 전체 중단(재현): 소스·뷰 단위 격리, 오타 폴더가 GitHub 저장소로 등록됨.
5. CP949 CSV 누락, CP949 문서 깨짐(재현).
6. 실제 저장소에서 테이블 폭증(400 JSON → 401 테이블): max_tables, include, agents.root 에 검수 테이블.
7. 실제 모델 경로 미검증: 선택형 live 테스트, SDK 예외 타입별 처리.
8. docx/pptx/pdf 미적재: 표준 라이브러리 + 선택 의존성 pypdf, zip bomb 방어.

하지 않음: 임베딩, dbt, 증분 sync, .gitignore 준수, 파티션 자동 병합, 웹 UI/Slack.
