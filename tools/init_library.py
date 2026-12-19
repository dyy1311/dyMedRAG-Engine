"""从可信的 MediRAG 源码创建独立建库目录。默认只预演，不访问服务。"""
import argparse
from pathlib import Path
import shutil
import sys
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
SKILLS = Path(".medrag/skills")
FILES = SKILLS / "medirag-ingest-to-wiki/assets/library-files.txt"
REGISTRY = Path("tools/corpus/manifest/registry_data.py")
EMPTY_REGISTRY = SKILLS / "medirag-corpus-pipeline/scripts/corpus_tools/manifest/registry_data.py"
BASE = ("LICENSE", "requirements.txt", "corpus_config.yaml", "chunk_config.yaml",
        "rag_config.yaml", "vector/lexicon/v1.txt")


def _source(rel: Path) -> Path:
    src = ROOT / rel
    if (rel.is_absolute() or ".." in rel.parts or src.resolve() != src or not src.is_file()):
        raise ValueError(f"缺少普通源文件或路径无效: {rel}")
    return src


def _check_layout(sources: dict[Path, Path]) -> None:
    corpus = yaml.safe_load(sources[Path("corpus_config.yaml")].read_text(encoding="utf-8"))
    chunk = yaml.safe_load(sources[Path("chunk_config.yaml")].read_text(encoding="utf-8"))
    structure = corpus["structure"]
    dirs = chunk["paths"]
    if (Path(structure["corpus_root"]) != Path("corpus")
            or Path(structure["manifest"]) != Path("docs/MANIFEST.json")
            or Path(structure["inbox_dir"]) != Path("_inbox")
            or Path(dirs["chunk_root"]) != Path("chunk")):
        raise ValueError("首装需使用标准 corpus、收件箱、清单和 chunk 路径")
    for value in [*structure["paths"].values(), *dirs.values()]:
        path = Path(value)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"建库配置路径须在工程内: {value}")


def _runtime() -> str:
    cfg = yaml.safe_load(_source(Path("runtime_config.yaml")).read_text(encoding="utf-8"))
    providers = cfg["runtime"]["providers"]
    providers["vector_store"]["url"] = ""
    for slot in providers.values():
        if "base_url" in slot and slot["base_url"] != "https://api.deepseek.com":
            slot["base_url"] = ""
    return yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False)


def create(target: Path, *, apply: bool) -> None:
    if target.exists() or target.is_symlink():
        raise ValueError("目标已存在，请使用全新目录")
    target = target.resolve()
    if target.is_relative_to(ROOT):
        raise ValueError("建库目录必须在源工程之外")
    if not target.parent.is_dir():
        raise ValueError("目标父目录不存在")
    sources = {Path(name): _source(Path(name)) for name in BASE}
    for line in _source(FILES).read_text(encoding="utf-8").splitlines():
        rel = Path(line)
        if not ((rel.is_relative_to("tools") and rel.suffix in {".py", ".sh", ".mjs", ".yaml"})
                or (rel.is_relative_to(SKILLS) and rel.suffix in {".md", ".json"})):
            raise ValueError(f"建库文件清单有误: {rel}")
        sources[rel] = _source(rel)
    sources[REGISTRY] = _source(EMPTY_REGISTRY)
    _check_layout(sources)
    runtime = _runtime()
    print(f"target={target} files={len(sources)} apply={apply}")
    if not apply:
        return
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".medirag-") as tmp:
        stage = Path(tmp)
        for rel, src in sources.items():
            out = stage / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, out)
        # 首篇指南兼作两种语言的根说明。切换语言时仍留在根目录。
        guides = SKILLS / "medirag-ingest-to-wiki/references"
        for suffix in (".md", ".en.md"):
            first_book = (stage / guides / f"first-book{suffix}").read_text(encoding="utf-8")
            readme = first_book.replace("](./", f"]({guides.as_posix()}/")
            readme = readme.replace("](first-book.", "](README.")
            (stage / f"README{suffix}").write_text(readme, encoding="utf-8")
        (stage / "tools/corpus/clean/heading_gov/books.jsonl").touch()
        (stage / "runtime_config.yaml").write_text(runtime, encoding="utf-8")
        (stage / ".gitignore").write_text(
            ".env\n/corpus/\n/docs/MANIFEST.json\n/docs/audit/\n/chunk/\n"
            "/vector/*\n!/vector/lexicon/\n/logs/\n__pycache__/\n", encoding="utf-8")
        (stage / "docs").mkdir()
        for i in range(1, 7):
            (stage / f"corpus/_inbox/l{i}").mkdir(parents=True)
        if target.exists() or target.is_symlink():
            raise ValueError("目标已存在，停止交付")
        stage.rename(target)
    print("请在新目录配置独立 Qdrant。复用已有向量可留空嵌入地址，生成新向量前需配置服务。按 .medrag/skills/medirag-ingest-to-wiki 继续。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("--apply", action="store_true", help="创建新的建库目录")
    args = parser.parse_args()
    try:
        create(args.target, apply=args.apply)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(f"初始化失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
