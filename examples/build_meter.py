"""Build a local data-only .ilog package using the standard library."""
import hashlib
import json
from pathlib import Path


def build(version="1.0.0"):
    data = json.dumps({
        "style": "bar", "min": 0, "max": 100, "precision": 1,
        "unit": "%", "color": "#779FDF",
    }, ensure_ascii=False, separators=(",", ":"))
    manifest = {
        "api": 1, "kind": "component", "id": "example-percent",
        "version": version, "name": "百分比仪表",
        "description": "显示 0 到 100 的数值，保留一位小数。",
        "sha256": hashlib.sha256(data.encode("utf-8")).hexdigest(),
    }
    return {"manifest": manifest, "data": data}


if __name__ == "__main__":
    target = Path("example-percent.ilog")
    with target.open("x", encoding="utf-8") as stream:
        json.dump(build(), stream, ensure_ascii=False, indent=2)
    print(target.resolve())
