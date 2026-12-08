"""Build CPython extensions directly from the repository's C++ sources."""

from pathlib import Path
import shutil
import sys

from setuptools import Extension, setup
from setuptools.command.build_py import build_py


class BuildResources(build_py):
    def run(self):
        super().run()
        root = Path(self.build_lib, "workbench", "assets")
        for folder, patterns in (("conformance", ("*.json", "*.csv", "strategy.py")), ("examples", ("*.json",))):
            destination = root / folder
            destination.mkdir(parents=True, exist_ok=True)
            for pattern in patterns:
                for resource in Path(folder).glob(pattern):
                    shutil.copyfile(resource, destination / resource.name)


extensions = []
generated = Path("cpp/generated")
for source in sorted(generated.rglob("*.cpp")):
    module = ".".join(source.relative_to(generated).with_suffix("").parts)
    paths = [source.as_posix()]
    if module == "workbench._execution":
        paths.extend(["cpp/src/execution.cpp", "cpp/src/variance.cpp"])
    flags = ["/std:c++17", "/fp:strict"] if sys.platform == "win32" else ["-std=c++17", "-ffp-contract=off"]
    extensions.append(Extension(module, paths, include_dirs=["cpp/include"],
                                extra_compile_args=flags, language="c++"))
if not extensions:
    raise RuntimeError("Missing C++ translation units under cpp/generated.")
setup(ext_modules=extensions, cmdclass={"build_py": BuildResources})
