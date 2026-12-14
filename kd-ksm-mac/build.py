"""构建只依赖 Python 标准库的云客服 CLI。"""

import shutil
import tempfile
import zipapp
import zipfile
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    package = root / "dist/kd-ksm.pyz"
    package.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".build-", dir=package.parent) as directory:
        build_dir = Path(directory)
        sources = build_dir / "src"
        sources.mkdir()
        for source in sorted((root / "src").glob("*.py")):
            shutil.copyfile(source, sources / source.name)
        candidate = build_dir / package.name
        zipapp.create_archive(sources, candidate, interpreter="/usr/bin/env python3", compressed=True)
        with zipfile.ZipFile(candidate) as archive:
            if archive.testzip() is not None:
                raise RuntimeError("云客服 CLI 压缩包校验失败")
        candidate.replace(package)
    print(package)


if __name__ == "__main__":
    main()
