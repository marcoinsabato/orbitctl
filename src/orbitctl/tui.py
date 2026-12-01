"""orbit ui: mission control, with Textual. ui.run() starts it when Textual is installed (orbitctl[ui]).

Commands run like orbit on the command line: those that only print scroll in the "output" (or
"log") tab; those that ask something on the terminal (the .env editor, env push, a free command)
suspend the dashboard and run in the terminal, then you come back here.
"""
from __future__ import annotations

import asyncio
import datetime
import math
import os
import shlex
import subprocess
import sys
from collections import deque
from functools import partial

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import Hit, Hits, Provider
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import (Button, DataTable, Footer, Input, Label, OptionList, RichLog, Sparkline, Static,
                             TabbedContent, TabPane, Tree)
from textual.widgets.option_list import Option

from . import envfile, ui
from .config import DB_LABELS, SrvError, list_domains, load_server, load_site

SERVER = "server"
# the tree's nodes: (kind, key). The kinds with a table on the right, and the sites' keys
LIST_NODES = ("sites", "databases", "services", "cronjobs", "backups", "runtimes", "security", "audit", "changes",
              "settings")
SITE_ACTIONS = {"plan", "apply", "deploy", "logs", "restart", "env", "artisan", "backup", "dns", "cert", "open",
                "files"}
FOLDERS = {"sites": ("▤", "Sites"), "databases": ("▦", "Databases"), "services": ("▣", "Services"),
           "cronjobs": ("◷", "Cronjobs"), "backups": ("⟲", "Backups"), "runtimes": ("◇", "Runtimes"),
           "security": ("◈", "Security"), "audit": ("◬", "Audit"), "changes": ("⇄", "Changes"), "settings": ("◍", "Settings")}
SERVICE_STATE = {"active": "ok", "reloading": "warning", "activating": "warning", "deactivating": "warning"}

THEME = Theme(
    name="orbit", dark=True,
    primary="#22d3ee", secondary="#a78bfa", accent="#f472b6",
    foreground="#d6e2ff", background="#060912", surface="#0b1120", panel="#121a2e",
    success="#4ade80", warning="#fbbf24", error="#f87171",
)
COLOR = {"ok": "#4ade80", "warning": "#fbbf24", "error": "#f87171", "dim": "#5b6b8c", None: "#d6e2ff",
         "cyan": "#22d3ee", "violet": "#a78bfa", "pink": "#f472b6"}
GAUGE = {"ok": "#22d3ee", "warning": "#fbbf24", "error": "#f87171"}

LOGO = ("▄▀▀▄ █▀▀▄ █▀▀▄ ▀█▀ ▀█▀",
        "█  █ █▄▄▀ █▀▀▄  █   █ ",
        " ▀▀  ▀  ▀ ▀▀▀  ▀▀▀  ▀ ")
GRADIENT = ("#22d3ee", "#38bdf8", "#60a5fa", "#818cf8", "#a78bfa", "#c084fc", "#e879f9", "#f472b6")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

HELP = """[b #22d3ee]tree[/]
  [b]↑ ↓[/]                 server, Sites (and the sites), Databases, Services, Cronjobs, Backups, Runtimes
  [b]space[/]               opens and closes a folder
  [b]enter[/]               on Sites, Databases, Runtimes, Backups: enters the table
                      there [b]enter[/] on a row opens the actions, [b]esc[/] goes back to the tree
  [b]1-9[/]                 in a menu: the option with that number
  [b]+[/]                   new: site (Sites, with questions by type), database (Databases),
                      version (Runtimes)

[b #22d3ee]Changes: the repository[/]
  [b]g[/] commit            the changes (all, or only the server's), with a message
  [b]p[/] [b]a[/]                 plan and apply of the sites touched or not applied yet
  [b]enter[/]               on a file: diff, editor, discard; on a commit: show, revert

[b #22d3ee]on the selected site[/]
  [b]p[/] plan              what apply would change
  [b]a[/] apply             the plan, then the confirmation
  [b]d[/] deploy            with confirmation
  [b]l[/] logs              nginx, laravel, programs: last lines or live ([b]x[/] stops)
  [b]r[/] restart           all the programs, one, or PHP
  [b]e[/] .env              editor (download, open, send), one variable, names, pull, push
  [b]A[/] artisan           php artisan as the site's user
  [b]f[/] files             a site file (site.env, cron, supervisor.conf…) in the editor, then plan
  [b]b[/] backup  [b]n[/] dns  [b]c[/] cert  [b]o[/] open in the browser

[b #22d3ee]always[/]
  [b]D[/] doctor  [b]S[/] status   [b]M[/] Databases  [b]W[/] Services  [b]C[/] Cronjobs
  [b]B[/] Backups  [b]V[/] Runtimes  [b]U[/] Audit  [b]G[/] Changes  [b],[/] Settings
  [b]:[/] command           any orbit command, in the terminal
  [b]ctrl+p[/]              palette: find a command or a tree node
  [b]1 2 3[/]               status, output, log tabs
  [b]R[/] refresh  [b]q[/] quit

[dim]The status comes from orbit status, sites, doctor and db list --json; status refreshes by itself every minute.[/]"""

def logo() -> Text:
    text = Text()
    width = len(LOGO[0])
    for row, line in enumerate(LOGO):
        for col, ch in enumerate(line):
            text.append(ch, style=f"bold {GRADIENT[min(len(GRADIENT) - 1, col * len(GRADIENT) // width)]}")
        if row < len(LOGO) - 1:
            text.append("\n")
    text.append("\n")
    text.append("mission control", style=f"italic {COLOR['dim']}")
    return text


ORBIT_STEPS = 72        # steps per orbit: with the timer at 0.1 s, one orbit every 7.2 seconds
ORBIT_SIZE = (19, 5)    # columns, rows
PLANET = {**{(dx, -1): "▄" for dx in (-1, 0, 1)}, **{(dx, 0): "█" for dx in (-2, -1, 0, 1, 2)},
          **{(dx, 1): "▀" for dx in (-1, 0, 1)}}
PLANET_COLOR = {-2: "#22d3ee", -1: "#38bdf8", 0: "#818cf8", 1: "#a78bfa", 2: "#c084fc"}
TRAIL = (("✦", "bold #f472b6"), ("•", "#e879f9"), ("·", "#a78bfa"), ("·", "#4c3d7a"))


def orbit_point(angle: float, width: int, height: int) -> tuple[int, int, bool]:
    """Column and row of the satellite on the tilted orbit; True if it passes in front of the planet."""
    cx, cy = (width - 1) / 2, (height - 1) / 2
    x = cx + cx * math.cos(angle)
    y = cy + (cy - 0.4) * math.sin(angle) - 0.4 * math.cos(angle)
    return round(x), max(0, min(height - 1, round(y))), math.sin(angle) >= 0


def orbiter(step: int, steps: int = ORBIT_STEPS, size: tuple[int, int] = ORBIT_SIZE) -> Text:
    """The planet, the dotted orbit and the satellite with its trail: behind the planet it disappears."""
    width, height = size
    cx, cy = width // 2, height // 2
    planet = {(cx + dx, cy + dy): (ch, PLANET_COLOR[dx]) for (dx, dy), ch in PLANET.items()}
    grid: dict[tuple[int, int], tuple[str, str]] = {}

    def put(x: int, y: int, front: bool, ch: str, style: str) -> None:
        if (x, y) in planet and not front:
            return  # behind the planet: not visible
        grid[(x, y)] = (ch, style)

    path = [orbit_point(2 * math.pi * k / 30, width, height) for k in range(30)]
    for x, y, front in path:
        if not front:
            put(x, y, False, "·", "#3a4870")
    grid.update(planet)
    for x, y, front in path:
        if front:
            put(x, y, True, "·", "#5a6fa8")
    for age in reversed(range(len(TRAIL))):
        x, y, front = orbit_point(2 * math.pi * (step - 2 * age) / steps, width, height)
        ch, style = TRAIL[age]
        put(x, y, front, ch, style if front else f"{style.split()[-1]} dim")

    text = Text()
    for y in range(height):
        for x in range(width):
            ch, style = grid.get((x, y), (" ", ""))
            text.append(ch, style=style)
        if y < height - 1:
            text.append("\n")
    return text


def bar(pct: float, width: int, color: str) -> Text:
    filled = max(0, min(width, round(pct * width / 100)))
    return Text.assemble(("▕", COLOR["dim"]), ("█" * filled, color), ("░" * (width - filled), "#1e2a44"),
                         ("▏", COLOR["dim"]))


def gauges_text(status: dict | None) -> Text:
    if status is None:
        return Text("telemetry on its way…", style=COLOR["dim"])
    text = Text()
    for g in ui.gauges(status):
        text.append(f"{g['label']} ", style=f"bold {COLOR['violet']}")
        text.append_text(bar(g["pct"], 16, GAUGE[g["level"]]))
        text.append(f" {g['text']:>5}\n", style=GAUGE[g["level"]])
    for message, level in ui.alerts(status):
        text.append(f"{ui.MARK[level]} {message}  ", style=COLOR[level])
    return text


def rows_table(rows: list[ui.Row]) -> Table:
    table = Table.grid(padding=(0, 2))
    table.add_column(style=f"bold {COLOR['violet']}", no_wrap=True)
    table.add_column()
    for label, value, level in rows:
        table.add_row(label, Text(value, style=COLOR.get(level, COLOR[None])))
    return table


def colorize(line: str) -> Text:
    text = Text.from_ansi(line)
    plain = text.plain.lstrip()
    if plain.startswith("error"):
        text.stylize(f"bold {COLOR['error']}")
    elif plain.startswith(("how to fix", "warning")):
        text.stylize(COLOR["warning"])
    elif plain.startswith("+"):
        text.stylize(COLOR["ok"])
    elif plain.startswith("-"):
        text.stylize(COLOR["error"])
    elif plain.startswith(("~", "@@")):
        text.stylize(COLOR["warning"])
    return text


# --- dialogs --------------------------------------------------------

class Confirm(ModalScreen[bool]):
    BINDINGS = [Binding("y", "answer(True)", "yes"), Binding("n,escape", "answer(False)", "no")]

    def __init__(self, question: str, danger: bool = False):
        super().__init__()
        self.question, self.danger = question, danger

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.question, classes="question")
            with Horizontal(classes="buttons"):
                yield Button("yes  [y]", variant="error" if self.danger else "primary", id="yes")
                yield Button("no  [n]", id="no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


class Pick(ModalScreen["int | None"]):
    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, title: str, options: list[str]):
        super().__init__()
        self.title_text, self.options = title, options

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.title_text, classes="question")
            # the number in front: 1-9 pick the option without arrows
            yield OptionList(*[Option(Text.assemble((f"{i + 1} " if i < 9 else "  ", COLOR["dim"]), o), id=str(i))
                               for i, o in enumerate(self.options)], id="pick")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(int(event.option.id))

    def on_key(self, event) -> None:
        if event.character and event.character in "123456789" and int(event.character) <= len(self.options):
            event.stop()
            self.dismiss(int(event.character) - 1)

    def action_cancel(self) -> None:
        self.dismiss(None)


