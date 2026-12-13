"""Downloader: a simple torrent and direct-link downloader for GNOME.

Torrents and magnet links go through libtorrent; http/https/ftp links go through aria2
with many connections per file.  One list shows both.
"""

import colorsys
import json
import math
import os
import subprocess
import shutil
import sys
import threading
import time
from collections import deque

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

import engines  # noqa: E402
import search  # noqa: E402
import search_ui  # noqa: E402
import stream  # noqa: E402
from engines import (CHECKING, CONNECTING, DONE, DOWNLOADING, ERROR, FINISHED_STATES,  # noqa: E402
                     METADATA, PAUSED, QUEUED, SEEDING)

APP_ID = os.environ.get("DOWNLOADER_APP_ID", "io.github.voidrlm.Downloader")
APP_NAME = "Downloader"
VERSION = "1.0"

STATE_DIR = os.environ.get("DOWNLOADER_STATE") or os.path.join(GLib.get_user_data_dir(), "downloader")
# Written while a closing copy saves its state, so a copy started meanwhile waits for it.
CLOSING_FILE = os.path.join(STATE_DIR, "closing.pid")
CONFIG_FILE = os.path.join(os.environ.get("DOWNLOADER_CONFIG_DIR") or
                           os.path.join(GLib.get_user_config_dir(), "downloader"), "config.json")

DEFAULTS = {
    "download_dir": GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
                    or os.path.expanduser("~/Downloads"),
    "max_down_kib": 0,     # 0 = unlimited
    "max_up_kib": 0,
    "connections": 16,     # per direct link
    "max_active": 5,       # direct links downloading at once
    "engines": {},         # search engine id -> on/off; missing = engine's default
}

NARROW = "max-width: 860sp"   # under this the column on the right gives the window to the list
COLUMN = 380                  # px: the column on the right
HISTORY = 60                  # seconds of speed the graphs show
VIEWS = (("all", "All"), ("active", "Downloading"), ("done", "Finished"), ("search", "Search"))
# Hues the window wears: its own blue, a direct link's purple, green when done, amber on hold, red for a failure.
HOUSE, LINK, FINE, HELD, BAD = 0.59, 0.76, 0.40, 0.10, 0.0

CSS = """
/* the window also fades between two shades of the colour of what is picked (see _apply_palette) */
window.dl { background-color: color-mix(in srgb, var(--window-bg-color), var(--dl-tint) 11%);
  transition: background-color 600ms ease; }
.dl-display { font-weight: 800; letter-spacing: -0.02em; }
.dl-dim { opacity: 0.56; }
.dl-wordmark { font-size: 1.3em; font-weight: 900; letter-spacing: -0.04em; color: var(--accent-color); }

/* the names of the views are the navigation: the one on show in full ink */
button.dl-tab { font-size: 1.7em; padding: 0 12px 0 0; min-height: 0; background: none; box-shadow: none;
  opacity: 0.32; transition: opacity 160ms ease; }
button.dl-tab:hover { opacity: 0.6; }
button.dl-tab.on { opacity: 1; }
.narrow button.dl-tab { font-size: 1.2em; padding-right: 8px; }
button.dl-sort { font-weight: 400; opacity: 0.75; }
.dl-head-title { font-size: 1.25em; }

list.dl-rows { background: none; }
list.dl-rows > row { padding: 0 22px; border-radius: 8px; }
list.dl-rows > row:selected { background-color: alpha(var(--accent-bg-color), 0.16); }
.dl-row { min-height: 40px; padding: 9px 0; border-bottom: 1px solid alpha(currentColor, 0.07); }
.dl-row-text { font-size: 1.03em; }
.dl-row-sub { font-size: 0.88em; opacity: 0.56; font-feature-settings: "tnum"; }
.dl-row-end { font-size: 0.9em; opacity: 0.5; font-feature-settings: "tnum"; }
.dl-row button.flat { opacity: 0.6; }
.dl-row button.flat:hover, .dl-row button.flat:checked { opacity: 1; }
.dl-tile { border-radius: 10px; min-width: 38px; min-height: 38px;
  background-color: alpha(var(--blue-3, #3584e4), 0.15);
  color: color-mix(in srgb, var(--blue-3, #3584e4) 78%, var(--window-fg-color)); }
.dl-tile.link { background-color: alpha(var(--purple-3, #9141ac), 0.15);
  color: color-mix(in srgb, var(--purple-3, #9141ac) 78%, var(--window-fg-color)); }
.dl-tile.finished { background-color: alpha(var(--success-color), 0.15); color: var(--success-color); }
.dl-tile.failed { background-color: alpha(var(--error-color), 0.15); color: var(--error-color); }
progressbar.dl > trough { min-height: 4px; border-radius: 99px; }
progressbar.dl > trough > progress { min-height: 4px; border-radius: 99px; }
progressbar.dl.paused > trough > progress { background-color: alpha(var(--window-fg-color), 0.35); }
progressbar.dl.failed > trough > progress { background-color: var(--error-color); }

.dl-welcome-title { font-size: 2em; }
.dl-mini { padding: 7px 22px; border-top: 1px solid alpha(currentColor, 0.1); font-size: 0.9em;
  font-feature-settings: "tnum"; }
.drop-highlight { background-color: alpha(var(--accent-bg-color), 0.08); }

/* the column on the right: the download that is picked, or all of them, in its colour */
.dl-stage { color: white;
  background-image: linear-gradient(to bottom, var(--dl-a), var(--dl-m) 46%, var(--dl-b)); }
.dl-stage button, .dl-stage windowcontrols button { color: white; box-shadow: none; }
.dl-stage button.flat:hover { background-color: alpha(white, 0.12); }
.dl-stage .dl-graph { color: var(--dl-ink); }
.dl-section { font-size: 0.8em; font-weight: 700; opacity: 0.62; }
.dl-stage-big { font-size: 2.6em; font-weight: 800; letter-spacing: -0.03em; font-feature-settings: "tnum"; }
.dl-stage-sub { font-size: 1.02em; font-weight: 600; color: var(--dl-ink); }
.dl-stage-title { font-size: 1.3em; line-height: 1.15; }
.dl-time { font-size: 0.82em; opacity: 0.62; font-feature-settings: "tnum"; }
.dl-key { opacity: 0.62; }
.dl-stat { font-weight: 700; font-feature-settings: "tnum"; }
.dl-detail { border-bottom: 1px solid alpha(white, 0.1); padding: 7px 0; }
.dl-note { opacity: 0.8; }
.dl-stage progressbar > trough { min-height: 4px; border-radius: 99px; background-color: alpha(white, 0.18); }
.dl-stage progressbar > trough > progress { min-height: 4px; border-radius: 99px; background-color: var(--dl-ink); }
.dl-stage button.dl-main { min-height: 40px; border-radius: 999px; font-weight: 700; padding: 0 22px;
  background-color: var(--dl-ink); color: #111114; }
.dl-stage button.dl-main:hover { filter: brightness(1.1); }
.dl-stage button.dl-second { min-height: 40px; border-radius: 999px; font-weight: 700; padding: 0 18px;
  background-color: alpha(white, 0.14); }
.dl-stage button.dl-second:hover { background-color: alpha(white, 0.22); }
.dl-stage button.dl-round { min-width: 40px; min-height: 40px; padding: 0; border-radius: 999px; }
.dl-stage button.dl-round.danger:hover { background-color: alpha(#ff6b6b, 0.34); }
"""


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE) as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    for gone in ("seed", "max_up_kib", "notify"):  # settings that no longer exist
        cfg.pop(gone, None)
    return cfg


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, CONFIG_FILE)


def fmt_size(n):
    return GLib.format_size(int(n))


def fmt_speed(n):
    return (fmt_size(n) if n else "0 B") + "/s"


def fmt_eta(sec):
    sec = int(sec)
    if sec < 60:
        return f"{sec} s left"
    if sec < 3600:
        return f"{sec // 60} min left"
    if sec < 86400:
        return f"{sec // 3600} h {sec % 3600 // 60} min left"
    return f"{sec // 86400} d {sec % 86400 // 3600} h left"


