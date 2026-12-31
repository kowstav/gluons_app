"""Takes the App Store pictures out of a test result and refuses any that App Store Connect would refuse.

    python store_pictures.py <result.xcresult> <folder> mac|iphone|ipad
"""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

# Pixels, upright. The iPhone 6.9-inch and iPad 13-inch sizes also stand for every smaller screen.
SIZES = {"mac": {(2880, 1800)}, "iphone": {(1320, 2868), (1290, 2796)}, "ipad": {(2064, 2752), (2048, 2732)}}
EXPECTED = 5


def problem(png: bytes, kind: str) -> str | None:
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        return "is not a PNG"
    width, height, _, colour = struct.unpack(">IIBB", png[16:26])
    if (width, height) not in SIZES[kind]:
        return f"is {width} by {height}"
    return "has transparency" if colour in (4, 6) else None


def main() -> None:
    result, folder, kind = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    with tempfile.TemporaryDirectory() as scratch:
        subprocess.run(  # noqa: S603 - fixed program, and the paths come from test.sh
            ["/usr/bin/xcrun", "xcresulttool", "export", "attachments", "--path", str(result), "--output-path", scratch], check=True, capture_output=True)
        found = {}
        for test in json.loads((Path(scratch) / "manifest.json").read_text()):
            for item in test["attachments"]:
                name = item["suggestedHumanReadableName"].split("_")[0].removesuffix(".png")
                found[name] = (Path(scratch) / item["exportedFileName"]).read_bytes()
        refused = [f"{name} {why}" for name, png in found.items() if (why := problem(png, kind))]
        if refused or len(found) != EXPECTED:
            sys.exit(f"{len(found)} of {EXPECTED} pictures. " + "; ".join(refused))
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        for name, png in sorted(found.items()):
            (folder / f"{name}.png").write_bytes(png)
    print(f"{EXPECTED} pictures for {kind} in {folder}")  # noqa: T201 - this is the tool's output


if __name__ == "__main__":
    main()
