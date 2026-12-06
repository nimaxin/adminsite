import hashlib
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from starlette.requests import Request

from adminsite.views import ModelView

__all__ = [
    "PAGING_KEYS",
    "STATIC_DIR",
    "QueryParams",
    "Urls",
    "keep_params",
    "sort_state",
]

QueryParams = Mapping[str, Any]

# The query values that say where in the list the page is.
PAGING_KEYS = frozenset({"page", "after", "before"})

# The stylesheet and scripts that ship with the package, served at /static.
STATIC_DIR = Path(__file__).parent.parent / "static"


class Urls:
    """Builds links inside the admin, wherever the admin is mounted."""

    def __init__(self, request: Request) -> None:
        root = request.scope.get("root_path", "")
        self.base = root.rstrip("/")
        self.request = request

    def index(self) -> str:
        """The front page of the admin."""
        return f"{self.base}/"

    def static(self, path: str) -> str:
        """A file that ships with the package, its address changing with it.

        The address ends in a short hash of the file, so a browser that kept
        the file from before an upgrade fetches the new one at once.
        """
        stamp = _fingerprint(path)
        address = f"{self.base}/static/{path}"
        return f"{address}?v={stamp}" if stamp else address

    def list(self, view: ModelView[Any], **params: Any) -> str:
        """The list page of a view."""
        return self._with(f"{self.base}/{view.name}", params)

    def create(self, view: ModelView[Any]) -> str:
        """The page for adding a record."""
        return f"{self.base}/{view.name}/new"

    def detail(self, view: ModelView[Any], key: str) -> str:
        """The page showing one record."""
        return f"{self.base}/{view.name}/{key}"

    def more_links(
        self, view: ModelView[Any], key: str, path: str, *, shown: int
    ) -> str:
        """Where a record page reads the records of a link after the `shown` first."""
        return f"{self.base}/{view.name}/{key}/linked/{path}?shown={shown}"

    def edit(self, view: ModelView[Any], key: str) -> str:
        """The page for changing one record."""
        return f"{self.base}/{view.name}/{key}/edit"

    def delete(self, view: ModelView[Any], key: str) -> str:
        """Where a delete is posted."""
        return f"{self.base}/{view.name}/{key}/delete"

    def edit_value(self, view: ModelView[Any], key: str, path: str) -> str:
        """Where a list cell's editor is fetched, and where its value is saved."""
        return f"{self.base}/{view.name}/{key}/edit/{path}"

    def action(self, view: ModelView[Any], name: str) -> str:
        """Where a bulk action is posted."""
        return f"{self.base}/{view.name}/action/{name}"

    def export(self, view: ModelView[Any], **params: Any) -> str:
        """Where the current list is exported."""
        return self._with(f"{self.base}/{view.name}/export", params)

    def save_view(self, view: ModelView[Any]) -> str:
        """Where the current list is saved under a name."""
        return f"{self.base}/{view.name}/saved-views"

    def delete_view(self, view: ModelView[Any], key: int | None) -> str:
        """Where a saved view is removed."""
        return f"{self.base}/{view.name}/saved-views/{key}/delete"

    def lookup(self, view: ModelView[Any], path: str) -> str:
        """Where a relation field searches for records."""
        return f"{self.base}/{view.name}/lookup/{path}"

    def filter_lookup(self, view: ModelView[Any], name: str) -> str:
        """Where a relation filter searches for records."""
        return f"{self.base}/{view.name}/filter/{name}/lookup"

    def document(self, view: ModelView[Any], path: str, key: str = "") -> str:
        """Where a JSON column's form is read into the document it stands for."""
        if key:
            return f"{self.base}/{view.name}/{key}/document/{path}"
        return f"{self.base}/{view.name}/document/{path}"

    def action_lookup(self, view: ModelView[Any], action: str, name: str) -> str:
        """Where a link an action asks for searches for records."""
        return f"{self.base}/{view.name}/action/{action}/lookup/{name}"

    def page(self, name: str) -> str:
        """A page of the project's own."""
        return f"{self.base}/-/{name}"

    def asset(self, path: str) -> str:
        """A stylesheet or script: relative paths start at the admin."""
        if path.startswith(("http://", "https://", "/")):
            return path
        return f"{self.base}/{path}"

    def file(self, view: ModelView[Any], path: str, key: str) -> str:
        """Where a stored file is fetched: its storage's address, or the admin."""
        item = view._fields.field_for(path)
        public = getattr(getattr(item, "storage", None), "url", None)
        address = public(key) if public is not None else ""
        return address or f"{self.base}/-/files/{view.name}/{path}/{key}"

    def language(self) -> str:
        """Where the language menu is posted."""
        return f"{self.base}/-/language"

    def timezone(self) -> str:
        """Where the time zone menu is posted."""
        return f"{self.base}/-/timezone"

    def back(self, wanted: str) -> str:
        """Where a menu goes back to: the page asked for, if it is in this site."""
        # Only a path inside this site, so the form cannot send anyone elsewhere.
        if not wanted.startswith("/") or wanted.startswith("//"):
            return self.index()
        return wanted

    def palette(self) -> str:
        """Where the command palette looks things up."""
        return f"{self.base}/-/search"

    def activity(self, **params: Any) -> str:
        """The page listing recent changes across the admin."""
        return self._with(f"{self.base}/-/activity", params)

    def login(self) -> str:
        """The login page."""
        return f"{self.base}/login"

    def password(self) -> str:
        """The page where people change their own password."""
        return f"{self.base}/-/password"

    def logout(self) -> str:
        """Where signing out is posted."""
        return f"{self.base}/logout"

    def here(self, **changes: Any) -> str:
        """This page again, with some query values changed or removed.

        A value of None drops the parameter, which is what a filter chip's
        remove button needs. Any change that is not about paging starts
        again from the first page.
        """
        paging = any(key in PAGING_KEYS for key in changes)
        params: list[tuple[str, str]] = [
            (key, value)
            for key, value in self.request.query_params.multi_items()
            if key not in changes and (paging or key not in PAGING_KEYS)
        ]
        for key, value in changes.items():
            if value is None:
                continue
            if isinstance(value, list | tuple):
                params.extend((key, str(item)) for item in value)
            else:
                params.append((key, str(value)))
        path = self.request.url.path
        return f"{path}?{urlencode(params)}" if params else path

    def sorted_by(self, path: str) -> str:
        """This page again, sorted by a column, turning it around if set."""
        current = self.request.query_params.get("sort", "")
        wanted = f"-{path}" if current == path else path
        return self.here(sort=wanted)

    def _with(self, path: str, params: QueryParams) -> str:
        pairs: list[tuple[str, str]] = []
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, list | tuple):
                pairs.extend((key, str(item)) for item in value)
            else:
                pairs.append((key, str(value)))
        return f"{path}?{urlencode(pairs)}" if pairs else path


def sort_state(request: Request, path: str) -> str:
    """Whether a column is the one being sorted, and which way."""
    current = request.query_params.get("sort", "")
    if current == path:
        return "asc"
    if current == f"-{path}":
        return "desc"
    return ""


def keep_params(request: Request, drop: Sequence[str] = ()) -> str:
    """The current query string, without some of its parameters."""
    pairs = [
        (key, value)
        for key, value in request.query_params.multi_items()
        if key not in drop
    ]
    return urlencode(pairs)


@cache
def _fingerprint(path: str) -> str:
    """A short hash of a packaged file's contents, or "" when there is no such file."""
    try:
        contents = (STATIC_DIR / path).read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(contents).hexdigest()[:10]