def short_dir(path):
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path


def describe(it):
    """The grey line under a download's name."""
    parts = []
    if it.state == METADATA:
        parts.append("Getting torrent info")
        if it.peers:
            parts.append(f"{it.peers} peers")
    elif it.state == CHECKING:
        parts.append(f"Checking files · {int(it.progress * 100)}%")
    elif it.state == CONNECTING:
        parts.append("Connecting…")
    elif it.state == QUEUED:
        parts.append("Waiting")
        if it.total:
            parts.append(f"{fmt_size(it.done)} of {fmt_size(it.total)}")
    elif it.state == PAUSED:
        parts.append("Paused")
        if it.total:
            parts.append(f"{fmt_size(it.done)} of {fmt_size(it.total)} ({int(it.progress * 100)}%)")
    elif it.state == DOWNLOADING:
        parts.append(f"{fmt_size(it.done)} of {fmt_size(it.total)}" if it.total else fmt_size(it.done))
        parts.append("↓ " + fmt_speed(it.down))
        if it.eta is not None:
            parts.append(fmt_eta(it.eta))
        if it.kind == "torrent":
            parts.append(f"{it.peers} peers")
        elif it.peers > 1:
            parts.append(f"{it.peers} connections")
    elif it.state == SEEDING:
        parts.append(f"{fmt_size(it.total)} · Done, sharing")
        parts.append("↑ " + fmt_speed(it.up))
        parts.append(f"ratio {it.ratio:.2f}")
    elif it.state == DONE:
        parts.append(f"{fmt_size(it.total)} · Done" if it.total else "Done")
    elif it.state == ERROR:
        parts.append(error_text(it))
    return " · ".join(parts)


def error_text(it):
    msg = it.error or "Failed"
    if msg.startswith("CUID#"):
        msg = msg.split(" - ", 1)[-1]
    return msg.replace("failed:", "failed: ")


def figure(it):
    """The big figure in the column: how far a download is."""
    if it.state in FINISHED_STATES:
        return "Done"
    if it.state == ERROR:
        return "Failed"
    if it.state in (METADATA, CONNECTING):
        return "Starting"
    return f"{int(it.progress * 100)}%"


def headline(it):
    """What a download is doing, in a few words: the line under the big figure."""
    if it.state == METADATA:
        return "Getting torrent info"
    if it.state == CHECKING:
        return "Checking files"
    if it.state == CONNECTING:
        return "Connecting…"
    if it.state == QUEUED:
        return "Waiting"
    if it.state == PAUSED:
        return "Paused"
    if it.state == DOWNLOADING:
        return fmt_eta(it.eta) if it.eta is not None else "Downloading"
    if it.state == SEEDING:
        return "Sharing"
    if it.state == ERROR:
        return "Couldn't finish"
    return fmt_size(it.total) if it.total else "Finished"


def main_action(it):
    """The one thing to do with a download right now, as a button's words."""
    if it.state == SEEDING:
        return "Stop Sharing"
    if it.state == ERROR:
        return "Retry"
    if it.state == PAUSED:
        return "Resume"
    if it.state == DONE:
        return "Open"
    return "Pause"


def hue_of(it):
    """The colour the window wears for a download."""
    if it.state == ERROR:
        return BAD
    if it.state in FINISHED_STATES:
        return FINE
    if it.state in (PAUSED, QUEUED):
        return HELD
    return LINK if it.kind == "link" else HOUSE


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(round(min(1, max(0, c)) * 255) for c in rgb)


def icon_button(icon, tip, *classes, **kwargs):
    button = Gtk.Button(icon_name=icon, tooltip_text=tip, **kwargs)
    for c in classes:
        button.add_css_class(c)
    return button


class Graph(Gtk.DrawingArea):
    """The last minute of a speed as a line over a soft fill, in the widget's CSS colour."""

    def __init__(self, height=76, **kwargs):
        super().__init__(content_height=height, hexpand=True, **kwargs)
        self.add_css_class("dl-graph")
        self.points = ()
        self.set_draw_func(self._draw)

    def plot(self, points):
        self.points = tuple(points)
        self.queue_draw()

    def _draw(self, _area, cr, w, h):
        c = self.get_color()
        r = min(12, h / 4)
        cr.new_sub_path()
        cr.arc(w - r, r, r, -math.pi / 2, 0)
        cr.arc(w - r, h - r, r, 0, math.pi / 2)
        cr.arc(r, h - r, r, math.pi / 2, math.pi)
        cr.arc(r, r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
        cr.set_source_rgba(c.red, c.green, c.blue, 0.08)
        cr.fill_preserve()
        cr.clip()
        pts = self.points
        if len(pts) < 2:
            return
        top = max(max(pts), 64 * 1024) * 1.15   # a trickle stays a low line instead of filling the box
        step = w / (HISTORY - 1)
        x0 = w - (len(pts) - 1) * step
        cr.move_to(x0, h - 2 - (h - 6) * pts[0] / top)
        for i, p in enumerate(pts[1:], 1):
            cr.line_to(x0 + i * step, h - 2 - (h - 6) * p / top)
        line = cr.copy_path()
        cr.line_to(w, h)
        cr.line_to(x0, h)
        cr.close_path()
        cr.set_source_rgba(c.red, c.green, c.blue, 0.2)
        cr.fill()
        cr.append_path(line)
        cr.set_line_width(2)
        cr.set_line_join(1)   # round
        cr.set_source_rgba(c.red, c.green, c.blue, 0.95)
        cr.stroke()


# ---------------------------------------------------------------- download row


class DownloadRow(Gtk.ListBoxRow):
    def __init__(self, win, item):
        super().__init__(activatable=True)
        self.win = win
        self.item = item

        box = Gtk.Box(spacing=14, css_classes=["dl-row"])
        self.icon = Gtk.Image(pixel_size=18, valign=Gtk.Align.CENTER)
        self.icon.add_css_class("dl-tile")
        box.append(self.icon)

        mid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, hexpand=True,
                      valign=Gtk.Align.CENTER)
        self.name = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, css_classes=["dl-row-text"])
        self.bar = Gtk.ProgressBar()
        self.bar.add_css_class("dl")
        self.status = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, css_classes=["dl-row-sub"])
        mid.append(self.name)
        mid.append(self.bar)
        mid.append(self.status)
        box.append(mid)

        self.play = icon_button("media-playback-start-symbolic", "Play", "circular", "suggested-action",
                                valign=Gtk.Align.CENTER, visible=False)
        self.play.connect("clicked", lambda *_: self.win.app.play(self.item))
        box.append(self.play)

        self.toggle = icon_button("media-playback-pause-symbolic", "Pause", "flat", "circular",
                                  valign=Gtk.Align.CENTER)
        self.toggle.connect("clicked", lambda *_: self.win.toggle_item(self.item))
        box.append(self.toggle)

        self.folder = icon_button("folder-open-symbolic", "Show in Folder", "flat", "circular",
                                  valign=Gtk.Align.CENTER)
        self.folder.connect("clicked", lambda *_: self.win.show_in_folder(self.item))
        box.append(self.folder)

        # The "more" popover is a single row of icon buttons (tooltips name them).
        pop = Gtk.Popover(has_arrow=True)
        icons = Gtk.Box(spacing=2, margin_top=2, margin_bottom=2, margin_start=2, margin_end=2)
        for entry in (("open", "document-open-symbolic", "Open"),
                      ("folder", "folder-open-symbolic", "Show in Folder"),
                      ("copy", "edit-copy-symbolic", "Copy Link"),
                      None,
                      ("remove", "list-remove-symbolic", "Remove from List"),
                      ("delete", "user-trash-symbolic", "Remove and Delete Files")):
            if entry is None:
                icons.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_start=4,
                                           margin_end=4))
                continue
            action, icon, tip = entry
            b = Gtk.Button(icon_name=icon, tooltip_text=tip, action_name="row." + action)
            b.add_css_class("flat")
            if action == "delete":
                b.add_css_class("destructive-action")
            b.connect("clicked", lambda *_: pop.popdown())
            icons.append(b)
        pop.set_child(icons)
        more = Gtk.MenuButton(icon_name="view-more-symbolic", popover=pop,
                              valign=Gtk.Align.CENTER, tooltip_text="More")
        more.add_css_class("flat")
        more.add_css_class("circular")
        box.append(more)

        group = Gio.SimpleActionGroup()
        for name, fn in (("open", lambda: self.win.open_item(self.item)),
                         ("folder", lambda: self.win.show_in_folder(self.item)),
                         ("copy", lambda: self.win.copy_link(self.item)),
                         ("remove", lambda: self.win.remove_item(self.item, False)),
                         ("delete", lambda: self.win.remove_item(self.item, True))):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, fn=fn: fn())
            group.add_action(a)
        self.actions = group
        self.insert_action_group("row", group)

        self.set_child(box)
        self._last = None
        self.update(item)

    def update(self, it):
        self.item = it
        sig = (it.name, it.state, it.done, it.total, it.down, it.up, it.peers, it.error, it.stream)
        if sig == self._last:
            return
        self._last = sig
        self.name.set_label(it.name)
        self.name.set_tooltip_text(it.name)
        self.bar.set_fraction(it.progress)
        self.bar.set_visible(it.state != DONE)   # a finished download is just its name and size
        self.status.set_label(describe(it))
        self.status.set_tooltip_text(it.error or None)

        finished = it.state in FINISHED_STATES
        failed = it.state == ERROR
        for w in (self.bar, self.icon):
            w.remove_css_class("finished")
            w.remove_css_class("failed")
            if finished:
                w.add_css_class("finished")
            elif failed:
                w.add_css_class("failed")
        if it.state in (PAUSED, QUEUED):
            self.bar.add_css_class("paused")
        else:
            self.bar.remove_css_class("paused")
        if it.kind == "link":
            self.icon.add_css_class("link")
        if finished:
            self.icon.set_from_icon_name("object-select-symbolic")
        elif failed:
            self.icon.set_from_icon_name("dialog-warning-symbolic")
        elif it.kind == "torrent":
            self.icon.set_from_icon_name("network-transmit-receive-symbolic")
        else:
            self.icon.set_from_icon_name("web-browser-symbolic")

        if it.state == SEEDING:
            self.toggle.set_icon_name("media-playback-stop-symbolic")
        elif it.state == ERROR:
            self.toggle.set_icon_name("view-refresh-symbolic")
        elif it.state == PAUSED:
            self.toggle.set_icon_name("media-playback-start-symbolic")
        else:
            self.toggle.set_icon_name("media-playback-pause-symbolic")
        self.toggle.set_tooltip_text(main_action(it))
        self.toggle.set_visible(it.state != DONE)
        self.folder.set_visible(finished)
        self.play.set_visible(it.stream and it.state != ERROR)
        self.actions.lookup_action("open").set_enabled(finished or it.kind == "torrent")
        self.actions.lookup_action("copy").set_enabled(bool(it.link))


