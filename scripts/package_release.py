"""Build source or platform ZIPs from public files only, without publishing."""
import argparse, hashlib, json, re, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {"node_modules", "__pycache__", ".local", ".git", ".venv", "reports", "dist", ".pytest_cache"}
TEXT = {".cpp", ".md", ".py", ".mjs", ".json", ".yaml", ".txt", ".toml", ".svg", ".cjs", ".csv"}
PRIVATE_STATE = {
    "sources.json",
    "audit.json",
    "pending.tsv",
    "history.tsv",
    "annual-report.json",
    "weather-cache.json",
    "video-audit.json",
    "flight-history.json",
    "report-config.json",
    "increment-audit.json",
}


def public_files():
    roots = [
        ROOT / "plugins/flight-atlas",
        ROOT / "tests",
        ROOT / "scripts",
        ROOT / ".agents/plugins",
        ROOT / ".github",
    ]
    files = [ROOT / "README.md", ROOT / "LICENSE", ROOT / ".gitignore", ROOT / "requirements-dev.txt"]
    for root in roots:
        for p in root.rglob("*"):
            if not p.is_file() or any(x in EXCLUDED for x in p.relative_to(ROOT).parts):
                continue
            if (
                p.name in PRIVATE_STATE
                or p.name
                in {
                    "dynamic.txt",
                    "list.txt",
                    "annual.txt",
                    "aircraft.txt",
                    "continue-list.txt",
                    "extract-audit.json",
                }
                or p.name.startswith(("batch-", "archive-"))
                or p.suffix.lower() == ".tsv"
            ):
                raise ValueError("Private reporting state in public tree: " + p.name)
            if p.suffix.lower() in [".xlsx", ".xls", ".pyc", ".zip", ".mp4", ".dll", ".so", ".rgb"]:
                raise ValueError("Workbook or binary artifact in public tree: " + p.name)
            if p.suffix.lower() == ".csv" and p != ROOT / "plugins/flight-atlas/examples/sample.csv":
                raise ValueError("Unapproved CSV: " + p.name)
            if p.suffix.lower() in {".otf", ".ttf", ".ttc", ".woff", ".woff2"} and (
                p.parent != ROOT / "plugins/flight-atlas/assets/fonts"
                or p.name
                not in {"orbitron.ttf", "jetbrainsmono.ttf", "spacegrotesk.ttf", "SmileySans-Oblique.ttf"}
            ):
                raise ValueError("Unapproved font: " + p.name)
            files.append(p)
    for p in files:
        if p.suffix.lower() in TEXT:
            text = p.read_text(encoding="utf-8-sig")
            patterns = r"(?i)JIAQI\s*CHEN|CHEN\s*JIAQI|C:[/\\]Users[/\\]|" + "codex" + "-" + "clipboard"
            if re.search(patterns, text):
                raise ValueError("Private path/name found: " + str(p.relative_to(ROOT)))
    return sorted(set(files))


def package_files(files, platform):
    if platform == "source":
        return files
    extra = {"codex": ".agents/plugins/marketplace.json", "agy": "scripts/install_antigravity.py"}[platform]
    return [
        p
        for p in files
        if p.is_relative_to(ROOT / "plugins/flight-atlas")
        or p.relative_to(ROOT).as_posix() in {"LICENSE", "README.md", extra}
    ]


def build(files, version, folder, platform):
    suffix = {"source": "", "codex": "-Codex", "agy": "-AGY"}[platform]
    target = folder / f"FlightAtlas-{version}{suffix}.zip"
    manifest = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in files:
            z.write(p, "FlightAtlas/" + p.relative_to(ROOT).as_posix())
        z.writestr("FlightAtlas/RELEASE_FILES.json", json.dumps(manifest, indent=2))
    with zipfile.ZipFile(target) as z:
        for name, expected in manifest.items():
            if hashlib.sha256(z.read("FlightAtlas/" + name)).hexdigest() != expected:
                raise ValueError("Checksum mismatch: " + name)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix(".sha256").write_text(digest + "  " + target.name + "\n", encoding="ascii")
    print(
        json.dumps(
            {"files": len(files), "zip": str(target), "sha256": digest, "bytes": target.stat().st_size}
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("source", "codex", "agy", "both"), default="source")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    version = json.loads((ROOT / "plugins/flight-atlas/plugin.json").read_text(encoding="utf-8"))["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid release version")
    files = public_files()
    args.output.mkdir(exist_ok=True, parents=True)
    for platform in ("codex", "agy") if args.platform == "both" else (args.platform,):
        build(package_files(files, platform), version, args.output, platform)


if __name__ == "__main__":
    main()