class Ask(ModalScreen["str | None"]):
    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, question: str, password: bool = False, placeholder: str = ""):
        super().__init__()
        self.question, self.password, self.placeholder = question, password, placeholder

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.question, classes="question")
            yield Input(password=self.password, placeholder=self.placeholder)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class Help(ModalScreen[None]):
    BINDINGS = [Binding("escape,q,question_mark", "close", "close")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="dialog help"):
            yield Static(HELP)

    def action_close(self) -> None:
        self.dismiss(None)


class Grid(DataTable):
    """The tables of Sites, Databases, Runtimes and Backups: esc goes back to the tree."""
    BINDINGS = [Binding("escape", "app.focus_tree", "tree")]


# --- command palette (ctrl+p) ---------------------------------------------------

COMMANDS = (
    ("plan", "plan", "what apply would change"), ("apply", "apply", "the plan, then the confirmation"),
    ("deploy", "deploy", "deploy of the site"), ("logs", "log", "nginx, laravel, programs"),
    ("restart", "restart", "programs or PHP"), ("env", ".env", "editor, variables, pull, push"),
    ("artisan", "artisan", "php artisan as the site's user"), ("backup", "backup", "the site's snapshots"),
    ("dns", "dns", "records at the DNS provider"), ("cert", "cert", "Let's Encrypt certificate"), ("open", "open", "in the browser"),
)
GLOBAL = (
    ("doctor", "doctor", "all the checks"), ("status", "status", "server status"),
    ("refresh", "refresh", "reloads the status"), ("command", "command", "an orbit command in the terminal"),
)

class OrbitCommands(Provider):
    def _hits(self):
        app: OrbitApp = self.app  # type: ignore[assignment]
        d = app.current
        if d != SERVER:
            for action, name, help_text in COMMANDS:
                yield f"{name} {d}", help_text, partial(app.run_action, action)
        for action, name, help_text in GLOBAL:
            yield name, help_text, partial(app.run_action, action)
        for key in app.tree_nodes:
            yield f"vai a {app.node_name(key)}", "selects in the tree", partial(app.select, key)

    async def discover(self) -> Hits:
        for text, help_text, callback in self._hits():
            yield Hit(1, text, callback, help=help_text)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for text, help_text, callback in self._hits():
            score = matcher.match(text)
            if score > 0:
                yield Hit(score, matcher.highlight(text), callback, help=help_text)


# --- l'app --------------------------------------------------------------------

