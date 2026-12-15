"""`gage help review`: how an agent turns Gage's findings into a review. Shipped text, so
it follows the procedural register: one instruction per sentence, condition first."""

TEXT = """\
gage help review: how an agent turns Gage's findings into a review

Gage finds names a doc still uses after the code dropped them, and dates each
removal to a commit. It cannot read intent. A finding is a candidate; the
review below decides whether the doc is wrong. Report your proposals to
whoever asked for the review. Never file an issue, a pull request, or a
comment on a project you do not own.

1. Prove the run can see drift
   Before trusting a short or empty result, make one finding Gage must report.
   1. Pick a commit from this repository's history that removed or renamed a
      name its docs used at the time.
   2. In a scratch worktree at that commit's parent, apply the commit's code
      change only, leaving out every doc path:
      git diff C~1 C -- . ':!docs' ':!*.md' ':!*.mdx' ':!*.rst' | git apply --index
      If a Sphinx conf.py reads another suffix (Django's .txt), leave its
      directory out too.
   3. Run `gage check --staged` there. It must flag the doc lines that still
      use the removed name.
   If it flags nothing, the result you were about to trust is not evidence.
   Say what the run could not see; do not report it clean.

2. Run the audit
   gage audit --all --json --unknown --suspects > audit.json
   If the run says ast-grep is not installed, install it first. Without it,
   code comments go unread, and the names they cite stay live.
   On an unfamiliar repository, read `gage scope` first. It lists the docs a
   run leaves out and why, and the declared string catalogs and label markers.
   If the docs quote interface text and `gage scope` lists no catalog, say
   the labels went unchecked.

3. Sort before you judge
   Group findings by `commit`. One commit dating dozens of names is usually a
   trap, not dozens of drifts. Read that commit's subject and file list:
   - It edited a fixture or results file that embeds copies of docs: mark the
     file linguist-generated in .gitattributes, then rerun.
   - It moved code to another repository: the name may be live there. Check
     that repository before calling the doc wrong.
   - It deleted a changelog or release-notes tree: run
     `gage scope PATH --mark history` on that path, then rerun.
   - It deleted an old doc tree (LaTeX, Texinfo, SGML) or backups (.bak,
     .orig): Gage leaves these out already. Report the commit as a Gage bug.
   - It is a translation sync that dated an interface label: the catalog
     dropped the string then, and the interface may have changed earlier.
     Find the replacement label in the current interface strings.
   Fix the scope, rerun, then judge what remains.

4. Judge each remaining finding
   Open the doc line and the dating commit side by side. Decide one of three:
   real       The doc describes the current code in the present tense, and the
              thing it names is gone or renamed. Name the replacement if the
              commit shows one.
   arguable   The doc narrates past behaviour, or the name survives in a
              private or renamed form the reader could still find.
   noise      A placeholder (foo, your_func, app1, date2), an example name, a
              prefix pattern (PyMapping_), another system's API, or a marked
              word that names an element rather than quoting its label.
   A doc that already says the name was removed is not drift, even when the
   removal note sits on a nearby line. Cite the note.
   Internals docs, design notes, and contributor guides drift most. Tutorials
   and reference pages full of examples produce most of the noise.

5. Look past the names Gage lists
   Read each entry under `suspects`, newest change first. Open the doc line
   and the commit that changed the cited signature. Judge it real, arguable
   or noise, as in step 4. A change that only adds type hints is noise.
   Then, for each file a change touches, read its comments and docstrings.
   Ask whether each one still describes the code beneath it. Gage audits the
   backticked names in them and each docstring's parameter list; a comment
   can still go stale in what it says the code does.

6. Report
   For each real or arguable finding, give the doc and line, the stale name,
   the commit that removed it, and the corrected wording if the commit makes
   it clear. Give counts for noise by cause, so the next run can narrow its
   scope. State which control from step 1 passed."""

FOOTER = "Agents: `gage help review` turns these findings into a review."
