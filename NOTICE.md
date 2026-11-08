# 출처와 권리 고지

## 원본 아케인

Arcane/아케인 원본 실행 파일, 그래픽, 음악, 소리, 지도와 상표의 권리는 각 권리자에게 있습니다. 이 프로젝트는 비공식 로컬 복원이며 공식 서버 소스나 운영 서비스를 제공하지 않습니다.

Git에 포함하지 않는 자료: 원본 ZIP/ISO/설치·추출본, `runtime/`의 실행 파일과 게임 자산, 실제 캐릭터 저장, 개인 설정·실행 로그, 개발 백업.

상호운용성 분석에 쓰는 `arcane/data/`의 정의·성장·진입 데이터, `inspection/items.bin`, `creatures.bin`, `stats.bin`의 고정 숫자 테이블과 원본 화면 캡처는 원본 자료에서 유래합니다. 전체 게임 배포물이 아니며, 자체 제작 서버 코드의 권리 범위와 구분합니다. 출처·확인 수준은 각 JSON의 provenance와 검사 코드, 이미지 출처 기록을 참고하세요.

## 제3자 도구

- [cnc-ddraw](https://github.com/FunkyFr3sh/cnc-ddraw), 확인 버전7.1.0.0: DirectDraw 호환. DLL을 저장소에 포함하지 않으며 사용자가 공식 릴리스에서 준비합니다. 로컬 보관 라이선스 사본은 `tools/cnc-ddraw-LICENSE.txt`입니다.
- [Unicorn](https://github.com/unicorn-engine/unicorn): 원본 x86 코드의 격리 검사.
- [pefile](https://github.com/erocarrera/pefile): PE 구조 읽기.
- [Capstone](https://github.com/capstone-engine/capstone): 명령어 분석.

Python 의존성은 `requirements-dev.txt`로 설치하며 각 배포물의 라이선스가 적용됩니다. 해당 패키지의 복사본은 Git에 포함하지 않습니다.

## 프로젝트 코드의 라이선스

작성자가 아직 저장소 전체에 적용할 라이선스를 선택하지 않았습니다. 공개 저장소라는 이유만으로 MIT 등 특정 오픈소스 라이선스가 부여되지는 않습니다. 재사용·배포 정책을 정할 때 원본 유래 데이터와 제3자 자료를 함께 묶어 재허가하지 않아야 합니다.
