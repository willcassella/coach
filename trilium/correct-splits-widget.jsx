/*
 * Corrected splits upload widget for coach (Preact, Trilium v0.101+). See docs/sync-process.md.
 *
 * Install: Insert child note → Code → Widget (or a Code note with language JSX and a #widget label),
 * paste this in, and reload Trilium.
 *
 * It appears on notes with the #fitCorrectSplitsWidget label (usually set on a template, so the notes
 * using it inherit the label). Drop the file from Garmin Connect's "Download Splits to CSV" on it, or
 * click "Upload CSV…". It then:
 *   - replaces the contents of the attachment #fitSplitsFile points at, if it's on this note;
 *     otherwise attaches the file and sets #fitSplitsFile;
 *   - deletes #fitRenderStamp, so the next sync re-renders the note.
 * "Remove" (after a confirmation) deletes the current file, #fitSplitsFile and #fitRenderStamp, so the
 * next sync goes back to the watch's sets.
 * The only check: a file named like Garmin's export (activity_<id>.csv) whose ID isn't this note's
 * #garminActivityId asks for confirmation first. The sync shows the file verbatim under "Corrected Splits".
 */
import { defineWidget, useNoteContext, useEffect, useState } from "trilium:preact";
import { runOnBackend, showMessage, showError } from "trilium:api";

// --- backend -----------------------------------------------------------------------------------
// runOnBackend sends just these functions' source to Trilium's server and runs them there (where
// `api` is the backend script API), so they can't use anything else from this file.

function backendCurrent(noteId) {
    const note = api.getNote(noteId);
    const id = note.getLabelValue("fitSplitsFile");
    const att = id && note.getAttachments().find(a => a.attachmentId === id);
    return att ? att.title : null;
}

function backendSave(noteId, fileName, content) {
    const note = api.getNote(noteId);
    const id = note.getLabelValue("fitSplitsFile");
    const att = id && note.getAttachments().find(a => a.attachmentId === id);
    if (att) {
        att.title = fileName;
        att.save();
        att.setContent(content);
    } else {
        const created = note.saveAttachment({ role: "file", mime: "text/csv", title: fileName, content });
        note.setLabel("fitSplitsFile", created.attachmentId);
    }
    note.removeLabel("fitRenderStamp");
    return !!att;
}

function backendRemove(noteId) {
    const note = api.getNote(noteId);
    const id = note.getLabelValue("fitSplitsFile");
    const att = id && note.getAttachments().find(a => a.attachmentId === id);
    if (att) {
        att.markAsDeleted();
    }
    note.removeLabel("fitSplitsFile");
    note.removeLabel("fitRenderStamp");
    return att ? att.title : null;
}

// --- widget ------------------------------------------------------------------------------------

/** The activity ID in Garmin's export name ("activity_123123123.csv", or "activity_123123123 (1).csv"
 *  when the browser renamed a repeat download), or null for other names. */
function exportId(fileName) {
    const m = /^activity_(\d+)(?: \(\d+\))?\.csv$/i.exec(fileName.trim());
    return m ? m[1] : null;
}

