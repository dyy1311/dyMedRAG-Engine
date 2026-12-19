"""Check tracked release files across HEAD's history without printing file contents."""
import re
import subprocess
import sys
from pathlib import PurePosixPath

ROOT = {
    ".env.example", ".gitignore", "LICENSE", "NOTICE.md", "README.md", "README.en.md",
    "agent_config.yaml", "chunk_config.yaml", "context_config.yaml", "corpus_config.yaml",
    "patient_config.yaml", "rag_config.yaml", "runtime_config.yaml",
    "package-lock.json", "package.json", "requirements.txt", "run.sh",
    ".github/workflows/ci.yml", ".github/check_release.py",
    "vector/lexicon/v1.txt", "vector/index/v1/stopwords.txt",
    "guides/zh/assets/architecture.png", "guides/en/assets/architecture.png",
    "tools/corpus/clean/heading_gov/books.jsonl",
}
SUFFIXES = {
    ".medrag": {".md", ".txt", ".json", ".yaml", ".py"},
    "guides": {".md", ".svg"},
    "demos": {".yaml"},
    "tools": {".py", ".sh", ".mjs", ".yaml", ".html", ".css", ".js"},
    "side": {".ts"},
    "web": {".ts", ".tsx", ".css", ".json", ".yaml", ".html", ".svg"},
}
CREDENTIAL = re.compile(
    rb"sk-[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{24,}|"
    rb"github_pat[_][A-Za-z0-9_]{25,}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY"
)


def git(*args):
    return subprocess.check_output(["git", *args])


def check(path, data):
    name = path.as_posix()
    if name not in ROOT and path.suffix not in SUFFIXES.get(path.parts[0], ()):
        return False
    if "node_modules" in path.parts or "dist" in path.parts:
        return False
    if path.suffix == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if b"\0" in data or CREDENTIAL.search(data):
        return False
    if name == ".env.example":
        return all(not line or line.startswith(b"#") or re.fullmatch(rb"[A-Z0-9_]+=", line)
                   for line in data.splitlines())
    if path.suffix == ".jsonl":
        return data == b""
    if path.parts[0] == "demos":
        return re.fullmatch(rb"(?:#[^\n]*\n)?id: demo_[a-z0-9_]+\naudience: public\npatient: \{\}\n?", data)
    if path.name == "registry_data.py":
        return b"\nNEW_ENTRIES = []\n" in data and b"\nROLE_OVERRIDES = {}\n" in data
    return True


def main():
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        sys.exit("Rejected shallow clone. Fetch the full history first.")
    commits = git("rev-list", "HEAD").splitlines()
    seen = set()
    for commit in commits:
        for entry in git("ls-tree", "-rz", commit).split(b"\0")[:-1]:
            if entry in seen:
                continue
            meta, filename = entry.split(b"\t", 1)
            mode, _, oid = meta.split()
            path = PurePosixPath(filename.decode())
            if mode not in (b"100644", b"100755") or not check(path, git("cat-file", "blob", oid)):
                sys.exit(f"Rejected file in {commit.decode()[:12]}: {ascii(str(path))}")
            seen.add(entry)
    print(f"Checked {len(seen)} file revisions across {len(commits)} commits.")


if __name__ == "__main__":
    main()
