# 검증 안내

## 기본 검사

```powershell
python tools/run_tests.py --suite core
python tools/check_publication.py
```

기본 suite는 원본 게임·DLL·서버 실행이 필요 없는 저장·화면 설정·창 복구의 격리 검사를 수행합니다. CI는 Windows/Python3.12에서 기본 suite, Python 구문, 공개 파일·문서 링크·화면 출처 검사를 실행합니다. 창 복구 테스트는 Win32 경계를 모의하고 실제 게임 창을 조작하지 않습니다.

## 전체 검사

```powershell
python -m pip install -r requirements-dev.txt
python tools/run_tests.py --suite full
```

[설치 안내](../user/installation.md)에 따라 지원 원본을 준비해야 합니다. `runtime/`의 게임 자산과 수정 실행 파일, `inspection/extracted/Program_Executable_Files/Main.exe`가 필요합니다.

전체 검사는 다음을 사용합니다.

- 임시 SQLite: 이관·백업·소유권·revision·중복 지급·실제 SQL 실패 롤백.
- loopback TCP: 로그인·이동·전투·거래·부분 전송 실패·재접속.
- Unicorn: 원본 x86 writer/reader·registry·dispatcher·모션·아이템 커서.

소리 출력·픽셀 렌더링·일부 운영체제 경계는 격리합니다. 자동 검사 통과는 실제 클릭·시각적 타격감·모든 지형의 보행 가능성에 대한 확인이 아닙니다.

## 최근 확인

- v20 기능 마무리: 전체341개 통과, 171.450초.
- GitHub 패키지 구조 변경 후: 전체341개 통과, 172.554초.
- 기본 저장/설정/창 검사26개와 공개 경계 검사4개: 최종 공개 파일을 복사한 새 환경에서 총30개 통과, 0.404초.
- Git 공개 파일만 복사한 별도 폴더 + 새 venv + 고정 의존성 설치: 기존341개와 당시 공개 검사3개를 합한344개 통과, 174.682초. 원본 자산은 기존 보존본을 참조하고 개인 저장은 가져오지 않았습니다.
- 이후 추가한 `.env` 추적 거절을 포함해 공개 경계4개를 별도로 다시 통과했습니다.
- 클라이언트 준비 `--check`: 현재 환경과 새 venv 모두 원본/패치 검사를 통과했고 파일 변경·게임 실행은 없었습니다.
- Git 공개 파일109개 약5MB의 경로·흔한 비밀키·문서 링크·이미지 해시 검사 통과.

고정 JSON 데이터와 두 native 증명 파일의 줄바꿈 변환을 막아 Git을 거쳐도 해시 검증이 유지되는 것을 확인했습니다. 실행 시간은 당시 환경의 기록이며 성능 보장이 아닙니다.

실제 사용자 플레이 확인 순서는 [플레이 안내](../user/playing.md)를 참고하세요. 회귀를 위해 실제 `saves/arcane.sqlite3`를 수정하거나 게임 프로세스를 자동 실행하지 않습니다.
