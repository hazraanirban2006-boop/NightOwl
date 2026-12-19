
import subprocess
import sys
import time
from pathlib import Path


def test_process_lock_blocks_another_python_process(tmp_path):
    repository = tmp_path.resolve()
    logs = repository / "logs"
    logs.mkdir()

    project_root = Path(__file__).resolve().parents[1]

    child_code = """
import sys
import time
from pathlib import Path
from src.monitoring.engine import repository_process_lock

repository = Path(sys.argv[1])

with repository_process_lock(repository):
    print("LOCK_ACQUIRED", flush=True)
    time.sleep(15)
"""

    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            child_code,
            str(repository),
        ],
        cwd=str(project_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        output = process.stdout.readline().strip()

        assert output == "LOCK_ACQUIRED"

        from src.monitoring.engine import repository_process_lock

        try:
            with repository_process_lock(repository):
                raise AssertionError(
                    "Second process unexpectedly acquired the lock."
                )
        except RuntimeError as error:
            assert "already active" in str(error)

    finally:
        process.terminate()
        process.wait(timeout=5)
        process.stdout.close()
        process.stderr.close()
