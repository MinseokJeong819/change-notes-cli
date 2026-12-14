"""임시 Git 저장소에서 AgentTrace CLI의 입력, 저장, 재조회 동작을 확인한다."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "agenttrace.py"
REQUEST = "덧셈 함수 오류 수정"
PURPOSE = "두 정수의 합을 반환한다."
REASON = "덧셈 함수이므로 빼기 연산자를 더하기로 바꾼다."
BEFORE = "def add(a, b):\n    return a - b"
AFTER = "def add(a, b):\n    return a + b"


class AgentTraceTests(unittest.TestCase):
    def setUp(self):
        if not SCRIPT.is_file():
            self.fail("저장소 최상위 폴더에 agenttrace.py가 필요합니다.")

        folder = tempfile.TemporaryDirectory(prefix="agenttrace-")
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name) / "테스트 저장소"
        self.repo.mkdir()
        self.sessions = self.repo / ".agenttrace" / "sessions"
        self.calc = self.repo / "calc.py"

        # 호출한 셸의 Git 저장소 지정과 사용자 설정이 테스트에 개입하지 않게 한다.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q")
        self.git("config", "user.name", "AgentTrace Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.calc.write_bytes(BEFORE.encode())
        self.git("add", "calc.py")
        self.git("commit", "-qm", "Initial example")

    def command(self, *args, stdin="", success=True):
        result = subprocess.run(
            args, cwd=self.repo, env=self.env, input=stdin,
            text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=30,
        )
        details = f"{args}\n{result.stdout}\n{result.stderr}"
        if success:
            self.assertEqual(result.returncode, 0, details)
        else:
            self.assertNotEqual(result.returncode, 0, details)
            self.assertNotIn("Traceback (most recent call last)", details)
        return result.stdout

    def git(self, *args):
        return self.command("git", *args)

    def cli(self, *args, **kwargs):
        return self.command(sys.executable, str(SCRIPT), *args, **kwargs)

    def start(self):
        return self.cli("start", stdin=f"{REQUEST}\n{PURPOSE}\n{REASON}\n")

    def finish(self):
        output = self.cli("end")
        records = list(self.sessions.glob("*.json"))
        self.assertEqual(len(records), 1, output)
        path = records[0]
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        self.assertEqual(data["session_id"], path.stem)
        self.assertIn(path.stem, output)
        return data

    def test_save_and_reopen(self):
        """A. 시작·종료와 JSON, 별도 프로세스의 조회 결과가 일치한다."""
        started = self.start()
        self.calc.write_bytes(AFTER.encode())
        record = self.finish()
        session_id = record["session_id"]
        self.assertIn(session_id, started)
        shown = self.cli("show", session_id)
        self.assertIn(session_id, shown)
        for value in (REQUEST, PURPOSE, REASON, "return a - b", "return a + b"):
            self.assertIn(value, json.dumps(record, ensure_ascii=False))
            self.assertIn(value, shown)

    def test_missing_final_newline(self):
        """B. 파일 끝에 개행이 없어도 diff의 삭제와 추가를 다른 행에 표시한다."""
        self.start()
        self.calc.write_bytes(AFTER.encode())
        record = self.finish()
        shown = self.cli("show", record["session_id"])
        for source, text in (("JSON", record["diff"]), ("show", shown)):
            with self.subTest(source=source):
                lines = [line.rstrip() for line in text.splitlines()]
                self.assertIn("-    return a - b", lines)
                self.assertIn("+    return a + b", lines)

    def test_preexisting_changes_and_index(self):
        """C. 시작 전 수정과 내부 기록을 제외하고 사용자의 스테이징을 유지한다."""
        self.calc.write_bytes(b"first = 0\n")
        self.git("add", "calc.py")
        self.calc.write_bytes(b"first = 1\n")
        staged = self.git("diff", "--cached")
        commit = self.git("rev-parse", "HEAD")
        self.start()
        self.calc.write_bytes(b"first = 2\n")
        diff = self.finish()["diff"]
        self.assertIn("-first = 1", diff)
        self.assertIn("+first = 2", diff)
        self.assertNotIn("first = 0", diff)
        self.assertNotIn("return a - b", diff)
        self.assertNotIn(".agenttrace/", diff)
        self.assertEqual(self.git("diff", "--cached"), staged)
        self.assertEqual(self.git("rev-parse", "HEAD"), commit)
        self.assertEqual(self.calc.read_bytes(), b"first = 2\n")

    def test_add_and_delete(self):
        """D. 작업 중 추가한 파일과 삭제한 파일을 함께 기록한다."""
        self.start()
        self.calc.unlink()
        (self.repo / "new.py").write_bytes(b"added_value = 42\n")
        diff = self.finish()["diff"]
        for part in ("calc.py", "new.py", "-def add(a, b):", "+added_value = 42"):
            self.assertIn(part, diff)

    def test_duplicate_start(self):
        """E. 중복 시작을 거절하고 진행하던 세션을 보존한다."""
        started = self.start()
        self.cli("start", stdin="다른 작업\n다른 목적\n다른 근거\n", success=False)
        self.calc.write_bytes(AFTER.encode())
        record = self.finish()
        self.assertIn(record["session_id"], started)
        self.assertIn(REQUEST, json.dumps(record, ensure_ascii=False))

    def test_missing_session(self):
        """F. 진행 중인 작업이 없거나 ID가 잘못되면 오류로 종료한다."""
        self.cli("end", success=False)
        self.cli("show", "00000000-0000-4000-8000-000000000000", success=False)
        self.assertFalse(list(self.sessions.glob("*.json")))


    def test_find_by_file(self):
        """G. 여러 세션 중 파일 경로로 찾고 가장 최근 세션도 다시 연다."""
        self.start()
        self.calc.write_bytes(AFTER.encode())
        first = self.finish()["session_id"]
        self.cli("start", stdin="사용법 작성\n예시 추가\n첫 실행 안내\n")
        (self.repo / "설명 파일.md").write_text("예시", encoding="utf-8")
        self.cli("end")
        latest = self.cli("show", "latest")
        self.assertIn("사용법 작성", latest)
        self.assertNotIn(first, latest)
        history = self.cli("list")
        self.assertLess(history.index("사용법 작성"), history.index(REQUEST))
        filtered = self.cli("list", "--file", "calc.py")
        self.assertIn(first, filtered)
        self.assertNotIn("사용법 작성", filtered)
        self.assertIn("사용법 작성", self.cli("list", "--file", "설명 파일.md"))
        self.assertNotIn(first, self.cli("list", "--file", "other/calc.py"))

    def test_legacy_record(self):
        """H. 변경 목록이 없는 초기 JSON도 조회하고 diff의 파일명으로 찾는다."""
        self.sessions.mkdir(parents=True)
        uid = "12345678-abcd-4000-8000-123456789abc"
        record = {
            "session_id": uid, "started_at": "2025-01-01T10:00:00Z",
            "ended_at": "2025-01-01T10:01:00Z", "request": REQUEST,
            "purpose": PURPOSE, "rationale": REASON,
            "diff": "--- a/calc.py\n+++ b/calc.py\n@@ -1 +1 @@\n-old+new",
        }
        path = self.sessions / f"{uid}.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        saved = path.read_bytes()
        self.assertIn(REQUEST, self.cli("show", uid))
        self.assertIn(uid, self.cli("list", "--file", "calc.py"))
        self.assertEqual(saved, path.read_bytes())

    def test_empty_binary_and_deleted_files(self):
        """I. 빈 파일·바이너리·삭제 파일의 경로와 상태를 빠짐없이 기록한다."""
        self.start()
        self.calc.unlink()
        (self.repo / "empty.txt").touch()
        (self.repo / "raw.bin").write_bytes(b"\xff\x01")
        record = self.finish()
        self.assertEqual(record["changes"], {"calc.py": "D", "empty.txt": "A", "raw.bin": "A"})
        self.assertIn("Binary files", record["diff"])
        self.assertIn("empty.txt", record["diff"])
        self.assertIn(REQUEST, self.cli("list", "--file", "calc.py"))

    def test_no_changes_and_local_files(self):
        """J. 변경이 없으면 빈 diff를 기록하고 세션 파일을 Git에서 제외한다."""
        self.start()
        self.assertEqual(self.git("status", "--porcelain"), "")
        record = self.finish()
        self.assertEqual(record["changes"], {})
        self.assertEqual(record["diff"], "")
        self.assertIn("(변경 없음)", self.cli("show", "latest"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_corrupt_data(self):
        """K. 손상 기록은 건너뛰고, 읽을 수 없는 진행 기록은 보존한다."""
        self.start()
        self.calc.write_bytes(AFTER.encode())
        uid = self.finish()["session_id"]
        (self.sessions / "broken.json").write_text("{", encoding="utf-8")
        self.assertIn(uid, self.cli("list"))
        self.assertIn(uid, self.cli("show", "latest"))
        active = self.repo / ".agenttrace" / "active.json"
        active.write_bytes(b"{}")
        self.cli("end", success=False)
        self.assertEqual(active.read_bytes(), b"{}")

    def test_blank_input_and_wrong_id(self):
        """L. 공백 입력과 잘못된 ID를 거절하고 세션을 새로 만들지 않는다."""
        self.cli("start", stdin="   \n", success=False)
        self.assertFalse((self.repo / ".agenttrace" / "active.json").exists())
        self.cli("show", "wrong-id", success=False)
        self.cli("show", "latest", success=False)


if __name__ == "__main__":
    unittest.main()
