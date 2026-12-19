# How `coach sync-activities` works

This describes how the sync decides what to fetch, what to re-render and which attachments it owns.
The code follows this design.

```
coach sync-activities (--days N | --start YYYY-MM-DD [--end YYYY-MM-DD])
                      [--pull-garmin [--force-pull]] [--force-render]
```

A run has up to two steps over the requested date range:

1. **Pull** (only with `--pull-garmin`): bring Garmin's data into Trilium.
2. **Render** (always): re-render the day and activity notes whose inputs have changed.

| Flag | Effect |
|---|---|
| `--pull-garmin` | Run the pull step. Without it, nothing at all is sent to Garmin (not even a token request). |
| `--force-pull` | In the pull step, re-download every activity file and rewrite any stored summary that differs from Garmin's. Only valid with a pull flag (`--pull-garmin`, or future `--pull-X` flags). |
| `--force-render` | Treat every render stamp as invalid: re-render every note in the range. |

## Labels

| Label | On | Value | Set by |
|---|---|---|---|
| `#garminSummaryFile` | day, activity | attachment ID of Garmin's summary (`garmin-daily.json` / `garmin-activity.json`), stored exactly as received | pull |
| `#garminSummaryHash` | day, activity | hash of Garmin's summary | pull |
| `#fitActivityFile` | activity | attachment ID of the original activity file (FIT, TCX or GPX) as downloaded | pull |
| `#fitActivityTypes` | activity | the activity type and its parent types, most specific first (`trail_running,running`; Garmin's root type `all` is left out). The only type label; templates are matched on it | pull |
| `#fitAnalysisFile` | activity | attachment ID of `coach-analysis.json` (what the sync derives from the activity file) | render |
| `#fitSplitsFile` | activity | attachment ID of Garmin Connect's "Download Splits to CSV" export (corrected sets) | the user / the upload widget |
| `#fitName` | activity | the Garmin activity name last written as the title | render |
| `#fitRenderStamp` | day, activity | hash of everything the rendered note depends on (below) | render |
| `#fitCorrectSetsWidget` | template (inherited) | shows the upload widget on notes using that template | the user |

The file labels are the record of which attachments belong to the sync. Anything else attached to a
note is the user's and is never read, changed or deleted.

`#fitActivityTypes` exists so the render step can choose an activity's template without asking
Garmin anything; it's refreshed on every pull. It's built from the activity's own type and parent
type IDs (in Garmin's summary). A parent is named by another activity of that type in the same pull,
or by the table of Garmin's top-level categories in `coach/garmin.py`; a parent ID found in neither is
reported in a warning so it can be added there.

## Step 1: Pull (`--pull-garmin`)

1. Get an API token and download Garmin's data for the range in bulk: the activity list (100
   activities per request), the daily summaries
   (`/usersummary-service/v2/dailysummaries`, 3 months per request: whole years got 500s), range
   requests in 4-week chunks for sleep, HRV, weight and VO₂ max, and fitness age for the last 7 days only.
2. Find the existing day and activity notes in the range: one search per month window, matched by
   `#fitDay` and `#garminActivityId`. An activity not found there (e.g. its `#startDate` was edited)
   gets one exact lookup by `#garminActivityId` before it's created. If two notes share a key, the
   oldest is used and the others are reported as duplicates.
3. For each day with data or with an activity, and for each activity:
   - **No note yet**: create it with its template's Notes section, creating its year and month
     folders if needed (looked up at insertion time). Attach the summary and set
     `#garminSummaryFile` and `#garminSummaryHash`. For an activity, also set `#garminActivityId`,
     `#startDate` (so the render step finds it) and `#fitActivityTypes`, and download its original
     file and set `#fitActivityFile`.
   - **Note exists**: hash the new summary. If it differs from `#garminSummaryHash`, update the
     summary attachment (in place) and `#garminSummaryHash`; the new hash invalidates the render
     stamp by itself. Update `#fitActivityTypes` if it changed. With `--force-pull`, also rewrite the
     summary attachment if its stored contents differ from Garmin's, even when the hash matches.
   - **Activity file**: downloaded only when the note has no usable `#fitActivityFile`, or with
     `--force-pull` (then replaced in place if the file differs, which keeps its ID, so clear the
     stamp in that case). A summary change alone doesn't re-download it, since renames and
     description edits don't change the file. Activities with no file on Garmin (e.g. manual
     entries) retry the download on each pull of their range (one request each).
4. If Garmin fails for part of the range, existing notes for the affected days are left as they are.

Attaching comes before setting the label. If a run is interrupted in between, the attachment is
unreferenced and Trilium erases it later (`eraseUnusedAttachmentsAfterSeconds`).

