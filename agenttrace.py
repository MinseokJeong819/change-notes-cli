#!/usr/bin/env python3
"""Track a single task's working-tree changes in a Git repository."""

import argparse
import base64
import difflib
import json
import os
import stat
import subprocess
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class AgentTraceError(Exception):
    """An expected command or repository error."""


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def git_root():
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=Path.cwd(),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise AgentTraceError("Git을 찾을 수 없습니다. Git이 설치되어 있는지 확인하세요.") from exc
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.strip() or "현재 폴더가 Git 저장소가 아닙니다."
        raise AgentTraceError(message) from exc
    return Path(result.stdout.strip())


def repository_files(root):
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", errors="replace").strip()
        raise AgentTraceError(message or "Git 파일 목록을 읽지 못했습니다.") from exc

    paths = set()
    for raw_path in result.stdout.split(b"\0"):
        if not raw_path:
            continue
        relative = raw_path.decode("utf-8", errors="surrogateescape")
        normalized = relative.replace(os.sep, "/")
        parts = normalized.split("/")
        if any(part in ("", ".", "..") for part in parts) or os.path.isabs(relative):
            raise AgentTraceError("저장소에서 유효하지 않은 파일 경로를 발견했습니다.")
        if parts[0].casefold() == ".agenttrace":
            continue
        paths.add(normalized)
    return paths


def capture_snapshot(root):
    snapshot = {}
    for relative in repository_files(root):
        path = root.joinpath(*relative.split("/"))
        try:
            file_stat = path.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise AgentTraceError(f"파일 상태를 읽지 못했습니다: {relative}: {exc}") from exc

        try:
            if stat.S_ISLNK(file_stat.st_mode):
                kind = "symlink"
                content = os.fsencode(os.readlink(path))
                mode = 0o120000
            elif stat.S_ISREG(file_stat.st_mode):
                kind = "file"
                content = path.read_bytes()
                mode = 0o100755 if file_stat.st_mode & stat.S_IXUSR else 0o100644
            else:
                continue
        except OSError as exc:
            raise AgentTraceError(f"파일을 읽지 못했습니다: {relative}: {exc}") from exc

        snapshot[relative] = {
            "kind": kind,
            "mode": mode,
            "content": base64.b64encode(content).decode("ascii"),
        }
    return snapshot


def decode_snapshot(encoded_snapshot):
    if not isinstance(encoded_snapshot, dict):
        raise AgentTraceError("시작 시점의 파일 목록을 읽지 못했습니다.")
    snapshot = {}
    for relative, entry in encoded_snapshot.items():
        try:
            content = base64.b64decode(entry["content"], validate=True)
            mode = int(entry["mode"])
            kind = entry["kind"]
        except (KeyError, TypeError, ValueError) as exc:
            raise AgentTraceError("진행 중 세션의 파일 상태가 손상되었습니다.") from exc
        snapshot[relative] = {"kind": kind, "mode": mode, "content": content}
    return snapshot


