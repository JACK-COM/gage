"""Known-positive mutants for walk-equivalence.sh --selfcheck: Gage builds with a deliberately wrong
removal walk. The gate must report each as differing from the real build or misdating a known
removal, never merely as crashing.
Usage: python3 mutants.py <mode> <gage src/gage dir> <gage args...>
  oldest      the removal walk streams oldest first, so every word dates to its OLDEST removal
  norenames   the removal walk runs without rename detection
The patch rebinds gagelib.repo._stream, which the walk calls through the module global. If the walk
moves to a module that imports _stream by name, the mutant becomes a no-op and the self-check fails
loudly ("mutant passed the gate")."""
from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

MODES = ("oldest", "norenames")
if len(sys.argv) < 3 or sys.argv[1] not in MODES:
    sys.exit(f"usage: mutants.py {{{'|'.join(MODES)}}} <gage src/gage dir> <gage args...>")
mode = sys.argv.pop(1)
sys.path.insert(0, sys.argv.pop(1))
from gagelib import repo  # noqa: E402

_stream = repo._stream


def mutated(root: Path, *args: str, **kw: Any) -> Iterator[str]:
    if args and args[0] == "log" and "-p" in args:
        if mode == "oldest":
            args = (args[0], "--reverse", *args[1:])
        else:
            args = tuple("--no-renames" if a == "-M" else a for a in args)
    return _stream(root, *args, **kw)


repo._stream = mutated
from gagelib.cli import main  # noqa: E402

sys.exit(main())
