"""Everything that reads or writes Trilium: the ETAPI client, label naming, note content and
rendering, templates, the note writer used by the sync, and the readers used by the coach."""

from .client import ScopeError, Trilium, TriliumError

__all__ = ["ScopeError", "Trilium", "TriliumError"]
