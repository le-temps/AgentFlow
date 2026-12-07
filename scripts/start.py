"""Build the frontend if necessary, then start the API and UI on one port."""

import subprocess
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"


def main():
    npm = shutil.which("npm")
    if not npm:
        raise RuntimeError("Node.js and npm are required to build the frontend")
    if not (FRONTEND / "node_modules").exists():
        subprocess.run([npm, "ci"], cwd=FRONTEND, check=True, shell=False)
    subprocess.run([npm, "run", "build"], cwd=FRONTEND, check=True, shell=False)
    from agentflow.__main__ import main as serve

    serve()


if __name__ == "__main__":
    main()