# ---------------------------------------------------------------- add dialog


class AddDialog(Adw.Dialog):
    def __init__(self, win, text=""):
        super().__init__(title="Add Download", content_width=560)
        self.win = win
        self.folder = win.app.cfg["download_dir"]

        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        tv.add_top_bar(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=6,
                       margin_bottom=24, margin_start=24, margin_end=24)

        intro = Gtk.Label(xalign=0, wrap=True,
                          label="Paste magnet links, .torrent links or direct download links — one per line.")
        intro.add_css_class("dim-label")
        body.append(intro)

        self.buffer = Gtk.TextBuffer()
        self.view = Gtk.TextView(buffer=self.buffer, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                 top_margin=10, bottom_margin=10, left_margin=12, right_margin=12,
                                 accepts_tab=False)
        self.view.add_css_class("monospace")
        self.view.add_css_class("card")
        sw = Gtk.ScrolledWindow(min_content_height=130, max_content_height=260,
                                propagate_natural_height=True, child=self.view)
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        body.append(sw)

        self.summary = Gtk.Label(xalign=0)
        self.summary.add_css_class("caption")
        self.summary.add_css_class("dim-label")

        pick = Gtk.Button(child=Adw.ButtonContent(icon_name="document-open-symbolic",
                                                  label="Choose .torrent Files…"))
        pick.add_css_class("flat")
        pick.connect("clicked", self.on_pick_files)
        row = Gtk.Box(spacing=12)
        row.append(pick)
        self.summary.set_hexpand(True)
        self.summary.set_xalign(1)
        row.append(self.summary)
        body.append(row)

        group = Adw.PreferencesGroup()
        self.folder_row = Adw.ActionRow(title="Save to", subtitle=short_dir(self.folder),
                                        activatable=True)
        self.folder_row.add_prefix(Gtk.Image(icon_name="folder-symbolic"))
        self.folder_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        self.folder_row.connect("activated", self.on_pick_folder)
        group.add(self.folder_row)
        body.append(group)

        self.add_btn = Gtk.Button(label="Download", halign=Gtk.Align.CENTER)
        self.add_btn.add_css_class("pill")
        self.add_btn.add_css_class("suggested-action")
        self.add_btn.connect("clicked", self.on_add)
        body.append(self.add_btn)

        tv.set_content(body)
        self.set_child(tv)
        self.set_default_widget(self.add_btn)

        self.buffer.connect("changed", lambda *_: self.refresh())
        if text:
            self.buffer.set_text(text.strip() + "\n")
        self.refresh()
        self.set_focus(self.view)

    def text(self):
        return self.buffer.get_text(self.buffer.get_start_iter(), self.buffer.get_end_iter(), False)

    def refresh(self):
        links = engines.split_links(self.text())
        n_t = sum(1 for k, _ in links if k != "link")
        n_l = len(links) - n_t
        bits = []
        if n_t:
            bits.append(f"{n_t} torrent" + ("s" if n_t > 1 else ""))
        if n_l:
            bits.append(f"{n_l} link" + ("s" if n_l > 1 else ""))
        self.summary.set_label(" · ".join(bits) if bits else ("Nothing recognised yet" if self.text().strip() else ""))
        self.add_btn.set_sensitive(bool(links))
        self.add_btn.set_label(f"Download {len(links)}" if len(links) > 1 else "Download")

    def on_pick_files(self, *_):
        f = Gtk.FileFilter(name="Torrent files")
        f.add_pattern("*.torrent")
        f.add_mime_type("application/x-bittorrent")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(f)
        dlg = Gtk.FileDialog(title="Choose Torrent Files", filters=filters, default_filter=f)

        def done(d, res):
            try:
                files = d.open_multiple_finish(res)
            except GLib.Error:
                return
            paths = [files.get_item(i).get_path() for i in range(files.get_n_items())]
            cur = self.text().rstrip("\n")
            self.buffer.set_text((cur + "\n" if cur else "") + "\n".join(p for p in paths if p) + "\n")

        dlg.open_multiple(self.win, None, done)

    def on_pick_folder(self, *_):
        dlg = Gtk.FileDialog(title="Save Downloads To", initial_folder=Gio.File.new_for_path(self.folder))

        def done(d, res):
            try:
                self.folder = d.select_folder_finish(res).get_path()
            except GLib.Error:
                return
            self.folder_row.set_subtitle(short_dir(self.folder))

        dlg.select_folder(self.win, None, done)

    def on_add(self, *_):
        links = engines.split_links(self.text())
        if not links:
            return
        self.close()
        self.win.add_links(links, self.folder)


# ---------------------------------------------------------------- preferences