## Step 2: Render (always)

For every day and activity note in the range, found with one search per month window (including
notes just created in step 1):

1. Work out the template the note should use (`#fitTemplateFor`: `day`, the activity type or one of
   its parents from `#fitActivityTypes`, or `default`; none means no template).
2. Compute the correct stamp:

   ```
   fitRenderStamp = hash(RENDER_VERSION, template note ID,
                         #garminSummaryHash, #fitActivityFile, #fitAnalysisFile, #fitSplitsFile)
   ```

   `RENDER_VERSION` is bumped by any code change that affects rendering, including the file parser
   and the analysis. All inputs are label values the search already returned, so checking a note
   costs no requests.
3. If `#fitRenderStamp` is missing, differs from the correct value, or `--force-render` is given,
   queue the note for re-render. Otherwise leave it untouched.

### Re-rendering a note

1. **Ownership.** For each file label, check that the attachment exists and belongs to this note.
   - If it belongs to another note (e.g. this note is a copy of it), copy the attachment to this
     note and update the label to the copy's ID.
   - If the summary is missing, the note can't be rendered: report it (a pull recreates it).
   - If the activity file is missing, remove `#fitActivityFile`, render without file analysis and
     report it (the next pull downloads it again).
   - If the splits file is missing, remove `#fitSplitsFile` and report it.
2. **Analysis** (activities). Analyse the activity file and write `coach-analysis.json`: in place if
   `#fitAnalysisFile` already points at it, otherwise as a new attachment, setting the label. It's
   generated here, not in the pull, so a `RENDER_VERSION` bump also refreshes it. Without an
   analysable file, `#fitAnalysisFile` is removed.
3. **Body.** Generate the summary, tables and so on from Garmin's summary and the analysis:
   - **Corrected sets**: if `#fitSplitsFile` is set, a table rendered verbatim from the CSV (its own
     columns and values, no conversion), shown instead of the watch's detected sets.
   - **Files**: a table of the sync's attachments (Garmin Summary, Activity File, Corrected Sets,
     Analysis). Every owned attachment must be linked from the note, or Trilium erases it.
   - **Notes**: everything from the note's "Notes" heading on is carried over unchanged. A new note
     gets its template's Notes section. If an existing note has no Notes heading, its content isn't
     changed (and a warning says its attachments may be erased).
4. **Labels.** Write the labels derived from the data (`#fitDistanceKm`, `#startDate`,
   `#geolocation`, ...) and the template relation. Which of Garmin's activity properties become
   labels, and under which names, is an explicit list in `coach/trilium/content.py` (each property is
   either turned into a label, used another way, or ignored); a property not on the list is ignored
   and reported in one warning for the run. These are outputs only and aren't checked for
   invalidation, so hand edits (to labels or the body) stay until the note is next re-rendered.
5. **Title.** Set the title to Garmin's activity name unless the user renamed the note: if the
   current title differs from `#fitName`, it's the user's and is kept. `#fitName` is set to Garmin's
   name either way.
6. **Stamp.** Set `#fitRenderStamp` to the correct value, computed from the final file IDs.

Only actual differences are written (content, labels, attachments), so Trilium doesn't pile up note
revisions.

## Forcing a re-render

- `--force-render`: re-render every note in the range.
- One note: delete its `#fitRenderStamp`, or point a file label at a new attachment.
- Editing an attachment's contents in place isn't detected on its own: clear the stamp afterwards.

## Corrected sets and the upload widget

Garmin's watch guesses each strength exercise; corrections made later in Garmin Connect aren't
available through the Personal API, but the website's "Download Splits to CSV" has them. Any
activity type can use this.

The widget (`trilium/strength-sets-widget.jsx`) appears on notes with `#fitCorrectSetsWidget`
(usually inherited from a template). It doesn't check the activity type or the file's contents.
Uploading a file:

1. replaces the contents of the attachment `#fitSplitsFile` points at, if there is one on this note;
   otherwise attaches it and sets `#fitSplitsFile`;
2. deletes `#fitRenderStamp`, so the next sync re-renders the note.

The coach reads the same CSV verbatim and is told so: weights are in whatever units Garmin wrote
(`88.5 kg`, `195 lbs`), the one exception to the notes being metric.

## What each run costs

| Run | Garmin requests | Trilium requests for an unchanged note |
|---|---|---|
| render only | none | none (the month-window search returns its labels) |
| `--pull-garmin` | token, bulk lists (about 65 requests for a year), one file per activity without one | none beyond the bulk search |
| `--pull-garmin --force-pull` | as above, plus every activity file | reads each stored summary and activity file to compare |
| `--force-render` | as for the pull flags given | every note is re-rendered |
