"""Check files required by the Viewer at runtime inside the final VSIX."""

from pathlib import Path
import sys
import zipfile


REQUIRED = (
    "extension/out/extension.js",
    "extension/webview-dist/assets/index.js",
    "extension/webview-dist/assets/index.css",
    "extension/out/node_modules/ajv/dist/runtime/validation_error.js",
    "extension/out/node_modules/ajv/dist/runtime/uri.js",
    "extension/out/node_modules/ajv/dist/runtime/ucs2length.js",
    "extension/out/node_modules/ajv/dist/runtime/equal.js",
    "extension/out/node_modules/ajv-formats/dist/formats.js",
)


def verify(path: Path) -> None:
    with zipfile.ZipFile(path) as package:
        contents = {entry.filename for entry in package.infolist() if entry.file_size}
        missing = sorted(set(REQUIRED) - contents)
        if missing:
            raise SystemExit(f"Missing or empty Viewer files in {path}: {', '.join(missing)}")
        corrupt = package.testzip()
        if corrupt:
            raise SystemExit(f"Corrupt Viewer file in {path}: {corrupt}")


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