class PrefsDialog(Adw.PreferencesDialog):
    def __init__(self, win):
        super().__init__(title="Preferences")
        self.win = win
        cfg = win.app.cfg
        page = Adw.PreferencesPage()

        g = Adw.PreferencesGroup(title="Downloads")
        self.folder_row = Adw.ActionRow(title="Save to", subtitle=short_dir(cfg["download_dir"]),
                                        activatable=True)
        self.folder_row.add_suffix(Gtk.Image(icon_name="folder-open-symbolic"))
        self.folder_row.connect("activated", self.on_folder)
        g.add(self.folder_row)
        page.add(g)

        page.set_title("General")
        page.set_icon_name("emblem-system-symbolic")
        self.add(page)

        page = Adw.PreferencesPage(name="search", title="Search", icon_name="system-search-symbolic")
        g = Adw.PreferencesGroup(title="Search Engines")
        on = cfg.get("engines", {})
        for e in search.ENGINES:
            row = Adw.SwitchRow(title=e.name, active=on.get(e.id, e.default_enabled))
            row.connect("notify::active", lambda r, _p, eid=e.id: self.set_engine(eid, r.get_active()))
            g.add(row)
        page.add(g)
        self.add(page)

    def set_engine(self, eid, active):
        engines_on = dict(self.win.app.cfg.get("engines", {}))
        engines_on[eid] = active
        self.win.app.set_pref("engines", engines_on)

    def switch(self, title, subtitle_or_key, key=None):
        if key is None:
            key, subtitle = subtitle_or_key, None
        else:
            subtitle = subtitle_or_key
        row = Adw.SwitchRow(title=title, active=bool(self.win.app.cfg[key]))
        if subtitle:
            row.set_subtitle(subtitle)
        row.connect("notify::active", lambda r, _p: self.win.app.set_pref(key, r.get_active()))
        return row

    def spin(self, title, subtitle, key, lo, hi, step):
        row = Adw.SpinRow.new_with_range(lo, hi, step)
        row.set_title(title)
        if subtitle:
            row.set_subtitle(subtitle)
        row.set_value(self.win.app.cfg[key])
        row.connect("notify::value", lambda r, _p: self.win.app.set_pref(key, int(r.get_value())))
        return row

    def on_folder(self, *_):
        dlg = Gtk.FileDialog(title="Save Downloads To",
                             initial_folder=Gio.File.new_for_path(self.win.app.cfg["download_dir"]))

        def done(d, res):
            try:
                path = d.select_folder_finish(res).get_path()
            except GLib.Error:
                return
            self.win.app.set_pref("download_dir", path)
            self.folder_row.set_subtitle(short_dir(path))

        dlg.select_folder(self.win, None, done)


