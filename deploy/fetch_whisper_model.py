from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import requests


BASE_URL = "https://github.com/ebroms/whisper-base-model-mirror/releases/download/v1"
FILES = {
    "config.json": 2309,
    "tokenizer.json": 2203239,
    "vocabulary.txt": 459861,
    "model.bin": 145217532,
}
MODEL_SHA256 = "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"


def download(name: str, expected_size: int, target: Path) -> None:
    url = f"{BASE_URL}/{name}"
    with requests.get(url, stream=True, timeout=120, allow_redirects=True) as response:
        response.raise_for_status()
        temporary = target.with_suffix(target.suffix + ".part")
        with temporary.open("wb") as output:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    output.write(chunk)
        if temporary.stat().st_size != expected_size:
            temporary.unlink(missing_ok=True)
            raise RuntimeError(f"{name} size mismatch: expected {expected_size}")
        temporary.replace(target)
    print(f"downloaded {name}: {expected_size} bytes")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="private/models/faster-whisper-base")
    args = parser.parse_args()
    target = Path(args.output)
    target.mkdir(parents=True, exist_ok=True)
    for name, expected_size in FILES.items():
        path = target / name
        if not path.exists() or path.stat().st_size != expected_size:
            download(name, expected_size, path)
        else:
            print(f"exists {name}: {expected_size} bytes")
    digest = hashlib.sha256((target / "model.bin").read_bytes()).hexdigest()
    if digest != MODEL_SHA256:
        raise SystemExit(f"model.bin SHA-256 mismatch: {digest}")
    print(f"verified model.bin SHA-256: {digest}")


if __name__ == "__main__":
    main()
