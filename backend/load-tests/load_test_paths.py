"""Keep generated benchmark evidence separate from executable test tools."""

import os
from pathlib import Path


RESULTS = Path(__file__).resolve().parent / 'results'
# Host runners and Docker mounts share one installation, normally beside the repository.
JMETER_HOME = Path(
    os.getenv('JMETER_HOME') or Path(__file__).resolve().parents[3] / 'apache-jmeter-5.6.3'
).expanduser().resolve()


def new_result_directory(name):
    """Create a private run directory and refuse to overwrite an existing run."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    directory = RESULTS / name
    directory.mkdir(mode=0o700)
    return directory


def resolve_result_directory(value):
    """Locate explicit paths, run names and paths retained in pre-migration logs."""
    directory = Path(value)
    if directory.is_dir():
        return directory.resolve()
    # Archived logs retain the old checkout path; run names survive directory moves.
    archived = RESULTS / directory.name
    if archived.is_dir():
        return archived
    raise FileNotFoundError(f'Load-test result directory not found: {value}')
