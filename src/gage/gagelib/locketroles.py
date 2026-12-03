"""The seam to Locket, a Panoply piece that keeps a memory store's surfaces. A store's
ledgers grow by appending dated entries, so they narrate what the code once was, like a
changelog; files outside its corpus (archives, host state, excluded drafts) are not docs
about the code at all. Locket owns that answer, so Gage asks `locket roles --json` and never
reads `locket.json` itself: a copy of Locket's defaults here would fork the day they change.

Asked only where the root holds a `locket.json` and `locket` is on PATH. Any failure leaves
the built-in rules in force, with a note."""
from __future__ import annotations

import json
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

TIMEOUT = 30  # seconds; a store's walk is bounded by Locket itself
_NO_ANSWER = "`locket roles` gave no answer (Locket 0.16 or later has it), so this store's ledgers read as docs"


@lru_cache(maxsize=None)
def roles(root: Path) -> tuple[dict[str, str] | None, str]:
    """({doc path relative to `root`: role}, note). None when no Locket store is here or
    Locket could not answer, and the note says which, empty when nothing needs saying."""
    if not (root / "locket.json").is_file():
        return None, ""
    exe = shutil.which("locket")
    if exe is None:
        return None, "this is a Locket store, but `locket` is not on PATH, so its ledgers read as docs"
    try:
        out = subprocess.run([exe, "roles", str(root), "--json"], capture_output=True, text=True,
                             timeout=TIMEOUT, check=True).stdout
        got = json.loads(out)
        top, files, skipped = Path(got["root"]).resolve(), dict(got["files"]), list(got.get("skipped", []))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None, _NO_ANSWER
    if got.get("trusted") is False:
        return None, "this store's locket.json is not trusted (`locket trust` it), so its ledgers read as docs"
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
