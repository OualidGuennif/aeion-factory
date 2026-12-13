"""Install the host-native controller: hash-locked Python venv, pinned tokenizers and the locked Flue harness."""
from pathlib import Path
import shutil
import subprocess
import sys

DEMO = Path(__file__).resolve().parent
LOCAL = DEMO / ".local"
VENV = LOCAL / "venv"


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("Python 3.11+ is required")
    node = shutil.which("node")
    version = subprocess.check_output([node, "--version"]).decode().strip().lstrip("v") if node else "0"
    if tuple(int(part) for part in version.split(".")[:2]) < (22, 19) or not shutil.which("npm"):
        raise SystemExit("Node.js 22.19+ and npm are required for the Flue harness")
    LOCAL.mkdir(mode=0o700, exist_ok=True)
    for folder, mode in ((LOCAL / "data", 0o700), (LOCAL / "work", 0o700), (LOCAL / "work/published", 0o755)):
        folder.mkdir(mode=mode, parents=True, exist_ok=True)
    # Always rebuild: pip skips the hash check for requirements already satisfied in an existing venv,
    # and a fresh venv also drops packages outside the lock.
    subprocess.run([sys.executable, "-m", "venv", "--clear", str(VENV)], check=True)
    python = str(VENV / "bin/python")
    # Hash-locked install (SECURITY.md section 2): requirements.lock pins every transitive
    # dependency with sha256 hashes; requirements.txt only lists the direct pins it was compiled from.
    subprocess.run([python, "-m", "pip", "install", "--quiet", "--require-hashes", "-r",
                    str(DEMO / "requirements.lock")], check=True)
    subprocess.run([python, str(DEMO / "fetch_tokenizers.py")], check=True)
    # Exact lockfile install with every lifecycle script disabled (SECURITY.md section 2). None of the
    # locked packages that declare one needs it at runtime: esbuild resolves its binary from the
    # @esbuild/<platform> optional package; fsevents ships a prebuilt binary; the just-bash optional
    # natives (@mongodb-js/zstd, node-liblzma) load lazily for tar xz/zstd only and report an error
    # otherwise; protobufjs and core-js-pure scripts only print a version warning or a banner;
    # @google/genai's preinstall is an echo.
    subprocess.run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=DEMO / "flue", check=True)
    print("Controller installed. Start the cockpit with: python3 demo/run.py")


if __name__ == "__main__":
    main()