function SplitsUploader({ note }) {
    const [current, setCurrent] = useState(undefined);   // undefined: loading; null: none
    const [dragging, setDragging] = useState(false);
    const [busy, setBusy] = useState(false);
    const [version, setVersion] = useState(0);            // bumped after an upload to reload
    const [pending, setPending] = useState(null);         // { file, fileId }: awaiting confirmation
    const [confirmRemove, setConfirmRemove] = useState(false);
    const activityId = note.getLabelValue("garminActivityId");

    useEffect(() => {
        let cancelled = false;
        setCurrent(undefined);
        runOnBackend(backendCurrent, [note.noteId]).then(title => { if (!cancelled) setCurrent(title); });
        return () => { cancelled = true; };
    }, [note.noteId, version]);

    function upload(file) {
        if (!file || busy) return;
        const fileId = exportId(file.name);
        if (fileId && activityId && fileId !== activityId) {
            setPending({ file, fileId });  // looks like another activity's export: ask first
            return;
        }
        save(file);
    }

    async function remove() {
        setConfirmRemove(false);
        setBusy(true);
        try {
            const title = await runOnBackend(backendRemove, [note.noteId]);
            showMessage(`Removed ${title || "the corrected splits"}. The next sync will show the watch's sets.`, 10000);
            setVersion(v => v + 1);
        } catch (e) {
            showError(`Removing failed: ${e.message || e}`, 0);
        } finally {
            setBusy(false);
        }
    }

    async function save(file) {
        setPending(null);
        setConfirmRemove(false);
        setBusy(true);
        try {
            const replaced = await runOnBackend(backendSave, [note.noteId, file.name, await file.text()]);
            showMessage(`${replaced ? "Replaced the corrected splits with" : "Attached"} ${file.name}. `
                + "The next sync will show it.", 10000);
            setVersion(v => v + 1);
        } catch (e) {
            showError(`Upload failed: ${e.message || e}`, 0);
        } finally {
            setBusy(false);
        }
    }

    let input;
    const muted = { color: "var(--muted-text-color)" };
    // One row: [icon] Corrected splits · message ............ [buttons]. While asking for confirmation,
    // the message is the question and the buttons are the answers.
    let message, buttons;
    if (confirmRemove) {
        message = <span>Remove <strong>{current}</strong>? The watch's sets will be shown again.</span>;
        buttons = [
            <button key="yes" className="btn btn-sm btn-danger" disabled={busy} onClick={remove}>Remove</button>,
            <button key="no" className="btn btn-sm btn-secondary" onClick={() => setConfirmRemove(false)}>Cancel</button>,
        ];
    } else if (pending) {
        message = <span>
            <span className="bx bx-error" /> <strong>{pending.file.name}</strong> is for activity {pending.fileId},
            not this one ({activityId}). Upload it anyway?
        </span>;
        buttons = [
            <button key="yes" className="btn btn-sm btn-danger" disabled={busy} onClick={() => save(pending.file)}>
                Upload anyway
            </button>,
            <button key="no" className="btn btn-sm btn-secondary" onClick={() => setPending(null)}>Cancel</button>,
        ];
    } else {
        message = <span style={muted}>
            {busy ? "working…" : current === undefined ? "…" : current ? `using ${current}` : "none - drop a CSV here"}
        </span>;
        buttons = [
            current && (
                <button key="remove" className="btn btn-sm btn-secondary" disabled={busy}
                        onClick={() => { setPending(null); setConfirmRemove(true); }}>
                    Remove
                </button>
            ),
            <button key="upload" className="btn btn-sm btn-primary" disabled={busy} onClick={() => input.click()}>
                Upload CSV…
            </button>,
        ];
    }
    return (
        <div
            title="Drop the splits CSV file from Garmin Connect here"
            style={{ margin: "8px 12px", padding: "6px 12px", borderRadius: 8, display: "flex", alignItems: "center",
                     gap: 10, border: `1px ${dragging ? "solid" : "dashed"} var(--main-border-color)` }}
            onDragOver={e => { e.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={e => { e.preventDefault(); setDragging(false); upload(e.dataTransfer.files[0]); }}
        >
            <span className="bx bx-bar-chart" style={{ fontSize: "1.3em", flexShrink: 0 }} />
            <strong style={{ flexShrink: 0, whiteSpace: "nowrap" }}>Corrected splits</strong>
            <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {message}
            </span>
            <span style={{ display: "flex", gap: 6, flexShrink: 0 }}>{buttons}</span>
            <input type="file" accept=".csv,text/csv" style={{ display: "none" }} ref={el => (input = el)}
                   onChange={e => { const f = e.currentTarget.files[0]; e.currentTarget.value = ""; upload(f); }} />
        </div>
    );
}

export default defineWidget({
    parent: "note-detail-pane",
    position: 100,
    render() {
        const { note } = useNoteContext();
        // Keyed by note so its state resets when you move to another note; nothing at all elsewhere.
        return note?.hasLabel("fitCorrectSplitsWidget") ? <SplitsUploader key={note.noteId} note={note} /> : null;
    },
});
