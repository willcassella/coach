"""Template notes, matched to day and activity notes by #fitTemplateFor labels."""

from __future__ import annotations

from dataclasses import dataclass

from .client import Trilium, label_values
from .labels import DAY_TEMPLATE_KEY, DEFAULT_TEMPLATE_KEY, TEMPLATE_MATCH_LABEL, norm_type
from .render import Format

@dataclass
class Template:
    note_id: str | None
    fmt: Format
    user_section: str
    title: str = "(none)"


NO_TEMPLATE = Template(None, Format(), Format().notes_heading())


def template_keys(note: dict) -> list[str]:
    """Normalised types a template claims; one label may list several ('running, trail_running')."""
    keys = []
    for raw in label_values(note, TEMPLATE_MATCH_LABEL):
        keys += [norm_type(part) for part in raw.replace(";", ",").split(",") if norm_type(part)]
    return keys


class Templates:
    """Template notes under FITNESS_TEMPLATES_NOTE_ID, matched by #fitTemplateFor labels:
    'day' for day notes; Garmin activity types (running, trail_running, strength_training, ...)
    and 'default' for activities. Activity resolution: the type, then its parent types (from the
    note's #fitActivityTypes, most specific first) -> 'default' -> no template. Day notes: 'day' ->
    no template.
    """

    def __init__(self, tri: Trilium, folder_id: str | None, load: callable):
        self.by_type: dict[str, Template] = {}
        self.conflicts: list[str] = []
        if folder_id:
            for n in tri.search_elsewhere(f"#{TEMPLATE_MATCH_LABEL}", folder_id):
                for key in template_keys(n):
                    if key in self.by_type and self.by_type[key].note_id != n["noteId"]:
                        self.conflicts.append(f"'{key}' is claimed by both '{self.by_type[key].title}' "
                                              f"and '{n['title']}' - using the first")
                        continue
                    self.by_type[key] = load(n["noteId"])

    @property
    def day(self) -> Template:
        return self.by_type.get(DAY_TEMPLATE_KEY, NO_TEMPLATE)

    def resolve(self, chain: list[str]) -> tuple[Template, str]:
        """(template, how it matched) for an activity whose type chain is `chain`."""
        for key in (norm_type(k) for k in chain):
            if key in self.by_type and key != DAY_TEMPLATE_KEY:
                return self.by_type[key], key
        if DEFAULT_TEMPLATE_KEY in self.by_type:
            return self.by_type[DEFAULT_TEMPLATE_KEY], DEFAULT_TEMPLATE_KEY
        return NO_TEMPLATE, "none"
