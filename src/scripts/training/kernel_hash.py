"""A fingerprint of the Rust code that is compiled into the training image:
the kernel and the senses helper. The image records its own when it is built;
the pod compares it with the fingerprint of any code it fetches, so a run
never pairs new Python with an old kernel without saying so.

    python src/scripts/training/kernel_hash.py [project folder]

Only the files that decide what is compiled are read (Rust sources and the
packages' own descriptions), and line endings are ignored, so a copy checked
out on Windows gives the same answer as one on Linux.
"""
import hashlib
import sys
from pathlib import Path

FOLDERS = ("src/kernel-rs", "src/training/senses-rs")
NAMES = ("Cargo.toml", "pyproject.toml")
SKIP = {"target", ".git", "__pycache__", "node_modules"}


def of(root):
    root, digest = Path(root), hashlib.sha256()
    for folder in FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        found = [p for p in base.rglob("*") if p.is_file() and (p.suffix == ".rs" or p.name in NAMES)
                 and not SKIP.intersection(p.relative_to(base).parts)]
        for path in sorted(found, key=lambda p: p.relative_to(root).as_posix()):
            digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
            digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()[:16]


if __name__ == "__main__":
    print(of(sys.argv[1] if len(sys.argv) > 1 else "."))
