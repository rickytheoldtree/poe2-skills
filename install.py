#!/usr/bin/env python3
"""Link or copy skills from this repository into local agent skill directories."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
SKILLS_ROOT = REPO_ROOT / "skills"

TARGETS: dict[str, Path] = {
    "antigravity": Path.home() / ".gemini" / "config" / "skills",
    "agents": Path.home() / ".agents" / "skills",
    "claude": Path.home() / ".claude" / "skills",
}


def discover_skills() -> list[Path]:
    if not SKILLS_ROOT.exists():
        return []
    return sorted(p for p in SKILLS_ROOT.iterdir() if p.is_dir() and (p / "SKILL.md").exists())


def install_skill(src: Path, dst_parent: Path, copy_mode: bool, force: bool) -> str:
    dst_parent.mkdir(parents=True, exist_ok=True)
    dst = dst_parent / src.name
    if dst.exists() or dst.is_symlink():
        if not force:
            return f"skip (exists): {dst}"
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        else:
            shutil.rmtree(dst)
    if copy_mode:
        shutil.copytree(src, dst)
        return f"copied: {src} -> {dst}"
    try:
        os.symlink(src, dst, target_is_directory=True)
        return f"linked: {dst} -> {src}"
    except OSError:
        shutil.copytree(src, dst)
        return f"copied (symlink fallback): {src} -> {dst}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install poe2-skills into agent skill directories.")
    parser.add_argument(
        "--target",
        action="append",
        choices=list(TARGETS.keys()),
        help="Target agent directory (repeatable). Defaults to antigravity + agents.",
    )
    parser.add_argument("--dest", help="Custom destination skills directory.")
    parser.add_argument("--copy", action="store_true", help="Copy files instead of symlinking.")
    parser.add_argument("--force", action="store_true", help="Replace existing destination entries.")
    args = parser.parse_args(argv)

    skills = discover_skills()
    if not skills:
        sys.stderr.write("No skills found under skills/.\n")
        return 1

    destinations = [Path(args.dest).expanduser()] if args.dest else [TARGETS[t] for t in (args.target or ["antigravity", "agents"])]
    for dst_dir in destinations:
        for skill in skills:
            print(install_skill(skill, dst_dir, copy_mode=args.copy, force=args.force))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
