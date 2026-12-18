/*
 * Corrected sets upload widget for coach (Preact, Trilium v0.101+). See docs/sync-process.md.
 *
 * Install: Insert child note → Code → Widget (or a Code note with language JSX and a #widget label),
 * paste this in, and reload Trilium.
 *
 * It appears on notes with the #fitCorrectSetsWidget label (usually set on a template, so the notes
 * using it inherit the label). Drop the file from Garmin Connect's "Download Splits to CSV" on it, or
 * click "Upload CSV…". It then:
 *   - replaces the contents of the attachment #fitSplitsFile points at, if it's on this note;
 *     otherwise attaches the file and sets #fitSplitsFile;
 *   - deletes #fitRenderStamp, so the next sync re-renders the note.
 * It doesn't check the file; the sync shows it verbatim under "Corrected sets".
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

// --- widget ------------------------------------------------------------------------------------

function SplitsUploader({ note }) {
    const [current, setCurrent] = useState(undefined);   // undefined: loading; null: none
    const [dragging, setDragging] = useState(false);
    const [busy, setBusy] = useState(false);
    const [version, setVersion] = useState(0);            // bumped after an upload to reload

    useEffect(() => {
        let cancelled = false;
        setCurrent(undefined);
        runOnBackend(backendCurrent, [note.noteId]).then(title => { if (!cancelled) setCurrent(title); });
        return () => { cancelled = true; };
    }, [note.noteId, version]);

    async function upload(file) {
        if (!file || busy) return;
        setBusy(true);
        try {
            const replaced = await runOnBackend(backendSave, [note.noteId, file.name, await file.text()]);
            showMessage(`${replaced ? "Replaced the corrected sets with" : "Attached"} ${file.name}. `
                + "The next sync will show it.");
            setVersion(v => v + 1);
        } catch (e) {
            showError(`Upload failed: ${e.message || e}`);
        } finally {
            setBusy(false);
        }
    }

    let input;
    const status = busy ? "uploading…" : current === undefined ? "…" : current ? `using ${current}` : "none uploaded";
    return (
        <div
            style={{ margin: "8px 12px", padding: "10px 12px", borderRadius: 8,
                     border: `1px ${dragging ? "solid" : "dashed"} var(--main-border-color)` }}
            onDragOver={e => { e.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={e => { e.preventDefault(); setDragging(false); upload(e.dataTransfer.files[0]); }}
        >
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                <span className="bx bx-dumbbell" style={{ fontSize: "1.3em" }} />
                <strong>Corrected sets</strong>
                <span style={{ color: "var(--muted-text-color)" }}>{status}</span>
                <span style={{ flex: 1 }} />
                <button className="btn btn-sm btn-primary" disabled={busy} onClick={() => input.click()}>
                    Upload CSV…
                </button>
                <input type="file" accept=".csv,text/csv" style={{ display: "none" }} ref={el => (input = el)}
                       onChange={e => { const f = e.currentTarget.files[0]; e.currentTarget.value = ""; upload(f); }} />
            </div>
            <div style={{ marginTop: 6, fontSize: "0.9em", color: "var(--muted-text-color)" }}>
                Drop the file from Garmin Connect's “Download Splits to CSV” here.
            </div>
        </div>
    );
}

export default defineWidget({
    parent: "note-detail-pane",
    position: 100,
    render() {
        const { note } = useNoteContext();
        // Keyed by note so its state resets when you move to another note; nothing at all elsewhere.
        return note?.hasLabel("fitCorrectSetsWidget") ? <SplitsUploader key={note.noteId} note={note} /> : null;
    },
});
