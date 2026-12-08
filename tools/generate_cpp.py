"""Regenerate the checked-in C++ translation units from the CPython integration sources."""

from pathlib import Path
import os
import subprocess
import sys

import Cython


ROOT = Path(__file__).resolve().parents[1]
VERSION = "3.1.4"


def main():
    if Cython.__version__ != VERSION:
        raise SystemExit(f"Source generation requires Cython {VERSION} (found {Cython.__version__}).")
    for source in sorted(Path("workbench").rglob("*.pyx")):
        module = ".".join(source.with_suffix("").parts)
        target = Path("cpp/generated") / source.with_suffix(".cpp")
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-m", "cython", "--cplus", "-3", "--module-name", module,
                        "-X", "annotation_typing=False,infer_types=False,binding=True",
                        "-o", str(target), str(source)], check=True)


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
