"""Check the files Git would publish, without uploading or reading local saves."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote
import zipfile

from _bootstrap import ROOT

PRIVATE_PREFIXES = (
    "runtime/", "saves/", "logs/", "backups/", "runs/", "development/", ".ro/",
    ".venv/", "tools/pydeps/", "inspection/extracted/", "inspection/installer/",
    "inspection/netpower-cd/", "inspection/official-archive/",
)
FORBIDDEN_SUFFIXES = {
    ".exe", ".dll", ".iso", ".sqlite", ".sqlite3", ".db", ".dmp", ".log",
    ".pem", ".key", ".pfx", ".p12", ".pyc",
}
PRIVATE_FILES = {"display-settings.json", "agents.md", "handoff.md", "plan.md", "discoveries.md"}
ALLOWED_ARCHIVES = {"tests/fixtures/schema-v5.zip"}
ALLOWED_TABLES = {"inspection/items.bin", "inspection/creatures.bin", "inspection/stats.bin"}
TEXT_SUFFIXES = {".py", ".rs", ".lock", ".sql", ".md", ".json", ".toml", ".txt", ".yml", ".yaml", ".cmd"}
SECRET_PATTERNS = {
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,})\b"),
    "API key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}\b"),
    "AWS key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
    "personal path": re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+(?!Public\b)[^\s\"']+"),
}
LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def text_findings(name, content):
    """Report category and line only; never print matched credential material."""
    found = []
    for category, pattern in SECRET_PATTERNS.items():
        for match in pattern.finditer(content):
            line = content.count("\n", 0, match.start()) + 1
            found.append(f"{name}:{line}: {category}")
    return found


def check_files(root, names):
    root = Path(root).resolve()
    public = set(names)
    errors = []
    total = 0
    for name in sorted(public):
        path = root / name
        if not path.resolve().is_relative_to(root) or path.is_symlink():
            errors.append(f"{name}: path escapes repository or is a symlink")
            continue
        if (name.startswith(PRIVATE_PREFIXES) or name in PRIVATE_FILES or
                path.suffix.lower() in FORBIDDEN_SUFFIXES or
                (path.name.startswith(".env") and path.name != ".env.example")):
            errors.append(f"{name}: private/generated file selected")
        if path.suffix.lower() == ".zip" and name not in ALLOWED_ARCHIVES:
            errors.append(f"{name}: archive is not an approved test fixture")
        if path.suffix.lower() == ".bin" and name not in ALLOWED_TABLES:
            errors.append(f"{name}: unexpected binary fixture")
        if not path.is_file():
            errors.append(f"{name}: missing file")
            continue
        raw = path.read_bytes()
        total += len(raw)
        if len(raw) > 10 * 1024 * 1024:
            errors.append(f"{name}: exceeds the 10 MiB source/fixture limit")
        if path.suffix.lower() in TEXT_SUFFIXES or path.name.startswith("."):
            try:
                content = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                errors.append(f"{name}: text is not UTF-8")
                continue
            errors.extend(text_findings(name, content))
            if path.suffix == ".md":
                for match in LINK.finditer(content):
                    link = match.group(1).strip().split(' "', 1)[0].strip("<>")
                    if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", link) or link.startswith("#"):
                        continue
                    target = (path.parent / unquote(link.split("#", 1)[0])).resolve()
                    if not target.is_relative_to(root):
                        errors.append(f"{name}: link leaves repository")
                    elif target.relative_to(root).as_posix() not in public:
                        errors.append(f"{name}: link target is not public: {link}")
        if name in ALLOWED_ARCHIVES:
            with zipfile.ZipFile(path) as archive:
                for member in archive.infolist():
                    if member.file_size > 1024 * 1024:
                        errors.append(f"{name}: oversized archived fixture")
                        continue
                    content = archive.read(member).decode("utf-8-sig")
                    errors.extend(text_findings(name + "!" + member.filename, content))
    provenance = root / "docs/images/provenance.json"
    if "docs/images/provenance.json" in public:
        entries = json.loads(provenance.read_text(encoding="utf-8"))
        for entry in entries:
            name = "docs/images/" + entry["file"]
            if name not in public:
                errors.append(f"{name}: image not selected")
            elif hashlib.sha256((root / name).read_bytes()).hexdigest() != entry["sha256"]:
                errors.append(f"{name}: image differs from provenance record")
    return errors, total


def main():
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT, capture_output=True, check=True,
    )
    names = result.stdout.decode("utf-8").strip("\0").split("\0")
    names = [name for name in names if name]
    # A cleaned working copy must not hide different bytes already staged.
    unstaged = subprocess.run(["git", "diff", "--quiet"], cwd=ROOT).returncode
    if unstaged:
        print("FAIL: tracked files differ from the index; inspect and stage the intended changes first.")
        return 1
    errors, total = check_files(ROOT, names)
    if errors:
        for error in errors:
            print("FAIL:", error)
        return 1
    print(f"PASS: {len(names)} public files, {total:,} bytes; paths, common secrets, links and image hashes checked.")
    print("No upload performed. This scan does not replace review of outgoing Git history.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
