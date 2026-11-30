"""Package a verified desktop MSI and its starter data with a release receipt."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile


def file_metadata(path: Path) -> dict[str, str | int]:
    with path.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    return {"file": path.name, "bytes": path.stat().st_size, "sha256": checksum}


def package(output: Path, msi: Path, starter: Path, candidate: Path) -> None:
    manifest = json.loads(candidate.read_text(encoding="utf-8-sig"))
    msi_metadata = file_metadata(msi)
    msi_metadata["version"] = manifest.pop("msi_version", None) or manifest["msi"]["version"]
    starter_metadata = file_metadata(starter)
    manifest.update(msi=msi_metadata, starter=starter_metadata, starter_sha256=starter_metadata["sha256"])
    sums = "".join(f"{item['sha256']}  {item['file']}\n" for item in (msi_metadata, starter_metadata))
    # The MSI cabinet and starter are already compressed.
    with ZipFile(output, "x", compression=ZIP_STORED) as archive:
        archive.write(msi, msi.name)
        archive.write(starter, starter.name)
        archive.writestr("SHA256SUMS", sums)
        archive.writestr("desktop-local-candidate.json", json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("msi", type=Path)
    parser.add_argument("starter", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    package(args.output, args.msi, args.starter, args.candidate)
