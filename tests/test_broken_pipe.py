"""Output piped into a reader that stops early, such as `head`."""

import subprocess
import sys

from diffkitsune import storage


def _seed(db_path, steps=2000):
    storage.init_db(db_path)
    storage.insert_events(
        db_path,
        [
            {
                "session_id": "sess_pipe",
                "session_name": "pipe",
                "seq": seq,
                "step": f"step_{seq}",
                "source_file": "app.py",
                "payload": {"n": seq, "items": list(range(seq % 7))},
            }
            for seq in range(steps)
        ],
    )


def _run_into_head(db_path, *args):
    command = [sys.executable, "-m", "diffkitsune.cli", "--db", str(db_path), *args]
    producer = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    first = producer.stdout.readline()
    producer.stdout.close()
    stderr = producer.stderr.read().decode()
    producer.stderr.close()
    return producer.wait(timeout=30), first, stderr


def test_diff_into_head_has_no_traceback(tmp_path):
    db_path = tmp_path / "pipe.db"
    _seed(db_path)
    code, first, stderr = _run_into_head(db_path, "diff", "sess_pipe")
    assert first.startswith(b"pipe")
    assert "Traceback" not in stderr
    assert "BrokenPipeError" not in stderr
    assert code == 0


def test_show_into_head_has_no_traceback(tmp_path):
    db_path = tmp_path / "pipe.db"
    _seed(db_path)
    code, _, stderr = _run_into_head(db_path, "show", "sess_pipe")
    assert "Traceback" not in stderr
    assert code == 0
