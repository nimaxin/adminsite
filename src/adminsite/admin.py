from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import (
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from adminsite._http import api
from adminsite._http.actions import run_action
from adminsite._http.activity import activity
from adminsite._http.csrf import TOKEN_HEADER, is_valid
from adminsite._http.dashboard import index
from adminsite._http.detail import detail, more_links
from adminsite._http.editing import (
    create_form,
    create_record,
    delete_record,
    document,
    edit_form,
    edit_record,
)
from adminsite._http.export import export_records
from adminsite._http.files import stored_file
from adminsite._http.importing import (
    import_form,
    import_preview,
    import_records,
    import_template,
)
from adminsite._http.languages import choose_language
from adminsite._http.list_editing import edit_value, save_value
from adminsite._http.listing import list_records
from adminsite._http.lookups import action_lookup, filter_lookup, lookup
from adminsite._http.pages import custom_page
from adminsite._http.palette import palette
from adminsite._http.password import change_password, password_form
from adminsite._http.requests import own_cookie
from adminsite._http.saved_views import delete_list_view, save_list_view
from adminsite._http.signing_in import login, login_form, logout
from adminsite._http.templating import Templates
from adminsite._http.timezones import choose_timezone
from adminsite._http.urls import STATIC_DIR, Urls
from adminsite._text import snake_case
from adminsite.audit import AuditLog, AuditStore
from adminsite.audit._actor import USER_KEY
from adminsite.audit.store import lives_in
from adminsite.auth import AuthProvider
from adminsite.dashboard import ModelCounts, Widget
from adminsite.database import Database, SessionSource
from adminsite.exceptions import AdminSiteError, PermissionDeniedError
from adminsite.fields import FieldRegistry, default_registry
from adminsite.i18n import Translations, activate, canonical, negotiate
from adminsite.i18n import gettext as _
from adminsite.inspector import SQLAlchemyInspector
from adminsite.pages import AdminPage
from adminsite.permissions import GRANTS_KEY, Permission
from adminsite.plugins import Plugin
from adminsite.saved_views import SavedViews
from adminsite.timezones import (
    BROWSER_TIMEZONE_COOKIE,
    TIMEZONE_COOKIE,
    activate_timezone,
    find_timezone,
    known_timezone,
)
from adminsite.views import ModelView, ViewRegistry
from adminsite.views.model_view import view_class

__all__ = [
    "HEADINGS",
    "LANGUAGE_COOKIE",
    "RESERVED_PAGES",
    "SAFE_METHODS",
    "Admin",
    "Endpoint",
]


HEADINGS = {403: "Not allowed", 404: "Not found"}

# Paths under /-/ that the admin keeps for itself.
RESERVED_PAGES = frozenset(
    {
        "activity",
        "api",
        "files",
        "language",
        "password",
        "search",
        "static",
        "timezone",
    }
)
LANGUAGE_COOKIE = "adminsite_language"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

Endpoint = Callable[["Admin", Request], Awaitable[Response]]


class Admin:
    """The admin itself: a small ASGI app you mount into your own.

    ```python
    admin = Admin(engine, title="Acme")
    admin.add_view(OrderView)
    app.mount("/admin", admin)
    ```

    Args:
        source: Where the records live: an engine, an async engine, or a
            session factory for either. Sync and async behave the same.
        title: The name in the sidebar, the browser tab and the sign in
            page. It names the session cookie too.
        banner: One line above every page and the sign in page, such as
            "Staging: changes here are not real". Escaped, unless given as
            `Html`.
        views: The views to show, each a class such as `OrderView`, an
            alias such as `ModelView[Tag]`, or a view already built.
        inspector: Reads the models' columns and relationships. Rarely
            needed.
        field_registry: Picks the field for each type of column. Left out,
            `adminsite.fields.default_registry`, where a project registers
            fields of its own.
        template_dirs: Folders searched for templates before the built in
            ones, to override one of the admin's or to add your own.
        auth: Decides who may sign in. Left out, the admin is open to
            anyone who can reach it.
        secret_key: Signs the session cookie. Required with `auth`; keep it
            out of your repository.
        audit: True to write down who changed what in a SQLite file of its
            own, or an `AuditStore`, such as `AuditLog(engine)`, to keep it
            elsewhere.
        saved_views: True to let people save lists they come back to, in a
            SQLite file of their own, or a `SavedViews` that keeps them
            elsewhere.
        session_cookie: The session cookie's name. Left out, one made from
            the title, so two admins in one app keep separate sessions.
        pages: Pages of your own, each an `AdminPage` class or instance.
        plugins: Plugins, each set up as the admin is built.
        dashboard: The cards on the overview page. Left out, how many
            records each view holds; an empty list, no cards.
        api: True to answer JSON under /-/api, through the same views and
            permissions as the pages.
        min_options_for_dropdown_search: How many options a dropdown on a
            form needs to get a search box, which narrows them as you type;
            11 unless you say. With fewer it is a plain select, and 0 gives
            every dropdown the box. A link with more than 100 records to
            choose from always has it.
        session_https_only: True to send the session cookie over HTTPS
            only. Switch it on wherever the admin is served over HTTPS.
        session_max_age: How long the session cookie lasts, in seconds; two
            weeks unless you say. None keeps it for the browser session.
        language: The language the admin speaks, such as "fa", and the
            default for anyone whose browser asks for none of `languages`.
        languages: More languages people may switch to, in the account menu
            at the foot of the sidebar. The first visit follows the browser.
        translations: Your own wording, by language and then by the English
            text, such as `{"en": {"Username": "Email"}}`. It wins over the
            built in translations, and adds a language adminsite does not
            ship.
        timezone: The time zone times are shown in, such as "Asia/Tehran",
            until a person's browser says its own, and for an API token.
        timezones: More time zones people may switch to, in the account menu
            at the foot of the sidebar. Until they do, times follow the
            browser.
        database_timezone: The time zone the database keeps times in, for a
            column that keeps none of its own as `DateTime(timezone=True)`
            does.

    Raises:
        AdminSiteError: When `auth` is given without a `secret_key`, or a
            time zone is not one the time zone database knows.
    """

    def __init__(
        self,
        source: Database | SessionSource,
        *,
        title: str = "Admin",
        banner: str = "",
        views: Sequence[ModelView[Any] | type[ModelView[Any]]] = (),
        inspector: SQLAlchemyInspector | None = None,
        field_registry: FieldRegistry | None = None,
        template_dirs: Sequence[str | Path] = (),
        auth: AuthProvider | None = None,
        secret_key: str = "",
        audit: AuditStore | bool = False,
        saved_views: SavedViews | bool = False,
        session_cookie: str | None = None,
        pages: Sequence[AdminPage | type[AdminPage]] = (),
        plugins: Sequence[Plugin] = (),
        dashboard: Sequence[Widget] | None = None,
        api: bool = False,
        min_options_for_dropdown_search: int = 11,
        session_https_only: bool = False,
        session_max_age: int | None = 14 * 24 * 3600,
        language: str = "en",
        languages: Sequence[str] = (),
        translations: Translations | None = None,
        timezone: str = "UTC",
        timezones: Sequence[str] = (),
        database_timezone: str = "UTC",
    ) -> None:
        if auth is not None and not secret_key:
            raise AdminSiteError(
                "Signing in needs a secret_key to sign the session cookie."
            )
        for name in (timezone, *timezones):
            known_timezone(name)
        self._database_zone = known_timezone(database_timezone)
        self.database = source if isinstance(source, Database) else Database(source)
        self.title = title
        self.banner = banner
        self.inspector = inspector or SQLAlchemyInspector()
        self.field_registry = field_registry or default_registry
        self.views = ViewRegistry()
        self.templates = Templates(template_dirs)
        self.auth = auth
        self.audit: AuditStore | None = AuditLog() if audit is True else (audit or None)
        self.saved_views = (
            SavedViews() if saved_views is True else (saved_views or None)
        )
        self.secret_key = secret_key
        # Named after the title, so two admins in one app keep separate
        # sessions without anyone having to think about it.
        self.session_cookie = session_cookie or f"adminsite_{snake_case(title)}"
        # Off by default so the admin works over plain HTTP while you build
        # it. Switch it on wherever the admin is served over HTTPS.
        self.session_https_only = session_https_only
        self.session_max_age = session_max_age
        self._app: Starlette | None = None
        self.pages: dict[str, AdminPage] = {}
        # The cards on the overview; the record counts unless you choose.
        self.dashboard: list[Widget] = (
            list(dashboard) if dashboard is not None else [ModelCounts()]
        )
        self.plugins: list[Plugin] = []
        self.stylesheets: list[str] = []
        self.scripts: list[str] = []
        self._extra_routes: list[Route | Mount] = []
        # The JSON API at /-/api, off unless asked for.
        self.api = api
        self.min_options_for_dropdown_search = min_options_for_dropdown_search
        # The language the admin speaks, and the ones people may switch to,
        # each written the usual way, so pt-br finds the catalog for pt-BR.
        self.language = canonical(language)
        self.languages = list(
            dict.fromkeys(canonical(code) for code in [language, *languages])
        )
        self.translations = {
            canonical(code): texts for code, texts in (translations or {}).items()
        }
        # The time zone times are shown in until the browser says its own,
        # the ones people may switch to, and the one the database keeps.
        self.timezone = timezone
        self.timezones = list(dict.fromkeys([timezone, *timezones]))
        self.database_timezone = database_timezone

        for view in views:
            self.add_view(view)
        for page in pages:
            self.add_page(page)
        for plugin in plugins:
            self.use(plugin)
        # A provider that brings more than a sign in, such as AdminUsers,
        # sets itself up as a plugin does.
        if isinstance(auth, Plugin):
            self.use(auth)

    def add_view(self, view: ModelView[Any] | type[ModelView[Any]]) -> ModelView[Any]:
        """Register a view, given as its class, `ModelView[Tag]` or an instance.

        Args:
            view: The view, as `views` takes it.

        Returns:
            The view as the admin built it.
        """
        built = (
            view
            if isinstance(view, ModelView)
            else view_class(view)(self.inspector, self.field_registry)
        )
        built._actions.check_database(self.database.is_async)
        if built._audit_log is None:
            built._audit_log = self.audit
        if built._audit_log is not None:
            built._audit_with_changes = lives_in(built._audit_log, self.database)
        return self.views.add(built)

    def add_page(self, page: AdminPage | type[AdminPage]) -> AdminPage:
        """Add a page of your own, served at /-/ and its name.

        Args:
            page: The page, as an `AdminPage` class or instance.

        Returns:
            The page as the admin built it.

        Raises:
            AdminSiteError: When a page of that name is already there, or
                the admin keeps the name for itself.
        """
        built = page() if isinstance(page, type) else page
        if built.name in RESERVED_PAGES or built.name in self.pages:
            raise AdminSiteError(f"A page is already called {built.name!r}.")
        built.admin = self
        self.pages[built.name] = built
        return built

    def use(self, plugin: Plugin) -> Plugin:
        """Let a plugin add what it brings, by calling its `setup`.

        Args:
            plugin: The plugin.

        Returns:
            The same plugin.
        """
        plugin.setup(self)
        self.plugins.append(plugin)
        return plugin

    def add_route(
        self,
        path: str,
        endpoint: Endpoint,
        *,
        methods: Sequence[str] = ("GET",),
        name: str | None = None,
        guarded: bool = True,
    ) -> None:
        """Answer one more path, called as `endpoint(admin, request)`.

        The path has to start with /-/, which no model name can take, and
        the route sits behind the admin's sign in unless `guarded` is off.

        Args:
            path: The path under the admin, such as "/-/reports/export".
            endpoint: An async function given the admin and the request,
                which answers with a response.
            methods: The HTTP methods it answers.
            name: The route's name, for building its URL.
            guarded: False to answer people who have not signed in.

        Raises:
            AdminSiteError: When the path is not under /-/, or the admin has
                already answered its first request.
        """
        if not path.startswith("/-/"):
            raise AdminSiteError(f"Extra routes live under /-/, not at {path!r}.")
        self._before_start("routes")
        handler = self._handler(endpoint, guarded)
        self._extra_routes.append(
            Route(path, handler, methods=list(methods), name=name)
        )

    def add_static(self, name: str, directory: str | Path) -> None:
        """Serve a folder of files at /-/static/ and the name.

        Args:
            name: The folder's name in the URL.
            directory: The folder on disk.

        Raises:
            AdminSiteError: When the admin has already answered its first
                request.
        """
        self._before_start("static files")
        self._extra_routes.append(
            Mount(f"/-/static/{name}", app=StaticFiles(directory=directory))
        )

    def add_template_dir(self, directory: str | Path) -> None:
        """Look for templates in one more folder, before the built in ones.

        Args:
            directory: The folder on disk.
        """
        self.templates.add_directory(directory)

    def add_stylesheet(self, href: str) -> None:
        """Load a stylesheet on every page.

        Args:
            href: The stylesheet's address. A relative one starts at the
                admin, such as "-/static/reports/reports.css".
        """
        self.stylesheets.append(href)

    def add_script(self, src: str) -> None:
        """Load a script on every page.

        Args:
            src: The script's address. A relative one starts at the admin.
        """
        self.scripts.append(src)

    async def pages_allowing(self, request: Request) -> list[AdminPage]:
        """The pages of your own this user may open."""
        return [page for page in self.pages.values() if await page.allows(request)]

    def _before_start(self, what: str) -> None:
        if self._app is not None:
            raise AdminSiteError(
                f"Add {what} before the admin answers its first request."
            )

    async def views_allowing(
        self, request: Request, *permissions: Permission | str
    ) -> list[ModelView[Any]]:
        """The views where this user has every one of these permissions."""
        wanted = permissions or (Permission.VIEW,)
        found = []
        for view in self.views:
            for permission in wanted:
                if not await view.allows(permission, request=request, record=None):
                    break
            else:
                found.append(view)
        return found

    @property
    def changes_passwords(self) -> bool:
        """Whether people may change their own password, as the provider allows."""
        return (
            self.auth is not None
            and type(self.auth).change_password is not AuthProvider.change_password
        )

    async def history_views(self, request: Request) -> list[ModelView[Any]]:
        """The views whose history this user may read, if auditing is on."""
        if self.audit is None:
            return []
        return await self.views_allowing(request, Permission.VIEW, Permission.HISTORY)

    @property
    def app(self) -> Starlette:
        """The Starlette app behind the admin, built once."""
        if self._app is None:
            # Every view is registered by now, so a link can be checked
            # against the view it names before any page draws it.
            self.views.check_links()
            self._app = Starlette(
                routes=self.routes(),
                middleware=self.middleware(),
                exception_handlers={
                    HTTPException: self._error_page,
                    PermissionDeniedError: self._error_page,
                },
            )
        return self._app

    def language_for(self, request: Request) -> str:
        """The language to answer in: the one chosen, else the browser's."""
        chosen = own_cookie(request, LANGUAGE_COOKIE)
        if chosen in self.languages:
            return chosen
        if len(self.languages) > 1:
            header = request.headers.get("accept-language", "")
            found = negotiate(header, self.languages)
            if found is not None:
                return found
        return self.language

    def timezone_for(self, request: Request) -> str:
        """The time zone to show times in: the one chosen, else the browser's."""
        chosen = own_cookie(request, TIMEZONE_COOKIE)
        # A choice counts while the menu that undoes it is there.
        if len(self.timezones) > 1 and chosen in self.timezones:
            return chosen
        browser = own_cookie(request, BROWSER_TIMEZONE_COOKIE)
        if find_timezone(browser) is not None:
            return browser
        return self.timezone

    def speak(self, request: Request) -> str:
        """Answer this request in its language, with times on its clock."""
        language = self.language_for(request)
        activate(language, self.translations)
        request.scope["adminsite_language"] = language
        timezone = self.timezone_for(request)
        activate_timezone(known_timezone(timezone), self._database_zone)
        request.scope["adminsite_timezone"] = timezone
        return language

    async def _error_page(self, request: Request, error: Exception) -> Response:
        """Show a refusal or a missing page inside the admin, not as bare text."""
        self.speak(request)
        if isinstance(error, HTTPException):
            status, message = error.status_code, str(error.detail)
            headers = error.headers
        else:
            status, message, headers = 403, str(error), None
        if request.headers.get("hx-request") == "true" or status < 400:
            return PlainTextResponse(message, status_code=status, headers=headers)
        response = await self.render(
            "error.html",
            request,
            {
                "status": status,
                "heading": _(HEADINGS.get(status, "Something went wrong")),
                "message": message,
            },
            status_code=status,
        )
        if headers:
            response.headers.update(headers)
        return response

    def middleware(self) -> list[Middleware]:
        """The middleware the admin runs behind, if it needs any."""
        if not self.secret_key:
            return []
        return [
            Middleware(
                SessionMiddleware,
                secret_key=self.secret_key,
                session_cookie=self.session_cookie,
                same_site="lax",
                https_only=self.session_https_only,
                max_age=self.session_max_age,
            )
        ]

    def routes(self) -> list[Route | Mount]:
        """Every route the admin answers."""
        # The fixed paths come first, so a record cannot be called "new".
        return [
            Route("/", self._handler(index), name="index"),
            Mount(
                "/static",
                app=StaticFiles(directory=STATIC_DIR),
                name="static",
            ),
            Route(
                "/login",
                self._handler(login_form, guarded=False),
                methods=["GET"],
                name="login_form",
            ),
            Route(
                "/login",
                self._handler(login, guarded=False),
                methods=["POST"],
                name="login",
            ),
            Route(
                "/logout",
                self._handler(logout, guarded=False),
                methods=["POST"],
                name="logout",
            ),
            # Pages that are not a model sit under /-/ so no model name can
            # ever collide with them.
            Route(
                "/-/language",
                self._handler(choose_language, guarded=False),
                methods=["POST"],
                name="language",
            ),
            Route(
                "/-/timezone",
                self._handler(choose_timezone, guarded=False),
                methods=["POST"],
                name="timezone",
            ),
            Route(
                "/-/search",
                self._handler(palette),
                name="palette",
            ),
            Route(
                "/-/activity",
                self._handler(activity),
                name="activity",
            ),
            Route(
                "/-/files/{view}/{path}/{key:path}",
                self._handler(stored_file),
                name="file",
            ),
            *self._password_routes(),
            *self._api_routes(),
            *self._extra_routes,
            Route(
                "/-/{page}",
                self._handler(custom_page),
                methods=["GET", "POST"],
                name="page",
            ),
            Route("/{view}", self._handler(list_records), name="list"),
            Route(
                "/{view}/new",
                self._handler(create_form),
                methods=["GET"],
                name="create_form",
            ),
            Route(
                "/{view}/new",
                self._handler(create_record),
                methods=["POST"],
                name="create",
            ),
            Route(
                "/{view}/export",
                self._handler(export_records),
                name="export",
            ),
            Route(
                "/{view}/import",
                self._handler(import_form),
                methods=["GET"],
                name="import_form",
            ),
            Route(
                "/{view}/import",
                self._handler(import_preview),
                methods=["POST"],
                name="import_preview",
            ),
            Route(
                "/{view}/import/template",
                self._handler(import_template),
                methods=["GET"],
                name="import_template",
            ),
            Route(
                "/{view}/import/{token}",
                self._handler(import_records),
                methods=["POST"],
                name="import",
            ),
            Route(
                "/{view}/saved-views",
                self._handler(save_list_view),
                methods=["POST"],
                name="save_view",
            ),
            Route(
                "/{view}/saved-views/{saved}/delete",
                self._handler(delete_list_view),
                methods=["POST"],
                name="delete_view",
            ),
            Route(
                "/{view}/action/{name}",
                self._handler(run_action),
                methods=["POST"],
                name="action",
            ),
            Route(
                "/{view}/action/{name}/lookup/{input}",
                self._handler(action_lookup),
                name="action_lookup",
            ),
            Route(
                "/{view}/lookup/{path}",
                self._handler(lookup),
                name="lookup",
            ),
            Route(
                "/{view}/filter/{name}/lookup",
                self._handler(filter_lookup),
                name="filter_lookup",
            ),
            Route(
                "/{view}/document/{path}",
                self._handler(document),
                methods=["POST"],
                name="document",
            ),
            Route(
                "/{view}/{key}/document/{path}",
                self._handler(document),
                methods=["POST"],
                name="record_document",
            ),
            Route(
                "/{view}/{key}",
                self._handler(detail),
                name="detail",
            ),
            Route(
                "/{view}/{key}/linked/{path}",
                self._handler(more_links),
                name="more_links",
            ),
            Route(
                "/{view}/{key}/edit",
                self._handler(edit_form),
                methods=["GET"],
                name="edit_form",
            ),
            Route(
                "/{view}/{key}/edit",
                self._handler(edit_record),
                methods=["POST"],
                name="edit",
            ),
            Route(
                "/{view}/{key}/edit/{path}",
                self._handler(edit_value),
                methods=["GET"],
                name="edit_value",
            ),
            Route(
                "/{view}/{key}/edit/{path}",
                self._handler(save_value),
                methods=["POST"],
                name="save_value",
            ),
            Route(
                "/{view}/{key}/delete",
                self._handler(delete_record),
                methods=["POST"],
                name="delete",
            ),
        ]

    def _password_routes(self) -> list[Route]:
        if not self.changes_passwords:
            return []
        return [
            Route(
                "/-/password",
                self._handler(password_form),
                methods=["GET"],
                name="password_form",
            ),
            Route(
                "/-/password",
                self._handler(change_password),
                methods=["POST"],
                name="password",
            ),
        ]

    def _api_routes(self) -> list[Route]:
        if not self.api:
            return []
        handler = self._api_handler
        return [
            Route("/-/api", handler(api.index), name="api"),
            Route(
                "/-/api/{view}",
                handler(api.collection),
                methods=["GET", "POST"],
                name="api_collection",
            ),
            Route(
                "/-/api/{view}/actions/{name}",
                handler(api.action),
                methods=["POST"],
                name="api_action",
            ),
            Route(
                "/-/api/{view}/{key}",
                handler(api.item),
                methods=["GET", "PATCH", "DELETE"],
                name="api_item",
            ),
        ]

    def _api_handler(self, endpoint: Any) -> Any:
        """Guard an API endpoint: JSON answers, and tokens as well as sessions."""

        async def handle(request: Request) -> Response:
            self.speak(request)
            try:
                by_token = False
                if self.auth is not None:
                    user, by_token = await self._api_user(request)
                    if user is None:
                        return JSONResponse(
                            {"error": _("Sign in first.")},
                            status_code=401,
                            headers={"WWW-Authenticate": "Bearer"},
                        )
                    await self._keep_user(request, user)
                # A browser sends the session cookie by itself, so a change
                # made with it has to carry the form token as a header.
                if request.method not in SAFE_METHODS and not by_token:
                    sent = request.headers.get(TOKEN_HEADER)
                    if not is_valid(request, sent):
                        return JSONResponse(
                            {
                                "error": _(
                                    "Send the {header} header.", header=TOKEN_HEADER
                                )
                            },
                            status_code=403,
                        )
                answer: Response = await endpoint(self, request)
                return answer
            except (api.ApiError, HTTPException, PermissionDeniedError) as error:
                return api.error_response(error)
            finally:
                await request.close()

        return handle

    async def _keep_user(self, request: Request, user: Any) -> None:
        """Keep the signed in user with the request, and what they may do."""
        assert self.auth is not None
        request.state.user = user
        request.scope["user_record"] = user
        request.scope[USER_KEY] = self.auth.identity(user)
        request.scope[GRANTS_KEY] = await self.auth.grants_for(user)

    async def _api_user(self, request: Request) -> tuple[Any, bool]:
        """Who is calling: a bearer token first, then the session."""
        assert self.auth is not None
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            return await self.auth.authenticate_token(token.strip()), True
        return await self.auth.current_user(request), False

    async def render(
        self,
        name: str,
        request: Request,
        context: dict[str, Any] | None = None,
        status_code: int = 200,
    ) -> Response:
        """Render one of the admin templates."""
        return await self.templates.render(name, request, self, context, status_code)

    async def render_template(
        self,
        name: str,
        request: Request,
        context: dict[str, Any] | None = None,
        status_code: int = 200,
    ) -> Response:
        """Render a template of your own, found in the admin's template dirs.

        The template gets what every page of the admin has, such as the
        sidebar, as well as `context`.

        Args:
            name: The template's path inside one of the template folders.
            request: The request being answered.
            context: More values for the template.
            status_code: The response's status.

        Returns:
            The page, as an HTML response.
        """
        return await self.templates.render(
            name, request, self, context, status_code, own=False
        )

    def _handler(self, endpoint: Any, guarded: bool = True) -> Any:
        checks_user = guarded and self.auth is not None

        async def handle(request: Request) -> Response:
            self.speak(request)
            try:
                if checks_user and self.auth is not None:
                    user = await self.auth.current_user(request)
                    if user is None:
                        return RedirectResponse(Urls(request).login(), status_code=303)
                    await self._keep_user(request, user)
                answer: Response = await endpoint(self, request)
                return answer
            finally:
                # Uploaded files wait in temporary files until the form is
                # closed, which Starlette leaves to the endpoint.
                await request.close()

        return handle

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """Let the admin be mounted like any other ASGI app."""
        await self.app(_with_mount_path(scope), receive, send)


def _with_mount_path(scope: Any) -> Any:
    """The scope with the admin's own path back, where the framework took it out."""
    # Litestar hands a mounted app only the rest of the path, with a slash added,
    # and no root_path, so every link the admin drew would leave it. The path the
    # browser asked for is still in raw_path.
    raw_path = scope.get("raw_path")
    if not raw_path or scope.get("root_path"):
        return scope
    # A test client may leave the query string on it.
    path = unquote(raw_path.decode("latin-1").partition("?")[0])
    asked, given = path.rstrip("/"), scope["path"].rstrip("/")
    if path == scope["path"] or not asked.endswith(given):
        return scope
    return {**scope, "root_path": asked[: len(asked) - len(given)], "path": path}
