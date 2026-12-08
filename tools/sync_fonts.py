"""Prepare or verify the offline theme fonts from the lockfile-installed npm packages."""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "app/node_modules"
FACES = {
    "@fontsource/lato": ("400", "900"),
    "@fontsource/shadows-into-light": ("400",),
    "@fontsource/long-cang": ("400",),
    "@fontsource/yomogi": ("400",),
    "@fontsource/zen-kurenaido": ("400",),
    "@fontsource/vt323": ("400",),
    "@fontsource/dotgothic16": ("400",),
    "@fontsource-variable/inter": ("wght",),
}


def fontsource_files():
    lock = json.loads((MODULES.parent / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    for package, weights in FACES.items():
        src = MODULES / package
        version = json.loads((src / "package.json").read_text(encoding="utf-8"))["version"]
        if version != lock[f"node_modules/{package}"]["version"]:
            raise ValueError(f"{package} {version} differs from package-lock.json; run npm ci in app")
        family = Path(src.name)
        license_text = (src / "LICENSE").read_bytes()
        if b"sil open font license" not in license_text.lower():
            raise ValueError(f"Missing OFL in {src}")
        yield family / "LICENSE", license_text
        for weight in weights:
            css = (src / f"{weight}.css").read_text(encoding="utf-8")
            css = re.sub(r", url\([^()]+\.woff\) format\('woff'\)", "", css)
            urls = re.findall(r"url\(([^)]+)\)", css)
            if not urls or len(urls) != css.count("@font-face"):
                raise ValueError(f"Unexpected font sources in {package}/{weight}.css")
            for url in urls:
                if not re.fullmatch(r"\./files/[\w.-]+\.woff2", url):
                    raise ValueError(f"Unexpected font path {url}")
                data = (src / url).read_bytes()
                if not data.startswith(b"wOF2"):
                    raise ValueError(f"Invalid WOFF2: {url}")
                yield family / url, data
            yield family / f"{weight}.css", css.encode("utf-8")


def install_file(path: Path, data: bytes, verify: bool) -> None:
    if path.is_file() and path.read_bytes() == data:
        return
    if verify:
        raise ValueError(f"Missing or mismatched bundled font resource: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def sync(vendor: Path, verify: bool) -> None:
    fonts = vendor / "fonts"
    expected = set()
    for name, data in fontsource_files():
        expected.add(name)
        install_file(fonts / name, data, verify)
    for file in fonts.rglob("*"):
        if file.is_file() and file.relative_to(fonts) not in expected:
            if verify:
                raise ValueError(f"Stale bundled font resource: {file}")
            file.unlink()
    # MiSans is also used by Electron. Keep its original package layout and CSS.
    misans = MODULES / "misans"
    normal = misans / "lib/Normal"
    for notice in ("README.md", "LICENSE"):
        install_file(vendor / "misans" / notice, (misans / notice).read_bytes(), verify)
    for file in normal.iterdir():
        if file.is_file():
            install_file(vendor / "misans/Normal" / file.name, file.read_bytes(), verify)
    for weight in ("ExtraLight", "Light", "Regular", "Medium", "Bold"):
        css = (normal / f"MiSans-{weight}.min.css").read_text(encoding="utf-8")
        shards = re.findall(r"url\('([^']+\.woff2)'\)", css)
        if not shards or any(not (normal / shard).is_file() for shard in shards):
            raise ValueError(f"Incomplete MiSans {weight} in {normal}")
    print(f"Verified {len(expected)} Fontsource resources and five MiSans weights")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, metavar="VENDOR", help="check the staged or packaged directory")
    args = parser.parse_args()
    sync(args.verify or ROOT / "design/vendor", args.verify is not None)