# ---------------------------------------------------------------- main window


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME, default_width=1080, default_height=680)
        self.set_size_request(360, 300)
        self.add_css_class("dl")
        self.app = app
        self.rows = {}
        self.items = []
        self.filter = "all"        # the view on show: all, active, done or search
        self.narrow = False
        self.stage_open = False    # on a narrow window: the column has taken the window over
        self.history = {}          # download key -> its speed over the last minute
        self.total_history = deque(maxlen=HISTORY)
        self._sampled = 0.0
        self._free = ""
        self._hue = None
        self._shown = None         # what the column last showed of the picked download

        self._palette = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self._palette,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self._apply_palette(HOUSE)
        Adw.StyleManager.get_default().connect("notify::dark",
                                               lambda *_: self._apply_palette(self._hue, force=True))

        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        whole = Gtk.Box()
        self.toasts.set_child(whole)

        self.library = Adw.ToolbarView(hexpand=True)
        self.library.add_top_bar(self._build_header())
        self.library.add_top_bar(self._build_tabs())
        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", lambda *_: app.install_engines())
        self.library.add_top_bar(self.banner)
        self.show_missing_banner()

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, valign=Gtk.Align.START,
                                activate_on_single_click=False, css_classes=["dl-rows"])
        self.list.set_sort_func(lambda a, b: (b.item.added > a.item.added) - (b.item.added < a.item.added))
        self.list.set_filter_func(self.filter_row)
        self.list.connect("row-activated", self.on_row_activated)
        self.list.connect("row-selected", lambda *_: self._refresh_stage())
        self.scroll = Gtk.ScrolledWindow(child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER)

        empty_btn = Gtk.Button(label="Add Download", action_name="win.add",
                               css_classes=["pill", "suggested-action"])
        self.empty = search_ui.welcome(
            "No downloads yet",
            "Add a magnet link, a .torrent file or any direct download link.\n"
            "You can also paste with Ctrl+V or drop files here.", empty_btn)
        self.empty_filtered = search_ui.welcome("Nothing here")

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120,
                               vexpand=True)
        self.stack.add_named(self.empty, "empty")
        self.stack.add_named(self.empty_filtered, "empty-filtered")
        self.stack.add_named(self.scroll, "list")
        self.search_page = search_ui.SearchPage(self)
        self.stack.add_named(self.search_page, "search")
        self.library.set_content(self.stack)
        self.library.add_bottom_bar(self._build_mini())
        whole.append(self.library)
        whole.append(self._build_stage())

        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(NARROW))
        narrow.connect("apply", lambda b: self._set_narrow(True))
        narrow.connect("unapply", lambda b: self._set_narrow(False))
        self.add_breakpoint(narrow)
        self._layout()

        for name, fn in (("pause-all", lambda: self.all_items(pause=True)),
                         ("resume-all", lambda: self.all_items(pause=False)),
                         ("clear-finished", self.clear_finished),
                         ("open-dir", lambda: self.launch_folder(self.app.cfg["download_dir"])),
                         ("add", self.show_add), ("paste", self.paste)):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, fn=fn: fn())
            self.add_action(a)

        # Ctrl+V anywhere outside a text field opens the add dialog with the clipboard.
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        # Escape lets go of the picked download, once nothing else (the search box) wanted the key.
        escape = Gtk.EventControllerKey()
        escape.connect("key-pressed", self.on_escape)
        self.add_controller(escape)
        back = Gtk.GestureClick(button=8)   # the mouse's Back button
        back.connect("pressed", lambda *_: self.show_stage(False))
        self.add_controller(back)

        drop = Gtk.DropTarget(actions=Gdk.DragAction.COPY)
        drop.set_gtypes([Gdk.FileList, str])
        drop.connect("drop", self.on_drop)
        drop.connect("enter", lambda *_: (self.toasts.add_css_class("drop-highlight"), Gdk.DragAction.COPY)[1])
        drop.connect("leave", lambda *_: self.toasts.remove_css_class("drop-highlight"))
        self.add_controller(drop)
        self._refresh_stage()

    # -- building

    def _build_header(self):
        self.header = Adw.HeaderBar(show_title=False, show_end_title_buttons=False)
        self.header.pack_start(Gtk.Label(label="downloader", css_classes=["dl-wordmark"], margin_start=10))
        menu = Gio.Menu()
        s = Gio.Menu()
        s.append("Clear Finished", "win.clear-finished")
        menu.append_section(None, s)
        s = Gio.Menu()
        s.append("Open Downloads Folder", "win.open-dir")
        s.append("Preferences", "app.preferences")
        s.append("About Downloader", "app.about")
        menu.append_section(None, s)
        self.header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                            primary=True, tooltip_text="Main Menu"))
        self.search_entry = Gtk.SearchEntry(placeholder_text="Search", width_request=150,
                                            max_width_chars=22, tooltip_text="Search (Ctrl+F)")
        self.search_entry.connect("activate", lambda e: self.run_search(e.get_text()))
        self.search_entry.connect("stop-search", lambda *_: self.leave_search())
        self.header.pack_end(self.search_entry)
        return self.header

    def _build_tabs(self):
        """The row of big words under the header: which downloads are on show."""
        row = Gtk.Box(spacing=4, margin_start=22, margin_end=14, margin_top=2, margin_bottom=10)
        names = Gtk.Box(spacing=4)
        self.tabs = {}
        for name, title in VIEWS:
            tab = self.tabs[name] = Gtk.Button(label=title, css_classes=["dl-tab", "dl-display"])
            tab.connect("clicked", lambda b, n=name: self.set_view(n))
            names.append(tab)
        self.tabs["all"].add_css_class("on")
        # Where the window is too tight the names give way at their end; they never push the column.
        row.append(Gtk.ScrolledWindow(child=names, hexpand=True, propagate_natural_width=True,
                                      propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                                      vscrollbar_policy=Gtk.PolicyType.NEVER))
        for icon, tip, action in (("media-playback-start-symbolic", "Resume All", "win.resume-all"),
                                  ("media-playback-stop-symbolic", "Stop All", "win.pause-all"),
                                  ("list-add-symbolic", "Add Download (Ctrl+N)", "win.add")):
            row.append(icon_button(icon, tip, "flat", "dl-sort", valign=Gtk.Align.END, action_name=action))
        return row

    def _build_mini(self):
        """On a narrow window there is no column, so the speed and the room left sit under the list."""
        self.mini = Gtk.Box(spacing=18, css_classes=["dl-mini"], visible=False)
        self.speed_label = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                                     css_classes=["dl-dim"])
        self.free_label = Gtk.Label(xalign=1, css_classes=["dl-dim"])
        self.mini.append(self.speed_label)
        self.mini.append(self.free_label)
        return self.mini

    def _build_stage(self):
        self.stage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["dl-stage"])
        strip = Gtk.Box(margin_start=8, margin_end=6, margin_top=6)
        self.stage_back = icon_button("go-previous-symbolic", "Back", "flat", valign=Gtk.Align.CENTER)
        self.stage_back.connect("clicked", lambda b: self.show_stage(False))
        strip.append(self.stage_back)
        # While one download is picked, the speed of all of them together stays in sight up here.
        self.stage_total = Gtk.Label(css_classes=["dl-time"], margin_start=18, visible=False)
        strip.append(self.stage_total)
        strip.append(Gtk.Box(hexpand=True, height_request=34))
        strip.append(Gtk.WindowControls(side=Gtk.PackType.END))
        self.stage.append(Gtk.WindowHandle(child=strip))
        self.stage_pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120,
                                     vhomogeneous=False)
        self.stage_pages.add_named(self._build_overview(), "overview")
        self.stage_pages.add_named(self._build_detail(), "item")
        self.stage_clamp = Adw.Clamp(child=self.stage_pages, maximum_size=COLUMN, tightening_threshold=COLUMN)
        self.stage.append(Gtk.ScrolledWindow(child=self.stage_clamp, vexpand=True,
                                             hscrollbar_policy=Gtk.PolicyType.NEVER))
        return self.stage

    @staticmethod
    def _stage_page():
        return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_start=26, margin_end=26, margin_top=6,
                       margin_bottom=24)

    @staticmethod
    def _detail(box, key):
        """A line of the column: a pale name and its value.  Returns the value's label."""
        row = Gtk.Box(spacing=12, css_classes=["dl-detail"])
        name = Gtk.Label(label=key, xalign=0, css_classes=["dl-key"])
        value = Gtk.Label(xalign=1, hexpand=True, ellipsize=Pango.EllipsizeMode.START, css_classes=["dl-stat"])
        row.append(name)
        row.append(value)
        box.append(row)
        value.row, value.key = row, name
        return value

    def _build_overview(self):
        page = self._stage_page()
        page.append(Gtk.Label(label="All downloads", xalign=0, css_classes=["dl-section"]))
        self.ov_big = Gtk.Label(xalign=0, css_classes=["dl-stage-big"])
        self.ov_sub = Gtk.Label(xalign=0, wrap=True, css_classes=["dl-stage-sub"])
        self.ov_graph = Graph(margin_top=18, margin_bottom=8)
        page.append(self.ov_big)
        page.append(self.ov_sub)
        page.append(self.ov_graph)
        self.ov_active = self._detail(page, "Downloading")
        self.ov_done = self._detail(page, "Finished")
        self.ov_free = self._detail(page, "Free space")
        page.append(Gtk.Button(label="Add Download", css_classes=["dl-main"], action_name="win.add",
                               margin_top=22))
        pair = Gtk.Box(spacing=10, homogeneous=True, margin_top=10)
        pair.append(Gtk.Button(label="Resume All", css_classes=["dl-second"], action_name="win.resume-all"))
        pair.append(Gtk.Button(label="Stop All", css_classes=["dl-second"], action_name="win.pause-all"))
        page.append(pair)
        return page

    def _build_detail(self):
        page = self._stage_page()
        self.it_kind = Gtk.Label(xalign=0, css_classes=["dl-section"])
        self.it_big = Gtk.Label(xalign=0, css_classes=["dl-stage-big"])
        self.it_sub = Gtk.Label(xalign=0, wrap=True, css_classes=["dl-stage-sub"])
        self.it_bar = Gtk.ProgressBar(margin_top=14)
        self.it_name = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, lines=4,
                                 ellipsize=Pango.EllipsizeMode.END, margin_top=16,
                                 css_classes=["dl-stage-title", "dl-display"])
        self.it_graph = Graph(margin_top=18)
        for w in (self.it_kind, self.it_big, self.it_sub, self.it_bar, self.it_name, self.it_graph):
            page.append(w)
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=8)
        self.it_speed = self._detail(details, "Speed")
        self.it_size = self._detail(details, "Downloaded")
        self.it_peers = self._detail(details, "Peers")
        self.it_dir = self._detail(details, "Saved in")
        page.append(details)
        self.it_error = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, margin_top=12,
                                  visible=False, css_classes=["dl-note"])
        page.append(self.it_error)

        self.it_main = Gtk.Button(css_classes=["dl-main"], margin_top=22)
        self.it_main.connect("clicked", lambda b: self.on_picked(self.toggle_item))
        page.append(self.it_main)
        self.it_play = Gtk.Button(label="Play", css_classes=["dl-second"], margin_top=10, visible=False)
        self.it_play.connect("clicked", lambda b: self.on_picked(self.app.play))
        page.append(self.it_play)
        tools = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER, margin_top=14)
        self.it_tools = {}
        for name, icon, tip, fn in (
                ("open", "document-open-symbolic", "Open", self.open_item),
                ("folder", "folder-open-symbolic", "Show in Folder", self.show_in_folder),
                ("copy", "edit-copy-symbolic", "Copy Link", self.copy_link),
                ("remove", "list-remove-symbolic", "Remove from List", lambda it: self.remove_item(it, False)),
                ("delete", "user-trash-symbolic", "Remove and Delete Files",
                 lambda it: self.remove_item(it, True))):
            b = self.it_tools[name] = icon_button(icon, tip, "flat", "dl-round")
            if name == "delete":
                b.add_css_class("danger")
            b.connect("clicked", lambda _b, fn=fn: self.on_picked(fn))
            tools.append(b)
        page.append(tools)
        return page

    # -- layout

    def _set_narrow(self, narrow):
        self.narrow = narrow
        (self.add_css_class if narrow else self.remove_css_class)("narrow")
        if not narrow:
            self.stage_open = False
        # Without the column in sight, one click on a download opens it over the list.
        self.list.set_activate_on_single_click(narrow)
        self._layout()

    def _layout(self):
        wide = not self.narrow
        self.library.set_visible(wide or not self.stage_open)
        self.stage.set_visible(wide or self.stage_open)
        self.stage.set_hexpand(not wide)
        self.stage.set_size_request(COLUMN if wide else -1, -1)
        for setter in (self.stage_clamp.set_maximum_size, self.stage_clamp.set_tightening_threshold):
            setter(COLUMN if wide else 560)
        self.stage_back.set_visible(not wide)
        self.header.set_show_end_title_buttons(not self.stage.get_visible())
        self.mini.set_visible(not wide)

    def show_stage(self, show):
        show = bool(show and self.narrow and self.picked() is not None)
        if show != self.stage_open:
            self.stage_open = show
            self._layout()

    def on_row_activated(self, _list, row):
        if self.narrow:
            self.show_stage(True)
        else:
            self.open_item(row.item)

    def on_escape(self, _ctl, keyval, _code, _state):
        if keyval != Gdk.KEY_Escape:
            return False
        if self.stage_open:
            self.show_stage(False)
        elif self.list.get_selected_row() is not None:
            self.list.unselect_all()
        else:
            return False
        return True

    # -- the column

    def picked(self):
        row = self.list.get_selected_row()
        return row.item if row is not None else None

    def on_picked(self, fn):
        it = self.picked()
        if it is not None:
            fn(it)

    def _refresh_stage(self):
        it = self.picked()
        items = self.items
        self.stage_pages.set_visible_child_name("item" if it is not None else "overview")
        self.stage_total.set_visible(it is not None)
        if it is None:
            self._shown = None
            if self.stage_open:
                self.show_stage(False)
            self._show_overview(items)
            # Its own blue; green once everything in the list has arrived.
            hue = FINE if items and all(i.state in FINISHED_STATES for i in items) else HOUSE
        else:
            self._show_item(it)
            hue = hue_of(it)
        self._apply_palette(hue)

    def _show_overview(self, items):
        active = sum(1 for i in items if i.state in (DOWNLOADING, METADATA, CONNECTING))
        done = sum(1 for i in items if i.state in FINISHED_STATES)
        self.ov_big.set_label(fmt_speed(sum(i.down for i in items)))
        if active:
            left = [i.eta for i in items if i.eta is not None]
            sub = f"{active} downloading" + (" · " + fmt_eta(max(left)) if left else "")
        elif items:
            sub = "Nothing downloading right now"
        else:
            sub = "Nothing here yet"
        self.ov_sub.set_label(sub)
        self.ov_graph.plot(self.total_history)
        self.ov_active.set_label(str(active))
        self.ov_done.set_label(str(done))
        self.ov_free.set_label(self._free)
        self.ov_free.row.set_visible(bool(self._free))

    def _show_item(self, it):
        self.stage_total.set_label("All  ↓ " + fmt_speed(sum(i.down for i in self.items)))
        self.it_graph.plot(self.history.get(it.key, ()))
        sig = (it.key, it.name, it.state, it.done, it.total, it.down, it.peers, it.error, it.stream,
               it.save_dir, it.link)
        if sig == self._shown:
            return
        self._shown = sig
        finished = it.state in FINISHED_STATES
        failed = it.state == ERROR
        self.it_kind.set_label("Torrent" if it.kind == "torrent" else "Direct link")
        self.it_big.set_label(figure(it))
        self.it_sub.set_label(headline(it))
        self.it_bar.set_fraction(it.progress)
        self.it_name.set_label(it.name)
        self.it_name.set_tooltip_text(it.name)
        self.it_graph.set_visible(not finished and not failed)

        self.it_speed.set_label(fmt_speed(it.down))
        self.it_speed.row.set_visible(it.state == DOWNLOADING)
        if finished:
            self.it_size.key.set_label("Size")
            self.it_size.set_label(fmt_size(it.total))
        else:
            self.it_size.key.set_label("Downloaded")
            self.it_size.set_label(f"{fmt_size(it.done)} of {fmt_size(it.total)}" if it.total
                                   else fmt_size(it.done))
        self.it_size.row.set_visible(bool(it.total or it.done))
        self.it_peers.key.set_label("Peers" if it.kind == "torrent" else "Connections")
        self.it_peers.set_label(str(it.peers))
        self.it_peers.row.set_visible(it.state in (DOWNLOADING, METADATA) and it.peers > 0)
        self.it_dir.set_label(short_dir(it.save_dir))
        self.it_dir.set_tooltip_text(it.save_dir)
        self.it_dir.row.set_visible(bool(it.save_dir))
        self.it_error.set_label(error_text(it) if failed else "")
        self.it_error.set_visible(failed)

        self.it_main.set_label(main_action(it))
        self.it_play.set_visible(bool(it.stream) and not failed)
        self.it_tools["open"].set_sensitive(finished or it.kind == "torrent")
        self.it_tools["copy"].set_sensitive(bool(it.link))

    def _apply_palette(self, h, force=False):
        """Paint the window and the column in one hue: the wash, the column's gradient, the accent."""
        if h == self._hue and not force:
            return
        self._hue = h
        s, h2 = 0.62, (h + 0.08) % 1
        dark = Adw.StyleManager.get_default().get_dark()
        top = colorsys.hls_to_rgb(h, 0.27, 0.6)
        mid = colorsys.hls_to_rgb(h, 0.19, 0.55)
        bottom = colorsys.hls_to_rgb(h, 0.1, 0.5)
        ink = colorsys.hls_to_rgb(h, 0.76, s + 0.15)
        text = colorsys.hls_to_rgb(h, 0.72 if dark else 0.36, s)
        fill = colorsys.hls_to_rgb(h, 0.64 if dark else 0.42, s)
        on_fill = "#111114" if 0.2126 * fill[0] + 0.7152 * fill[1] + 0.0722 * fill[2] > 0.5 else "#ffffff"
        wash = 0.34 if dark else 0.55
        wa = colorsys.hls_to_rgb(h, wash, s)
        wm = colorsys.hls_to_rgb(h, wash * (0.7 if dark else 1.2), s * 0.8)
        wb = colorsys.hls_to_rgb(h2, wash, s)
        amount, middle = (30, 13) if dark else (22, 9)

        def mix(colour, part):
            return f"color-mix(in srgb, var(--window-bg-color), {_hex(colour)} {part}%)"
        self._palette.load_from_string(
            f"window.dl {{ background-image: linear-gradient(to right, {mix(wa, amount)}, "
            f"{mix(wm, middle)} 50%, {mix(wb, amount)}); }}\n"
            f":root {{ --dl-tint: {_hex(top)}; --dl-a: {_hex(top)}; --dl-m: {_hex(mid)}; --dl-b: {_hex(bottom)}; "
            f"--dl-ink: {_hex(ink)}; --accent-color: {_hex(text)}; --accent-bg-color: {_hex(fill)}; "
            f"--accent-fg-color: {on_fill}; }}")

    def show_missing_banner(self):
        pkgs = self.app.missing_packages()
        if not pkgs:
            self.banner.set_revealed(False)
        else:
            if len(pkgs) == 2:
                title = "Torrents and direct links need two small packages to work"
            elif pkgs[0] == "aria2":
                title = "Direct links need the aria2 package to work"
            else:
                title = "Torrents need the libtorrent package to work"
            self.banner.set_title(title)
            self.banner.set_button_label("Install")
            self.banner.set_revealed(True)

    # -- refresh

    def update(self, items):
        self.items = items
        seen = set()
        for it in items:
            seen.add(it.key)
            row = self.rows.get(it.key)
            if row is None:
                row = DownloadRow(self, it)
                self.rows[it.key] = row
                self.list.append(row)
            else:
                row.update(it)
        for key in list(self.rows):
            if key not in seen:
                self.list.remove(self.rows.pop(key))
                self.history.pop(key, None)
        # One reading a second for the graphs, however often the list is refreshed.
        now = time.monotonic()
        if now - self._sampled >= 0.9:
            self._sampled = now
            self.total_history.append(sum(i.down for i in items))
            for it in items:
                self.history.setdefault(it.key, deque(maxlen=HISTORY)).append(it.down)
        self.list.invalidate_filter()
        picked = self.list.get_selected_row()
        if picked is not None and (self.filter == "search" or not self.filter_row(picked)):
            self.list.unselect_row(picked)
        visible = any(self.filter_row(r) for r in self.rows.values())
        if self.filter == "search":
            pass  # the search page stays up; the column and the line below still update
        elif not self.rows:
            self.stack.set_visible_child_name("empty")
        elif not visible:
            self.empty_filtered.title.set_label("Nothing downloading" if self.filter == "active"
                                                else "Nothing finished yet")
            self.stack.set_visible_child_name("empty-filtered")
        else:
            self.stack.set_visible_child_name("list")

        active = sum(1 for i in items if i.state in (DOWNLOADING, METADATA, CONNECTING))
        text = "↓ " + fmt_speed(sum(i.down for i in items))
        if active:
            text += f"    {active} downloading"
        self.speed_label.set_label(text)
        try:
            info = Gio.File.new_for_path(self.app.cfg["download_dir"]).query_filesystem_info(
                "filesystem::free", None)
            self._free = fmt_size(info.get_attribute_uint64("filesystem::free"))
        except GLib.Error:
            self._free = ""
        self.free_label.set_label(f"{self._free} free" if self._free else "")
        self._refresh_stage()

    def filter_row(self, row):
        st = row.item.state
        if self.filter == "active":
            return st not in FINISHED_STATES
        if self.filter == "done":
            return st in FINISHED_STATES
        return True

    def set_view(self, name):
        if name not in dict(VIEWS):
            name = "all"
        self.filter = name
        for n, tab in self.tabs.items():
            (tab.add_css_class if n == name else tab.remove_css_class)("on")
        if name == "search":
            self.stack.set_visible_child_name("search")
            self.search_page.refresh()
            if not self.search_page.query:
                self.search_entry.grab_focus()
        self.app.tick()

    # -- search

    def run_search(self, text):
        if not text.strip():
            return
        self.set_view("search")
        self.search_page.search(text)

    def leave_search(self):
        if self.filter == "search":
            self.set_view("all")

    # -- adding

    def show_add(self, text=""):
        AddDialog(self, text).present(self)

    def paste(self):
        cb = self.get_clipboard()

        def got(c, res):
            try:
                text = c.read_text_finish(res) or ""
            except GLib.Error:
                text = ""
            self.show_add(text if engines.split_links(text) else "")

        cb.read_text_async(None, got)

    def on_key(self, _ctl, keyval, _code, state):
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        if not ctrl or self.get_visible_dialog() is not None:
            return False
        if keyval in (Gdk.KEY_v, Gdk.KEY_V):
            focus = self.get_focus()
            if isinstance(focus, (Gtk.Text, Gtk.TextView, Gtk.Editable)):
                return False
            self.paste()
            return True
        if keyval in (Gdk.KEY_f, Gdk.KEY_F):
            self.search_entry.grab_focus()
            return True
        if keyval in (Gdk.KEY_n, Gdk.KEY_N, Gdk.KEY_o, Gdk.KEY_O):
            self.show_add()
            return True
        return False

    def on_drop(self, _t, value, _x, _y):
        self.toasts.remove_css_class("drop-highlight")
        if isinstance(value, Gdk.FileList):
            text = "\n".join(f.get_path() or f.get_uri() for f in value.get_files())
        else:
            text = str(value)
        links = engines.split_links(text)
        if not links:
            self.toast("Drop .torrent files, magnet links or download links")
            return False
        self.add_links(links, self.app.cfg["download_dir"])
        return True

    def add_links(self, links, folder):
        n = self.app.add_links(links, folder)
        if n:
            self.toast(f"Added {n} download" + ("s" if n > 1 else ""))

    # -- item actions

    def toggle_item(self, it):
        if it.state == DONE:
            self.open_item(it)
        elif it.state in (PAUSED, ERROR):
            self.app.engine(it).resume(it.key[2:])
        else:
            self.app.engine(it).pause(it.key[2:])
        self.app.tick()

    def all_items(self, pause):
        for row in self.rows.values():
            it = row.item
            eng = self.app.engine(it)
            if pause and it.state not in (PAUSED, DONE, ERROR):
                eng.pause(it.key[2:])
            elif not pause and it.state in (PAUSED, ERROR):
                eng.resume(it.key[2:])
        self.app.tick()

    def clear_finished(self):
        for row in list(self.rows.values()):
            if row.item.state == DONE:
                self.app.engine(row.item).remove(row.item.key[2:], False)
        self.app.tick()

    def remove_item(self, it, delete_files):
        if not delete_files:
            self.app.engine(it).remove(it.key[2:], False)
            self.app.tick()
            return
        dlg = Adw.AlertDialog(heading="Delete Files?",
                              body=f"“{it.name}” will be removed and its files deleted from disk.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")

        def on_resp(_d, resp):
            if resp == "delete":
                self.app.engine(it).remove(it.key[2:], True)
                self.app.tick()

        dlg.connect("response", on_resp)
        dlg.present(self)

    def open_item(self, it):
        if it.state not in FINISHED_STATES:
            self.show_in_folder(it)
            return
        if not os.path.exists(it.path):
            self.toast("The file isn't there anymore")
            return
        Gtk.FileLauncher(file=Gio.File.new_for_path(it.path)).launch(self, None, self._launched)

    def show_in_folder(self, it):
        if os.path.exists(it.path):
            Gtk.FileLauncher(file=Gio.File.new_for_path(it.path)).open_containing_folder(
                self, None, self._launched)
        else:
            self.launch_folder(it.save_dir)

    def launch_folder(self, path):
        Gtk.FileLauncher(file=Gio.File.new_for_path(path)).launch(self, None, self._launched)

    def _launched(self, launcher, res):
        try:
            launcher.launch_finish(res)
        except GLib.Error:
            try:
                launcher.open_containing_folder_finish(res)
            except GLib.Error as e:
                if not e.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.toast("Couldn't open it")

    def copy_link(self, it):
        if it.link:
            self.get_clipboard().set(it.link)
            self.toast("Link copied")

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=3))


