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
    # MiSans: ship the single variable font (MiSansVF, weight 150-700, ~4.4 MiB) once under
    # design/vendor/misans/Normal for both Electron and all screen pages, instead of shipping
    # 11 static+VF weight families twice across app.asar and resources/design.
    misans = MODULES / "misans"
    normal = misans / "lib/Normal"
    misans_expected = set()
    for notice in ("README.md", "LICENSE"):
        rel = Path(notice)
        misans_expected.add(rel)
        install_file(vendor / "misans" / rel, (misans / notice).read_bytes(), verify)

    vf_css = (normal / "MiSansVF.min.css").read_text(encoding="utf-8")
    if "font-family:MiSans VF;" not in vf_css:
        raise ValueError(f"Unexpected MiSansVF CSS in {normal}")
    shards = re.findall(r"url\('([^']+\.woff2)'\)", vf_css)
    if not shards or len(shards) != vf_css.count("@font-face"):
        raise ValueError(f"Unexpected MiSansVF shards in {normal}")
    for shard in shards:
        if not re.fullmatch(r"MiSansVF\.[0-9a-f]+\.\d+\.woff2", shard):
            raise ValueError(f"Unexpected MiSansVF shard name: {shard}")
        data = (normal / shard).read_bytes()
        if not data.startswith(b"wOF2"):
            raise ValueError(f"Invalid WOFF2: {shard}")
        rel = Path("Normal") / shard
        misans_expected.add(rel)
        install_file(vendor / "misans" / rel, data, verify)

    # Expose MiSansVF under font-family:MiSans (weight 150-700) + keep original MiSansVF.min.css
    # and tiny compatibility aliases so existing user custom pages importing MiSans-<Weight>.min.css keep working.
    misans_css = vf_css.replace("font-family:MiSans VF;", "font-family:MiSans;")
    css_files = {
        "MiSans.min.css": misans_css.encode("utf-8"),
        "MiSansVF.min.css": vf_css.encode("utf-8"),
        **{
            f"MiSans-{weight}.min.css": b"@import url('MiSans.min.css');\n"
            for weight in ("ExtraLight", "Light", "Regular", "Medium", "Bold")
        },
    }
    for name, payload in css_files.items():
        rel = Path("Normal") / name
        misans_expected.add(rel)
        install_file(vendor / "misans" / rel, payload, verify)

    misans_root = vendor / "misans"
    for file in list(misans_root.rglob("*")):
        if file.is_file() and file.relative_to(misans_root) not in misans_expected:
            if verify:
                raise ValueError(f"Stale bundled MiSans resource: {file}")
            file.unlink()
    print(f"Verified {len(expected)} Fontsource resources and MiSansVF ({len(shards)} shards)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, metavar="VENDOR", help="check the staged or packaged directory")
    args = parser.parse_args()
    sync(args.verify or ROOT / "design/vendor", args.verify is not None)
