"""Validate the public catalogue and build local-install files in build/extensions."""
import hashlib
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from app.plugins.extension_store import BUNDLED, catalog, verify

if __name__ == "__main__":
    out = root / "build" / "extensions"
    out.mkdir(parents=True, exist_ok=True)
    index = BUNDLED / "catalog-v2.json"
    entries = json.loads(index.read_bytes())
    for item in entries:
        key = item["id"]
        import re
        if not re.fullmatch("[a-z][a-z0-9-]{1,47}", key):
            raise ValueError(key)
        path = BUNDLED / (key + ".json")
        data = path.read_bytes()
        item["sha256"] = hashlib.sha256(data).hexdigest()
        verify(item, path)
        blob = json.dumps(dict(manifest=item, data=data.decode("utf8")), ensure_ascii=False).encode()
        if len(blob) > 131072:
            raise ValueError("Package exceeds local install limit")
        (out / (key + "-" + item["version"] + ".ilog")).write_bytes(blob)
    raw = json.dumps(entries, indent=2).encode()
    catalog(raw)
    if len(raw) > 65536:
        raise ValueError("Catalogue exceeds 64 KiB")
    index.write_bytes(raw)
    (BUNDLED / "catalog.json").write_bytes(json.dumps([m for m in entries if m["kind"] != "component"], indent=2).encode())
    print(f"{len(entries)} validated packages in {out}")
