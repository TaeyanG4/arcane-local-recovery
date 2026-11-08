# GitHub 공개 관리

공개 저장소는 [TaeyanG4/arcane-local-recovery](https://github.com/TaeyanG4/arcane-local-recovery)이며 기본 브랜치는 `main`입니다. 이 문서는 후속 변경을 게시할 때 유지할 공개 범위와 검사 절차를 설명합니다.

## 공개 대상

`.gitignore`는 루트 허용 목록을 사용합니다. 실행 패키지, 테스트, 준비·분석 도구, 사용자/개발 문서, 실제 화면과 필요한 고정 분석 fixture를 공개합니다. `inspection/` 전체가 포함되는 것은 아닙니다.

원본 ZIP·ISO·설치/추출본, `runtime/`, `saves/`, `logs/`, `runs/`, `backups/`, 개인 화면 설정, 개발 대화·조정 기록, 미완성 판매 시제품과 가상환경/다운로드 의존성은 제외합니다. 공개될 파일은 다음으로 확인합니다.

```powershell
git status --short
git ls-files
python tools/check_publication.py
git diff --cached --stat
```

검사 도구는 공개 경로, 크기, 흔한 비밀키 형식, 개인 절대 경로, 문서의 로컬 링크와 이미지 출처 해시를 확인합니다. 모든 종류의 비밀정보를 발견한다는 보장은 없으므로 게시 전 변경 내용을 직접 검토합니다. 파일이 이미 커밋되었다면 `.gitignore` 추가만으로 과거 이력에서 사라지지 않습니다.

## 변경 사항 게시

README의 지원 범위·초기 캡처 표기와 [NOTICE](../../NOTICE.md)의 권리 범위를 확인하세요. 자체 코드의 오픈소스 라이선스는 아직 지정하지 않았습니다. MIT 등 특정 라이선스를 적용하려면 작성자가 범위를 선택하고 원본 유래 자료는 구분해야 합니다.

검토를 마친 후:

```powershell
git add .
python tools/check_publication.py
git diff --cached --check
git commit -m "Describe the recovery update"
git push origin main
```

전체 게임 배포용 ZIP을 릴리스에 올리는 절차가 아닙니다. 원본 자산은 사용자가 직접 준비하며, 공개 코드만으로 모든 콘텐츠가 있는 게임을 내려받을 수 있다고 설명하지 마세요.
