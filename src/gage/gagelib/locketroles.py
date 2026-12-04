"""The seam to Locket, a Panoply piece that keeps a memory store's surfaces. A store's
ledgers grow by appending dated entries, so they narrate what the code once was, like a
changelog; files outside its corpus (archives, host state, excluded drafts) are not docs
about the code at all. Locket owns that answer, so Gage asks `locket roles --json` and never
reads `locket.json` itself: a copy of Locket's defaults here would fork the day they change.

Asked only where the work tree's root holds a `locket.json` and `locket` is on PATH; Locket
answers for the work tree, so a run at a commit uses its ledgers only. Any failure leaves the
built-in rules in force, with a note."""
from __future__ import annotations

import json
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from . import repo

TIMEOUT = 30  # seconds; a store's walk is bounded by Locket itself
VERSION = 1   # the `roles --json` shape this module reads
_FALLBACK = "so this store's ledgers read as docs"


@lru_cache(maxsize=None)  # one answer per root for the process: a run asks several times
def roles(root: Path) -> tuple[dict[str, str] | None, str]:
    """({doc path relative to `root`: role}, note). None when no Locket store is here or
    Locket could not answer, and the note says which, empty when nothing needs saying."""
    if not (root / "locket.json").is_file():
        return None, ""
    exe = shutil.which("locket")
    if exe is None:
        return None, f"this is a Locket store, but `locket` is not on PATH, {_FALLBACK}"
    try:
        # Scrubbed like a git call, so a hook's index variables never reach Locket.
        run = subprocess.run([exe, "roles", str(root), "--json"], capture_output=True, text=True, cwd=root,
                             env=repo.clean_env(root), stdin=subprocess.DEVNULL, timeout=TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"`locket roles` did not run ({e.__class__.__name__}), {_FALLBACK}"
    if run.returncode != 0:
        if "unknown command 'roles'" in run.stderr or "invalid choice: 'roles'" in run.stderr:
            return None, f"this Locket has no `roles` (0.16 or later has it), {_FALLBACK}"
        last = (run.stderr.strip().splitlines() or [f"exit {run.returncode}"])[-1]
        return None, f"`locket roles` failed ({last[:120]}), {_FALLBACK}"
    try:
        got = json.loads(run.stdout)
        if got.get("version") != VERSION:
            return None, f"`locket roles` answered in a shape this Gage does not read, {_FALLBACK}"
        top, files, skipped = Path(got["root"]).resolve(), dict(got["files"]), list(got.get("skipped", []))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, f"`locket roles` gave unreadable JSON, {_FALLBACK}"
    if got.get("complete") is False:
        return None, f"Locket's walk of this store stopped at its size limit before naming every file, {_FALLBACK}"
    if got.get("trusted") is False:
        return None, f"this store's locket.json is not trusted (`locket trust` it), {_FALLBACK}"
    # A file the walk passes over (a link, an oversize file) is still a doc, so it reads as one.
    files.update({str(p): "durable" for p in skipped})
    # Locket answers for the whole store, which can sit above `root` when `root` joined it;
    # a joined store's own files come keyed by absolute path, which `top /` leaves as is.
    here, out_roles = root.resolve(), {}
    for key, role in files.items():
        try:
            out_roles[(top / str(key)).relative_to(here).as_posix()] = str(role)
        except ValueError:
            continue
    return out_roles, ""