# ---------------------------------------------------------------- application


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window = None
        self.streamer = None
        self.torrents = None
        self.links = None
        self.cfg = load_config()
        self.add_main_option("version", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Show the version", None)

    def do_handle_local_options(self, opts):
        if opts.contains("version"):
            print(APP_NAME, VERSION)
            return 0
        return -1

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        os.makedirs(STATE_DIR, exist_ok=True)
        if engines.TorrentEngine.available:
            self.torrents = engines.TorrentEngine(STATE_DIR, self.cfg)
        self.links = engines.LinkEngine(STATE_DIR, self.cfg)

        for name, fn, accels in (("preferences", self.show_prefs, ["<Control>comma"]),
                                 ("about", self.show_about, []),
                                 ("quit", self.quit, ["<Control>q"])):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, fn=fn: fn())
            self.add_action(a)
            if accels:
                self.set_accels_for_action("app." + name, accels)
        self.set_accels_for_action("win.add", ["<Control>n"])
        GLib.timeout_add(1000, self.tick)

    def ensure_window(self):
        if self.window is None or self.window not in self.get_windows():
            self.window = Window(self)
            self.window.connect("close-request", lambda *_: (self.quit(), False)[1])
            self.tick()
        self.window.present()
        return self.window

    def do_activate(self):
        self.ensure_window()

    def do_command_line(self, cmdline):
        win = self.ensure_window()
        args = cmdline.get_arguments()[1:]
        text = []
        for a in args:
            if os.path.exists(os.path.join(cmdline.get_cwd() or "", a)):
                a = cmdline.create_file_for_arg(a).get_path()
            text.append(a)
        links = engines.split_links("\n".join(text))
        if links:
            win.add_links(links, self.cfg["download_dir"])
        elif args:
            win.toast("Nothing to download in: " + " ".join(args))
        return 0

    def do_shutdown(self):
        if self.window:
            self.window.set_visible(False)
        try:
            with open(CLOSING_FILE, "w") as f:
                f.write(str(os.getpid()))
        except OSError:
            pass
        if self.links:
            self.links.shutdown()
        if self.torrents:
            self.torrents.shutdown()
        Adw.Application.do_shutdown(self)

    # -- engines

    def engine(self, it):
        return self.torrents if it.kind == "torrent" else self.links

    def add_links(self, links, folder):
        os.makedirs(folder, exist_ok=True)
        added = 0
        for kind, value in links:
            try:
                if kind == "link":
                    self.links.add(value, folder)
                elif not self.torrents:
                    raise RuntimeError(engines.TorrentEngine.missing_hint)
                elif kind == "magnet":
                    self.torrents.add_magnet(value, folder)
                elif kind == "torrent-file":
                    self.torrents.add_file(value, folder)
                elif kind == "torrent-url":
                    self.fetch_torrent(value, folder)
                added += 1
            except Exception as e:
                self.window.toast(str(e))
        self.tick()
        return added

    # -- watching videos

    def play(self, it, waited=0):
        """Open the torrent's video in a player, streaming it if it isn't finished yet."""
        if it.kind != "torrent" or not self.torrents:
            return
        key = it.key[2:]
        info = self.torrents.video_info(key)
        if not info:
            self.window.toast("No video in this download")
            return
        if it.state == PAUSED:
            self.torrents.resume(key)
        # Subtitles are fetched first; give them a few seconds so the player can load them.
        pending_subs = [p for p, done in info["subs"] if not done]
        if pending_subs and not any(done for _p, done in info["subs"]) and waited < 15 and not info["complete"]:
            if waited == 0:
                self.window.toast("Getting subtitles first…")
            GLib.timeout_add(1000, lambda: (self.play(it, waited + 1), False)[1])
            return
        subs = [p for p, done in info["subs"] if done]
        if info["complete"]:
            target = info["path"]
        else:
            if self.streamer is None:
                self.streamer = stream.StreamServer(self.torrents)
            target = self.streamer.url(key, info["index"], info["name"])
        self.launch_player(target, info["name"], subs)

    def launch_player(self, target, title, subs):
        is_url = target.startswith("http")
        mime = Gio.content_type_guess(title, None)[0]
        app = Gio.AppInfo.get_default_for_type(mime, False) or Gio.AppInfo.get_default_for_type("video/mp4", False)
        app_id = (app.get_id() or "") if app else ""
        cmd = None
        if "reel" in app_id.lower():
            reel = os.path.expanduser("~/.local/bin/reel")
            cmd = [reel if os.path.exists(reel) else "reel", f"--title={title}"] + \
                  [f"--sub-file={s}" for s in subs[:1]] + [target]
        elif "vlc" in app_id.lower():
            base = ["flatpak", "run", "org.videolan.VLC"] if app_id == "org.videolan.VLC.desktop" else ["vlc"]
            cmd = base + [f"--meta-title={title}"] + [f"--sub-file={s}" for s in subs[:1]] + [target]
        elif "celluloid" in app_id.lower():
            cmd = ["celluloid"] + [f"--mpv-sub-file={s}" for s in subs] + [target]
        elif "mpv" in app_id.lower():
            cmd = ["mpv", "--force-window=immediate", f"--force-media-title={title}"] + \
                  [f"--sub-file={s}" for s in subs] + [target]
        if cmd:
            try:
                subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except OSError:
                pass
        uri = target if is_url else Gio.File.new_for_path(target).get_uri()
        try:
            if app:
                app.launch_uris([uri], None)
                return
        except GLib.Error:
            pass
        Gtk.UriLauncher(uri=uri).launch(self.window, None, None)

    def fetch_torrent(self, url, folder):
        def work():
            try:
                path = engines.fetch_torrent_url(url)
            except Exception as e:
                GLib.idle_add(self.window.toast, f"Couldn't get the torrent: {e}")
                return
            GLib.idle_add(finish, path)

        def finish(path):
            try:
                self.torrents.add_file(path, folder)
            except Exception as e:
                self.window.toast(f"Not a valid torrent: {e}")
            finally:
                os.remove(path)
            self.tick()

        threading.Thread(target=work, daemon=True).start()

    def tick(self):
        items = []
        if self.torrents:
            items += self.torrents.poll()
        if self.links:
            items += self.links.poll()
        if self.window:
            self.window.update(items)
        for eng in (self.torrents, self.links):
            if eng:
                eng.pop_finished()  # no notifications: the user doesn't want dock badges
        return True

    def set_pref(self, key, value):
        self.cfg[key] = value
        save_config(self.cfg)
        if self.torrents:
            self.torrents.apply_settings(self.cfg)
        if self.links:
            self.links.apply_settings(self.cfg)

    # -- dialogs

    def show_prefs(self, page=None):
        dlg = PrefsDialog(self.window)
        if page:
            dlg.set_visible_page_name(page)
        dlg.present(self.window)

    def show_about(self):
        about = Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID,
                                version=VERSION, developer_name="Arjun",
                                comments="Torrents, magnet links and fast direct downloads.",
                                license_type=Gtk.License.MIT_X11)
        engines_info = []
        engines_info.append("libtorrent " + engines.lt.__version__ if engines.lt else "libtorrent: not installed")
        engines_info.append("aria2: " + ("ready" if self.links.available else "not installed"))
        about.set_debug_info("\n".join(engines_info))
        about.present(self.window)

    # -- installing the engines

    def missing_packages(self):
        pkgs = []
        if not engines.TorrentEngine.available:
            pkgs.append("libtorrent")
        if not self.links.binary:
            pkgs.append("aria2")
        return pkgs

    def install_engines(self):
        """Install the missing engines with the system's package manager behind the password prompt."""
        pkgs = self.missing_packages()
        win = self.window
        if not pkgs:
            return
        cmd = engines.install_command(pkgs)
        if not cmd or not shutil.which("pkexec"):
            win.toast("Install " + " and ".join(pkgs) + " with your package manager, then restart Downloader")
            return
        win.banner.set_title("Installing… enter your password if asked")
        win.banner.set_button_label(None)
        try:
            proc = Gio.Subprocess.new(["pkexec", *cmd],
                                      Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_PIPE)
        except GLib.Error as e:
            win.toast(f"Couldn't start the installer: {e.message}")
            win.show_missing_banner()
            return

        def done(p, res):
            try:
                _ok, _out, err = p.communicate_utf8_finish(res)
            except GLib.Error as e:
                err = e.message
            code = p.get_exit_status() if p.get_if_exited() else -1
            if code == 0:
                win.banner.set_title("Installed — restarting Downloader…")
                self.restart = True
                GLib.timeout_add(800, lambda: (self.quit(), False)[1])
                return
            if code in (126, 127):  # pkexec: password dialog dismissed / not authorised
                win.toast("Install cancelled")
            else:
                last = (err or "").strip().splitlines()[-1:] or ["unknown error"]
                win.toast(f"Install failed: {last[0]}")
            win.show_missing_banner()

        proc.communicate_utf8_async(None, None, done)


