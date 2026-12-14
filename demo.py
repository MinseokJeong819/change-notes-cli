"""임시 저장소에서 덧셈 함수의 한 줄을 수정하고 변경 이유와 내역을 다시 조회한다."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    tool = Path(__file__).resolve().with_name("agenttrace.py")
    command = [sys.executable, str(tool)]
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["PYTHONIOENCODING"] = "utf-8"

    with tempfile.TemporaryDirectory(prefix="agenttrace-demo-") as folder:
        def run(*args, stdin=""):
            result = subprocess.run(
                args, cwd=folder, env=env, input=stdin, capture_output=True,
                encoding="utf-8", errors="replace",
            )
            if result.returncode:
                raise SystemExit(result.stderr.strip() or result.stdout.strip())
            return result.stdout

        run("git", "init", "--quiet")
        calc = Path(folder) / "calc.py"
        # 원본과 수정본 모두 마지막 행에 개행이 없는 예시다.
        calc.write_bytes(b"def add(a, b):\n    return a - b")
        answers = (
            "덧셈 함수 오류 수정\n"
            "add(2, 3)이 5를 반환하도록 한다.\n"
            "두 인수를 빼고 있어 연산자를 +로 바꾼다.\n"
        )
        run(*command, "start", stdin=answers)
        calc.write_bytes(b"def add(a, b):\n    return a + b")
        run(*command, "end")
        print("list --file calc.py")
        print(run(*command, "list", "--file", "calc.py"))
        print("show latest")
        print(run(*command, "show", "latest"), end="")


if __name__ == "__main__":
    main()
