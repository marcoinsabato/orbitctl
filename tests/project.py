"""A throwaway project for the tests: tests/fixture copied to a temporary folder, in git."""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")


def setup() -> str:
    if os.environ.get("ORBIT_TEST_PROJECT"):
        return os.environ["ORBIT_TEST_PROJECT"]
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="orbit-test-"))
    atexit.register(shutil.rmtree, tmp, True)
    shutil.copytree(os.path.join(HERE, "fixture"), tmp, dirs_exist_ok=True)
    os.rename(os.path.join(tmp, "gitignore"), os.path.join(tmp, ".gitignore"))
    git = ["git", "-C", tmp, "-c", "user.name=orbit", "-c", "user.email=orbit@example.com", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "fixture"]):
        subprocess.run([*git, *args], check=True)
    os.environ["ORBIT_PROJECT"] = os.environ["ORBIT_TEST_PROJECT"] = tmp
    # orbit started by the tests (python -m orbitctl) finds the package
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [SRC, os.environ.get("PYTHONPATH")]))
    return tmp


if SRC not in sys.path:
    sys.path.insert(0, SRC)
