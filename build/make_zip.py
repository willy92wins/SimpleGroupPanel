"""Zip con separadores '/' (Compress-Archive de PowerShell 5.1 usa '\\', que algunos extractores no aceptan).

Uso: python make_zip.py <carpeta> <zip>   -> el zip contiene <nombre-carpeta>/...
"""
import sys
import zipfile
from pathlib import Path


def main() -> int:
    src = Path(sys.argv[1]).resolve()
    dest = Path(sys.argv[2]).resolve()
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(src.rglob("*")):
            if path.is_file():
                zf.write(path, (Path(src.name) / path.relative_to(src)).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
