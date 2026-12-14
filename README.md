# AgentTrace

`calc.py`의 연산자가 왜 바뀌었는지 궁금할 때, 당시 AI에 보낸 요청과 판단 근거를 수정 전후 코드 옆에서 확인하는 Python CLI입니다. 세션 ID를 잊어도 파일 경로로 작업을 찾을 수 있습니다.

Git의 파일 목록을 이용해 작업 시작과 종료 시점의 내용을 비교합니다. 요청은 직접 입력하고 기록은 해당 저장소에만 저장합니다. AI 계정이나 API 키 없이 실행할 수 있습니다.

## 먼저 예제 실행하기

**준비물**은 Python 3.10 이상과 Git입니다. [Python](https://www.python.org/downloads/)과 [Git](https://git-scm.com/downloads)을 설치하고 터미널을 다시 열어 주세요. 별도 Python 패키지는 필요 없습니다.

Windows PowerShell에서 다음 명령을 순서대로 실행합니다. 이미 복제했다면 프로젝트 폴더에서 마지막 줄만 실행하면 됩니다.

```powershell
git clone https://github.com/MinseokJeong819/change-notes-cli.git
Set-Location change-notes-cli
py demo.py
```

macOS와 Linux에서는 복제 후 `cd change-notes-cli`를 실행하고 이어서 `python3 demo.py`를 실행합니다.

예제는 임시 Git 저장소에 덧셈 함수를 만들고 `start`로 기록을 시작합니다. `return a - b`를 `return a + b`로 바꾸고 `end`로 저장한 뒤, 파일별 목록과 최근 기록을 출력합니다. 예제 종료 시 임시 폴더도 삭제됩니다.

![실행 결과. calc.py로 찾은 세션에서 연산자를 바꾼 이유와 삭제·추가된 두 줄이 보입니다.](docs/result.png)

위 이미지는 예제의 실제 출력에 색을 입힌 것입니다. 실행할 때마다 시간과 세션 ID가 달라집니다. 두 코드 줄 아래의 `No newline at end of file`은 예제 파일 끝에 줄바꿈이 없다는 표시입니다.

## 직접 작업 기록하기

기록할 Git 저장소에서 실행합니다. 도구의 경로를 절대 경로로 기억해 두면 다른 저장소에서도 같은 파일을 사용할 수 있습니다. 다음은 PowerShell 예시입니다.

1. **도구 경로를 저장합니다.** 복제한 프로젝트 폴더에서 아래 명령을 한 번 실행합니다.

   ```powershell
   $trace = (Resolve-Path .\agenttrace.py).Path
   ```

2. **작업을 시작합니다.** 같은 터미널에서 기록할 저장소로 이동하세요. 다음 예시는 새 임시 폴더를 만들어 시작합니다. 기존 저장소에서 사용할 때는 해당 저장소로 이동한 뒤 마지막 줄만 실행하세요.

   ```powershell
   $sample = py -c "import tempfile; print(tempfile.mkdtemp(prefix='trace-'))"
   Set-Location $sample
   git init --quiet
   Set-Content -Path calc.py -Value 'def add(a, b):', '    return a - b' -Encoding ascii
   py $trace start
   ```

   프롬프트에 요청 내용, 요청 목적, 주요 판단 근거를 차례로 입력합니다. 예를 들어 `덧셈 오류 수정`, `add(2, 3)이 5를 반환한다.`, `두 수를 빼는 식을 더하는 식으로 바꾼다.`를 한 줄씩 입력합니다.

3. **파일을 수정하고 종료합니다.** 예제 폴더에서 다음 명령으로 한 줄을 바꿉니다. 실제 작업에서는 원하는 파일을 수정하고 저장한 후 `py $trace end`만 실행합니다.

   ```powershell
   Set-Content -Path calc.py -Value 'def add(a, b):', '    return a + b' -Encoding ascii
   py $trace end
   ```

4. **기록을 찾습니다.** 마지막 명령은 최근 세션의 요청, 목적, 판단 근거, 파일 상태와 diff를 표시합니다.

   ```powershell
   py $trace list
   py $trace list --file calc.py
   py $trace show latest
   ```

   이전 세션을 지정하려면 `latest` 자리에 목록에서 복사한 전체 ID를 입력합니다. 터미널을 다시 열면 도구 경로를 다시 지정하고 같은 대상 저장소에서 조회하세요.

## 명령과 저장 형식

| 명령 | 동작 |
| --- | --- |
| `start` | 요청 정보를 받고 시작 시점의 상태를 저장합니다. 한 저장소에서 한 번에 한 작업만 진행합니다. |
| `end` | 이전 상태와 비교한 변경을 JSON에 저장하고 ID와 파일 경로를 출력합니다. |
| `list` | 완료된 세션을 종료 시간(UTC)이 최근인 순서대로 출력합니다. |
| `list --file src/calc.py` | 저장소 루트 기준으로 경로가 일치하는 파일의 작업만 찾습니다. |
| `show latest` 또는 `show <세션 ID>` | 요청·목적·판단 근거와 파일별 변경을 다시 읽습니다. |

- **비교 기준**은 `start`를 실행한 순간입니다. Git이 추적하는 파일과 무시되지 않은 새 파일을 비교합니다. 이미 수정한 파일은 시작 후 바뀐 부분만 기록합니다. 세션 도중 바꿨다가 되돌린 내용은 남지 않습니다.
- **진행 중**에는 `.agenttrace/active.json`에 대상 파일의 시작 상태를 보관합니다. 종료하면 `.agenttrace/sessions/<세션 ID>.json`에 요청 정보, 시각, 파일별 상태(`A` 추가, `M` 수정, `D` 삭제)와 diff가 남습니다. 완료 기록은 변경분만 보관합니다.
- **기존 기록**은 `show`로 그대로 조회합니다. 파일별 상태가 없는 구버전은 diff의 텍스트 경로로 검색하므로 경로가 남지 않은 변경은 검색에서 빠질 수 있습니다.
- **저장 범위**는 한 저장소의 작업 시작·종료 간 차이입니다. 다른 작업이 섞이면 누가 만든 변경인지 자동으로 구분할 수 없습니다. UTF-8로 읽을 수 없거나 NUL 문자가 있는 파일은 변경 여부만 표시합니다.
- **로컬 기록**에는 요청과 소스 내용이 들어 있습니다. 새 기록 폴더에는 Git 제외 규칙을 만듭니다. 이미 Git이 추적하는 파일과 강제로 추가한 파일에는 제외 규칙이 적용되지 않습니다. 공유 전에 `git status --short`로 확인하세요.

## 검증 및 개발

프로젝트 루트에서 아래 명령을 실행하면 각각의 테스트가 독립된 임시 Git 저장소를 만듭니다. Windows에서는 `py`, macOS와 Linux에서는 `python3`를 사용합니다.

```powershell
py -m unittest discover -s tests -v
```

정상 결과는 `Ran 12 tests`와 `OK`입니다. [통합 테스트](tests/test_agenttrace.py)는 새 프로세스에서의 재조회, 마지막 줄 개행, 시작 전 수정 분리, 파일별 이력과 기존 JSON 호환성 등을 검사합니다. 개발에 사용한 [에이전트 작업 지침](.github/copilot-instructions.md)에는 수정 범위와 검증 절차가 있습니다.
