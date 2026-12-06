"""Check pinned installed distributions without downloading or altering an environment."""
import argparse
from importlib import metadata
from pathlib import Path
import re
import sys

PIN = re.compile(r'^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+\-]+)$')


def missing_requirements(path):
    missing = []
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = PIN.fullmatch(line)
        if not match:
            raise ValueError(f'Unsupported requirement: {line}')
        name, required = match.groups()
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            installed = None
        if installed is None or installed.lower() != required.lower():
            missing.append((name, required, installed))
    return missing


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('requirements', type=Path)
    args = parser.parse_args(argv)
    try:
        missing = missing_requirements(args.requirements)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr, flush=True)
        return 2
    for name, required, installed in missing:
        print(f'{name}: need {required}; installed {installed or "missing"}', flush=True)
    return 1 if missing else 0


if __name__ == '__main__':
    raise SystemExit(main())
