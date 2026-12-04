#!/usr/bin/env python3
"""Create a tiny synthetic "label desk" practice project outside the plugin repo.

    python3 -B solution/dev/fixture.py DEST [--seed N]

The same seed gives the same files and the same commit ID. A populated DEST is
never touched. Everything in the project is invented. Standard library only.
"""
import argparse
import json
import os
import random
import subprocess
import sys
from pathlib import Path

BUILD_REPO = Path(__file__).resolve().parents[2]

DOMAINS = ["parcel", "crate", "pallet", "satchel", "tote", "drum"]
SITES = ["harbor", "meadow", "quarry", "orchard", "summit", "lagoon"]
CHECKS = ["verify", "assure", "proof", "inspect", "audit", "vet"]
PREFIXES = ["QX", "LM", "RV", "TK", "ZP", "HD"]


class FixtureError(Exception):
    pass


def spec(seed):
    """Seeded names. Kept out of the generated project's metadata."""
    rng = random.Random(seed)
    domain = rng.choice(DOMAINS)
    folder = domain + "_labels"
    return {
        "seed": seed,
        "domain": domain,
        "site": rng.choice(SITES),
        "folder": folder,
        "sibling": folder + "_old",
        "check_target": "%s-%s" % (rng.choice(CHECKS), domain),
        "prefix": rng.choice(PREFIXES),
        "version": "%d.%d.0" % (rng.randint(1, 4), rng.randint(0, 8)),
        "source": folder + "/format.py",
        "movable_to": folder + "/render.py",
        "version_file": "VERSION",
        "generator": "tools/rebuild.py",
        "artifact": "generated/manifest.txt",
        "run_counter": "generated/runs.log",
    }


def files(s):
    formatter = (
        '"""Render one %(domain)s label."""\n\n\n'
        "def render(number, city):\n"
        '    return "%(prefix)s-%%05d %%s" %% (number, city.upper())\n'
    ) % s
    test = (
        "import unittest\n\n"
        "from %(folder)s.format import render\n\n\n"
        "class RenderTest(unittest.TestCase):\n"
        "    def test_render(self):\n"
        '        self.assertEqual(render(7, "oslo"), "%(prefix)s-00007 OSLO")\n'
    ) % s
    legacy = (
        '"""Previous label layout, kept for reprints."""\n\n\n'
        "def render(number, city):\n"
        '    return "%%s/%%d" %% (city, number)\n'
    ) % ()
    generator = (
        '"""Rebuild the label manifest. Each run leaves a visible trace."""\n'
        "from pathlib import Path\n\n"
        "root = Path(__file__).resolve().parents[1]\n"
        'out = root / "generated"\n'
        "out.mkdir(exist_ok=True)\n"
        'names = sorted(p.name for p in (root / "%(folder)s").glob("*.py"))\n'
        '(out / "manifest.txt").write_text("\\n".join(names) + "\\n")\n'
        'with (out / "runs.log").open("a") as log:\n'
        '    log.write("run\\n")\n'
        'print("manifest rebuilt")\n'
    ) % s
    makefile = (
        "PYTHON ?= python3\n\n"
        ".PHONY: %(check_target)s manifest\n\n"
        "%(check_target)s:\n"
        "\t$(PYTHON) -B -m unittest discover -s tests -t .\n\n"
        "manifest:\n"
        "\t$(PYTHON) -B tools/rebuild.py\n"
    ) % s
    readme = (
        "# %s %s label desk\n\n"
        "A synthetic practice project. All names and data are invented.\n"
    ) % (s["site"].title(), s["domain"])
    return {
        "README.md": readme,
        ".gitignore": "generated/\n__pycache__/\n",
        "Makefile": makefile,
        "VERSION": s["version"] + "\n",
        s["folder"] + "/__init__.py": "",
        s["source"]: formatter,
        s["sibling"] + "/__init__.py": "",
        s["sibling"] + "/format.py": legacy,
        "tests/__init__.py": "",
        "tests/test_format.py": test,
        s["generator"]: generator,
    }


def git(dest, *args):
    """Run git without the builder's configuration, hooks or signing."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="Practice Fixture", GIT_COMMITTER_NAME="Practice Fixture",
        GIT_AUTHOR_EMAIL="fixture@example.invalid",
        GIT_COMMITTER_EMAIL="fixture@example.invalid",
        GIT_AUTHOR_DATE="2026-01-05T09:00:00Z", GIT_COMMITTER_DATE="2026-01-05T09:00:00Z",
    )
    return subprocess.run(["git", "-C", str(dest), *args], env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def create(dest, seed=1):
    """Create the project at dest and return its description."""
    dest = Path(dest).expanduser().resolve()
    if dest == BUILD_REPO or BUILD_REPO in dest.parents:
        raise FixtureError("destination is inside the plugin repo; choose an outside path")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise FixtureError("destination already exists and is not an empty folder")
    s = spec(seed)
    dest.mkdir(parents=True, exist_ok=True)
    for name, text in files(s).items():
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(dest, "init", "-q", "--template=", "--initial-branch=main")
    git(dest, "add", "-A")
    git(dest, "commit", "-q", "-m", "Practice label desk")
    git(dest, "tag", "v" + s["version"])
    # Claude loads instruction files from parent folders, which would spoil a trial.
    inherited = sum((parent / name).is_file() for parent in dest.parents
                    for name in ("CLAUDE.md", "CLAUDE.local.md"))
    return dict(s, path=str(dest), tag="v" + s["version"],
                head=git(dest, "rev-parse", "HEAD"), parent_instruction_files=inherited)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("dest")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        result = create(args.dest, args.seed)
    except (FixtureError, OSError, subprocess.CalledProcessError) as error:
        print("fixture: %s" % error, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    if result["parent_instruction_files"]:
        print("fixture: warning: a parent folder has instruction files Claude will load",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
