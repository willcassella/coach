"""Template notes, matched to day and activity notes by #fitTemplateFor labels."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ..extract import as_list, first_key
from ..garmin import GarminApiError, GarminPersonalApi
from .client import Trilium, label_values
from .labels import DAY_TEMPLATE_KEY, DEFAULT_TEMPLATE_KEY, TEMPLATE_MATCH_LABEL, norm_type
from .render import Format

log = logging.getLogger(__name__)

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
    and 'default' for activities. Activity resolution: exact type -> Garmin parent type(s) ->
    'default' -> no template. Day notes: 'day' -> no template.
    """

    def __init__(self, tri: Trilium, folder_id: str | None, load: callable, garmin: GarminPersonalApi | None):
        self.by_type: dict[str, Template] = {}
        self.conflicts: list[str] = []
        self._parents: dict[str, str] | None = None
        self._garmin = garmin
        if folder_id:
            for n in tri.search_elsewhere(f"#{TEMPLATE_MATCH_LABEL}", folder_id):
                for key in template_keys(n):
                    if key in self.by_type and self.by_type[key].note_id != n["noteId"]:
                        self.conflicts.append(f"'{key}' is claimed by both '{self.by_type[key].title}' "
                                              f"and '{n['title']}' - using the first")
                        continue
                    self.by_type[key] = load(n["noteId"])

    def _parent_map(self) -> dict[str, str]:
        """typeKey -> parent typeKey, from Garmin's activity type list (fetched once, lazily)."""
        if self._parents is None:
            self._parents = {}
            if self._garmin:
                try:
                    types = as_list(self._garmin.request("/activity-service/activity/activityTypes/simple"))
                    by_id = {t.get("typeId"): t.get("typeKey") for t in types}
                    self._parents = {t["typeKey"]: by_id[t["parentTypeId"]] for t in types
                                     if t.get("typeKey") and by_id.get(t.get("parentTypeId"))}
                except GarminApiError as e:
                    log.warning("Could not load Garmin activity types (parent matching disabled): %s", e)
        return self._parents

    def chain(self, activity: dict) -> list[str]:
        """Type keys to try, most specific first."""
        at = activity.get("activityType") if isinstance(activity.get("activityType"), dict) else {}
        key = norm_type(str(at.get("typeKey") or first_key(activity, ("typeKey",)) or ""))
        out, seen = [], set()
        parents = self._parent_map()
        while key and key not in seen and len(out) < 5:
            out.append(key)
            seen.add(key)
            key = norm_type(parents.get(key, ""))
        return out

    @property
    def day(self) -> Template:
        return self.by_type.get(DAY_TEMPLATE_KEY, NO_TEMPLATE)

    def resolve(self, activity: dict, chain: list[str] | None = None) -> tuple[Template, str]:
        """(template, how it matched) for an activity. `chain` (e.g. stored with the activity) is used
        if Garmin's type hierarchy isn't available."""
        computed = self.chain(activity)
        if chain and len(chain) > len(computed):
            computed = [norm_type(k) for k in chain]
        for key in computed:
            if key in self.by_type and key != DAY_TEMPLATE_KEY:
                return self.by_type[key], key
        if DEFAULT_TEMPLATE_KEY in self.by_type:
            return self.by_type[DEFAULT_TEMPLATE_KEY], DEFAULT_TEMPLATE_KEY
        return NO_TEMPLATE, "none"
