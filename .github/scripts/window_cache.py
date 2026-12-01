"""Keep the NISAR window cache (data/lakes) between rebuilds in a GitHub release, one tar file per lake.

  pack    --cache C --out D             (rebuild job, after lakes-cache-shrink) write D/<lake>.tar for every lake
                                        folder of C that holds a window
  unpack  --from D --cache C            (rebuild job, before lakes-fetch) extract each D/<lake>.tar into C
  publish --from D --release TAG        (keep-cache job, write token, no Earthdata) upload D/*.tar to the release TAG
                                        of $GITHUB_REPOSITORY (created on first use), then delete the lake files the
                                        release still holds that D no longer has

Why a release and not the Actions cache: GitHub deletes a cache that has not been used for 7 days, and the weekly
refresh can start more than 7 days after the last one (scheduled runs start late). A release file never expires.
One file per lake keeps every file far below the 2 GiB limit as the passes pile up, and a lake whose file is lost or
broken is only fetched again in full (lakes-fetch never holds back a published lake).

`unpack` never fails the run: a missing, broken or unsafe file is skipped with a note, and that lake starts from an
empty cache. A file is unsafe when any entry is not a plain file or folder inside its own lake's folder.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

LAKE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
HALF_WRITTEN = (".part", ".tmp.npz")  # left by a fetch that was killed; never kept
NOTES = ("The NISAR window cache the weekly refresh reads, one file per lake, kept by the workflows. "
         "Not a release of SARtale.")


def pack(cache: Path, out: Path) -> list[str]:
    """Write out/<lake>.tar for every lake folder of `cache` that holds a window; returns the lake ids packed."""
    cache, out = Path(cache), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    packed = []
    for d in sorted(p for p in cache.iterdir() if p.is_dir()) if cache.is_dir() else []:
        if not LAKE_ID.match(d.name) or not any(d.glob("*.npz")):
            continue
        with tarfile.open(out / f"{d.name}.tar", "w") as tar:  # the windows are compressed .npz already
            for f in sorted(d.rglob("*")):
                if f.is_file() and not f.is_symlink() and not f.name.endswith(HALF_WRITTEN):
                    tar.add(f, arcname=f.relative_to(cache).as_posix(), recursive=False)
        packed.append(d.name)
    mb = sum(p.stat().st_size for p in out.glob("*.tar")) / 1e6
    print(f"packed {len(packed)} lakes, {mb:.1f} MB")
    return packed


def _safe(tar: tarfile.TarFile, lake: str) -> bool:
    for m in tar.getmembers():
        parts = m.name.split("/")
        if not (m.isfile() or m.isdir()) or m.name.startswith("/") or ".." in parts or parts[0] != lake:
            return False
    return True


def unpack(src: Path, cache: Path) -> list[str]:
    """Extract every src/<lake>.tar into `cache`; returns the lake ids restored. Skips (with a note) what is unsafe."""
    import shutil

    src, cache = Path(src), Path(cache)
    restored = []
    for f in sorted(src.glob("*.tar")) if src.is_dir() else []:
        lake = f.stem
        try:
            if not LAKE_ID.match(lake):
                raise ValueError("not a lake id")
            with tarfile.open(f, "r:") as tar:
                if not _safe(tar, lake):
                    raise ValueError("an entry outside its lake folder, or not a plain file")
                cache.mkdir(parents=True, exist_ok=True)
                tar.extractall(cache, filter="data")
            restored.append(lake)
        except (OSError, tarfile.TarError, ValueError) as e:
            if LAKE_ID.match(lake):
                shutil.rmtree(cache / lake, ignore_errors=True)  # nothing half-restored: the lake is fetched in full
            print(f"skipped {f.name}: {type(e).__name__}: {e}")
    print(f"restored {len(restored)} lakes from the window cache")
    return restored


def _gh(args: list[str]) -> tuple[int, str]:
    p = subprocess.run(["gh", *args], capture_output=True, text=True)
    if p.returncode:
        sys.stderr.write(p.stderr)
    return p.returncode, p.stdout


def publish(src: Path, release: str, run=_gh) -> None:
    """Upload src/*.tar to `release` (created as a pre-release on main if missing), then delete the release's lake
    files that src no longer has. Exits 1 when gh fails; an empty src is refused (it would delete every lake)."""
    repo = os.environ["GITHUB_REPOSITORY"]
    files = sorted(Path(src).glob("*.tar"))
    if not files:
        print("::error::no lake files to keep")
        sys.exit(1)

    def gh(*args):
        code, out = run([*args, "--repo", repo])
        if code:
            print(f"::error::gh {' '.join(args[:2])} failed")
            sys.exit(1)
        return out

    code, out = run(["release", "view", release, "--json", "assets", "--repo", repo])
    if code:  # no release yet
        gh("release", "create", release, "--target", "main", "--prerelease", "--title", "NISAR window cache",
           "--notes", NOTES)
        kept = []
    else:
        kept = [a["name"] for a in json.loads(out)["assets"]]
    gh("release", "upload", release, *[str(f) for f in files], "--clobber")
    names = {f.name for f in files}
    for name in kept:
        if name.endswith(".tar") and name not in names:
            gh("release", "delete-asset", release, name, "--yes")
    print(f"kept {len(files)} lakes in the {release} release")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="window_cache")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack")
    p.add_argument("--cache", required=True)
    p.add_argument("--out", required=True)
    u = sub.add_parser("unpack")
    u.add_argument("--from", dest="src", required=True)
    u.add_argument("--cache", required=True)
    k = sub.add_parser("publish")
    k.add_argument("--from", dest="src", required=True)
    k.add_argument("--release", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "pack":
        pack(Path(a.cache), Path(a.out))
    elif a.cmd == "unpack":
        unpack(Path(a.src), Path(a.cache))
    else:
        publish(Path(a.src), a.release)


if __name__ == "__main__":
    main()
