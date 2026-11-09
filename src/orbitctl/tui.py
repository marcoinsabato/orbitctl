"""orbit ui: mission control, con Textual. Lo avvia ui.run() dentro il .venv del repository.

I comandi girano come ./orbit: quelli che stampano e basta scorrono nella scheda "output" (o
"log"); quelli che chiedono qualcosa sul terminale (l'editor del .env, env push, un comando
libero) sospendono la dashboard e girano nel terminale, poi si torna qui.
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
from .config import SrvError, list_domains, load_server, load_site

SERVER = "server"
# i nodi dell'albero: (tipo, chiave). I tipi con una tabella a destra, e i tasti dei siti
LIST_NODES = ("sites", "databases", "services", "cronjobs", "backups", "runtimes", "security", "audit", "changes",
              "settings")
SITE_ACTIONS = {"plan", "apply", "deploy", "logs", "restart", "env", "artisan", "backup", "dns", "cert", "open",
                "files"}
FOLDERS = {"sites": ("▤", "Sites"), "databases": ("▦", "Databases"), "services": ("▣", "Services"),
           "cronjobs": ("◷", "Cronjobs"), "backups": ("⟲", "Backups"), "runtimes": ("◇", "Runtimes"),
           "security": ("◈", "Security"), "audit": ("◬", "Audit"), "changes": ("⇄", "Changes"), "settings": ("◍", "Settings")}
SERVICE_STATE = {"active": "ok", "reloading": "avviso", "activating": "avviso", "deactivating": "avviso"}

THEME = Theme(
    name="orbit", dark=True,
    primary="#22d3ee", secondary="#a78bfa", accent="#f472b6",
    foreground="#d6e2ff", background="#060912", surface="#0b1120", panel="#121a2e",
    success="#4ade80", warning="#fbbf24", error="#f87171",
)
COLOR = {"ok": "#4ade80", "avviso": "#fbbf24", "errore": "#f87171", "dim": "#5b6b8c", None: "#d6e2ff",
         "cyan": "#22d3ee", "violet": "#a78bfa", "pink": "#f472b6"}
GAUGE = {"ok": "#22d3ee", "avviso": "#fbbf24", "errore": "#f87171"}

LOGO = ("▄▀▀▄ █▀▀▄ █▀▀▄ ▀█▀ ▀█▀",
        "█  █ █▄▄▀ █▀▀▄  █   █ ",
        " ▀▀  ▀  ▀ ▀▀▀  ▀▀▀  ▀ ")
GRADIENT = ("#22d3ee", "#38bdf8", "#60a5fa", "#818cf8", "#a78bfa", "#c084fc", "#e879f9", "#f472b6")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

HELP = """[b #22d3ee]albero[/]
  [b]↑ ↓[/]                 server, Sites (e i siti), Databases, Services, Cronjobs, Backups, Runtimes
  [b]spazio[/]              apre e chiude una cartella
  [b]invio[/]               su Sites, Databases, Runtimes, Backups: entra nella tabella
                      lì [b]invio[/] su una riga apre le azioni, [b]esc[/] torna all'albero
  [b]1-9[/]                 in un menu: l'opzione con quel numero
  [b]+[/]                   nuovo: sito (Sites, con domande per tipo), database (Databases),
                      versione (Runtimes)

[b #22d3ee]Changes: il repository[/]
  [b]g[/] commit            delle modifiche (tutte, o solo quelle del server), con il messaggio
  [b]p[/] [b]a[/]                 plan e apply dei siti toccati o non ancora applicati
  [b]invio[/]               su un file: diff, editor, annulla; su un commit: mostra, torna indietro

[b #22d3ee]sul sito scelto[/]
  [b]p[/] plan              cosa cambierebbe apply
  [b]a[/] apply             il plan, poi la conferma
  [b]d[/] deploy            con conferma
  [b]l[/] log               nginx, laravel, processi: ultime righe o in diretta ([b]x[/] ferma)
  [b]r[/] riavvia           tutti i processi, uno, o PHP
  [b]e[/] .env              editor (scarica, apri, manda), una variabile, nomi, pull, push
  [b]A[/] artisan           php artisan come utente del sito
  [b]f[/] file              un file del sito (site.env, cron, supervisor.conf…) nell'editor, poi plan
  [b]b[/] backup  [b]n[/] dns  [b]c[/] cert  [b]o[/] apri nel browser

[b #22d3ee]sempre[/]
  [b]D[/] doctor  [b]S[/] status   [b]M[/] Databases  [b]W[/] Services  [b]C[/] Cronjobs
  [b]B[/] Backups  [b]V[/] Runtimes  [b]U[/] Audit  [b]G[/] Changes  [b],[/] Settings
  [b]:[/] comando           un comando orbit qualunque, nel terminale
  [b]ctrl+p[/]              palette: cerca un comando o un nodo dell'albero
  [b]1 2 3[/]               schede stato, output, log
  [b]R[/] aggiorna  [b]q[/] esci

[dim]Lo stato arriva da orbit status, sites, doctor e db list --json; status si aggiorna da solo ogni minuto.[/]"""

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


ORBIT_STEPS = 72        # passi per giro: con il timer a 0,1 s, un giro ogni 7,2 secondi
ORBIT_SIZE = (19, 5)    # colonne, righe
PLANET = {**{(dx, -1): "▄" for dx in (-1, 0, 1)}, **{(dx, 0): "█" for dx in (-2, -1, 0, 1, 2)},
          **{(dx, 1): "▀" for dx in (-1, 0, 1)}}
PLANET_COLOR = {-2: "#22d3ee", -1: "#38bdf8", 0: "#818cf8", 1: "#a78bfa", 2: "#c084fc"}
TRAIL = (("✦", "bold #f472b6"), ("•", "#e879f9"), ("·", "#a78bfa"), ("·", "#4c3d7a"))


def orbit_point(angle: float, width: int, height: int) -> tuple[int, int, bool]:
    """Colonna e riga del satellite sull'orbita inclinata; True se passa davanti al pianeta."""
    cx, cy = (width - 1) / 2, (height - 1) / 2
    x = cx + cx * math.cos(angle)
    y = cy + (cy - 0.4) * math.sin(angle) - 0.4 * math.cos(angle)
    return round(x), max(0, min(height - 1, round(y))), math.sin(angle) >= 0


def orbiter(step: int, steps: int = ORBIT_STEPS, size: tuple[int, int] = ORBIT_SIZE) -> Text:
    """Il pianeta, l'orbita a puntini e il satellite con la scia: dietro al pianeta sparisce."""
    width, height = size
    cx, cy = width // 2, height // 2
    planet = {(cx + dx, cy + dy): (ch, PLANET_COLOR[dx]) for (dx, dy), ch in PLANET.items()}
    grid: dict[tuple[int, int], tuple[str, str]] = {}

    def put(x: int, y: int, front: bool, ch: str, style: str) -> None:
        if (x, y) in planet and not front:
            return  # dietro al pianeta: non si vede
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
        return Text("telemetria in arrivo…", style=COLOR["dim"])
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
    if plain.startswith("errore"):
        text.stylize(f"bold {COLOR['errore']}")
    elif plain.startswith(("come fare", "attenzione")):
        text.stylize(COLOR["avviso"])
    elif plain.startswith("+"):
        text.stylize(COLOR["ok"])
    elif plain.startswith("-"):
        text.stylize(COLOR["errore"])
    elif plain.startswith(("~", "@@")):
        text.stylize(COLOR["avviso"])
    return text


# --- finestre di dialogo --------------------------------------------------------

class Confirm(ModalScreen[bool]):
    BINDINGS = [Binding("s,y", "answer(True)", "sì"), Binding("n,escape", "answer(False)", "no")]

    def __init__(self, question: str, danger: bool = False):
        super().__init__()
        self.question, self.danger = question, danger

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.question, classes="question")
            with Horizontal(classes="buttons"):
                yield Button("sì  [s]", variant="error" if self.danger else "primary", id="yes")
                yield Button("no  [n]", id="no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


class Pick(ModalScreen["int | None"]):
    BINDINGS = [Binding("escape", "cancel", "annulla")]

    def __init__(self, title: str, options: list[str]):
        super().__init__()
        self.title_text, self.options = title, options

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.title_text, classes="question")
            # il numero davanti: 1-9 scelgono l'opzione senza frecce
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
    BINDINGS = [Binding("escape", "cancel", "annulla")]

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
    BINDINGS = [Binding("escape,q,question_mark", "close", "chiudi")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="dialog help"):
            yield Static(HELP)

    def action_close(self) -> None:
        self.dismiss(None)


class Grid(DataTable):
    """Le tabelle di Sites, Databases, Runtimes e Backups: esc torna all'albero."""
    BINDINGS = [Binding("escape", "app.focus_tree", "albero")]


# --- palette dei comandi (ctrl+p) ---------------------------------------------------

COMMANDS = (
    ("plan", "plan", "cosa cambierebbe apply"), ("apply", "apply", "il plan, poi la conferma"),
    ("deploy", "deploy", "deploy del sito"), ("logs", "log", "nginx, laravel, processi"),
    ("restart", "riavvia", "processi o PHP"), ("env", ".env", "editor, variabili, pull, push"),
    ("artisan", "artisan", "php artisan come utente del sito"), ("backup", "backup", "gli snapshot del sito"),
    ("dns", "dns", "record su OVH"), ("cert", "cert", "certificato Let's Encrypt"), ("open", "apri", "nel browser"),
)
GLOBAL = (
    ("doctor", "doctor", "tutti i controlli"), ("status", "status", "stato del server"),
    ("refresh", "aggiorna", "rilegge lo stato"), ("command", "comando", "un comando orbit nel terminale"),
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
            yield f"vai a {app.node_name(key)}", "sceglie nell'albero", partial(app.select, key)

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
        Binding("l", "logs", "log"), Binding("r", "restart", "riavvia"), Binding("e", "env", ".env"),
        Binding("V", "goto('runtimes')", "Runtimes", show=False), Binding("colon", "command", "comando"),
        Binding("R", "refresh", "aggiorna"), Binding("question_mark", "help", "aiuto"), Binding("q", "quit", "esci"),
        Binding("A", "artisan", "artisan", show=False), Binding("b", "backup", "backup", show=False),
        Binding("n", "dns", "dns", show=False), Binding("c", "cert", "cert", show=False),
        Binding("o", "open", "apri", show=False), Binding("x", "stop", "ferma il log", show=False),
        Binding("plus", "new", "nuovo"), Binding("g", "commit", "commit"), Binding("f", "files", "file"),
        Binding("G", "goto('changes')", "Changes", show=False),
        Binding("comma", "goto('settings')", "Settings", show=False),
        Binding("U", "goto('audit')", "Audit", show=False),
        Binding("D", "doctor", "doctor", show=False), Binding("S", "status", "status", show=False),
        Binding("M", "goto('databases')", "Databases", show=False),
        Binding("B", "goto('backups')", "Backups", show=False),
        Binding("W", "goto('services')", "Services", show=False),
        Binding("C", "goto('cronjobs')", "Cronjobs", show=False),
        Binding("1", "tab('stato')", show=False), Binding("2", "tab('output')", show=False),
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
        self.pending: set[str] = set()  # siti toccati da commit fatti qui, da applicare
        self.status: dict | None = None
        self.sites: list | None = None
        self.doctor: list | None = None
        self.updated: datetime.datetime | None = None
        self.loads: deque[float] = deque(maxlen=60)
        self.server_lock = asyncio.Lock()  # un orbit alla volta: ognuno sostituisce il repository sul server
        self.log_proc: asyncio.subprocess.Process | None = None
        self.frame = 0
        # i dati dell'ultima sessione: si vedono subito, finché il server non risponde
        cached, self.cached_at = ui.load_cache(self.host)
        self.fresh: set[str] = set()  # i pannelli già chiesti al server in questa sessione
        for attr in self.CACHED:
            if cached.get(attr) is not None:
                setattr(self, attr, cached[attr])
        self.runtimes = self.runtimes or {}

    # struttura

    def compose(self) -> ComposeResult:
        with Horizontal(id="banner"):
            yield Static(orbiter(0), id="orbiter")
            yield Static(logo(), id="logo")
            yield Static(id="gauges")
            with Vertical(id="loadbox"):
                yield Label("carico, un punto al minuto", id="loadlabel")
                yield Sparkline([0], id="load")
            yield Static(id="sync")
        with Horizontal(id="main"):
            with Vertical(id="nav"):
                yield Tree("servers", id="tree")
            with TabbedContent(id="tabs", initial="stato"):
                with TabPane("◉ stato", id="stato"):
                    with VerticalScroll(id="detail"):
                        yield Static(id="info")
                        yield Static(id="cert")
                        yield Grid(id="grid", cursor_type="row", zebra_stripes=True)
                        yield DataTable(id="checks", cursor_type="none", zebra_stripes=True)
                with TabPane("≡ output", id="output-tab"):
                    yield RichLog(id="output", wrap=True, markup=False, max_lines=5000)
                with TabPane("⟳ log", id="log-tab"):
                    yield Static("nessun log aperto: l per sceglierne uno", id="logbar")
                    yield RichLog(id="log", wrap=True, markup=False, max_lines=5000)
        yield Footer()

    def on_mount(self) -> None:
        self.register_theme(THEME)
        saved = ui.prefs().get("theme")
        self.theme = saved if saved in self.available_themes else "orbit"
        self.base.query_one("#nav").border_title = "◉ SERVERS"
        self.base.query_one("#tabs").border_title = f"orbit · {self.host}"
        table = self.base.query_one("#checks", DataTable)
        table.add_columns("", "controllo", "dettaglio", "come fare")
        self.build_tree()
        self.update_detail()
        self.update_banner()
        self.set_interval(0.1, self.tick)
        self.set_interval(60, self.refresh_status)
        self.base.query_one("#tree", Tree).focus()
        self.refresh_data()

    @property
    def base(self):
        """La schermata principale: le finestre di dialogo stanno sopra e non hanno questi widget."""
        return self.screen_stack[0]

    @property
    def current(self) -> str:
        """Il dominio del sito scelto, o SERVER se nell'albero non c'è un sito."""
        return self.node[1] if self.node[0] == "site" else SERVER

    # dati

    # quello che resta in ~/.cache/orbit tra una sessione e l'altra (ui.save_cache)
    CACHED = ("status", "sites", "doctor", "databases", "runtimes", "services", "crons", "security",
              "audit", "backup_status", "monitor")

    def store_cache(self) -> None:
        now = datetime.datetime.now()
        try:
            ui.save_cache(self.host, {attr: getattr(self, attr) for attr in self.CACHED}, now)
        except OSError:
            return  # senza copia locale la dashboard funziona lo stesso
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
            self.notify(err, title="errore", severity="error", timeout=8)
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
        # gli altri pannelli solo se aperti in questa sessione: quelli della copia locale si aggiornano all'apertura
        if "runtimes" in self.fresh:
            await self.fetch_runtimes()
        for kind in self.LAZY:
            if self.LAZY[kind][0][0] in self.fresh:
                await self.fetch_lazy(kind)
        self.refresh_git()
        self.updated = datetime.datetime.now()
        self.store_cache()

    # i nodi che leggono dal server solo quando si aprono: attributo e comando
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
            return  # c'è un comando in corso: al prossimo giro
        data = await self.fetch(["status"])
        if data is not None:
            self.set_status(data)
            self.update_banner()

    # disegno

    def tick(self) -> None:
        self.frame += 1
        try:
            sync = self.base.query_one("#sync", Static)
            self.base.query_one("#orbiter", Static).update(orbiter(self.frame))
        except NoMatches:  # l'app si sta chiudendo
            return
        if self.server_lock.locked() and not self.updated and self.cached_at:
            # all'avvio: si vedono i dati dell'ultima sessione mentre arrivano quelli nuovi
            sync.update(Text(f"{SPINNER[self.frame % len(SPINNER)]} dati di {self.cached_at:%d/%m %H:%M}",
                             style=COLOR["cyan"]))
        elif self.server_lock.locked():
            sync.update(Text(f"{SPINNER[self.frame % len(SPINNER)]} in contatto col server", style=COLOR["cyan"]))
        elif self.updated:
            sync.update(Text.assemble(("● ", COLOR["ok"]), (f"agganciato · {self.updated:%H:%M}", COLOR["dim"])))
        elif self.cached_at:
            sync.update(Text(f"○ dati di {self.cached_at:%d/%m %H:%M}", style=COLOR["dim"]))
        else:
            sync.update(Text("○ in attesa", style=COLOR["dim"]))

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
        tree.auto_expand = False  # invio entra nella tabella; spazio apre e chiude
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
            if state in ("avviso", "errore"):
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
        audit_state = None if self.audit is None else "errore" if critical else "ok"
        nodes[("audit", None)].set_label(folder("audit", f" ({len(critical)})" if critical else "", audit_state))
        todo = len(self.changes) + len(self.to_apply())
        nodes[("changes", None)].set_label(folder("changes", f" ({todo})" if todo else "", "avviso" if todo else None))
        nodes[("cronjobs", None)].set_label(folder("cronjobs", f" ({len(self.crons)})" if self.crons is not None else ""))
        backups = [c for c in self.doctor or [] if c["name"] == "backup"]
        nodes[("backups", None)].set_label(folder("backups", "", ui.worst(backups)))

    def fill_checks(self, scope: str) -> None:
        checks = self.base.query_one("#checks", DataTable)
        checks.clear()
        data = self.checks(scope)
        if data is None:
            checks.add_row(Text("·", style=COLOR["dim"]), Text("controlli in arrivo…", style=COLOR["dim"]), "", "")
            return
        for c in sorted(data, key=lambda c: -ui.RANK.get(c["status"], 2)):
            color = COLOR.get(c["status"], COLOR["errore"])
            checks.add_row(Text(ui.MARK.get(c["status"], "?"), style=color), Text(c["name"], style="bold"),
                           Text(c["detail"], style=COLOR["dim"]),
                           Text(c["hint"] if c["status"] != "ok" else "", style=color))

    def fill_grid(self, columns: list[str], rows: list[tuple[str, list]]) -> None:
        grid = self.base.query_one("#grid", DataTable)
        cursor = grid.cursor_row
        grid.clear(columns=True)
        grid.add_columns(*columns)
        for n, (key, cells) in enumerate(rows):
            grid.add_row(*cells, key=key or f"_{n}")  # le righe senza azioni: chiave unica, ignorata da row_action
        if rows:
            grid.move_cursor(row=min(cursor, len(rows) - 1))

    def update_detail(self) -> None:
        kind, key = self.node
        info_widget, cert_widget = self.base.query_one("#info", Static), self.base.query_one("#cert", Static)
        self.base.query_one("#grid").display = kind in LIST_NODES
        self.base.query_one("#checks").display = kind in ("server", "site")
        cert_widget.update("")
        table_hint = ("tasti", "invio entra nella tabella · invio su una riga: azioni · esc torna all'albero", "dim")
        if kind == "server":
            title, rows = f"◎ server {self.host}", ui.server_rows(self.status)
            self.fill_checks(SERVER)
        elif kind == "site":
            title = f"◉ {key}"
            try:
                site = load_site(key)
            except SrvError as e:
                rows = [("errore", e.message, "errore")]
            else:
                info = self.site_info(key)
                rows = ui.site_rows(key, info, site, envfile.state(key))
                days = ui.cert_days(info)
                if days is not None:
                    level = "errore" if days < 15 else "avviso" if days < 30 else "ok"
                    cert_widget.update(Text.assemble(("TLS  ", f"bold {COLOR['violet']}"),
                                                     bar(days * 100 / 90, 30, GAUGE[level]),
                                                     (f" {days} giorni", GAUGE[level])))
            self.fill_checks(key)
        elif kind == "sites":
            title, rows = "▤ Sites", [("siti", f"{len(self.domains)} in sites/", None),
                                      ("tasti", "invio entra nella tabella · invio su un sito lo apre", "dim")]
            self.fill_grid(["", "sito", "PHP", "certificato", "processi", "ultimo apply"], self.sites_rows())
        elif kind == "databases":
            title = "▦ Databases"
            rows = [("database", f"{len(self.databases)} MySQL" if self.databases is not None else "in arrivo…", None),
                    table_hint, ("nuovo", "+ crea il database di un sito con DB=mysql in site.env", "dim")]
            self.fill_grid(["database", "sito", "utente", "dimensione", "tabelle"], self.database_rows())
        elif kind == "runtimes":
            title = "◇ Runtimes"
            rows = [("versioni", "PHP, Node e Python sul server, e i siti che le usano", None), table_hint,
                    ("nuova", "+ installa una versione", "dim")]
            self.fill_grid(["", "versione", "siti"], self.runtime_rows())
        elif kind == "services":
            title = "▣ Services"
            down = [name for name, st in self.services_states() if st == "errore"]
            rows = [("servizi", "in arrivo…" if self.services is None else
                     f"fermi: {', '.join(down)}" if down else "tutti attivi", "errore" if down else None),
                    table_hint, ("riavvio", "nginx e PHP-FPM passano prima da nginx -t e php-fpm -t; ssh solo reload",
                                 "dim")]
            self.fill_grid(["", "servizio", "cosa", "stato", "da", "memoria"], self.service_rows())
        elif kind == "cronjobs":
            title = "◷ Cronjobs"
            rows = [("cron", f"{len(self.crons)} in /etc/cron.d" if self.crons is not None else "in arrivo…", None),
                    table_hint, ("modifica", "i cron dei siti sono in sites/<sito>/cron: modifica, plan, commit, apply",
                                 "dim")]
            self.fill_grid(["di", "quando", "prossima", "ultima", "comando"], self.cron_rows())
        elif kind == "security":
            title = "◈ Security"
            state = self.security_state()
            rows = [("stato", {"ok": "a posto", "avviso": "da guardare", "errore": "da sistemare"}.get(state, "in arrivo…"),
                     None if state in (None, "ok") else state),
                    ("tasti", "invio su un IP bloccato lo sblocca · invio su \"riavvio\" riavvia il server", "dim")]
            self.fill_grid(["", "voce", "valore", "dettaglio"], self.security_rows())
        elif kind == "audit":
            title = "◬ Audit"
            if self.audit is None:
                rows = [("stato", "in arrivo…", "dim")]
            else:
                found = self.audit_findings()
                active = [f for _, _, f in found if f.get("scope") != "build"]
                by = {s: sum(f["severity"] == s for f in active) for s in ("critica", "alta", "media", "bassa")}
                sites = sorted({d for d, _, f in found if f["severity"] == "critica" and f.get("scope") != "build"})
                last = max((r["at"] for r in self.audit.values()), default=None)
                rows = [("critici", f"{by['critica']} su {', '.join(sites)}" if sites else "nessuno",
                         "errore" if sites else None),
                        ("altri", f"{by['alta']} alti, {by['media']} medi, {by['bassa']} bassi", None),
                        ("solo build", f"{len(found) - len(active)} nei pacchetti npm che servono solo agli asset "
                                       "(in grigio, in fondo)", "dim"),
                        ("controllo", f"ultimo {ui.fmt_date(last)} · ogni notte alle 4:00" if last else "mai", None),
                        ("tasti", "invio su una riga: dettagli, OSV nel browser, controlla di nuovo", "dim")]
            self.fill_grid(["", "gravità", "sito", "cosa", "versione → corretta in", "descrizione"], self.audit_rows())
        elif kind == "settings":
            title = "◍ Settings"
            rows = [("tasti", "invio su backup, monitor, dns o tema: azioni · le chiavi si scrivono nel terminale",
                     "dim")]
            self.fill_grid(["", "voce", "valore"], self.settings_rows())
        elif kind == "changes":
            title = "⇄ Changes"
            touched = ui.affected_sites([c["path"] for c in self.changes], self.domains)
            todo = self.to_apply()
            rows = [("modifiche", f"{len(self.changes)} file non in commit" if self.changes else "nessuna: tutto in commit",
                     "avviso" if self.changes else None),
                    ("toccano", f"tutti i siti ({len(touched)})" if touched and len(touched) == len(self.domains)
                     else ", ".join(touched) if touched else "-", None),
                    ("da applicare", ", ".join(todo) if todo else "nessun sito", "avviso" if todo else None),
                    ("tasti", "g commit · p plan e a apply dei siti toccati · invio su una riga: azioni", "dim")]
            self.fill_grid(["", "cosa", "stato", "dove"], self.changes_rows())
        else:  # backups
            title = "⟲ Backups"
            server = next((c for c in self.checks(SERVER) or [] if c["name"] == "backup"), None)
            rows = [("backup", server["detail"] if server else "in arrivo…",
                     None if not server or server["status"] == "ok" else server["status"]), table_hint]
            self.fill_grid(["", "sito", "ultimo backup", "come fare"], self.backup_rows())
        info_widget.update(_stack(Text(title, style=f"bold {COLOR['cyan']}"), rows_table(rows)))

    def sites_rows(self) -> list[tuple[str, list]]:
        rows = []
        for d in self.domains:
            state = ui.worst(self.checks(d))
            info = self.site_info(d) or {}
            try:
                # i siti senza PHP (static, nextjs): il tipo al posto della versione
                site = load_site(d)
                php = site.php or site.type
            except SrvError:
                php = "?"
            days = ui.cert_days(info)
            cert = f"{days} giorni" if days is not None else (info.get("cert") or {}).get("type", "-")
            programs = info.get("programs") or []
            running = sum(p["state"] == "RUNNING" for p in programs)
            applied = (info.get("applied") or {}).get("at")
            rows.append((d, [Text(ui.MARK.get(state, "✖"), style=COLOR.get(state, COLOR["dim"])), Text(d, style="bold"),
                             php, cert, f"{running}/{len(programs)}" if programs else "-",
                             ui.fmt_date(applied) if applied else "-"]))
        return rows

    def database_rows(self) -> list[tuple[str, list]]:
        if self.databases is None:
            return [("", [Text("in arrivo…", style=COLOR["dim"]), "", "", "", ""])]
        return [(db["name"], [Text(db["name"], style="bold"), db.get("site") or "-", db.get("user") or "-",
                              ui.human_size(db["size"]), str(db["tables"])]) for db in self.databases]

    def runtime_rows(self) -> list[tuple[str, list]]:
        rows = []
        for kind, label, _ in ui.RUNTIMES:
            data = self.runtimes.get(kind)
            if data is None:
                rows.append((f"{kind}:", [Text(label, style=f"bold {COLOR['violet']}"),
                                          Text("in arrivo…", style=COLOR["dim"]), ""]))
                continue
            versions = ui.runtime_rows(kind, data)
            if not versions:
                rows.append((f"{kind}:", [Text(label, style=f"bold {COLOR['violet']}"),
                                          Text("nessuna", style=COLOR["dim"]), ""]))
            for version, shown, sites in versions:
                rows.append((f"{kind}:{version}", [Text(label, style=f"bold {COLOR['violet']}"), shown,
                                                   Text(sites, style=COLOR["dim"] if sites == "nessun sito" else "")]))
        return rows

    def refresh_git(self) -> None:
        try:
            self.changes, self.commits = ui.git_changes(), ui.git_log()
        except SrvError as e:
            self.notify(e.message, severity="error")
        self.refresh_labels()

    def to_apply(self) -> list[str]:
        """Siti con la configurazione in commit ma non sul server: doctor ("configurazione") e i commit fatti qui."""
        drift = {c["scope"] for c in self.doctor or [] if c["name"] == "configurazione" and c["status"] != "ok"}
        return [d for d in self.domains if d in drift or d in self.pending]

    def changes_rows(self) -> list[tuple[str, list]]:
        rows = []
        for c in self.changes:
            sites = ui.affected_sites([c["path"]], self.domains)
            where = "tutti i siti" if len(sites) > 1 else sites[0] if sites else "-"
            rows.append((f"file:{c['path']}", [Text("●", style=COLOR["avviso"]), Text(c["path"], style="bold"),
                                                Text(c["status"], style=COLOR["avviso"]), Text(where, style=COLOR["dim"])]))
        if self.commits:
            rows.append(("", [Text(""), Text("ultimi commit", style=f"bold {COLOR['violet']}"), Text(""), Text("")]))
        for c in self.commits:
            subject = c["subject"] if len(c["subject"]) <= 52 else c["subject"][:51] + "…"
            rows.append((f"commit:{c['hash']}", [Text("◦", style=COLOR["dim"]),
                                                  Text.assemble((c["hash"] + " ", COLOR["violet"]), subject),
                                                  Text(ui.fmt_date(c["date"]), style=COLOR["dim"]),
                                                  Text(c["author"], style=COLOR["dim"])]))
        return rows

    def audit_findings(self, only_critical: bool = False) -> list[tuple[str, int, dict]]:
        """(sito, indice, problema): prima per gravità, quelli che servono solo alla build in fondo."""
        order = {s: i for i, s in enumerate(("critica", "alta", "media", "bassa", "non indicata"))}
        out = []
        for d, r in (self.audit or {}).items():
            for n, f in enumerate(r.get("findings", [])):
                build = f.get("scope") == "build"
                if only_critical and (build or f["severity"] != "critica"):
                    continue
                out.append((d, n, f))
        return sorted(out, key=lambda x: (x[2].get("scope") == "build", order.get(x[2]["severity"], 9), x[0]))

    def audit_rows(self) -> list[tuple[str, list]]:
        if self.audit is None:
            return [("", [Text("in arrivo…", style=COLOR["dim"]), "", "", "", "", ""])]
        level = {"critica": "errore", "alta": "avviso", "media": "avviso"}
        rows = []
        for d, n, f in self.audit_findings():
            build = f.get("scope") == "build"
            color = COLOR["dim"] if build else COLOR.get(level.get(f["severity"]), COLOR[None])
            what = f["package"] if f["kind"] == "pacchetto" else f["id"]
            version = f"{f.get('version', '')} → {', '.join(f.get('fixed') or ['?'])}" if f["kind"] == "pacchetto" \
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
            return "errore"
        up = sec["updates"]
        return "avviso" if up["reboot_required"] or (up["security"] or 0) > 0 else "ok"

    def security_rows(self) -> list[tuple[str, list]]:
        def row(key, level, label, value, detail=""):
            mark = Text(ui.MARK[level], style=COLOR[level]) if level else Text("")
            return (key, [mark, Text(label, style="bold" if level else COLOR["dim"]), Text(str(value)),
                          Text(detail, style=COLOR["dim"])])
        sec = self.security
        if sec is None:
            return [row("", None, "in arrivo…", "")]
        fw, f2b, ssh, up = sec["firewall"], sec["fail2ban"], sec["ssh"], sec["updates"]
        rows = [row("", "ok" if fw["active"] else "errore", "firewall", "attivo" if fw["active"] else "SPENTO",
                    fw["default"])]
        rows += [row("", None, "  regola", r["to"], f"{r['action']} da {r['from']}") for r in fw["rules"]]
        rows.append(row("", "ok", "fail2ban", f"{f2b['banned_now']} IP bloccati adesso",
                        f"{f2b['banned_total']} in tutto · {f2b['failed_now']} tentativi in corso"))
        rows += [row(f"ban:{ip}", None, "  bloccato", ip, "invio per sbloccarlo") for ip in f2b["banned"]]
        only_keys = ssh.get("passwordauthentication") == "no" and ssh.get("kbdinteractiveauthentication", "no") == "no"
        rows.append(row("", "ok" if only_keys else "errore", "ssh",
                        "solo chiavi" if only_keys else "password ammesse",
                        f"porta {ssh.get('port', '?')} · root {ssh.get('permitrootlogin', '?')} · "
                        f"{ssh.get('maxauthtries', '?')} tentativi"))
        rows += [row("", None, "  chiave root", f"{k['type']} {k['bits']}", f"{k['fingerprint']} {k['comment']}")
                 for k in sec["root_keys"]]
        rows.append(row("", None, "  chiavi deploy", sum(sec["deploy_keys"].values()),
                        f"{len(sec['deploy_keys'])} utenti, limitate al deploy"))
        logins = sec["logins"]
        rows.append(row("", "ok", "accessi", f"{logins['failed_24h']} tentativi falliti in 24 ore",
                        "respinti: solo chiavi"))
        rows += [row("", None, "  entrato", f"{x['user']} da {x['ip']}", ui.fmt_date(x["time"]))
                 for x in logins["accepted"][:5]]
        pending = "?" if up["pending"] is None else f"{up['pending']} in attesa ({up['security']} di sicurezza)"
        rows.append(row("", "avviso" if (up["security"] or 0) > 0 else "ok", "aggiornamenti", pending,
                        f"automatici · ultimo giro {ui.fmt_date(up['last_auto'])}" if up["last_auto"] else "automatici"))
        if up["reboot_required"]:
            rows.append(row("reboot", "avviso", "riavvio", "richiesto",
                            ", ".join(up["reboot_packages"][:4]) + (" …" if len(up["reboot_packages"]) > 4 else "")
                            + " · invio per riavviare"))
        return rows

    def settings_rows(self) -> list[tuple[str, list]]:
        def row(key, section, label, value, level=None):
            # chiave unica per riga (la tabella lo vuole); il menu guarda solo la sezione, prima dei due punti
            return (f"{key}:{label}" if key else "", [Text(section, style=f"bold {COLOR['violet']}"), Text(label, style="bold"),
                          Text(str(value), style=COLOR.get(level, COLOR[None]))])
        system = (self.status or {}).get("system") or {}
        rows = [row("", "server", "indirizzo", f"{self.server['HOST']} (ssh come {self.server.get('SSH_USER', 'root')})"),
                row("", "", "nome", system.get("hostname", "…")),
                row("", "", "sistema", f"{system.get('os', '…')} · kernel {system.get('kernel', '…')}"),
                row("", "", "fuso", system.get("timezone", "…"))]
        b = self.backup_status
        if b is None:
            rows.append(row("backup", "backup", "stato", "in arrivo…", "dim"))
        elif not b["configured"]:
            rows.append(row("backup", "backup", "stato", "non configurati: invio per configurarli", "avviso"))
        else:
            k = b["keep"]
            rows += [row("backup", "backup", "repository", b["repository"]),
                     row("backup", "", "quando", b["schedule"] or "manca il cron", None if b["schedule"] else "avviso"),
                     row("backup", "", "conservati", f"{k['daily']} giornalieri, {k['weekly']} settimanali, "
                                                     f"{k['monthly']} mensili")]
        m = self.monitor
        if m is None:
            rows.append(row("monitor", "monitor", "stato", "in arrivo…", "dim"))
        elif not m["configured"]:
            rows.append(row("monitor", "monitor", "stato", "non configurato: invio per configurarlo", "avviso"))
        else:
            rows += [row("monitor", "monitor", "avvisi", f"ntfy, ogni {m['every_minutes']} minuti"
                         + ("" if m["cron"] else " (manca il cron)"), None if m["cron"] else "avviso"),
                     row("monitor", "", "ultimo giro", ui.fmt_date(m["last_run"]) if m["last_run"] else "mai"),
                     row("monitor", "", "problemi", ", ".join(p.get("name", "?") for p in m["problems"]) or "nessuno",
                         "avviso" if m["problems"] else None)]
        if m and m.get("last_error"):
            rows.append(row("monitor", "", "ultimo errore", m["last_error"], "errore"))
        from . import dns
        rows.append(row("dns", "dns", "provider", "OVH · chiavi " + ("presenti sul Mac" if dns.configured()
                                                                 else "mancano: invio per configurarle"),
                        None if dns.configured() else "avviso"))
        rows += [row("theme", "dashboard", "tema", self.theme),
                 row("", "", "editor", shlex.join(ui.editor_cmd()) + "  (VISUAL o EDITOR)"),
                 row("", "", "lingua", "italiano")]
        return rows

    def services_states(self) -> list[tuple[str, str]]:
        """(nome, livello) di servizi e worker, per l'albero e la tabella."""
        if self.services is None:
            return []
        out = [(s["name"], SERVICE_STATE.get(s["active"], "errore")) for s in self.services["services"]]
        out += [(w["name"], "ok" if w["state"] == "RUNNING" else "errore") for w in self.services["workers"]]
        return out

    def service_rows(self) -> list[tuple[str, list]]:
        if self.services is None:
            return [("", [Text("·", style=COLOR["dim"]), Text("in arrivo…", style=COLOR["dim"]), "", "", "", ""])]
        rows = []
        for s in self.services["services"]:
            level = SERVICE_STATE.get(s["active"], "errore")
            rows.append((f"unit:{s['name']}", [
                Text(ui.MARK[level], style=COLOR[level]), Text(s["name"], style="bold"),
                Text(s["description"], style=COLOR["dim"]), Text(f"{s['active']}/{s['sub']}", style=COLOR[level]),
                ui.fmt_date(s["since"]) if s["since"] else "-",
                ui.human_size(s["memory"]) if s["memory"] is not None else "-"]))
        for w in self.services["workers"]:
            level = "ok" if w["state"] == "RUNNING" else "errore"
            rows.append((f"worker:{w['name']}", [
                Text(ui.MARK[level], style=COLOR[level]), Text(f"worker {w['program']}", style="bold"),
                Text(w["site"] or "-", style=COLOR["dim"]), Text(w["state"], style=COLOR[level]),
                Text(w["info"], style=COLOR["dim"]), ""]))
        return rows

    def cron_rows(self) -> list[tuple[str, list]]:
        if self.crons is None:
            return [("", [Text("in arrivo…", style=COLOR["dim"]), "", "", "", ""])]
        rows = []
        order = {"sito": 0, "orbit": 1, "sistema": 2}
        for c in sorted(self.crons, key=lambda c: (order.get(c["kind"], 3), c["id"])):
            owner = c["site"] or f"{c['kind']} · {c['file'].removeprefix('srv-')}"
            style = "bold" if c["kind"] == "sito" else COLOR["violet"] if c["kind"] == "orbit" else COLOR["dim"]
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
                             Text(check["detail"] if check else "in arrivo…", style=COLOR["dim"]),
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
        # quello che c'è viene dalla copia locale o da prima: si mostra e si aggiorna una volta per sessione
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
        # i tasti dei siti valgono solo su un sito; + solo dove c'è qualcosa da creare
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
        self.base.query_one("#tabs", TabbedContent).active = {"stato": "stato", "output": "output-tab",
                                                          "log": "log-tab"}[name]

    # comandi

    def site(self) -> str | None:
        if self.current == SERVER:
            self.notify("scegli un sito nella lista", severity="warning")
            return None
        return self.current

    async def stream(self, args: list[str], target: str = "output", stdin: bytes | None = None,
                     local: bool = False) -> tuple[int, list[str]]:
        """orbit <args> (o, con local, un comando sul Mac come git) con l'output che scorre nella scheda output
        (o log). Restituisce codice e righe."""
        log = self.base.query_one(f"#{target}", RichLog)
        self.action_tab(target)
        if self.server_lock.locked() and not local:
            log.write(Text("… aspetto che finisca l'altro comando", style=COLOR["dim"]))
        lines: list[str] = []
        lock = asyncio.Lock() if local else self.server_lock  # git sul Mac non tocca il server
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
        log.write(Text("✓ fatto", style=COLOR["ok"]) if code == 0 else Text(f"✗ uscito con il codice {code}",
                                                                              style=COLOR["errore"]))
        return code, lines

    def in_terminal(self, fn) -> None:
        """Sospende la dashboard: fn usa il terminale (editor, input). Poi si torna qui."""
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
                self.notify("nessun sito toccato da modifiche o da applicare")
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
        if lines and lines[-1].endswith("nessuna modifica"):
            self.notify(f"{d}: niente da applicare")
            return
        if await self.ask(Confirm(f"Applico la configurazione a {d}?")):
            code, _ = await self.stream(["apply", d])
            self.notify(f"apply di {d}: " + ("fatto" if code == 0 else "fallito"),
                        severity="information" if code == 0 else "error")
            self.refresh_data()

    @work
    async def action_deploy(self) -> None:
        if (d := self.site()) and await self.ask(Confirm(f"Deploy di {d}?")):
            code, _ = await self.stream(["deploy", d])
            self.notify(f"deploy di {d}: " + ("fatto" if code == 0 else "fallito"),
                        severity="information" if code == 0 else "error")
            self.refresh_data()

    @work
    async def action_cert(self) -> None:
        if (d := self.site()) and await self.ask(Confirm(f"Certificato Let's Encrypt per {d}? Solo dopo il cambio DNS.")):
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
        options = [f"{k}: in diretta" for k in kinds] + [f"{k}: ultime 300 righe" for k in kinds]
        i = await self.ask(Pick(f"log di {d}", options))
        if i is None:
            return
        if i >= len(kinds):
            await self.stream(["logs", d, kinds[i - len(kinds)], "-n", "300"], target="log")
        else:
            self.follow(["logs", d, kinds[i], "-n", "50", "-f"], f"{kinds[i]} di {d}")

    @work(exclusive=True, group="follow")
    async def follow(self, args: list[str], title: str) -> None:
        """Un log in diretta nella scheda log (orbit logs … -f, orbit service logs … -f); x lo ferma."""
        await self.stop_log()
        log, logbar = self.base.query_one("#log", RichLog), self.base.query_one("#logbar", Static)
        self.action_tab("log")
        logbar.update(Text.assemble(("● in diretta ", COLOR["errore"]), (title, "bold"),
                                    ("   x per fermare", COLOR["dim"])))
        log.write(Text(f"\n❯ orbit {shlex.join(args)}", style=f"bold {COLOR['cyan']}"))
        async with self.server_lock:  # solo per la partenza: poi è tail sul server
            self.log_proc = proc = await asyncio.create_subprocess_exec(
                ui.ORBIT[0], "-u", *ui.ORBIT[1:], *args,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            first = await proc.stdout.readline()
        if first:
            log.write(colorize(first.decode(errors="replace").rstrip("\n")))
        async for raw in proc.stdout:
            log.write(colorize(raw.decode(errors="replace").rstrip("\n")))
        await proc.wait()
        logbar.update(Text(f"log {title} chiuso", style=COLOR["dim"]))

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
        options = (["tutti i processi"] if programs else []) + programs + ["php (reload di PHP-FPM)"]
        i = await self.ask(Pick(f"riavvio di {d}", options))
        if i is None:
            return
        what = [] if options[i] == "tutti i processi" else ["php"] if i == len(options) - 1 else [options[i]]
        await self.stream(["restart", d, *what])
        self.refresh_data()

    @work
    async def action_env(self) -> None:
        if not (d := self.site()):
            return
        state = envfile.state(d)
        local = f"sites/{d}/.env"
        options = [("modifica nell'editor: " + ("riapri la copia con le modifiche, poi manda" if state == "modificato"
                                                else "scarica, apri, manda"), "edit"),
                   ("imposta una variabile (il valore non si vede)", "set"),
                   ("togli una variabile", "unset"),
                   ("i nomi delle variabili", "keys")]
        if state != "modificato":
            options.append((f"scarica in {local} (pull)", "pull"))
        else:
            options += [("manda al server (push)", "push"), ("riscarica, buttando le modifiche (pull --force)", "force")]
        if state is not None:
            options.append((f"togli {local} dal Mac", "forget"))
        i = await self.ask(Pick(f".env di {d}", [label for label, _ in options]))
        if i is None:
            return
        action = options[i][1]
        if action == "edit":
            self.in_terminal(lambda: ui.env_edit(d))
        elif action == "push":
            self.in_terminal(lambda: ui.env_push(d))
        elif action == "set":
            key = await self.ask(Ask(f"env set {d}: nome della variabile", placeholder="MAIL_PASSWORD"))
            if not key:
                return
            value = await self.ask(Ask(f"valore di {key.strip()} (non si vede, non resta da nessuna parte)", password=True))
            if value is None:
                return
            code, _ = await self.stream(["env", "set", d, key.strip()], stdin=value.encode())
            if code == 0:
                await self.optimize(d)
        elif action == "unset":
            key = await self.ask(Ask(f"env unset {d}: nome della variabile"))
            if key and await self.ask(Confirm(f"Tolgo {key.strip()} dal .env di {d}?", danger=True)):
                code, _ = await self.stream(["env", "unset", d, key.strip(), "--yes"])
                if code == 0:
                    await self.optimize(d)
        elif action == "keys":
            await self.stream(["env", "keys", d])
        elif action == "pull":
            await self.stream(["env", "pull", d])
        elif action == "force":
            if await self.ask(Confirm(f"Butto le modifiche in {local} e riscarico?", danger=True)):
                await self.stream(["env", "pull", d, "--force"])
        elif action == "forget":
            if state != "modificato" or await self.ask(Confirm(f"{local} ha modifiche non mandate: le butto?", danger=True)):
                envfile.remove_local(d)
                self.notify(f"tolto {local} dal Mac")
        self.update_detail()

    async def optimize(self, d: str) -> None:
        """Dopo una modifica al .env: optimize per Laravel, il riavvio per Next.js (Site.env_reload)."""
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
        cmd = await self.ask(Ask("orbit … (gira nel terminale, poi si torna qui)", placeholder="backup run example.com"))
        if cmd:
            args = shlex.split(cmd)
            self.in_terminal(lambda: ui.orbit(*args))
            self.refresh_data()

    # Changes: commit, revert, apply dei siti toccati

    async def apply_sites(self, sites: list[str]) -> None:
        """plan di ogni sito; se qualcuno cambia, una conferma e apply di quelli."""
        server_changes = [c for c in self.changes if c["path"].split("/")[0] in remote_paths()]
        if server_changes:
            self.notify("prima il commit (g): apply parte solo con le modifiche in commit", severity="warning", timeout=8)
            return
        if not sites:
            self.notify("nessun sito da applicare")
            return
        changed = []
        for d in sites:
            code, lines = await self.stream(["plan", d])
            if code == 0 and not (lines and lines[-1].endswith("nessuna modifica")):
                changed.append(d)
            elif code == 0:
                self.pending.discard(d)
        if not changed:
            self.notify("niente da applicare")
            self.refresh_labels()
            return
        if await self.ask(Confirm(f"Applico la configurazione a {', '.join(changed)}?")):
            for d in changed:
                code, _ = await self.stream(["apply", d])
                if code == 0:
                    self.pending.discard(d)
                self.notify(f"apply di {d}: " + ("fatto" if code == 0 else "fallito"),
                            severity="information" if code == 0 else "error")
            self.refresh_data()
        self.refresh_labels()

    @work
    async def action_commit(self) -> None:
        self.refresh_git()
        if not self.changes:
            self.notify("niente da mettere in commit")
            return
        paths = [c["path"] for c in self.changes]
        server = [p for p in paths if p.split("/")[0] in remote_paths()]
        if server and len(server) < len(paths):
            i = await self.ask(Pick("commit di", [f"tutte le modifiche ({len(paths)} file)",
                                                  f"solo quelle del server ({len(server)} file: sites, templates, orbitctl…)"]))
            if i is None:
                return
            if i == 1:
                paths = server
        sites = ui.affected_sites(paths, self.domains)
        default = f"config: {', '.join(sites)}" if 0 < len(sites) <= 3 else "config: tutti i siti" if sites else "docs"
        message = await self.ask(Ask(f"messaggio del commit ({len(paths)} file; invio per quello proposto)",
                                     placeholder=default))
        if message is None:
            return
        message = message.strip() or default
        if not await self.ask(Confirm(f"Commit di {len(paths)} file: «{message}»?")):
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
        if sites and await self.ask(Confirm(f"Plan e apply di {', '.join(sites)}?")):
            await self.apply_sites([d for d in self.domains if d in sites])
        self.update_detail()

    async def file_menu(self, path: str) -> None:
        change = next((c for c in self.changes if c["path"] == path), None)
        if change is None:
            return
        new = change["code"] == "??"
        options = ["diff", "apri nell'editor", "togli il file nuovo" if new else "annulla le modifiche (torna al commit)"]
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
        i = await self.ask(Pick(f"{h} {c['subject']}", ["mostra il commit", "torna indietro: un commit che lo annulla (revert)"]))
        if i == 0:
            await self.stream(["git", "show", "--stat", "--patch", h], local=True)
        elif i == 1:
            if self.changes:
                self.notify("prima metti in commit o annulla le modifiche aperte", severity="warning")
                return
            if not await self.ask(Confirm(f"Annullo «{c['subject']}» con un commit di revert?", danger=True)):
                return
            code, _ = await self.stream(["git", "revert", "--no-edit", h], local=True)
            if code != 0:
                self.notify("revert non riuscito: nel terminale, git revert --abort", severity="error", timeout=10)
            else:
                files = ui._git("show", "--name-only", "--format=", h).split()
                sites = ui.affected_sites(files, self.domains)
                self.pending |= set(sites)
                if sites and await self.ask(Confirm(f"Plan e apply di {', '.join(sites)}?")):
                    await self.apply_sites([d for d in self.domains if d in sites])
            self.refresh_git()
            self.update_detail()

    @work
    async def action_files(self) -> None:
        if not (d := self.site()):
            return
        folder = os.path.join(ui.PROJECT, "sites", d)
        options = [f + ("" if os.path.exists(os.path.join(folder, f)) else "   (nuovo)") for f in ui.SITE_FILES]
        i = await self.ask(Pick(f"file di {d} (docs/site-config.md)", options))
        if i is None:
            return
        path = os.path.join(folder, ui.SITE_FILES[i])
        self.in_terminal(lambda: subprocess.call([*ui.editor_cmd(), path]))
        self.refresh_git()
        if any(c["path"] == f"sites/{d}/{ui.SITE_FILES[i]}" for c in self.changes):
            await self.stream(["plan", d])
            self.notify("su Changes (G): g per il commit, poi apply", timeout=8)

    # le righe delle tabelle (invio) e + per i nuovi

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
            self.notify(f"{name} non è di un sito in sites/: dalla CLI", severity="warning")
            return
        d = db["site"]
        options = ["dump in un file sul Mac", "nuova password (anche nel .env del sito)", "console mysql, nel terminale",
                   "importa un dump (sostituisce i dati)", "elimina database e utente"]
        i = await self.ask(Pick(f"database {name} · {d}", options))
        if i == 0:
            default = os.path.expanduser(f"~/Downloads/{name}-{datetime.date.today():%Y%m%d}.sql.gz")
            path = await self.ask(Ask("dump in (invio per il percorso proposto)", placeholder=default))
            if path is not None:
                await self.stream(["db", "dump", d, "-o", os.path.expanduser(path.strip() or default)])
        elif i == 1:
            if await self.ask(Confirm(f"Password nuova per {name}? Va anche nel .env di {d}.")):
                code, _ = await self.stream(["db", "password", d, "--yes"])
                if code == 0:
                    await self.optimize(d)
        elif i == 2:
            self.in_terminal(lambda: ui.orbit("db", "shell", d))
        elif i == 3:
            path = await self.ask(Ask(f"import in {name}: file .sql o .sql.gz", placeholder="~/Downloads/dump.sql.gz"))
            if path and await self.ask(Confirm(f"Sostituisco i dati di {name} con {path.strip()}? "
                                               "Prima orbit fa un backup.", danger=True)):
                await self.stream(["db", "import", d, os.path.expanduser(path.strip()), "--yes"])
        elif i == 4:
            typed = await self.ask(Ask(f"Per eliminare {name} (prima orbit fa un backup) scrivi il suo nome"))
            if typed is not None and typed.strip() == name:
                await self.stream(["db", "drop", d, "--yes"])
                self.load_databases()
            elif typed is not None:
                self.notify("nome diverso: niente di fatto", severity="warning")

    async def runtime_menu(self, key: str) -> None:
        kind, version = key.split(":", 1)
        if not version:
            return
        label = next(name for k, name, _ in ui.RUNTIMES if k == kind)
        options = ["togli (prima mostra cosa toglie)"] + (["aggiorna all'ultima patch"] if kind != "php" else [])
        i = await self.ask(Pick(f"{label} {version}", options))
        if i == 0:
            # senza --yes mostra cosa toglie, o perché non può (un sito la usa)
            code, _ = await self.stream([kind, "remove", version])
            if code == 0 and await self.ask(Confirm(f"Tolgo {label} {version} dal server?", danger=True)):
                await self.stream([kind, "remove", version, "--yes"])
                self.load_runtimes()
        elif i == 1 and await self.ask(Confirm(f"Aggiorno {label} all'ultima patch?")):
            await self.stream([kind, "update"])
            self.load_runtimes()

    async def audit_menu(self, key: str) -> None:
        d, _, n = key.partition("|")
        try:
            f = self.audit[d]["findings"][int(n)]
        except (KeyError, IndexError, ValueError, TypeError):
            return
        what = f.get("package") or f["id"]
        options = ["dettagli", "controlla di nuovo questo sito", "controlla tutti i siti adesso"]
        if f.get("url"):
            options.insert(1, "apri su osv.dev")
        i = await self.ask(Pick(f"{what} · {d}", options))
        if i is None:
            return
        choice = options[i]
        if choice == "dettagli":
            log = self.base.query_one("#output", RichLog)
            self.action_tab("output")
            log.write(Text.assemble(("\n◬ ", COLOR["pink"]), (f"{what} {f.get('version', '')}", f"bold {COLOR['cyan']}"),
                                    (f"   {d} · {f['severity']}" + (" · solo build" if f.get("scope") == "build" else ""),
                                     COLOR["dim"])))
            log.write(f["summary"])
            if f.get("fixed"):
                log.write(Text(f"correzione: {', '.join(f['fixed'])}", style=COLOR["ok"]))
            if f.get("aliases") or f.get("url"):
                log.write(Text(" ".join([f["id"], *f.get("aliases", [])]) + (f"  {f['url']}" if f.get("url") else ""),
                               style=COLOR["dim"]))
            if f["kind"] == "pacchetto":
                tool = "composer update" if f["ecosystem"] == "Packagist" else "npm update" \
                    if f["ecosystem"] == "npm" else "uv lock --upgrade-package"
                log.write(Text(f"nel repository del sito: {tool} {f['package']}, commit, deploy", style=COLOR["dim"]))
        elif choice == "apri su osv.dev":
            subprocess.Popen(["open", f["url"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            await self.stream(["audit", "run", d] if choice.startswith("controlla di nuovo") else ["audit", "run", "--all"])
            await self.fetch_lazy("audit")
            self.refresh_data()

    async def security_menu(self, key: str) -> None:
        if key.startswith("ban:"):
            ip = key[4:]
            if await self.ask(Confirm(f"Sblocco {ip} in fail2ban?")):
                await self.stream(["security", "unban", ip])
                await self.fetch_lazy("security")
        elif key == "reboot":
            typed = await self.ask(Ask(f"Riavvio del server {self.host}: i siti restano giù per un minuto o due. "
                                       "Scrivi riavvia per confermare"))
            if typed is not None and typed.strip().lower() == "riavvia":
                code, _ = await self.stream(["reboot", "--yes"])
                if code == 0:
                    self.notify("il server torna fra un minuto o due: aggiorno fra 120 secondi", timeout=10)
                    self.set_timer(120, self.refresh_data)
            elif typed is not None:
                self.notify("niente di fatto", severity="warning")

    async def settings_menu(self, key: str) -> None:
        key = key.split(":", 1)[0]
        if key == "backup":
            options = ["backup di tutti i siti adesso", "controllo dell'integrità del repository",
                       "configura lo storage (nel terminale: chiavi e password)"]
            i = await self.ask(Pick("backup", options))
            if i == 0 and await self.ask(Confirm("Backup di tutti i siti adesso?")):
                await self.stream(["backup", "run", "--all"])
            elif i == 1:
                await self.stream(["backup", "check"])
            elif i == 2:
                current = (self.backup_status or {}).get("repository") or ""
                repo = await self.ask(Ask("repository restic", placeholder=current or "s3:https://<regione>.digitaloceanspaces.com/<bucket>/orbit"))
                repo = (repo or "").strip() or current
                if repo:
                    self.in_terminal(lambda: ui.orbit("backup", "init", repo))
                    await self.fetch_lazy("settings")
        elif key == "monitor":
            options = ["manda una notifica di prova", "un giro di controlli adesso", "configura ntfy (nel terminale)"]
            i = await self.ask(Pick("monitor", options))
            if i == 0:
                await self.stream(["monitor", "test"])
            elif i == 1:
                await self.stream(["monitor", "run"])
            elif i == 2:
                self.in_terminal(lambda: ui.orbit("monitor", "init"))
                await self.fetch_lazy("settings")
        elif key == "dns":
            i = await self.ask(Pick("dns su OVH", ["le zone dell'account", "configura le chiavi (nel terminale)"]))
            if i == 0:
                await self.stream(["dns", "list"])
            elif i == 1:
                self.in_terminal(lambda: ui.orbit("dns", "init"))
                self.update_detail()
        elif key == "theme":
            themes = sorted(self.available_themes)
            i = await self.ask(Pick("tema della dashboard", themes))
            if i is not None:
                self.theme = themes[i]
                ui.save_prefs(theme=themes[i])
                self.update_detail()

    async def service_menu(self, key: str) -> None:
        what, name = key.split(":", 1)
        if what == "worker":
            w = next((x for x in (self.services or {}).get("workers", []) if x["name"] == name), None)
            if not w or not w["site"]:
                self.notify(f"{name} non è di un sito in sites/", severity="warning")
                return
            d, prog = w["site"], w["program"]
            i = await self.ask(Pick(f"worker {prog} · {d}", ["riavvia", "log: in diretta", "log: ultime 300 righe"]))
            if i == 0 and await self.ask(Confirm(f"Riavvio il worker {prog} di {d}?")):
                await self.stream(["restart", d, prog])
                await self.fetch_lazy("services")
            elif i == 1:
                self.follow(["logs", d, prog, "-n", "50", "-f"], f"{prog} di {d}")
            elif i == 2:
                await self.stream(["logs", d, prog, "-n", "300"], target="log")
            return
        s = next((x for x in (self.services or {}).get("services", []) if x["name"] == name), None)
        if s is None:
            return
        options = []
        if s["reload"]:
            options.append(("reload: rilegge la configurazione, senza interrompere", "reload"))
        if s["restart"]:
            options.append(("restart: ferma e riparte (interrompe per un attimo)", "restart"))
        options += [("log: in diretta", "follow"), ("log: ultime 300 righe", "logs")]
        i = await self.ask(Pick(f"{name} · {s['description']}", [label for label, _ in options]))
        if i is None:
            return
        action = options[i][1]
        if action in ("reload", "restart"):
            if await self.ask(Confirm(f"{action} di {name}?", danger=action == "restart")):
                code, _ = await self.stream(["service", action, name])
                self.notify(f"{action} di {name}: " + ("fatto" if code == 0 else "fallito"),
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
        options = [("esegui adesso, con l'utente del cron", "run"), ("la riga intera", "show")]
        if c["site"]:
            options.append((f"modifica sites/{c['site']}/cron nell'editor, poi plan", "edit"))
        i = await self.ask(Pick(f"{c['site'] or c['kind']} · {c['human']}", [label for label, _ in options]))
        if i is None:
            return
        action = options[i][1]
        if action == "run":
            if await self.ask(Confirm(f"Eseguo adesso, come {c['user']}: {c['command'][:80]}?")):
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
                self.notify(f"poi: git commit, e apply di {c['site']} (a sul sito)", timeout=10)

    async def backup_menu(self, d: str) -> None:
        options = ["gli snapshot del sito", "backup adesso", "ripristina l'ultimo snapshot (sostituisce i dati)",
                   "backup di tutti i siti adesso", "controllo dell'integrità del repository"]
        i = await self.ask(Pick(f"backup di {d}", options))
        if i == 0:
            await self.stream(["backup", "list", d])
        elif i == 1 and await self.ask(Confirm(f"Backup di {d} adesso?")):
            await self.stream(["backup", "run", d])
            self.refresh_data()
        elif i == 2:
            typed = await self.ask(Ask(f"Il ripristino sostituisce .env, database e storage/app di {d}: scrivi il dominio"))
            if typed is not None and typed.strip() == d:
                await self.stream(["backup", "restore", d, "--yes"])
            elif typed is not None:
                self.notify("dominio diverso: niente di fatto", severity="warning")
        elif i == 3 and await self.ask(Confirm("Backup di tutti i siti adesso?")):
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
                    if load_site(d).db == "mysql" and d not in existing:
                        candidates.append(d)
                except SrvError:
                    pass
            if not candidates:
                self.notify("nessun sito senza database: prima DB=mysql in sites/<sito>/site.env e commit",
                            severity="warning", timeout=8)
                return
            i = await self.ask(Pick("database nuovo per", candidates))
            if i is not None and await self.ask(Confirm(f"Creo database e utente MySQL di {candidates[i]}?")):
                await self.stream(["db", "create", candidates[i]])
                self.load_databases()
        elif kind == "runtimes":
            i = await self.ask(Pick("installa", [label for _, label, _ in ui.RUNTIMES]))
            if i is None:
                return
            rkind, label, example = ui.RUNTIMES[i]
            version = await self.ask(Ask(f"orbit {rkind} install: versione", placeholder=example))
            if version and await self.ask(Confirm(f"Installo {label} {version.strip()} sul server?")):
                await self.stream([rkind, "install", version.strip()])
                self.load_runtimes()

    async def site_questions(self) -> list[str] | None:
        """Le domande di un sito nuovo; gli argomenti di orbit site new, o None se annullato (esc)."""
        domain = await self.ask(Ask("nuovo sito: dominio principale", placeholder="esempio.it"))
        domain = (domain or "").strip().lower()
        if not domain:
            return None
        if domain in self.domains:
            self.notify(f"{domain} c'è già in sites/", severity="warning")
            return None
        i = await self.ask(Pick(f"tipo di {domain}", [f"{name:<8} {text}" for name, text in ui.SITE_TYPES]))
        if i is None:
            return None
        kind = ui.SITE_TYPES[i][0]
        repo = await self.ask(Ask("repository, indirizzo ssh", placeholder="git@github.com:utente/repo.git"))
        if not (repo or "").strip():
            return None
        branch = await self.ask(Ask("branch (invio per main)", placeholder="main"))
        if branch is None:
            return None
        answers = {"branch": branch.strip()}
        if kind in ("laravel", "php"):
            php = await self.ask(Ask("versione di PHP (invio per 8.4)", placeholder="8.4"))
            if php is None:
                return None
            answers["php"] = php.strip()
        if kind != "static":
            options = ["SQLite", "MySQL"] if kind == "laravel" else ["nessuno", "MySQL"]
            i = await self.ask(Pick("database", options))
            if i is None:
                return None
            answers["mysql"] = i == 1
        if kind != "nextjs":
            options = ["niente: gli asset sono nel repository", "npm ci e npm run build"]
            if kind == "laravel":
                options.append("SSR di Inertia: build:ssr e il processo in supervisor")
            i = await self.ask(Pick("frontend", options))
            if i is None:
                return None
            answers["frontend"] = ui.FRONTENDS[i]
        if kind in ("php", "static"):
            webroot = await self.ask(Ask("root di nginx nella cartella del sito (invio per la cartella stessa)",
                                         placeholder="dist" if answers["frontend"] else "public"))
            if webroot is None:
                return None
            answers["webroot"] = webroot.strip()
        if kind == "nextjs":
            from . import site as sitecmd

            port = await self.ask(Ask("porta locale di next start (invio per la prima libera)",
                                      placeholder=sitecmd.free_port()))
            if port is None:
                return None
            answers["port"] = port.strip()
        return ui.site_new_args(domain, kind, repo.strip(), **answers)

    async def new_site(self) -> None:
        """Sito nuovo: orbit site new, i file da guardare, commit, orbit site create, deploy. Conferma a ogni passo."""
        args = await self.site_questions()
        if args is None:
            return
        domain, kind = args[2], args[4]
        if not await self.ask(Confirm(f"Creo sites/{domain}/ ({kind})? Solo in questo repository, il server dopo")):
            return
        code, _ = await self.stream(args)
        if code != 0:
            return
        site_dir = os.path.join(ui.PROJECT, "sites", domain)
        if os.path.isdir(site_dir):
            # i file scritti, da leggere prima del commit
            await self.stream(["tail", "-n", "+1", *sorted(os.path.join("sites", domain, f) for f in os.listdir(site_dir))],
                              local=True)
            self.add_site(domain)
        self.refresh_git()
        path = f"sites/{domain}"
        if not await self.ask(Confirm(f"Commit di {path}/: «feat: {domain}»?")):
            self.notify(f"i file sono in {path}/ (Changes): poi g per il commit e : site create {domain}", timeout=10)
            return
        code, _ = await self.stream(["git", "add", "--", path], local=True)
        if code == 0:
            code, _ = await self.stream(["git", "commit", "-m", f"feat: {domain}", "--", path], local=True)
        self.refresh_git()
        if code != 0:
            return
        if not await self.ask(Confirm(f"Creo {domain} sul server? Utente, deploy key su GitHub, clone e apply")):
            self.notify(f"quando vuoi: : site create {domain}", timeout=10)
            return
        code, _ = await self.stream(["site", "create", domain])
        self.refresh_data()
        if code != 0:
            return
        if kind != "static":
            # senza .env il deploy non va: Laravel non ha APP_KEY, e gli altri le loro variabili
            self.notify(f"{domain} creato. Prima del deploy il .env: e (.env) sul sito, o : site migrate {domain}; "
                        "poi d per il deploy", timeout=15)
            return
        if await self.ask(Confirm(f"{domain} creato. Deploy adesso?")):
            code, _ = await self.stream(["deploy", domain])
            self.notify(f"deploy di {domain}: " + ("fatto" if code == 0 else "fallito"),
                        severity="information" if code == 0 else "error")
            self.refresh_data()

    def add_site(self, domain: str) -> None:
        """Il sito nuovo nell'albero, al suo posto in ordine alfabetico."""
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
    """Le cartelle e i file che apply vuole in commit (remote.SERVER_PATHS)."""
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
