"""Athlete profile over ETAPI against the fake Trilium.  Run: python -m tests.test_profile"""

from __future__ import annotations

import tempfile
from pathlib import Path

from coach.config import Settings
from coach.trilium.profile import load_profile
from tests import fake_trilium as ft

MD = "# Athlete profile\n\n## Preferences\n- Units: imperial\n"
HTML = ("<h2>Preferences</h2><ul><li>Units: <strong>imperial</strong></li><li>Days: 5</li></ul>"
        "<p>Knee is fine now.</p>")


def main():
    store = ft.Store()
    store.add("p_md", "Athlete profile", "root", MD, ntype="code", mime="text/x-markdown")
    store.add("p_html", "Athlete profile (rich text)", "root", HTML)
    srv = ft.serve(store)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    tmp = Path(tempfile.mkdtemp())
    (tmp / "good").write_text(ft.TOKEN + "\n")
    (tmp / "bad").write_text("not-the-token")

    def load(note_id, token="good", trilium=url):
        return load_profile(Settings(trilium_url=trilium, trilium_token_file=tmp / token,
                                     profile_note_id=note_id))

    r = load("p_md")
    assert r == {"text": MD.strip(), "title": "Athlete profile", "source": "trilium"}, r

    r = load("p_html")
    print(r["text"])
    assert "## Preferences" in r["text"] and "- Units: **imperial**" in r["text"] and "Knee is fine" in r["text"]

    r = load("")
    assert r["text"] is None and "FITNESS_PROFILE_NOTE_ID" in r["warning"], r
    r = load("p_md", token="bad")
    assert r["text"] is None and "token" in r["warning"], r
    r = load("missing")
    assert r["text"] is None and "404" in r["warning"], r
    r = load("p_md", trilium="http://127.0.0.1:9")
    assert r["text"] is None and "cannot reach Trilium" in r["warning"], r
    assert not [w for w in store.writes], "profile loading never writes"

    # nested lists: no blank lines inside a list, and pretty-printed HTML matches compact HTML
    from coach.trilium.profile import html_to_text
    pretty = """<h2>
\tPrefs
</h2>
<ul>
\t<li data-list-item-id="a">
\t\tDays:
\t\t<ul>
\t\t\t<li>All days.</li>
\t\t\t<li>
\t\t\t\tSunday 10k.
\t\t\t</li>
\t\t</ul>
\t</li>
\t<li>Gym</li>
</ul>
<p>
\tAfter.
</p>"""
    want = "## Prefs\n\n- Days:\n  - All days.\n  - Sunday 10k.\n- Gym\n\nAfter."
    assert html_to_text(pretty) == want, repr(html_to_text(pretty))
    import re as _re
    assert html_to_text(_re.sub(r">\\s+<", "><", pretty)) == want
    assert html_to_text("<ol><li><p>One</p><ol><li>a</li></ol></li><li>Two</li></ol>") == "1. One\n   1. a\n2. Two"
    srv.shutdown()
    print("\nPROFILE CHECKS PASSED")


if __name__ == "__main__":
    main()