def wait_for_closing_copy(timeout=10.0):
    """If a previous Downloader is still saving its state on the way out, wait for it to exit.

    Otherwise this copy would hand its request to the closing one (which owns the app's
    D-Bus name until it exits) and nothing would open.
    """
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with open(CLOSING_FILE) as f:
                pid = int(f.read().strip() or 0)
            os.kill(pid, 0)  # raises if that process is gone
        except (OSError, ValueError):
            break
        if pid == os.getpid():
            break
        time.sleep(0.1)
    try:
        os.remove(CLOSING_FILE)
    except OSError:
        pass


def main():
    wait_for_closing_copy()
    for attempt in range(3):
        app = App()
        app.restart = False
        start = time.monotonic()
        rc = app.run(sys.argv)
        # run() returns 1 at once when registering with D-Bus failed (e.g. the old copy
        # disconnected mid-handover); try again rather than silently not opening.
        if rc == 1 and not app.get_is_registered() and time.monotonic() - start < 5:
            time.sleep(0.5)
            continue
        break
    if app.restart:
        # Start a fresh copy once this one has let go of its D-Bus name, so the newly
        # installed engines get loaded.
        launcher = os.path.realpath(sys.argv[0])
        subprocess.Popen(["sh", "-c", 'sleep 1; exec "$0"', launcher], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # Everything is saved by now.  Exit without running destructors: tearing down the
    # libtorrent session waits ~30 s on the router (UPnP), which kept the app's D-Bus name
    # taken and stopped it from opening again.
    try:
        os.remove(CLOSING_FILE)
    except OSError:
        pass
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)
