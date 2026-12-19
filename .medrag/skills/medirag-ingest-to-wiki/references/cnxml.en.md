# Convert an OpenStax CNXML selection

[中文](cnxml.md)

Use a dedicated staging directory outside the inbox. Preserve the original XML, attribution, license, version, changes and per-file digests. The converter uses local files and does not acquire media. With a local copy, point STAGE at `book.xml` and `modules/mNUMBER/index.cnxml` from the same edition and skip acquisition.

## Optional network sample

Only with permission, fetch chapter 1 of [Anatomy and Physiology 2e](https://openstax.org/books/anatomy-and-physiology-2e/pages/1-introduction) from the pinned [OpenStax revision](https://raw.githubusercontent.com/openstax/osbooks-anatomy-physiology/6f01e267ceaa69f1dfcb54f30a34dfd9d49041cd/LICENSE). Save the staging path. On interruption reuse it and repeat the downloads with the same digests. Use fresh independently verified digests for other editions.

```bash
set -e
STAGE=$(mktemp -d)
echo "$STAGE"
BASE=https://raw.githubusercontent.com/openstax/osbooks-anatomy-physiology/6f01e267ceaa69f1dfcb54f30a34dfd9d49041cd
python -m tools.corpus.fetch.fetch_http "$BASE/collections/anatomy-and-physiology-2e.collection.xml" "$STAGE/book.xml" --expected any --sha256 5a564a7e28abffaabc2563be429b044fe71406782a8486ca360a450108ec81bf
while read -r MID SHA; do
    mkdir -p "$STAGE/modules/$MID"
    python -m tools.corpus.fetch.fetch_http "$BASE/modules/$MID/index.cnxml" "$STAGE/modules/$MID/index.cnxml" --expected any --sha256 "$SHA"
done <<'MODULES'
m45981 4cbf447e495eb0b5880d6fa6d03d67a98acda67161b339c1699e2d7161ba8ee0
m45983 42bd87b82de679c1c237cbd625852b20da825eba238b9dd8d4425027dfc13858
m45985 d0b41a2a363398aaa29dc5492ffe4c844977ca35152bc102c4ee0b9287e1eba9
m45986 ff522a8404ca744e51c960932da1b7fcd1cbc3d1e625354745c83d878a29e185
m45988 8c61e4ba7f8075e8c818da3e3608daf209249a334314ec72a33e85f8f071a8a0
m45989 f88d742753409b3cbc076ff79d051bcd479fdc154c33c0f2c729f4d0675d1212
m45990 a9b83b1305a25ce4519f6e68670bb7e6eae132dd5880048bb0f420efff2b29f9
m45991 bf39ad74a88e8828033a91b73a0ecce23da5942f4972fb257f70d0c8fd4311b9
MODULES
```

## Preview before writing

Use collection order. Chapters count from one, expanding parts and excluding standalone front matter. Multiple chapters use e.g. `--chapter 1 2`. Output has H1 chapters, H2 modules and deeper sections.

```bash
python -m tools.corpus.parse.parse_cnxml --collection "$STAGE/book.xml" --modules "$STAGE/modules" --chapter 1 --out "$STAGE/Body.md"
```

Verify module order and individual SHA-256 values, figures, tables and exclusions. Save the JSON. Expect eight modules, 19 figures, no tables and 41 excluded exercises. The expected output digest appears in the sample check below.

```bash
python -m tools.corpus.parse.parse_cnxml --collection "$STAGE/book.xml" --modules "$STAGE/modules" --chapter 1 --out "$STAGE/Body.md" --apply
```

Expect planned, written or unchanged. Use a filesystem with hard links. Stop on a nonzero exit. For a changed edition use a fresh destination and the [revision procedure](first-book.en.md#revise-a-book).

Check teaching notes, terms, lists, simple rectangular tables and chapter-local figure references. The projection omits images, captions, objectives, interactions, exercises, summaries, sections marked as references and glossaries. Keep XML for excluded bibliographies. Stop for image-dependent material, unresolved references, merged cells, formulas or unsupported structures. Never accept an empty chapter after an error.

## Sample intake

Check the text and attribution first. Use only in a fresh workspace for this exact version. The sample uses the ordinary CC BY 4.0 route.

```bash
python - "$STAGE/Body.md" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

data = Path(sys.argv[1]).read_bytes()
if hashlib.sha256(data).hexdigest() != "56ddceee45980abbd28d8e062f8a0c23cc6ed9b5507428ac1d59c989fecf5a0a":
    sys.exit("Sample digest mismatch")
target = Path("corpus/_inbox/l1/Body.md")
meta = target.with_suffix(".meta.json")
if any(p.exists() or p.is_symlink() for p in (target, meta)):
    sys.exit("Check existing inbox entries")
with meta.open("x", encoding="utf-8") as stream:
    json.dump(dict(title="OpenStax, Anatomy and Physiology 2e — Chapter 1 An Introduction to the Human Body (text adaptation without images and exercises)",
                   source_url="https://github.com/openstax/osbooks-anatomy-physiology/tree/6f01e267ceaa69f1dfcb54f30a34dfd9d49041cd",
                   year=2022, license="CC BY 4.0", source_type="textbook",
                   group="l1_anatomy", reference_role="primary"), stream)
with target.open("xb") as stream:
    stream.write(data)
PY
python -m tools.corpus.manifest.ingest_inbox --json
```

Expect only Body.md accepted. Continue at [step 2](first-book.en.md#2-register-and-verify-input-offline) with inbox apply, replacing Model.md with Body.md and using the final registration ID, normally `L1-TEX-body_md`. Confirm cost and outbound scope. After review check one chapter, eight modules, 26 inner sections and source lines from the beginning, middle and end.