class OrbitApp(App):
    TITLE = "orbit"
    COMMANDS = App.COMMANDS | {OrbitCommands}
    CSS = """
    Screen { background: $background; }
    #banner { height: 6; padding: 0 1; background: $surface; border-bottom: heavy $primary 30%; }
    #orbiter { width: 21; }
    #logo { width: 26; padding-top: 1; }
    #gauges { width: 1fr; padding: 1 0 0 2; }
    #loadbox { width: 34; padding-top: 1; }
    #loadlabel { color: $text-muted; }
    #load { height: 3; }
    #load > .sparkline--max-color { color: $accent; }
    #load > .sparkline--min-color { color: $primary; }
    #sync { width: 26; padding-top: 1; text-align: right; }
    #main { height: 1fr; }
    #nav { width: 44; border: round $primary 40%; border-title-color: $primary; border-title-style: bold;
           background: $surface; }
    #tree { border: none; background: transparent; height: 1fr; padding: 0 1; scrollbar-size-horizontal: 0; }
    #tree > .tree--cursor { background: $primary 25%; }
    #tree > .tree--guides { color: $primary 30%; }
    #grid { height: auto; max-height: 100%; background: transparent; margin-bottom: 1; }
    #tabs { width: 1fr; border: round $secondary 40%; background: $surface; }
    #detail { padding: 0 1; }
    #info { margin: 1 0; }
    #cert { height: auto; margin-bottom: 1; }
    #checks { height: auto; max-height: 100%; background: transparent; }
    #output, #log { background: $background; padding: 0 1; }
    #logbar { height: 1; padding: 0 1; color: $text-muted; }
    ModalScreen { align: center middle; background: $background 70%; }
    .dialog { width: 72; height: auto; max-height: 80%; padding: 1 2; background: $panel;
              border: round $accent; }
    .dialog.help { width: 90; }
    .question { width: 100%; margin-bottom: 1; text-style: bold; color: $primary; }
    .buttons { height: auto; align-horizontal: right; }
    .buttons Button { margin-left: 2; }
    #pick { height: auto; max-height: 20; border: none; background: transparent; }
    """

    BINDINGS = [
        Binding("p", "plan", "plan"), Binding("a", "apply", "apply"), Binding("d", "deploy", "deploy"),
        Binding("l", "logs", "log"), Binding("r", "restart", "restart"), Binding("e", "env", ".env"),
        Binding("V", "goto('runtimes')", "Runtimes", show=False), Binding("colon", "command", "command"),
        Binding("R", "refresh", "refresh"), Binding("question_mark", "help", "help"), Binding("q", "quit", "quit"),
        Binding("A", "artisan", "artisan", show=False), Binding("b", "backup", "backup", show=False),
        Binding("n", "dns", "dns", show=False), Binding("c", "cert", "cert", show=False),
        Binding("o", "open", "open", show=False), Binding("x", "stop", "stop the log", show=False),
        Binding("plus", "new", "new"), Binding("g", "commit", "commit"), Binding("f", "files", "files"),
        Binding("G", "goto('changes')", "Changes", show=False),
        Binding("comma", "goto('settings')", "Settings", show=False),
        Binding("U", "goto('audit')", "Audit", show=False),
        Binding("D", "doctor", "doctor", show=False), Binding("S", "status", "status", show=False),
        Binding("M", "goto('databases')", "Databases", show=False),
        Binding("B", "goto('backups')", "Backups", show=False),
        Binding("W", "goto('services')", "Services", show=False),
        Binding("C", "goto('cronjobs')", "Cronjobs", show=False),
        Binding("1", "tab('status')", show=False), Binding("2", "tab('output')", show=False),
        Binding("3", "tab('log')", show=False),
    ]

    def __init__(self):
        super().__init__()
        self.server = load_server()
        self.host = self.server["HOST"]
        self.domains = list_domains()
        self.node: tuple[str, str | None] = ("site", self.domains[0]) if self.domains else ("server", None)
        self.tree_nodes: dict = {}
        self.databases: list | None = None
        self.runtimes: dict[str, object] = {}
        self.services: dict | None = None
        self.crons: list | None = None
        self.security: dict | None = None
        self.audit: dict | None = None
        self.backup_status: dict | None = None
        self.monitor: dict | None = None
        self.changes: list[dict] = []
        self.commits: list[dict] = []
        self.pending: set[str] = set()  # sites touched by commits made here, to apply
        self.status: dict | None = None
        self.sites: list | None = None
        self.doctor: list | None = None
        self.updated: datetime.datetime | None = None
        self.loads: deque[float] = deque(maxlen=60)
        self.server_lock = asyncio.Lock()  # one orbit at a time: each one replaces the archive on the server
        self.log_proc: asyncio.subprocess.Process | None = None
        self.frame = 0
        # the last session's data: visible at once, until the server answers
        cached, self.cached_at = ui.load_cache(self.host)
        self.fresh: set[str] = set()  # the panels already requested from the server in this session
        for attr in self.CACHED:
            if cached.get(attr) is not None:
                setattr(self, attr, cached[attr])
        self.runtimes = self.runtimes or {}

    # layout

    def compose(self) -> ComposeResult:
        with Horizontal(id="banner"):
            yield Static(orbiter(0), id="orbiter")
            yield Static(logo(), id="logo")
            yield Static(id="gauges")
            with Vertical(id="loadbox"):
                yield Label("load, one dot per minute", id="loadlabel")
                yield Sparkline([0], id="load")
            yield Static(id="sync")
        with Horizontal(id="main"):
            with Vertical(id="nav"):
                yield Tree("servers", id="tree")
            with TabbedContent(id="tabs", initial="status"):
                with TabPane("◉ status", id="status"):
                    with VerticalScroll(id="detail"):
                        yield Static(id="info")
                        yield Static(id="cert")
                        yield Grid(id="grid", cursor_type="row", zebra_stripes=True)
                        yield DataTable(id="checks", cursor_type="none", zebra_stripes=True)
                with TabPane("≡ output", id="output-tab"):
                    yield RichLog(id="output", wrap=True, markup=False, max_lines=5000)
                with TabPane("⟳ log", id="log-tab"):
                    yield Static("no log open: l to choose one", id="logbar")
                    yield RichLog(id="log", wrap=True, markup=False, max_lines=5000)
        yield Footer()

    def on_mount(self) -> None:
        self.register_theme(THEME)
        saved = ui.prefs().get("theme")
        self.theme = saved if saved in self.available_themes else "orbit"
        self.base.query_one("#nav").border_title = "◉ SERVERS"
        self.base.query_one("#tabs").border_title = f"orbit · {self.host}"
        table = self.base.query_one("#checks", DataTable)
        table.add_columns("", "check", "detail", "how to fix")
        self.build_tree()
        self.update_detail()
        self.update_banner()
        self.set_interval(0.1, self.tick)
        self.set_interval(60, self.refresh_status)
        self.base.query_one("#tree", Tree).focus()
        self.refresh_data()

    @property
    def base(self):
        """The main screen: the dialogs sit on top and do not have these widgets."""
        return self.screen_stack[0]

    @property
    def current(self) -> str:
        """The domain of the selected site, or SERVER if no site is selected in the tree."""
        return self.node[1] if self.node[0] == "site" else SERVER

    # data

    # what stays in ~/.cache/orbit between sessions (ui.save_cache)
    CACHED = ("status", "sites", "doctor", "databases", "runtimes", "services", "crons", "security",
              "audit", "backup_status", "monitor")

    def store_cache(self) -> None:
        now = datetime.datetime.now()
        try:
            ui.save_cache(self.host, {attr: getattr(self, attr) for attr in self.CACHED}, now)
        except OSError:
            return  # without a local copy the dashboard works anyway
        self.cached_at = now

    def checks(self, scope: str) -> list[dict] | None:
        if self.doctor is None:
            return None
        return [c for c in self.doctor if c["scope"] == scope]

    def site_info(self, domain: str) -> dict | None:
        return next((s for s in self.sites or [] if s["domain"] == domain), None)

    async def fetch(self, args: list[str]):
        async with self.server_lock:
            data, err = await asyncio.to_thread(ui.fetch, args)
        if err:
            self.notify(err, title="error", severity="error", timeout=8)
        return data

    def set_status(self, data: dict) -> None:
        self.status = data
        self.loads.append(data["load"][0])

    @work(exclusive=True, group="refresh")
    async def refresh_data(self) -> None:
        for attr, args in (("status", ["status"]), ("sites", ["sites"]), ("doctor", ["doctor"]),
                           ("databases", ["db", "list"])):
            data = await self.fetch(args)
            if data is not None:
                self.set_status(data) if attr == "status" else setattr(self, attr, data)
                self.fresh.add(attr)
                self.refresh_labels()
                self.update_detail()
                self.update_banner()
        # the other panels only if opened in this session: the ones from the local copy refresh when opened
        if "runtimes" in self.fresh:
            await self.fetch_runtimes()
        for kind in self.LAZY:
            if self.LAZY[kind][0][0] in self.fresh:
                await self.fetch_lazy(kind)
        self.refresh_git()
        self.updated = datetime.datetime.now()
        self.store_cache()

    # the nodes that read from the server only when opened: attribute and command
    LAZY = {"services": [("services", ["service", "list"])], "cronjobs": [("crons", ["cron", "list"])],
            "security": [("security", ["security", "show"])], "audit": [("audit", ["audit", "show"])],
            "settings": [("backup_status", ["backup", "status"]), ("monitor", ["monitor", "status"])]}

    def lazy_data(self, kind: str):
        return getattr(self, self.LAZY[kind][0][0])

    async def fetch_lazy(self, kind: str) -> None:
        for attr, args in self.LAZY[kind]:
            data = await self.fetch(args)
            if data is not None:
                setattr(self, attr, data)
                self.fresh.add(attr)
                self.refresh_labels()
                if self.node[0] == kind:
                    self.update_detail()
        self.store_cache()

    @work(group="lazy")
    async def load_lazy(self, kind: str) -> None:
        await self.fetch_lazy(kind)

    async def fetch_runtimes(self) -> None:
        for kind, _, _ in ui.RUNTIMES:
            data = await self.fetch([kind, "list"])
            if data is not None:
                self.runtimes[kind] = data
                self.fresh.add("runtimes")
                if self.node[0] == "runtimes":
                    self.update_detail()

    @work(exclusive=True, group="runtimes")
    async def load_runtimes(self) -> None:
        await self.fetch_runtimes()
        self.store_cache()

    @work(exclusive=True, group="databases")
    async def load_databases(self) -> None:
        data = await self.fetch(["db", "list"])
        if data is not None:
            self.databases = data
            self.fresh.add("databases")
            self.refresh_labels()
            if self.node[0] == "databases":
                self.update_detail()
            self.store_cache()

    @work(exclusive=True, group="status")
    async def refresh_status(self) -> None:
        if self.server_lock.locked():
            return  # a command is running: next time
        data = await self.fetch(["status"])
        if data is not None:
            self.set_status(data)
            self.update_banner()

    # drawing

    def tick(self) -> None:
        self.frame += 1
        try:
            sync = self.base.query_one("#sync", Static)
            self.base.query_one("#orbiter", Static).update(orbiter(self.frame))
        except NoMatches:  # the app is closing
            return
        if self.server_lock.locked() and not self.updated and self.cached_at:
            # at startup: the last session's data is shown while the new data arrives
            sync.update(Text(f"{SPINNER[self.frame % len(SPINNER)]} data from {self.cached_at:%d/%m %H:%M}",
                             style=COLOR["cyan"]))
        elif self.server_lock.locked():
            sync.update(Text(f"{SPINNER[self.frame % len(SPINNER)]} talking to the server", style=COLOR["cyan"]))
        elif self.updated:
            sync.update(Text.assemble(("● ", COLOR["ok"]), (f"connected · {self.updated:%H:%M}", COLOR["dim"])))
        elif self.cached_at:
            sync.update(Text(f"○ data from {self.cached_at:%d/%m %H:%M}", style=COLOR["dim"]))
        else:
            sync.update(Text("○ waiting", style=COLOR["dim"]))

    def update_banner(self) -> None:
        try:
            self.base.query_one("#gauges", Static).update(gauges_text(self.status))
        except NoMatches:
            return
        if self.loads:
            self.base.query_one("#load", Sparkline).data = list(self.loads) if len(self.loads) > 1 else [self.loads[0]] * 2

    def build_tree(self) -> None:
        tree = self.base.query_one("#tree", Tree)
        tree.show_root = False
        tree.auto_expand = False  # enter enters the table; space opens and closes
        tree.guide_depth = 3
        server = tree.root.add("", data=("server", None), expand=True)
        self.tree_nodes = {("server", None): server}
        sites = server.add("", data=("sites", None), expand=True)
        self.tree_nodes[("sites", None)] = sites
        for d in self.domains:
            self.tree_nodes[("site", d)] = sites.add_leaf("", data=("site", d))
        for kind in ("databases", "services", "cronjobs", "backups", "runtimes", "security", "audit", "changes",
                     "settings"):
            self.tree_nodes[(kind, None)] = server.add_leaf("", data=(kind, None))
        self.refresh_labels()
        self.call_after_refresh(self.select, self.node)

    def node_name(self, key: tuple) -> str:
        kind, value = key
        return value if kind == "site" else f"server {self.host}" if kind == "server" else FOLDERS[kind][1]

    def refresh_labels(self) -> None:
        if not self.tree_nodes:
            return

        def mark(state: str | None) -> Text:
            return Text(ui.MARK.get(state, "✖") + " ", style=COLOR.get(state, COLOR["dim"]))

        def folder(kind: str, count: str = "", state: str | None = None) -> Text:
            icon, name = FOLDERS[kind]
            text = Text.assemble((f"{icon} ", COLOR["violet"]), (name, "bold"), (count, COLOR["dim"]))
            if state in ("warning", "error"):
                text.append(f" {ui.MARK[state]}", style=COLOR[state])
            return text

        nodes = self.tree_nodes
        nodes[("server", None)].set_label(Text.assemble(mark(ui.worst(self.checks(SERVER))),
                                                        (f"server · {self.host}", f"bold {COLOR['cyan']}")))
        states = [{"status": s} for s in (ui.worst(self.checks(d)) for d in self.domains) if s]
        nodes[("sites", None)].set_label(folder("sites", f" ({len(self.domains)})", ui.worst(states)))
        for d in self.domains:
            nodes[("site", d)].set_label(Text.assemble(mark(ui.worst(self.checks(d))), d))
        count = f" ({len(self.databases)})" if self.databases is not None else ""
        nodes[("databases", None)].set_label(folder("databases", count))
        nodes[("runtimes", None)].set_label(folder("runtimes"))
        services = self.services_states()
        nodes[("services", None)].set_label(folder("services", f" ({len(services)})" if services else "",
                                                   ui.worst([{"status": st} for _, st in services])))
        nodes[("security", None)].set_label(folder("security", "", self.security_state()))
        nodes[("settings", None)].set_label(folder("settings"))
        critical = self.audit_findings(only_critical=True)
        audit_state = None if self.audit is None else "error" if critical else "ok"
        nodes[("audit", None)].set_label(folder("audit", f" ({len(critical)})" if critical else "", audit_state))
        todo = len(self.changes) + len(self.to_apply())
        nodes[("changes", None)].set_label(folder("changes", f" ({todo})" if todo else "", "warning" if todo else None))
        nodes[("cronjobs", None)].set_label(folder("cronjobs", f" ({len(self.crons)})" if self.crons is not None else ""))
        backups = [c for c in self.doctor or [] if c["name"] == "backup"]
        nodes[("backups", None)].set_label(folder("backups", "", ui.worst(backups)))

    def fill_checks(self, scope: str) -> None:
        checks = self.base.query_one("#checks", DataTable)
        checks.clear()
        data = self.checks(scope)
        if data is None:
            checks.add_row(Text("·", style=COLOR["dim"]), Text("checks on their way…", style=COLOR["dim"]), "", "")
            return
        for c in sorted(data, key=lambda c: -ui.RANK.get(c["status"], 2)):
            color = COLOR.get(c["status"], COLOR["error"])
            checks.add_row(Text(ui.MARK.get(c["status"], "?"), style=color), Text(c["name"], style="bold"),
                           Text(c["detail"], style=COLOR["dim"]),
                           Text(c["hint"] if c["status"] != "ok" else "", style=color))

    def fill_grid(self, columns: list[str], rows: list[tuple[str, list]]) -> None:
        grid = self.base.query_one("#grid", DataTable)
        cursor = grid.cursor_row
        grid.clear(columns=True)
        grid.add_columns(*columns)
        for n, (key, cells) in enumerate(rows):
            grid.add_row(*cells, key=key or f"_{n}")  # the rows without actions: unique key, ignored by row_action
        if rows:
            grid.move_cursor(row=min(cursor, len(rows) - 1))

    def update_detail(self) -> None:
        kind, key = self.node
        info_widget, cert_widget = self.base.query_one("#info", Static), self.base.query_one("#cert", Static)
        self.base.query_one("#grid").display = kind in LIST_NODES
        self.base.query_one("#checks").display = kind in ("server", "site")
        cert_widget.update("")
        table_hint = ("keys", "enter goes into the table · enter on a row: actions · esc back to the tree", "dim")
        if kind == "server":
            title, rows = f"◎ server {self.host}", ui.server_rows(self.status)
            self.fill_checks(SERVER)
        elif kind == "site":
            title = f"◉ {key}"
            try:
                site = load_site(key)
            except SrvError as e:
                rows = [("error", e.message, "error")]
            else:
                info = self.site_info(key)
                rows = ui.site_rows(key, info, site, envfile.state(key))
                days = ui.cert_days(info)
                if days is not None:
                    level = "error" if days < 15 else "warning" if days < 30 else "ok"
                    cert_widget.update(Text.assemble(("TLS  ", f"bold {COLOR['violet']}"),
                                                     bar(days * 100 / 90, 30, GAUGE[level]),
                                                     (f" {days} days", GAUGE[level])))
            self.fill_checks(key)
        elif kind == "sites":
            title, rows = "▤ Sites", [("sites", f"{len(self.domains)} in sites/", None),
                                      ("keys", "enter goes into the table · enter on a site opens it", "dim")]
            self.fill_grid(["", "site", "PHP", "certificate", "programs", "last apply"], self.sites_rows())
        elif kind == "databases":
            title = "▦ Databases"
            rows = [("database", f"{len(self.databases)} MySQL and PostgreSQL" if self.databases is not None
                     else "on its way…", None),
                    table_hint, ("new", "+ creates the database of a site with DB=mysql or DB=pgsql in site.env", "dim")]
            self.fill_grid(["database", "engine", "site", "user", "size", "tables"], self.database_rows())
        elif kind == "runtimes":
            title = "◇ Runtimes"
            rows = [("versions", "PHP, Node and Python on the server, and the sites using them", None), table_hint,
                    ("new", "+ installs a version", "dim")]
            self.fill_grid(["", "version", "sites"], self.runtime_rows())
        elif kind == "services":
            title = "▣ Services"
            down = [name for name, st in self.services_states() if st == "error"]
            rows = [("services", "on its way…" if self.services is None else
                     f"stopped: {', '.join(down)}" if down else "all running", "error" if down else None),
                    table_hint, ("restart", "nginx and PHP-FPM go through nginx -t and php-fpm -t first; ssh reload only",
                                 "dim")]
            self.fill_grid(["", "service", "what", "status", "since", "memory"], self.service_rows())
        elif kind == "cronjobs":
            title = "◷ Cronjobs"
            rows = [("cron", f"{len(self.crons)} in /etc/cron.d" if self.crons is not None else "on its way…", None),
                    table_hint, ("edit", "the sites' crons are in sites/<site>/cron: edit, plan, commit, apply",
                                 "dim")]
            self.fill_grid(["owner", "when", "next", "last", "command"], self.cron_rows())
        elif kind == "security":
            title = "◈ Security"
            state = self.security_state()
            rows = [("status", {"ok": "all good", "warning": "to look at", "error": "to fix"}.get(state, "on its way…"),
                     None if state in (None, "ok") else state),
                    ("keys", "enter on a banned IP unbans it · enter on \"reboot\" reboots the server", "dim")]
            self.fill_grid(["", "item", "value", "detail"], self.security_rows())
        elif kind == "audit":
            title = "◬ Audit"
            if self.audit is None:
                rows = [("status", "on its way…", "dim")]
            else:
                found = self.audit_findings()
                active = [f for _, _, f in found if f.get("scope") != "build"]
                by = {s: sum(f["severity"] == s for f in active) for s in ("critical", "high", "medium", "low")}
                sites = sorted({d for d, _, f in found if f["severity"] == "critical" and f.get("scope") != "build"})
                last = max((r["at"] for r in self.audit.values()), default=None)
                rows = [("critical", f"{by['critical']} on {', '.join(sites)}" if sites else "none",
                         "error" if sites else None),
                        ("others", f"{by['high']} high, {by['medium']} medium, {by['low']} low", None),
                        ("build only", f"{len(found) - len(active)} in npm packages only needed for the assets "
                                       "(in grey, at the bottom)", "dim"),
                        ("check", f"last {ui.fmt_date(last)} · every night at 4:00" if last else "never", None),
                        ("keys", "enter on a row: details, OSV in the browser, check again", "dim")]
            self.fill_grid(["", "severity", "site", "what", "version → fixed in", "description"], self.audit_rows())
        elif kind == "settings":
            title = "◍ Settings"
            rows = [("keys", "enter on backup, monitor, dns or theme: actions · keys are typed in the terminal",
                     "dim")]
            self.fill_grid(["", "item", "value"], self.settings_rows())
        elif kind == "changes":
            title = "⇄ Changes"
            touched = ui.affected_sites([c["path"] for c in self.changes], self.domains)
            todo = self.to_apply()
            rows = [("changes", f"{len(self.changes)} uncommitted files" if self.changes else "none: everything committed",
                     "warning" if self.changes else None),
                    ("touch", f"all the sites ({len(touched)})" if touched and len(touched) == len(self.domains)
                     else ", ".join(touched) if touched else "-", None),
                    ("to apply", ", ".join(todo) if todo else "no site", "warning" if todo else None),
                    ("keys", "g commit · p plan and a apply of the touched sites · enter on a row: actions", "dim")]
            self.fill_grid(["", "what", "status", "where"], self.changes_rows())
        else:  # backups
            title = "⟲ Backups"
            server = next((c for c in self.checks(SERVER) or [] if c["name"] == "backup"), None)
            rows = [("backup", server["detail"] if server else "on its way…",
                     None if not server or server["status"] == "ok" else server["status"]), table_hint]
            self.fill_grid(["", "site", "last backup", "how to fix"], self.backup_rows())
        info_widget.update(_stack(Text(title, style=f"bold {COLOR['cyan']}"), rows_table(rows)))

    def sites_rows(self) -> list[tuple[str, list]]:
        rows = []
        for d in self.domains:
            state = ui.worst(self.checks(d))
            info = self.site_info(d) or {}
            try:
                # the sites without PHP (static, nextjs): the type instead of the version
                site = load_site(d)
                php = site.php or site.type
            except SrvError:
                php = "?"
            days = ui.cert_days(info)
            cert = f"{days} days" if days is not None else (info.get("cert") or {}).get("type", "-")
            programs = info.get("programs") or []
            running = sum(p["state"] == "RUNNING" for p in programs)
            applied = (info.get("applied") or {}).get("at")
            rows.append((d, [Text(ui.MARK.get(state, "✖"), style=COLOR.get(state, COLOR["dim"])), Text(d, style="bold"),
                             php, cert, f"{running}/{len(programs)}" if programs else "-",
                             ui.fmt_date(applied) if applied else "-"]))
        return rows

    def database_rows(self) -> list[tuple[str, list]]:
        if self.databases is None:
            return [("", [Text("on its way…", style=COLOR["dim"]), "", "", "", "", ""])]
        return [(db["name"], [Text(db["name"], style="bold"), DB_LABELS.get(db.get("engine"), "-"), db.get("site") or "-",
                              db.get("user") or "-", ui.human_size(db["size"]), str(db["tables"])])
                for db in self.databases]

    def runtime_rows(self) -> list[tuple[str, list]]:
        rows = []
        for kind, label, _ in ui.RUNTIMES:
            data = self.runtimes.get(kind)
            if data is None:
                rows.append((f"{kind}:", [Text(label, style=f"bold {COLOR['violet']}"),
                                          Text("on its way…", style=COLOR["dim"]), ""]))
                continue
            versions = ui.runtime_rows(kind, data)
            if not versions:
                rows.append((f"{kind}:", [Text(label, style=f"bold {COLOR['violet']}"),
                                          Text("none", style=COLOR["dim"]), ""]))
            for version, shown, sites in versions:
                rows.append((f"{kind}:{version}", [Text(label, style=f"bold {COLOR['violet']}"), shown,
                                                   Text(sites, style=COLOR["dim"] if sites == "no site" else "")]))
        return rows

    def refresh_git(self) -> None:
        try:
            self.changes, self.commits = ui.git_changes(), ui.git_log()
        except SrvError as e:
            self.notify(e.message, severity="error")
        self.refresh_labels()

    def to_apply(self) -> list[str]:
        """Sites with the configuration committed but not on the server: doctor ("configuration") and the commits made here."""
        drift = {c["scope"] for c in self.doctor or [] if c["name"] == "configuration" and c["status"] != "ok"}
        return [d for d in self.domains if d in drift or d in self.pending]

    def changes_rows(self) -> list[tuple[str, list]]:
        rows = []
        for c in self.changes:
            sites = ui.affected_sites([c["path"]], self.domains)
            where = "all the sites" if len(sites) > 1 else sites[0] if sites else "-"
            rows.append((f"file:{c['path']}", [Text("●", style=COLOR["warning"]), Text(c["path"], style="bold"),
                                                Text(c["status"], style=COLOR["warning"]), Text(where, style=COLOR["dim"])]))
        if self.commits:
            rows.append(("", [Text(""), Text("latest commits", style=f"bold {COLOR['violet']}"), Text(""), Text("")]))
        for c in self.commits:
            subject = c["subject"] if len(c["subject"]) <= 52 else c["subject"][:51] + "…"
            rows.append((f"commit:{c['hash']}", [Text("◦", style=COLOR["dim"]),
                                                  Text.assemble((c["hash"] + " ", COLOR["violet"]), subject),
                                                  Text(ui.fmt_date(c["date"]), style=COLOR["dim"]),
                                                  Text(c["author"], style=COLOR["dim"])]))
        return rows

    def audit_findings(self, only_critical: bool = False) -> list[tuple[str, int, dict]]:
        """(site, index, finding): by severity first, those only needed by the build at the bottom."""
        order = {s: i for i, s in enumerate(("critical", "high", "medium", "low", "unspecified"))}
        out = []
        for d, r in (self.audit or {}).items():
            for n, f in enumerate(r.get("findings", [])):
                build = f.get("scope") == "build"
                if only_critical and (build or f["severity"] != "critical"):
                    continue
                out.append((d, n, f))
        return sorted(out, key=lambda x: (x[2].get("scope") == "build", order.get(x[2]["severity"], 9), x[0]))

    def audit_rows(self) -> list[tuple[str, list]]:
        if self.audit is None:
            return [("", [Text("on its way…", style=COLOR["dim"]), "", "", "", "", ""])]
        level = {"critical": "error", "high": "warning", "medium": "warning"}
        rows = []
        for d, n, f in self.audit_findings():
            build = f.get("scope") == "build"
            color = COLOR["dim"] if build else COLOR.get(level.get(f["severity"]), COLOR[None])
            what = f["package"] if f["kind"] == "package" else f["id"]
            version = f"{f.get('version', '')} → {', '.join(f.get('fixed') or ['?'])}" if f["kind"] == "package" \
                else ", ".join(f.get("fixed") or [])
            summary = f["summary"] if len(f["summary"]) <= 70 else f["summary"][:69] + "…"
            rows.append((f"{d}|{n}", [Text(ui.MARK.get(level.get(f["severity"]), "·"), style=color),
                                      Text(f["severity"] + (" · build" if build else ""), style=color),
                                      Text(d, style=COLOR["dim"] if build else "bold"), Text(what, style=color),
                                      Text(version, style=COLOR["dim"]), Text(summary, style=COLOR["dim"])]))
        return rows

    def security_state(self) -> str | None:
        if self.security is None:
            return None
        sec = self.security
        if not sec["firewall"]["active"] or sec["ssh"].get("passwordauthentication") == "yes":
            return "error"
        up = sec["updates"]
        return "warning" if up["reboot_required"] or (up["security"] or 0) > 0 else "ok"

    def security_rows(self) -> list[tuple[str, list]]:
        def row(key, level, label, value, detail=""):
            mark = Text(ui.MARK[level], style=COLOR[level]) if level else Text("")
            return (key, [mark, Text(label, style="bold" if level else COLOR["dim"]), Text(str(value)),
                          Text(detail, style=COLOR["dim"])])
        sec = self.security
        if sec is None:
            return [row("", None, "on its way…", "")]
        fw, f2b, ssh, up = sec["firewall"], sec["fail2ban"], sec["ssh"], sec["updates"]
        rows = [row("", "ok" if fw["active"] else "error", "firewall", "active" if fw["active"] else "OFF",
                    fw["default"])]
        rows += [row("", None, "  rule", r["to"], f"{r['action']} from {r['from']}") for r in fw["rules"]]
        rows.append(row("", "ok", "fail2ban", f"{f2b['banned_now']} IPs banned now",
                        f"{f2b['banned_total']} in total · {f2b['failed_now']} attempts in progress"))
        rows += [row(f"ban:{ip}", None, "  banned", ip, "enter to unban") for ip in f2b["banned"]]
        only_keys = ssh.get("passwordauthentication") == "no" and ssh.get("kbdinteractiveauthentication", "no") == "no"
        rows.append(row("", "ok" if only_keys else "error", "ssh",
                        "keys only" if only_keys else "passwords allowed",
                        f"porta {ssh.get('port', '?')} · root {ssh.get('permitrootlogin', '?')} · "
                        f"{ssh.get('maxauthtries', '?')} attempts"))
        rows += [row("", None, "  root key", f"{k['type']} {k['bits']}", f"{k['fingerprint']} {k['comment']}")
                 for k in sec["root_keys"]]
        rows.append(row("", None, "  deploy keys", sum(sec["deploy_keys"].values()),
                        f"{len(sec['deploy_keys'])} users, restricted to the deploy"))
        logins = sec["logins"]
        rows.append(row("", "ok", "logins", f"{logins['failed_24h']} failed attempts in 24 hours",
                        "rejected: keys only"))
        rows += [row("", None, "  logged in", f"{x['user']} from {x['ip']}", ui.fmt_date(x["time"]))
                 for x in logins["accepted"][:5]]
        pending = "?" if up["pending"] is None else f"{up['pending']} pending ({up['security']} security)"
        rows.append(row("", "warning" if (up["security"] or 0) > 0 else "ok", "updates", pending,
                        f"automatic · last run {ui.fmt_date(up['last_auto'])}" if up["last_auto"] else "automatic"))
        if up["reboot_required"]:
            rows.append(row("reboot", "warning", "reboot", "required",
                            ", ".join(up["reboot_packages"][:4]) + (" …" if len(up["reboot_packages"]) > 4 else "")
                            + " · enter to reboot"))
        return rows

    def settings_rows(self) -> list[tuple[str, list]]:
        def row(key, section, label, value, level=None):
            # a unique key per row (the table wants it); the menu only looks at the section, before the colon
            return (f"{key}:{label}" if key else "", [Text(section, style=f"bold {COLOR['violet']}"), Text(label, style="bold"),
                          Text(str(value), style=COLOR.get(level, COLOR[None]))])
        system = (self.status or {}).get("system") or {}
        rows = [row("", "server", "address", f"{self.server['HOST']} (ssh as {self.server.get('SSH_USER', 'root')})"),
                row("", "", "name", system.get("hostname", "…")),
                row("", "", "system", f"{system.get('os', '…')} · kernel {system.get('kernel', '…')}"),
                row("", "", "timezone", system.get("timezone", "…"))]
        b = self.backup_status
        if b is None:
            rows.append(row("backup", "backup", "status", "on its way…", "dim"))
        elif not b["configured"]:
            rows.append(row("backup", "backup", "status", "not configured: enter to configure", "warning"))
        else:
            k = b["keep"]
            rows += [row("backup", "backup", "repository", b["repository"]),
                     row("backup", "", "when", b["schedule"] or "the cron is missing", None if b["schedule"] else "warning"),
                     row("backup", "", "kept", f"{k['daily']} daily, {k['weekly']} weekly, "
                                                     f"{k['monthly']} monthly")]
        m = self.monitor
        if m is None:
            rows.append(row("monitor", "monitor", "status", "on its way…", "dim"))
        elif not m["configured"]:
            rows.append(row("monitor", "monitor", "status", "not configured: enter to configure", "warning"))
        else:
            rows += [row("monitor", "monitor", "alerts", f"ntfy, every {m['every_minutes']} minutes"
                         + ("" if m["cron"] else " (the cron is missing)"), None if m["cron"] else "warning"),
                     row("monitor", "", "last run", ui.fmt_date(m["last_run"]) if m["last_run"] else "never"),
                     row("monitor", "", "problems", ", ".join(p.get("name", "?") for p in m["problems"]) or "none",
                         "warning" if m["problems"] else None)]
        if m and m.get("last_error"):
            rows.append(row("monitor", "", "last error", m["last_error"], "error"))
        from . import dns
        rows.append(row("dns", "dns", "provider", dns.label() + " · keys " + ("present on this computer" if dns.configured()
                                                                 else "missing: enter to configure"),
                        None if dns.configured() else "warning"))
        rows += [row("theme", "dashboard", "theme", self.theme),
                 row("", "", "editor", shlex.join(ui.editor_cmd()) + "  (VISUAL or EDITOR)"),
                 row("", "", "language", "English")]
        return rows

    def services_states(self) -> list[tuple[str, str]]:
        """(name, level) of services and workers, for the tree and the table."""
        if self.services is None:
            return []
        out = [(s["name"], SERVICE_STATE.get(s["active"], "error")) for s in self.services["services"]]
        out += [(w["name"], "ok" if w["state"] == "RUNNING" else "error") for w in self.services["workers"]]
        return out

    def service_rows(self) -> list[tuple[str, list]]:
        if self.services is None:
            return [("", [Text("·", style=COLOR["dim"]), Text("on its way…", style=COLOR["dim"]), "", "", "", ""])]
        rows = []
        for s in self.services["services"]:
            level = SERVICE_STATE.get(s["active"], "error")
            rows.append((f"unit:{s['name']}", [
                Text(ui.MARK[level], style=COLOR[level]), Text(s["name"], style="bold"),
                Text(s["description"], style=COLOR["dim"]), Text(f"{s['active']}/{s['sub']}", style=COLOR[level]),
                ui.fmt_date(s["since"]) if s["since"] else "-",
                ui.human_size(s["memory"]) if s["memory"] is not None else "-"]))
        for w in self.services["workers"]:
            level = "ok" if w["state"] == "RUNNING" else "error"
            rows.append((f"worker:{w['name']}", [
                Text(ui.MARK[level], style=COLOR[level]), Text(f"worker {w['program']}", style="bold"),
                Text(w["site"] or "-", style=COLOR["dim"]), Text(w["state"], style=COLOR[level]),
                Text(w["info"], style=COLOR["dim"]), ""]))
        return rows

    def cron_rows(self) -> list[tuple[str, list]]:
        if self.crons is None:
            return [("", [Text("on its way…", style=COLOR["dim"]), "", "", "", ""])]
        rows = []
        order = {"site": 0, "orbit": 1, "system": 2}
        for c in sorted(self.crons, key=lambda c: (order.get(c["kind"], 3), c["id"])):
            owner = c["site"] or f"{c['kind']} · {c['file'].removeprefix('srv-')}"
            style = "bold" if c["kind"] == "site" else COLOR["violet"] if c["kind"] == "orbit" else COLOR["dim"]
            command = c["command"] if len(c["command"]) <= 60 else c["command"][:59] + "…"
            rows.append((c["id"], [Text(owner, style=style), c["human"],
                                   ui.fmt_date(c["next"]) if c["next"] else "-",
                                   ui.fmt_date(c["last"]) if c["last"] else Text("-", style=COLOR["dim"]),
                                   Text(command, style=COLOR["dim"])]))
        return rows

    def backup_rows(self) -> list[tuple[str, list]]:
        rows = []
        for d in self.domains:
            check = next((c for c in self.checks(d) or [] if c["name"] == "backup"), None)
            state = check["status"] if check else None
            rows.append((d, [Text(ui.MARK.get(state, "·"), style=COLOR.get(state, COLOR["dim"])), Text(d, style="bold"),
                             Text(check["detail"] if check else "on its way…", style=COLOR["dim"]),
                             Text(check["hint"] if check and state != "ok" else "", style=COLOR.get(state, ""))]))
        return rows

    def select(self, key: tuple) -> None:
        node = self.tree_nodes.get(key)
        if node is None:
            return
        if node.parent is not None:
            node.parent.expand()
        self.base.query_one("#tree", Tree).move_cursor(node)
        self.set_node(key)

    def set_node(self, key: tuple) -> None:
        self.node = key
        self.update_detail()
        self.refresh_bindings()
        # what is there comes from the local copy or from before: shown, and refreshed once per session
        if key[0] == "runtimes" and "runtimes" not in self.fresh:
            self.load_runtimes()
        if key[0] == "databases" and "databases" not in self.fresh:
            self.load_databases()
        if key[0] in self.LAZY and self.LAZY[key[0]][0][0] not in self.fresh:
            self.load_lazy(key[0])
        if key[0] == "changes":
            self.refresh_git()
            self.update_detail()

    @on(Tree.NodeHighlighted, "#tree")
    def on_tree_highlighted(self, event: Tree.NodeHighlighted) -> None:
        if event.node.data and event.node.data != self.node:
            self.set_node(event.node.data)

    @on(Tree.NodeSelected, "#tree")
    def on_tree_selected(self, event: Tree.NodeSelected) -> None:
        if event.node.data and event.node.data[0] in LIST_NODES:
            self.base.query_one("#grid", DataTable).focus()

    def action_focus_tree(self) -> None:
        self.base.query_one("#tree", Tree).focus()

    def action_goto(self, kind: str) -> None:
        self.select((kind, None))

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        # the site keys work only on a site; + only where there is something to create
        if action in ("plan", "apply"):
            return self.node[0] in ("site", "changes")
        if action == "commit":
            return self.node[0] == "changes"
        if action in SITE_ACTIONS:
            return self.node[0] == "site"
        if action == "new":
            return self.node[0] in ("sites", "site", "databases", "runtimes")
        return True

    def action_tab(self, name: str) -> None:
        self.base.query_one("#tabs", TabbedContent).active = {"status": "status", "output": "output-tab",
                                                          "log": "log-tab"}[name]

    # commands

    def site(self) -> str | None:
        if self.current == SERVER:
            self.notify("choose a site in the list", severity="warning")
            return None
        return self.current

    async def stream(self, args: list[str], target: str = "output", stdin: bytes | None = None,
                     local: bool = False) -> tuple[int, list[str]]:
        """orbit <args> (or, with local, a local command like git) with the output scrolling in the output tab
        (or log). Returns the code and the lines."""
        log = self.base.query_one(f"#{target}", RichLog)
        self.action_tab(target)
        if self.server_lock.locked() and not local:
            log.write(Text("… waiting for the other command to finish", style=COLOR["dim"]))
        lines: list[str] = []
        lock = asyncio.Lock() if local else self.server_lock  # git on your computer does not touch the server
        async with lock:
            log.write(Text.assemble(("\n❯ ", COLOR["pink"]),
                                    (shlex.join(args) if local else f"orbit {shlex.join(args)}", f"bold {COLOR['cyan']}"),
                                    (f"   {datetime.datetime.now():%H:%M:%S}", COLOR["dim"])))
            cmd = list(args) if local else [ui.ORBIT[0], "-u", *ui.ORBIT[1:], *args]
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, cwd=ui.PROJECT,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUNBUFFERED": "1"})
            if stdin is not None:
                proc.stdin.write(stdin)
                await proc.stdin.drain()
                proc.stdin.close()
            async for raw in proc.stdout:
                line = raw.decode(errors="replace").rstrip("\n")
                lines.append(line)
                log.write(colorize(line))
            code = await proc.wait()
        log.write(Text("✓ done", style=COLOR["ok"]) if code == 0 else Text(f"✗ exited with code {code}",
                                                                              style=COLOR["error"]))
        return code, lines

    def in_terminal(self, fn) -> None:
        """Suspends the dashboard: fn uses the terminal (editor, input). Then you come back here."""
        with self.suspend():
            try:
                fn()
            except KeyboardInterrupt:
                print()
            ui.pause()
        self.update_detail()

    async def ask(self, screen) -> object:
        return await self.push_screen_wait(screen)

    @work
    async def action_plan(self) -> None:
        if self.node[0] == "changes":
            targets = sorted(set(ui.affected_sites([c["path"] for c in self.changes], self.domains)) | set(self.to_apply()))
            if not targets:
                self.notify("no site touched by changes or to apply")
            for d in [d for d in self.domains if d in targets]:
                await self.stream(["plan", d])
            return
        if d := self.site():
            await self.stream(["plan", d])

    @work
    async def action_apply(self) -> None:
        if self.node[0] == "changes":
            await self.apply_sites(self.to_apply())
            return
        if not (d := self.site()):
            return
        code, lines = await self.stream(["plan", d])
        if code != 0:
            return
        if lines and lines[-1].endswith("no changes"):
            self.notify(f"{d}: nothing to apply")
            return
        if await self.ask(Confirm(f"Apply the configuration to {d}?")):
            code, _ = await self.stream(["apply", d])
            self.notify(f"apply of {d}: " + ("done" if code == 0 else "failed"),
                        severity="information" if code == 0 else "error")
            self.refresh_data()

    @work
    async def action_deploy(self) -> None:
        if (d := self.site()) and await self.ask(Confirm(f"Deploy {d}?")):
            code, _ = await self.stream(["deploy", d])
            self.notify(f"deploy of {d}: " + ("done" if code == 0 else "failed"),
                        severity="information" if code == 0 else "error")
            self.refresh_data()

    @work
    async def action_cert(self) -> None:
        if (d := self.site()) and await self.ask(Confirm(f"Let's Encrypt certificate for {d}? Only after the DNS switch.")):
            await self.stream(["cert", d])
            self.refresh_data()

    def programs(self, d: str) -> list[str]:
        user = load_site(d).user
        return [p["name"].removeprefix(f"{user}-") for p in (self.site_info(d) or {}).get("programs") or []]

    @work
    async def action_logs(self) -> None:
        if not (d := self.site()):
            return
        kinds = ["nginx", "laravel", *self.programs(d)]
        options = [f"{k}: live" for k in kinds] + [f"{k}: last 300 lines" for k in kinds]
        i = await self.ask(Pick(f"logs of {d}", options))
        if i is None:
            return
        if i >= len(kinds):
            await self.stream(["logs", d, kinds[i - len(kinds)], "-n", "300"], target="log")
        else:
            self.follow(["logs", d, kinds[i], "-n", "50", "-f"], f"{kinds[i]} of {d}")

    @work(exclusive=True, group="follow")
    async def follow(self, args: list[str], title: str) -> None:
        """A live log in the log tab (orbit logs … -f, orbit service logs … -f); x stops it."""
        await self.stop_log()
        log, logbar = self.base.query_one("#log", RichLog), self.base.query_one("#logbar", Static)
        self.action_tab("log")
        logbar.update(Text.assemble(("● live ", COLOR["error"]), (title, "bold"),
                                    ("   x to stop", COLOR["dim"])))
        log.write(Text(f"\n❯ orbit {shlex.join(args)}", style=f"bold {COLOR['cyan']}"))
        async with self.server_lock:  # only for the start: then it is tail on the server
            self.log_proc = proc = await asyncio.create_subprocess_exec(
                ui.ORBIT[0], "-u", *ui.ORBIT[1:], *args,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            first = await proc.stdout.readline()
        if first:
            log.write(colorize(first.decode(errors="replace").rstrip("\n")))
        async for raw in proc.stdout:
            log.write(colorize(raw.decode(errors="replace").rstrip("\n")))
        await proc.wait()
        logbar.update(Text(f"log {title} closed", style=COLOR["dim"]))

    async def stop_log(self) -> None:
        if self.log_proc and self.log_proc.returncode is None:
            self.log_proc.terminate()
            try:
                await asyncio.wait_for(self.log_proc.wait(), 5)
            except asyncio.TimeoutError:
                self.log_proc.kill()
        self.log_proc = None

    async def action_stop(self) -> None:
        await self.stop_log()

    @work
    async def action_restart(self) -> None:
        if not (d := self.site()):
            return
        programs = self.programs(d)
        options = (["all the programs"] if programs else []) + programs + ["php (PHP-FPM reload)"]
        i = await self.ask(Pick(f"restart of {d}", options))
        if i is None:
            return
        what = [] if options[i] == "all the programs" else ["php"] if i == len(options) - 1 else [options[i]]
        await self.stream(["restart", d, *what])
        self.refresh_data()

    @work
    async def action_env(self) -> None:
        if not (d := self.site()):
            return
        state = envfile.state(d)
        local = f"sites/{d}/.env"
        options = [("edit in the editor: " + ("reopen the copy with the changes, then send" if state == "modified"
                                                else "download, open, send"), "edit"),
                   ("set a variable (the value is not shown)", "set"),
                   ("remove a variable", "unset"),
                   ("the variable names", "keys")]
        if state != "modified":
            options.append((f"download to {local} (pull)", "pull"))
        else:
            options += [("send to the server (push)", "push"), ("download again, discarding the changes (pull --force)", "force")]
        if state is not None:
            options.append((f"remove {local} from this computer", "forget"))
        i = await self.ask(Pick(f".env of {d}", [label for label, _ in options]))
        if i is None:
            return
        action = options[i][1]
        if action == "edit":
            self.in_terminal(lambda: ui.env_edit(d))
        elif action == "push":
            self.in_terminal(lambda: ui.env_push(d))
        elif action == "set":
            key = await self.ask(Ask(f"env set {d}: variable name", placeholder="MAIL_PASSWORD"))
            if not key:
                return
            value = await self.ask(Ask(f"value of {key.strip()} (not shown, not kept anywhere)", password=True))
            if value is None:
                return
            code, _ = await self.stream(["env", "set", d, key.strip()], stdin=value.encode())
            if code == 0:
                await self.optimize(d)
        elif action == "unset":
            key = await self.ask(Ask(f"env unset {d}: variable name"))
            if key and await self.ask(Confirm(f"Remove {key.strip()} from the .env of {d}?", danger=True)):
                code, _ = await self.stream(["env", "unset", d, key.strip(), "--yes"])
                if code == 0:
                    await self.optimize(d)
        elif action == "keys":
            await self.stream(["env", "keys", d])
        elif action == "pull":
            await self.stream(["env", "pull", d])
        elif action == "force":
            if await self.ask(Confirm(f"Discard the changes in {local} and download again?", danger=True)):
                await self.stream(["env", "pull", d, "--force"])
        elif action == "forget":
            if state != "modified" or await self.ask(Confirm(f"{local} has unsent changes: discard them?", danger=True)):
                envfile.remove_local(d)
                self.notify(f"removed {local} from this computer")
        self.update_detail()

    async def optimize(self, d: str) -> None:
        """After a change to the .env: optimize for Laravel, a restart for Next.js (Site.env_reload)."""
        todo = load_site(d).env_reload()
        if todo and await self.ask(Confirm(f"Lancio {todo[0]}?")):
            await self.stream(todo[1])

    @work
    async def action_artisan(self) -> None:
        if (d := self.site()) and (cmd := await self.ask(Ask(f"orbit artisan {d} --", placeholder="migrate:status"))):
            await self.stream(["artisan", d, "--", *shlex.split(cmd)])

    @work
    async def action_backup(self) -> None:
        if d := self.site():
            await self.stream(["backup", "list", d])

    @work
    async def action_dns(self) -> None:
        if d := self.site():
            await self.stream(["dns", "show", d])

    def action_open(self) -> None:
        if d := self.site():
            subprocess.Popen(["open", f"https://{d}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @work
    async def action_doctor(self) -> None:
        await self.stream(["doctor"])

    @work
    async def action_status(self) -> None:
        await self.stream(["status"])

    def action_refresh(self) -> None:
        self.refresh_data()

    def action_help(self) -> None:
        self.push_screen(Help())

    @work
    async def action_command(self) -> None:
        cmd = await self.ask(Ask("orbit … (runs in the terminal, then you come back here)", placeholder="backup run example.com"))
        if cmd:
            args = shlex.split(cmd)
            self.in_terminal(lambda: ui.orbit(*args))
            self.refresh_data()

    # Changes: commit, revert, apply of the touched sites

    async def apply_sites(self, sites: list[str]) -> None:
        """plan of each site; if any changes, one confirmation and apply of those."""
        server_changes = [c for c in self.changes if c["path"].split("/")[0] in remote_paths()]
        if server_changes:
            self.notify("commit first (g): apply only starts with the changes committed", severity="warning", timeout=8)
            return
        if not sites:
            self.notify("no site to apply")
            return
        changed = []
        for d in sites:
            code, lines = await self.stream(["plan", d])
            if code == 0 and not (lines and lines[-1].endswith("no changes")):
                changed.append(d)
            elif code == 0:
                self.pending.discard(d)
        if not changed:
            self.notify("nothing to apply")
            self.refresh_labels()
            return
        if await self.ask(Confirm(f"Apply the configuration to {', '.join(changed)}?")):
            for d in changed:
                code, _ = await self.stream(["apply", d])
                if code == 0:
                    self.pending.discard(d)
                self.notify(f"apply of {d}: " + ("done" if code == 0 else "failed"),
                            severity="information" if code == 0 else "error")
            self.refresh_data()
        self.refresh_labels()

    @work
    async def action_commit(self) -> None:
        self.refresh_git()
        if not self.changes:
            self.notify("nothing to commit")
            return
        paths = [c["path"] for c in self.changes]
        server = [p for p in paths if p.split("/")[0] in remote_paths()]
        if server and len(server) < len(paths):
            i = await self.ask(Pick("commit", [f"all the changes ({len(paths)} files)",
                                                  f"only the server's ({len(server)} files: sites, templates, keys…)"]))
            if i is None:
                return
            if i == 1:
                paths = server
        sites = ui.affected_sites(paths, self.domains)
        default = f"config: {', '.join(sites)}" if 0 < len(sites) <= 3 else "config: all the sites" if sites else "docs"
        message = await self.ask(Ask(f"commit message ({len(paths)} files; enter for the suggested one)",
                                     placeholder=default))
        if message is None:
            return
        message = message.strip() or default
        if not await self.ask(Confirm(f"Commit {len(paths)} files: «{message}»?")):
            return
        code, _ = await self.stream(["git", "add", "--", *paths], local=True)
        if code == 0:
            code, _ = await self.stream(["git", "commit", "-m", message, "--", *paths], local=True)
        self.refresh_git()
        self.update_detail()
        if code != 0:
            return
        self.pending |= set(sites)
        self.refresh_labels()
        if sites and await self.ask(Confirm(f"Plan and apply of {', '.join(sites)}?")):
            await self.apply_sites([d for d in self.domains if d in sites])
        self.update_detail()

    async def file_menu(self, path: str) -> None:
        change = next((c for c in self.changes if c["path"] == path), None)
        if change is None:
            return
        new = change["code"] == "??"
        options = ["diff", "open in the editor", "remove the new file" if new else "discard the changes (back to the commit)"]
        i = await self.ask(Pick(path, options))
        if i == 0:
            cmd = ["git", "diff", "--no-index", "--", "/dev/null", path] if new else ["git", "diff", "HEAD", "--", path]
            await self.stream(cmd, local=True)
        elif i == 1:
            self.in_terminal(lambda: subprocess.call([*ui.editor_cmd(), os.path.join(ui.PROJECT, path)]))
        elif i == 2 and await self.ask(Confirm(f"{options[2].capitalize()}: {path}?", danger=True)):
            if new:
                os.remove(os.path.join(ui.PROJECT, path))
            else:
                await self.stream(["git", "checkout", "HEAD", "--", path], local=True)
        self.refresh_git()
        self.update_detail()

    async def commit_menu(self, h: str) -> None:
        c = next((x for x in self.commits if x["hash"] == h), None)
        if c is None:
            return
        i = await self.ask(Pick(f"{h} {c['subject']}", ["show the commit", "revert: a commit that undoes it"]))
        if i == 0:
            await self.stream(["git", "show", "--stat", "--patch", h], local=True)
        elif i == 1:
            if self.changes:
                self.notify("commit or discard the open changes first", severity="warning")
                return
            if not await self.ask(Confirm(f"Undo «{c['subject']}» with a revert commit?", danger=True)):
                return
            code, _ = await self.stream(["git", "revert", "--no-edit", h], local=True)
            if code != 0:
                self.notify("revert failed: in the terminal, git revert --abort", severity="error", timeout=10)
            else:
                files = ui._git("show", "--name-only", "--format=", h).split()
                sites = ui.affected_sites(files, self.domains)
                self.pending |= set(sites)
                if sites and await self.ask(Confirm(f"Plan and apply of {', '.join(sites)}?")):
                    await self.apply_sites([d for d in self.domains if d in sites])
            self.refresh_git()
            self.update_detail()

    @work
    async def action_files(self) -> None:
        if not (d := self.site()):
            return
        folder = os.path.join(ui.PROJECT, "sites", d)
        options = [f + ("" if os.path.exists(os.path.join(folder, f)) else "   (new)") for f in ui.SITE_FILES]
        i = await self.ask(Pick(f"files of {d} (docs/site-config.md)", options))
        if i is None:
            return
        path = os.path.join(folder, ui.SITE_FILES[i])
        self.in_terminal(lambda: subprocess.call([*ui.editor_cmd(), path]))
        self.refresh_git()
        if any(c["path"] == f"sites/{d}/{ui.SITE_FILES[i]}" for c in self.changes):
            await self.stream(["plan", d])
            self.notify("on Changes (G): g to commit, then apply", timeout=8)

    # the table rows (enter) and + for new ones

    @on(DataTable.RowSelected, "#grid")
    def on_grid_row(self, event: DataTable.RowSelected) -> None:
        self.row_action(event.row_key.value)

    @work
    async def row_action(self, key: str | None) -> None:
        kind = self.node[0]
        if not key or key.startswith("_"):
            return
        if kind == "sites":
            self.select(("site", key))
            self.action_focus_tree()
        elif kind == "databases":
            await self.database_menu(key)
        elif kind == "runtimes":
            await self.runtime_menu(key)
        elif kind == "backups":
            await self.backup_menu(key)
        elif kind == "services":
            await self.service_menu(key)
        elif kind == "cronjobs":
            await self.cron_menu(key)
        elif kind == "security":
            await self.security_menu(key)
        elif kind == "settings":
            await self.settings_menu(key)
        elif kind == "audit":
            await self.audit_menu(key)
        elif kind == "changes":
            what, value = key.split(":", 1)
            await (self.file_menu(value) if what == "file" else self.commit_menu(value))

    async def database_menu(self, name: str) -> None:
        db = next((x for x in self.databases or [] if x["name"] == name), None)
        if not db or not db.get("site"):
            self.notify(f"{name} does not belong to a site in sites/: use the CLI", severity="warning")
            return
        d = db["site"]
        options = ["dump to a local file", "new password (also in the site's .env)", "console (mysql or psql), in the terminal",
                   "import a dump (replaces the data)", "delete database and user"]
        i = await self.ask(Pick(f"database {name} · {d}", options))
        if i == 0:
            default = os.path.expanduser(f"~/Downloads/{name}-{datetime.date.today():%Y%m%d}.sql.gz")
            path = await self.ask(Ask("dump to (enter for the suggested path)", placeholder=default))
            if path is not None:
                await self.stream(["db", "dump", d, "-o", os.path.expanduser(path.strip() or default)])
        elif i == 1:
            if await self.ask(Confirm(f"New password for {name}? It also goes into the .env of {d}.")):
                code, _ = await self.stream(["db", "password", d, "--yes"])
                if code == 0:
                    await self.optimize(d)
        elif i == 2:
            self.in_terminal(lambda: ui.orbit("db", "shell", d))
        elif i == 3:
            path = await self.ask(Ask(f"import into {name}: .sql or .sql.gz file", placeholder="~/Downloads/dump.sql.gz"))
            if path and await self.ask(Confirm(f"Replace the data of {name} with {path.strip()}? "
                                               "orbit makes a backup first.", danger=True)):
                await self.stream(["db", "import", d, os.path.expanduser(path.strip()), "--yes"])
        elif i == 4:
            typed = await self.ask(Ask(f"To delete {name} (orbit makes a backup first) type its name"))
            if typed is not None and typed.strip() == name:
                await self.stream(["db", "drop", d, "--yes"])
                self.load_databases()
            elif typed is not None:
                self.notify("different name: nothing done", severity="warning")

    async def runtime_menu(self, key: str) -> None:
        kind, version = key.split(":", 1)
        if not version:
            return
        label = next(name for k, name, _ in ui.RUNTIMES if k == kind)
        options = ["remove (first shows what it removes)"] + (["update to the latest patch"] if kind != "php" else [])
        i = await self.ask(Pick(f"{label} {version}", options))
        if i == 0:
            # without --yes it shows what it removes, or why it cannot (a site uses it)
            code, _ = await self.stream([kind, "remove", version])
            if code == 0 and await self.ask(Confirm(f"Remove {label} {version} from the server?", danger=True)):
                await self.stream([kind, "remove", version, "--yes"])
                self.load_runtimes()
        elif i == 1 and await self.ask(Confirm(f"Update {label} to the latest patch?")):
            await self.stream([kind, "update"])
            self.load_runtimes()

    async def audit_menu(self, key: str) -> None:
        d, _, n = key.partition("|")
        try:
            f = self.audit[d]["findings"][int(n)]
        except (KeyError, IndexError, ValueError, TypeError):
            return
        what = f.get("package") or f["id"]
        options = ["details", "check this site again", "check all the sites now"]
        if f.get("url"):
            options.insert(1, "open on osv.dev")
        i = await self.ask(Pick(f"{what} · {d}", options))
        if i is None:
            return
        choice = options[i]
        if choice == "details":
            log = self.base.query_one("#output", RichLog)
            self.action_tab("output")
            log.write(Text.assemble(("\n◬ ", COLOR["pink"]), (f"{what} {f.get('version', '')}", f"bold {COLOR['cyan']}"),
                                    (f"   {d} · {f['severity']}" + (" · build only" if f.get("scope") == "build" else ""),
                                     COLOR["dim"])))
            log.write(f["summary"])
            if f.get("fixed"):
                log.write(Text(f"fix: {', '.join(f['fixed'])}", style=COLOR["ok"]))
            if f.get("aliases") or f.get("url"):
                log.write(Text(" ".join([f["id"], *f.get("aliases", [])]) + (f"  {f['url']}" if f.get("url") else ""),
                               style=COLOR["dim"]))
            if f["kind"] == "package":
                tool = "composer update" if f["ecosystem"] == "Packagist" else "npm update" \
                    if f["ecosystem"] == "npm" else "uv lock --upgrade-package"
                log.write(Text(f"in the site's repository: {tool} {f['package']}, commit, deploy", style=COLOR["dim"]))
        elif choice == "open on osv.dev":
            subprocess.Popen(["open", f["url"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            await self.stream(["audit", "run", d] if choice == "check this site again" else ["audit", "run", "--all"])
            await self.fetch_lazy("audit")
            self.refresh_data()

    async def security_menu(self, key: str) -> None:
        if key.startswith("ban:"):
            ip = key[4:]
            if await self.ask(Confirm(f"Unban {ip} in fail2ban?")):
                await self.stream(["security", "unban", ip])
                await self.fetch_lazy("security")
        elif key == "reboot":
            typed = await self.ask(Ask(f"Reboot of server {self.host}: the sites stay down for a minute or two. "
                                       "Type reboot to confirm"))
            if typed is not None and typed.strip().lower() == "reboot":
                code, _ = await self.stream(["reboot", "--yes"])
                if code == 0:
                    self.notify("the server is back in a minute or two: refreshing in 120 seconds", timeout=10)
                    self.set_timer(120, self.refresh_data)
            elif typed is not None:
                self.notify("nothing done", severity="warning")

    async def settings_menu(self, key: str) -> None:
        key = key.split(":", 1)[0]
        if key == "backup":
            options = ["backup of all the sites now", "repository integrity check",
                       "configure the storage (in the terminal: keys and password)"]
            i = await self.ask(Pick("backup", options))
            if i == 0 and await self.ask(Confirm("Back up all the sites now?")):
                await self.stream(["backup", "run", "--all"])
            elif i == 1:
                await self.stream(["backup", "check"])
            elif i == 2:
                current = (self.backup_status or {}).get("repository") or ""
                repo = await self.ask(Ask("repository restic", placeholder=current or "s3:https://<region>.digitaloceanspaces.com/<bucket>/orbit"))
                repo = (repo or "").strip() or current
                if repo:
                    self.in_terminal(lambda: ui.orbit("backup", "init", repo))
                    await self.fetch_lazy("settings")
        elif key == "monitor":
            options = ["send a test notification", "a round of checks now", "configure ntfy (in the terminal)"]
            i = await self.ask(Pick("monitor", options))
            if i == 0:
                await self.stream(["monitor", "test"])
            elif i == 1:
                await self.stream(["monitor", "run"])
            elif i == 2:
                self.in_terminal(lambda: ui.orbit("monitor", "init"))
                await self.fetch_lazy("settings")
        elif key == "dns":
            from . import dns
            i = await self.ask(Pick(f"dns on {dns.label()}", ["the account's zones", "configure the keys (in the terminal)"]))
            if i == 0:
                await self.stream(["dns", "list"])
            elif i == 1:
                self.in_terminal(lambda: ui.orbit("dns", "init"))
                self.update_detail()
        elif key == "theme":
            themes = sorted(self.available_themes)
            i = await self.ask(Pick("dashboard theme", themes))
            if i is not None:
                self.theme = themes[i]
                ui.save_prefs(theme=themes[i])
                self.update_detail()

    async def service_menu(self, key: str) -> None:
        what, name = key.split(":", 1)
        if what == "worker":
            w = next((x for x in (self.services or {}).get("workers", []) if x["name"] == name), None)
            if not w or not w["site"]:
                self.notify(f"{name} does not belong to a site in sites/", severity="warning")
                return
            d, prog = w["site"], w["program"]
            i = await self.ask(Pick(f"worker {prog} · {d}", ["restart", "logs: live", "logs: last 300 lines"]))
            if i == 0 and await self.ask(Confirm(f"Restart worker {prog} of {d}?")):
                await self.stream(["restart", d, prog])
                await self.fetch_lazy("services")
            elif i == 1:
                self.follow(["logs", d, prog, "-n", "50", "-f"], f"{prog} of {d}")
            elif i == 2:
                await self.stream(["logs", d, prog, "-n", "300"], target="log")
            return
        s = next((x for x in (self.services or {}).get("services", []) if x["name"] == name), None)
        if s is None:
            return
        options = []
        if s["reload"]:
            options.append(("reload: rereads the configuration, without interrupting", "reload"))
        if s["restart"]:
            options.append(("restart: stops and starts again (interrupts for a moment)", "restart"))
        options += [("logs: live", "follow"), ("logs: last 300 lines", "logs")]
        i = await self.ask(Pick(f"{name} · {s['description']}", [label for label, _ in options]))
        if i is None:
            return
        action = options[i][1]
        if action in ("reload", "restart"):
            if await self.ask(Confirm(f"{action} of {name}?", danger=action == "restart")):
                code, _ = await self.stream(["service", action, name])
                self.notify(f"{action} of {name}: " + ("done" if code == 0 else "failed"),
                            severity="information" if code == 0 else "error")
                await self.fetch_lazy("services")
        elif action == "follow":
            self.follow(["service", "logs", name, "-n", "50", "-f"], name)
        else:
            await self.stream(["service", "logs", name, "-n", "300"], target="log")

    async def cron_menu(self, key: str) -> None:
        c = next((x for x in self.crons or [] if x["id"] == key), None)
        if c is None:
            return
        options = [("run now, as the cron's user", "run"), ("the whole line", "show")]
        if c["site"]:
            options.append((f"edit sites/{c['site']}/cron in the editor, then plan", "edit"))
        i = await self.ask(Pick(f"{c['site'] or c['kind']} · {c['human']}", [label for label, _ in options]))
        if i is None:
            return
        action = options[i][1]
        if action == "run":
            if await self.ask(Confirm(f"Run now, as {c['user']}: {c['command'][:80]}?")):
                await self.stream(["cron", "run", c["id"]])
                await self.fetch_lazy("cronjobs")
        elif action == "show":
            log = self.base.query_one("#output", RichLog)
            self.action_tab("output")
            log.write(Text.assemble(("\n◷ ", COLOR["pink"]), (c["id"], f"bold {COLOR['cyan']}"),
                                    (f"   {c['human']}", COLOR["dim"])))
            log.write(f"{c['schedule']} {c['user']} {c['command']}")
        else:
            path = os.path.join(ui.PROJECT, "sites", c["site"], "cron")
            self.in_terminal(lambda: subprocess.call([*ui.editor_cmd(), path]))
            code, _ = await self.stream(["plan", c["site"]])
            if code == 0:
                self.notify(f"then: git commit, and apply of {c['site']} (a on the site)", timeout=10)

    async def backup_menu(self, d: str) -> None:
        options = ["the site's snapshots", "backup now", "restore the latest snapshot (replaces the data)",
                   "backup of all the sites now", "repository integrity check"]
        i = await self.ask(Pick(f"backup of {d}", options))
        if i == 0:
            await self.stream(["backup", "list", d])
        elif i == 1 and await self.ask(Confirm(f"Back up {d} now?")):
            await self.stream(["backup", "run", d])
            self.refresh_data()
        elif i == 2:
            typed = await self.ask(Ask(f"The restore replaces .env, database and storage/app of {d}: type the domain"))
            if typed is not None and typed.strip() == d:
                await self.stream(["backup", "restore", d, "--yes"])
            elif typed is not None:
                self.notify("different domain: nothing done", severity="warning")
        elif i == 3 and await self.ask(Confirm("Back up all the sites now?")):
            await self.stream(["backup", "run", "--all"])
            self.refresh_data()
        elif i == 4:
            await self.stream(["backup", "check"])

    @work
    async def action_new(self) -> None:
        kind = self.node[0]
        if kind in ("sites", "site"):
            await self.new_site()
        elif kind == "databases":
            existing = {db.get("site") for db in self.databases or []}
            candidates = []
            for d in self.domains:
                try:
                    if load_site(d).db and d not in existing:
                        candidates.append(d)
                except SrvError:
                    pass
            if not candidates:
                self.notify("no site without a database: first DB=mysql or DB=pgsql in sites/<site>/site.env and commit",
                            severity="warning", timeout=8)
                return
            i = await self.ask(Pick("new database for", candidates))
            if i is not None and await self.ask(Confirm(
                    f"Create the {load_site(candidates[i]).db_label} database and user of {candidates[i]}?")):
                await self.stream(["db", "create", candidates[i]])
                self.load_databases()
        elif kind == "runtimes":
            i = await self.ask(Pick("install", [label for _, label, _ in ui.RUNTIMES]))
            if i is None:
                return
            rkind, label, example = ui.RUNTIMES[i]
            version = await self.ask(Ask(f"orbit {rkind} install: version", placeholder=example))
            if version and await self.ask(Confirm(f"Install {label} {version.strip()} on the server?")):
                await self.stream([rkind, "install", version.strip()])
                self.load_runtimes()

    async def site_questions(self) -> list[str] | None:
        """The questions for a new site; the orbit site new arguments, or None if cancelled (esc)."""
        domain = await self.ask(Ask("new site: main domain", placeholder="example.com"))
        domain = (domain or "").strip().lower()
        if not domain:
            return None
        if domain in self.domains:
            self.notify(f"{domain} is already in sites/", severity="warning")
            return None
        i = await self.ask(Pick(f"type of {domain}", [f"{name:<8} {text}" for name, text in ui.SITE_TYPES]))
        if i is None:
            return None
        kind = ui.SITE_TYPES[i][0]
        repo = await self.ask(Ask("repository, ssh address", placeholder="git@github.com:user/repo.git"))
        if not (repo or "").strip():
            return None
        branch = await self.ask(Ask("branch (enter for main)", placeholder="main"))
        if branch is None:
            return None
        answers = {"branch": branch.strip()}
        if kind in ("laravel", "php"):
            php = await self.ask(Ask("PHP version (enter for 8.4)", placeholder="8.4"))
            if php is None:
                return None
            answers["php"] = php.strip()
        if kind != "static":
            options = ["SQLite" if kind == "laravel" else "none", "MySQL", "PostgreSQL"]
            i = await self.ask(Pick("database", options))
            if i is None:
                return None
            answers["db"] = ("", "mysql", "pgsql")[i]
        if kind != "nextjs":
            options = ["nothing: the assets are in the repository", "npm ci and npm run build"]
            if kind == "laravel":
                options.append("Inertia SSR: build:ssr and the program in supervisor")
            i = await self.ask(Pick("frontend", options))
            if i is None:
                return None
            answers["frontend"] = ui.FRONTENDS[i]
        if kind in ("php", "static"):
            webroot = await self.ask(Ask("nginx's root inside the site folder (enter for the folder itself)",
                                         placeholder="dist" if answers["frontend"] else "public"))
            if webroot is None:
                return None
            answers["webroot"] = webroot.strip()
        if kind == "nextjs":
            from . import site as sitecmd

            port = await self.ask(Ask("local port of next start (enter for the first free one)",
                                      placeholder=sitecmd.free_port()))
            if port is None:
                return None
            answers["port"] = port.strip()
        return ui.site_new_args(domain, kind, repo.strip(), **answers)

    async def new_site(self) -> None:
        """New site: orbit site new, the files to look at, commit, orbit site create, deploy. A confirmation at each step."""
        args = await self.site_questions()
        if args is None:
            return
        domain, kind = args[2], args[4]
        if not await self.ask(Confirm(f"Create sites/{domain}/ ({kind})? Only in this repository, the server comes later")):
            return
        code, _ = await self.stream(args)
        if code != 0:
            return
        site_dir = os.path.join(ui.PROJECT, "sites", domain)
        if os.path.isdir(site_dir):
            # the written files, to read before the commit
            await self.stream(["tail", "-n", "+1", *sorted(os.path.join("sites", domain, f) for f in os.listdir(site_dir))],
                              local=True)
            self.add_site(domain)
        self.refresh_git()
        path = f"sites/{domain}"
        if not await self.ask(Confirm(f"Commit {path}/: «feat: {domain}»?")):
            self.notify(f"the files are in {path}/ (Changes): then g to commit and : site create {domain}", timeout=10)
            return
        code, _ = await self.stream(["git", "add", "--", path], local=True)
        if code == 0:
            code, _ = await self.stream(["git", "commit", "-m", f"feat: {domain}", "--", path], local=True)
        self.refresh_git()
        if code != 0:
            return
        if not await self.ask(Confirm(f"Create {domain} on the server? User, deploy key on GitHub, clone and apply")):
            self.notify(f"whenever you want: : site create {domain}", timeout=10)
            return
        code, _ = await self.stream(["site", "create", domain])
        self.refresh_data()
        if code != 0:
            return
        if kind != "static":
            # without a .env the deploy fails: Laravel has no APP_KEY, the others miss their variables
            self.notify(f"{domain} created. Before the deploy, the .env: e (.env) on the site, or : site migrate {domain}; "
                        "then d to deploy", timeout=15)
            return
        if await self.ask(Confirm(f"{domain} created. Deploy now?")):
            code, _ = await self.stream(["deploy", domain])
            self.notify(f"deploy of {domain}: " + ("done" if code == 0 else "failed"),
                        severity="information" if code == 0 else "error")
            self.refresh_data()

    def add_site(self, domain: str) -> None:
        """The new site in the tree, in its place in alphabetical order."""
        if domain in self.domains or domain not in list_domains():
            return
        sites = self.tree_nodes[("sites", None)]
        before = [d for d in self.domains if d < domain]
        if before:
            node = sites.add_leaf("", data=("site", domain), after=self.tree_nodes[("site", before[-1])])
        elif self.domains:
            node = sites.add_leaf("", data=("site", domain), before=self.tree_nodes[("site", self.domains[0])])
        else:
            node = sites.add_leaf("", data=("site", domain))
        self.domains = sorted(self.domains + [domain])
        self.tree_nodes[("site", domain)] = node
        self.refresh_labels()
        self.select(("site", domain))

    async def action_quit(self) -> None:
        await self.stop_log()
        self.exit()


def remote_paths() -> set[str]:
    """The folders and files apply wants committed (remote.SERVER_PATHS)."""
    from .remote import SERVER_PATHS
    return set(SERVER_PATHS)


def _stack(title: Text, table: Table) -> Table:
    outer = Table.grid()
    outer.add_row(title)
    outer.add_row(Text(""))
    outer.add_row(table)
    return outer


def main() -> int:
    OrbitApp().run()
    return 0