@contextmanager
def session_lock(root):
    """시작과 종료가 겹치면 나중 명령을 거절한다. 프로세스 종료 시 OS가 잠금을 해제한다."""
    trace_dir = root / ".agenttrace"
    if trace_dir.is_symlink():
        raise AgentTraceError(".agenttrace 경로는 일반 폴더여야 합니다.")
    trace_dir.mkdir(exist_ok=True)
    with (trace_dir / "session.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise AgentTraceError("다른 세션 명령이 실행 중입니다. 잠시 후 다시 시도하세요.") from exc

        # 일반 Git 저장소에서 사용해도 세션 내용이 git add에 섞이지 않도록 한다.
        ignore = trace_dir / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        yield


def atomic_write_json(path, data):
    temporary_path = path.with_name(path.name + ".tmp")
    try:
        with temporary_path.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    except OSError as exc:
        raise AgentTraceError(f"JSON 파일을 저장하지 못했습니다: {path}: {exc}") from exc
    finally:
        temporary_path.unlink(missing_ok=True)


def text_lines(content):
    if b"\0" in content:
        return None
    try:
        return content.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return None


def diff_snapshots(before, after):
    """파일별 변경 종류와 사람이 읽을 수 있는 diff를 같은 비교 결과에서 만든다."""
    chunks = []
    changes = {}
    for relative in sorted(set(before) | set(after)):
        old = before.get(relative)
        new = after.get(relative)
        if old == new:
            continue

        chunks.append(f"diff --git a/{relative} b/{relative}\n")
        if old is None:
            changes[relative] = "A"
            chunks.append(f"new file mode {new['mode']:06o}\n")
        elif new is None:
            changes[relative] = "D"
            chunks.append(f"deleted file mode {old['mode']:06o}\n")
        else:
            changes[relative] = "M"
            if old["mode"] != new["mode"]:
                chunks.append(f"old mode {old['mode']:06o}\n")
                chunks.append(f"new mode {new['mode']:06o}\n")

        old_content = old["content"] if old else b""
        new_content = new["content"] if new else b""
        if old_content == new_content:
            continue
        old_label = f"a/{relative}" if old else "/dev/null"
        new_label = f"b/{relative}" if new else "/dev/null"
        old_lines = text_lines(old_content)
        new_lines = text_lines(new_content)
        if old_lines is None or new_lines is None:
            chunks.append(f"Binary files {old_label} and {new_label} differ\n")
            continue

        for line in difflib.unified_diff(old_lines, new_lines, old_label, new_label):
            chunks.append(line)
            # unified_diff는 원본 마지막 행의 개행 유무를 보존한다.
            if not line.endswith("\n"):
                chunks.append("\n\\ No newline at end of file\n")
    return changes, "".join(chunks)


def session_paths(root):
    trace_dir = root / ".agenttrace"
    return trace_dir, trace_dir / "active.json", trace_dir / "sessions"


def prompt(label):
    value = input(f"{label}: ").strip()
    if not value:
        raise AgentTraceError(f"{label} 항목을 입력하세요.")
    return value


def start_session(root):
    _, active_path, _ = session_paths(root)
    if active_path.exists():
        try:
            active = json.loads(active_path.read_text(encoding="utf-8"))
            active_id = active["session_id"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise AgentTraceError(
                f"진행 중 세션 파일을 읽지 못했습니다: {active_path}"
            ) from exc
        print(f"이미 진행 중인 세션이 있습니다: {active_id}")
        return 1

    request = prompt("요청 내용")
    purpose = prompt("요청 목적")
    rationale = prompt("주요 판단 근거")
    snapshot = capture_snapshot(root)
    session_id = str(uuid.uuid4())
    active = {
        "session_id": session_id,
        "started_at": timestamp(),
        "request": request,
        "purpose": purpose,
        "rationale": rationale,
        "start_snapshot": snapshot,
    }
    atomic_write_json(active_path, active)
    print(f"세션을 시작했습니다: {session_id}")
    return 0


def end_session(root):
    _, active_path, sessions_dir = session_paths(root)
    try:
        active = json.loads(active_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AgentTraceError("진행 중인 세션이 없습니다. 먼저 start를 실행하세요.") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentTraceError(f"진행 중 세션 파일을 읽지 못했습니다: {active_path}") from exc

    try:
        if not all(isinstance(active[k], str) for k in
                   ("session_id", "request", "purpose", "rationale", "started_at")):
            raise ValueError("잘못된 세션 정보")
        session_id = str(uuid.UUID(active["session_id"]))
        before = decode_snapshot(active["start_snapshot"])
        request = active["request"]
        purpose = active["purpose"]
        rationale = active["rationale"]
        started_at = active["started_at"]
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise AgentTraceError("진행 중 세션 파일의 형식이 올바르지 않습니다.") from exc

    record_path = sessions_dir / f"{session_id}.json"
    if record_path.exists():
        # 이전 end가 저장 직후 중단됐다면 원래 기록을 확인한 뒤 정리만 재시도한다.
        record = read_record(record_path)
        fields = ("request", "purpose", "rationale", "started_at")
        if any(record.get(key) != active[key] for key in fields):
            raise AgentTraceError("같은 ID의 다른 기록이 있습니다. 진행 중인 세션을 유지합니다.")
    else:
        after = decode_snapshot(capture_snapshot(root))
        changes, diff = diff_snapshots(before, after)
        record = {
            "session_id": session_id,
            "started_at": started_at,
            "ended_at": timestamp(),
            "request": request,
            "purpose": purpose,
            "rationale": rationale,
            "changes": changes,
            "diff": diff,
        }
        sessions_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(record_path, record)
    try:
        active_path.unlink()
    except OSError as exc:
        raise AgentTraceError("기록은 저장되었습니다. end를 다시 실행해 세션을 정리하세요.") from exc

    print(f"세션 종료: {session_id}")
    print(f"JSON 저장 경로: {record_path}")
    print_changes(record)
    return 0


def read_record(path):
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AgentTraceError(f"세션 기록을 찾을 수 없습니다: {path.stem}") from exc
    except (OSError, ValueError) as exc:
        raise AgentTraceError(f"세션 기록을 읽지 못했습니다: {path.name}") from exc

    fields = ("session_id", "request", "purpose", "rationale", "diff")
    if not isinstance(record, dict) or any(not isinstance(record.get(k), str) for k in fields):
        raise AgentTraceError(f"세션 기록의 형식이 올바르지 않습니다: {path.name}")
    try:
        canonical_id = str(uuid.UUID(record["session_id"]))
    except ValueError as exc:
        raise AgentTraceError(f"세션 ID 형식이 잘못되었습니다: {path.name}") from exc
    if canonical_id != path.stem or not isinstance(record.get("ended_at", ""), str):
        raise AgentTraceError(f"세션 ID 또는 종료 시간을 확인하세요: {path.name}")
    changes = record.get("changes")
    if "changes" in record:
        if not isinstance(changes, dict) or any(v not in ("A", "M", "D") for v in changes.values()):
            raise AgentTraceError(f"파일별 변경 정보가 올바르지 않습니다: {path.name}")
    return record


def print_changes(record):
    changes = record.get("changes")
    if changes is None:
        return
    print(f"변경 파일: {len(changes)}개")
    for path, status in changes.items():
        print(f"  {status}  {path}")


def history(root):
    """정상 기록은 최신순으로 보여 주고 손상된 기록은 파일명을 알린다."""
    _, _, sessions_dir = session_paths(root)
    rows = []
    for path in sessions_dir.glob("*.json"):
        try:
            record = read_record(path)
            rows.append((record.get("ended_at", ""), path.stat().st_mtime_ns, record))
        except (AgentTraceError, OSError) as exc:
            print(f"경고: {exc}", file=sys.stderr)
    rows.sort(key=lambda row: row[:2], reverse=True)
    return [row[2] for row in rows]


def touches_file(record, filename):
    if "changes" in record:
        return filename in record["changes"]
    # 초기 버전에는 changes가 없으므로 기존 텍스트 diff의 경로를 찾는다.
    labels = {f"--- a/{filename}", f"+++ b/{filename}"}
    return any(line in labels for line in record["diff"].splitlines())


def list_sessions(root, filename):
    records = history(root)
    if filename:
        filename = Path(filename).as_posix()
        records = [r for r in records if touches_file(r, filename)]
    if not records:
        print("조건에 맞는 완료 세션이 없습니다.")
        return 0
    for record in records:
        print(f"{record.get('ended_at', '-')}  {record['session_id']}  {record['request']}")
    return 0


def show_session(root, session_id):
    if session_id == "latest":
        records = history(root)
        if not records:
            raise AgentTraceError("조회할 완료 세션이 없습니다.")
        record = records[0]
    else:
        try:
            canonical_id = str(uuid.UUID(session_id))
        except ValueError as exc:
            raise AgentTraceError("세션 ID(UUID) 또는 latest를 입력하세요.") from exc
        _, _, sessions_dir = session_paths(root)
        record = read_record(sessions_dir / f"{canonical_id}.json")

    print(f"세션 ID: {record['session_id']}")
    print(f"요청 내용: {record['request']}")
    print(f"요청 목적: {record['purpose']}")
    print(f"주요 판단 근거: {record['rationale']}")
    print_changes(record)
    print("코드 변경 diff:")
    print(record["diff"].rstrip("\r\n") or "(변경 없음)")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Git 저장소에서 작업 요청과 코드 변경을 세션별로 기록합니다."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("start", help="세션을 시작하고 현재 파일 상태를 기록합니다.")
    commands.add_parser("end", help="변경 diff를 저장하고 세션을 종료합니다.")
    list_parser = commands.add_parser("list", help="최근 완료 세션부터 시간, ID, 요청을 나열합니다.")
    list_parser.add_argument("--file", help="저장소 루트 기준 경로로 해당 파일의 작업만 찾습니다.")
    show_parser = commands.add_parser("show", help="저장된 세션 기록을 표시합니다.")
    show_parser.add_argument("session_id", help="표시할 세션 ID 또는 latest")
    args = parser.parse_args(argv)

    try:
        root = git_root()
        if args.command == "list":
            return list_sessions(root, args.file)
        if args.command == "show":
            return show_session(root, args.session_id)
        with session_lock(root):
            if args.command == "start":
                return start_session(root)
            return end_session(root)
    except (EOFError, KeyboardInterrupt):
        print("입력이 중단되었습니다.", file=sys.stderr)
        return 1
    except (AgentTraceError, OSError, UnicodeError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
