# State-change details

Parts of SKILL.md section 4 (The state-change set) needed only in some candidates: recording artifacts and work branches, the completion report, running `follow-ups` when a new `pr` artifact is recorded, and copying a worker's figures and explainer pages into the vault. Section numbers (`section N`, `6.x`) refer to [SKILL.md](../SKILL.md), which keeps a summary of each section under the same number and names the reference that holds its full text.

## Artifact descriptions, work branches, and the completion report (section 4)

Artifact descriptions: wherever SKILL.md or its references record artifacts (6.3 steps 5 to 7, 6.4), give every `art_add` / `art_replace_group` item a `desc`, one line in the note's language (section 1) saying what it is for the user, from the task and the verified report, e.g. `TASK-B2 に対応する Pull Request`, `w-0185 の調査レポート`. When the worker's verified report finished subtasks (`subtasks_done`), also give its `pr` artifact `st` = that subtask (a subtask without one shows its verified commit through `st_set`), the first one when it finished several, so the subtask line lists it. Rows written before 0.71.0 have no description; add one with `art_set {n, fields: {desc}}` only when the user asks.

Work branches: `## 成果物` lists only what the user reviews or reads: pull requests (`pr`), CI runs (`ci`), and documents (`file`, including HTML reports; `doc` for a document that has only a URL, such as a Claude Artifact on claude.ai; `explainer` for a worker's explainer page copied into the vault, below). A git worker's branch and its verified head are not artifacts; record them in the task's `branches` (`{ref: "<cwd>#<branch>", head, pushed}`, [state-schema.md](state-schema.md), Work branches), which feeds the push decision, `{commit}`, serial queues (6.15), and follow-ups (6.7). Never add a `branch` or `commit` row (`art_add` refuses them). Rows of those kinds in notes written before this change stay in the note and read as `branches` entries of the view; leave them alone.

Completion report: the completion ask (section 5) tells the user to check `## 完了報告`, so in the candidate in which a task's work finishes (`commit` would add the completion ask: every worker finished, no user action or subtask open, not `confirmed`; typically the verification of 6.3 step 6 or `approve_ok` of 6.11), add `report_set` to its note's ops; `commit` fails with `the work of T-xxxx is finished: add report_set` otherwise. Write it in the note's language (section 1) from the request, the verified reports, and your own observations, as a list:
- each thing the request (and its done criteria, if any) asked for, and the observed fact that shows it is met: a verified commit or branch, a PR and its state, CI or tests and their result, a file or page checked, a manager's approval (R-NNNN);
- the subtasks finished, and by which worker;
- what was not done or is left to the user, and caveats (not pushed, a draft not posted, a check that could not be made), or that nothing is left.
Write only what you verified; a worker's claim you did not check is labeled as the worker's report. When the work finishes again after a follow-up, `report_set` replaces the report with one covering the whole task.

## Follow-ups (section 4 step 6)

In every candidate that records a newly verified `pr` artifact (6.3 step 6, 6.3 step 7 "Verification", and 6.4 for an external archive or a missing worker that reappeared), run this once, after all Edits and right before step 3 of section 4:

```bash
python3 "<dir>/.supervisor/state_tool.py" follow-ups --state "<dir>/state.json" --candidate "<dir>/state.next.json" --notes "<dir>/state.next.notes.json"
```

With `--notes` the follow-up user actions are added to the ops file as `ua_add` ops (the file is rewritten with the user action ids and artifact numbers filled), and new `pr` rows are found in the notes with the ops applied.

- It adds a follow-up user action for each `## Follow-ups` rule to each `pr` url that the candidate has and `state.json` does not, and prints the added actions as JSON. Already recorded PRs never get one again, so a completed follow-up does not come back.
- Pass `--closed <url>` (repeatable) only for urls whose `pr.state` the observer of that same verification (`verify-git` or `repo-side`, the "Merged PR" path of 6.3 step 5) reported as `MERGED` or `CLOSED`; `pr_closed` rules are skipped for them. Never launch an extra observer just to decide `--closed`. Omit it otherwise.
- When a candidate replaces a `pr` artifact, remove the follow-up user actions of the old url in the same candidate; `commit` rejects a follow-up whose url is not a `pr` artifact of its task.
- If you edit the candidate afterwards, read the file again first: the command rewrote it.
- **Exit 1 is not a failure of the state-change set** (step 5 does not apply): the candidate is unchanged. Tell the user the `error:` lines once and commit the candidate as it is.
- To add a missed follow-up by hand (only when the user asks), run `follow-ups --candidate "<dir>/state.next.json" --notes "<dir>/state.next.notes.json" --task T-xxxx --url <pr-url>` instead. It does not compare with `state.json`, so it also re-adds a follow-up the user already finished.

## Figures and explainer pages (section 4)

Figures: a worker may report images in `figures` (absolute paths in its figures folder `<dir>/.supervisor/figures/<worker id>/`, which `launch-plan` creates and passes with `--add-dir`, 6.2 step 4; [worker-prompt.md](worker-prompt.md)), with any status. When you record that report, copy them into the vault and embed them in the text you write for it, in the same candidate:

```bash
python3 "<dir>/.supervisor/state_tool.py" attach --state "<dir>/state.json" --uid "<task uid>" --worker w-0004 --file "<dir>/.supervisor/figures/w-0004/flow.svg"
```

- Workers are told to report only SVG converted from text (Mermaid, Graphviz, D2, ...; [worker-prompt.md](worker-prompt.md)) to keep the vault small; `attach` still accepts the other formats, so a worker's raster image is not refused, but tell that worker to send SVG next time.
- It copies each `--file` (repeatable; an image Obsidian embeds: `avif`, `bmp`, `gif`, `jpeg`, `jpg`, `png`, `svg`, `webp`) into `<vault>/<attachments>/<uid>/`, where `<attachments>` is the **Figures** folder the plugin's settings give for this `root` (`attachments` of `<vault>/.obsidian/plugins/session-supervisor/data.json`), else `attachments` of `## Locations`, else `_attachments/supervisor`, and prints `[{file, status, path, embed}]`. `status` is `created`, or `exists` when the same file is already there; a file of the same name with other content keeps its place and the copy gets `-2`, `-3`, ..., so earlier embeds still show what they showed. A file outside the figures folder of `--worker` (after resolving symlinks, so a link pointing out of it is refused too), one that is missing, is not such an image, or has a name a wiki link cannot hold (`[ ] | # ^ < > % \ :`, a leading `.`), or a uid with no note, makes it print `error:` lines and copy nothing.
- Put each `embed` (`![[<path>]]`) on its own line in the text that tells what the figure is about, with one line of explanation: the `log` of the report, the guidance body of a `needs_input` report (6.3 step 4), `report_set` when the work finishes, or an agent reply (`ua_answer`). A figure about the project as a whole goes into the project note's `log` or `kn_set`, attached with the project note's uid. Never write an embed into `## 成果物`; the image is not an artifact.
- A figure whose file is gone or rejected is not a failure of the report: `log` what `attach` said and go on.

Explainer pages: for an investigation result or a proposal of more than a dozen lines or so, a worker writes one self-contained HTML page (inline CSS and SVG, no JavaScript, no external resources) in the same figures folder and reports it in `explainers` (absolute paths), with any status; shorter results, or ones a bullet list conveys well enough, stay in the report as before. Copy each with the same `attach` command (`--file <dir>/.supervisor/figures/w-0004/report.html`; `.html` files and images may be mixed in one call).

- A `.html` file goes into `<vault>/<explainers>/<uid>/`, where `explainers` is the folder the user set for this root in the plugin's settings (**Settings → Session Supervisor → Explainers**, saved as `explainers` in `<vault>/.obsidian/plugins/session-supervisor/data.json`), or into `<vault>/<attachments>/<uid>/` when it is unset. Its result has `link` (`[[<path>]]`) in place of `embed`; the same name rules apply, and an invalid folder in the plugin's settings makes it print `error:` lines and copy nothing.
- Put each `link` on its own line with one line saying what the page explains, in the same texts as figures (`log`, the guidance body, `report_set`, `ua_answer`), next to a short summary of its conclusion, so that the note still reads without opening it. The plugin opens the link in Obsidian, in a sandboxed view that runs no scripts and loads nothing from outside.
- Record each page as an artifact of the task in the same candidate, whatever the report's status and without waiting for a project manager's review, so that it stays easy to reach after the action or log that links it is done: `art_add {items: [{kind: explainer, path: "<path attach printed>", label: "<title of the page>", desc: "<what it explains, and the worker>"}]}`, one op (its own group) per page. `path` may be a `.html` or a `.md` page. The row shows `[[<path>|<label>]]`, and the note info view opens it. Skip a page whose `path` the task already has in a row (`attach` said `exists`). When the page is a new version of one already recorded (the copy got `-2`, ...), update that row with `art_set {n, fields: {path, label, desc}}` instead of adding one; the texts that linked the earlier version still open it.
- An `explainer` row is not a delivery: it never stands for the `file` or `doc` a `files` worker must leave, and a No result that came with a page stays a No result.
