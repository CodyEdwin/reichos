"""GTK3 graphical theme manager for XFCE4."""

from __future__ import annotations

import html
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib, Gtk, Pango

from . import packages, util, xfce
from .catalog import DESIGNS, DESIGNS_BY_ID, Design


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    if len(value) != 6:
        return (32, 36, 44)
    try:
        return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except ValueError:
        return (32, 36, 44)


def placeholder_pixbuf(design: Design, width: int = 640, height: int = 360):
    """Render a simple gradient card for designs without a screenshot."""
    name = html.escape(design.name)
    accent = html.escape(design.accent)
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 640 360">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#12151c"/>
      <stop offset="1" stop-color="{accent}"/>
    </linearGradient>
  </defs>
  <rect width="640" height="360" fill="url(#g)"/>
  <circle cx="520" cy="86" r="150" fill="{accent}" fill-opacity="0.32"/>
  <circle cx="112" cy="306" r="118" fill="#ffffff" fill-opacity="0.07"/>
  <rect x="48" y="216" width="360" height="14" rx="7" fill="#ffffff" fill-opacity="0.22"/>
  <rect x="48" y="246" width="280" height="14" rx="7" fill="#ffffff" fill-opacity="0.15"/>
  <text x="48" y="148" font-family="Sans, sans-serif" font-size="64" font-weight="bold" fill="#ffffff">{name}</text>
  <text x="50" y="184" font-family="Sans, sans-serif" font-size="20" fill="#ffffff" fill-opacity="0.75">Athena design for XFCE4</text>
</svg>"""
    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.write(svg.encode("utf-8"))
        loader.close()
        pixbuf = loader.get_pixbuf()
        if pixbuf is not None:
            return pixbuf
    except Exception:
        pass
    r, g, b = _hex_to_rgb(design.accent)
    fallback = GdkPixbuf.Pixbuf.new(
        GdkPixbuf.Colorspace.RGB, False, 8, width, height
    )
    fallback.fill((r << 24) | (g << 16) | (b << 8) | 0xFF)
    return fallback


class PreviewCache:
    def __init__(self) -> None:
        self._cache: dict[tuple[str, int, int], GdkPixbuf.Pixbuf] = {}

    def pixbuf(self, design: Design, width: int, height: int):
        key = (design.id, width, height)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        base = None
        path = util.preview_file(design)
        if path is not None:
            try:
                base = GdkPixbuf.Pixbuf.new_from_file(str(path))
            except GLib.Error:
                base = None
        if base is None:
            base = placeholder_pixbuf(design, 640, 360)
        scaled = base.scale_simple(width, height, GdkPixbuf.InterpType.BILINEAR)
        self._cache[key] = scaled
        return scaled


class ThemeManagerWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="Reich Theme Manager")
        self.set_default_size(1120, 740)
        self.set_size_request(920, 620)

        self.statuses: dict[str, dict] = {}
        self.repo_ok: bool | None = None
        self.active_id: str | None = None
        self.selected_id: str | None = None
        self.backup_available = False
        self.busy = False
        self.refreshing = False
        self.initial_selection_done = False
        self.previews = PreviewCache()
        self.cards: dict[str, dict] = {}

        self._build_ui()
        self.refresh_async()

    # -- UI construction -------------------------------------------------

    def _build_ui(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_border_width(12)
        self.add(outer)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title = Gtk.Label(xalign=0)
        title.set_markup(
            '<span size="xx-large" weight="bold">Reich Theme Manager</span>'
        )
        subtitle = Gtk.Label(
            xalign=0, label="XFCE4 themes from the Athena OS repository"
        )
        subtitle.get_style_context().add_class("dim-label")
        titles.pack_start(title, False, False, 0)
        titles.pack_start(subtitle, False, False, 0)
        header.pack_start(titles, True, True, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.repo_label = Gtk.Label(xalign=1)
        right.pack_start(self.repo_label, False, False, 0)
        self.restore_button = Gtk.Button(label="Restore Previous XFCE Theme")
        self.restore_button.set_sensitive(False)
        self.restore_button.connect("clicked", self.on_restore_clicked)
        right.pack_start(self.restore_button, False, False, 0)
        header.pack_end(right, False, False, 0)
        outer.pack_start(header, False, False, 0)
        outer.pack_start(
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            False,
            False,
            8,
        )

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_wide_handle(True)
        paned.set_position(620)

        left_scroll = Gtk.ScrolledWindow()
        left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        left_scroll.set_shadow_type(Gtk.ShadowType.NONE)
        self.flowbox = Gtk.FlowBox()
        self.flowbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.flowbox.set_activate_on_single_click(True)
        self.flowbox.set_max_children_per_line(2)
        self.flowbox.set_min_children_per_line(2)
        self.flowbox.set_homogeneous(True)
        self.flowbox.set_column_spacing(6)
        self.flowbox.set_row_spacing(6)
        self.flowbox.set_valign(Gtk.Align.START)
        self.flowbox.set_border_width(4)
        self.flowbox.connect(
            "selected-children-changed", self.on_selection_changed
        )
        left_scroll.add(self.flowbox)
        paned.pack1(left_scroll, True, False)
        paned.pack2(self._build_detail_panel(), False, False)
        outer.pack_start(paned, True, True, 0)

        self.log_expander = Gtk.Expander(label="Installation output")
        self.log_expander.set_expanded(False)
        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        log_scroll.set_size_request(-1, 140)
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_monospace(True)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.set_left_margin(6)
        self.log_view.set_right_margin(6)
        self.log_view.set_top_margin(6)
        self.log_view.set_bottom_margin(6)
        self.log_buffer = self.log_view.get_buffer()
        log_scroll.add(self.log_view)
        self.log_expander.add(log_scroll)
        outer.pack_start(self.log_expander, False, False, 4)

        for design in DESIGNS:
            child = Gtk.FlowBoxChild()
            child.design_id = design.id
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            box.set_border_width(7)
            image = Gtk.Image.new_from_pixbuf(
                self.previews.pixbuf(design, 220, 124)
            )
            box.pack_start(image, False, False, 0)
            name_label = Gtk.Label(xalign=0)
            name_label.set_markup(f"<b>{html.escape(design.name)}</b>")
            name_label.set_ellipsize(Pango.EllipsizeMode.END)
            box.pack_start(name_label, False, False, 0)
            status_label = Gtk.Label(xalign=0, label="Checking…")
            status_label.set_ellipsize(Pango.EllipsizeMode.END)
            status_label.set_max_width_chars(26)
            status_label.get_style_context().add_class("dim-label")
            box.pack_start(status_label, False, False, 0)
            child.add(box)
            self.flowbox.add(child)
            self.cards[design.id] = {
                "child": child,
                "name": name_label,
                "status": status_label,
                "box": box,
            }

        self.flowbox.select_child(self.cards[DESIGNS[0].id]["child"])

    def _build_detail_panel(self) -> Gtk.Widget:
        detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        detail.set_border_width(12)
        detail.set_size_request(430, -1)

        self.detail_image = Gtk.Image()
        detail.pack_start(self.detail_image, False, False, 0)

        self.detail_title = Gtk.Label(xalign=0)
        self.detail_title.set_line_wrap(True)
        detail.pack_start(self.detail_title, False, False, 0)

        self.detail_summary = Gtk.Label(xalign=0)
        self.detail_summary.set_line_wrap(True)
        self.detail_summary.set_max_width_chars(52)
        self.detail_summary.set_justify(Gtk.Justification.LEFT)
        self.detail_summary.get_style_context().add_class("dim-label")
        detail.pack_start(self.detail_summary, False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        grid.set_margin_top(4)
        rows = [
            ("gtk", "GTK theme"),
            ("icons", "Icon theme"),
            ("cursor", "Cursor"),
            ("window", "Window decoration"),
            ("wallpaper", "Wallpaper"),
            ("package", "Package"),
        ]
        self.detail_values: dict[str, Gtk.Label] = {}
        for index, (key, caption) in enumerate(rows):
            caption_label = Gtk.Label(xalign=0, label=caption)
            caption_label.get_style_context().add_class("dim-label")
            value_label = Gtk.Label(xalign=0)
            value_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            value_label.set_max_width_chars(32)
            grid.attach(caption_label, 0, index, 1, 1)
            grid.attach(value_label, 1, index, 1, 1)
            self.detail_values[key] = value_label
        detail.pack_start(grid, False, False, 0)

        self.detail_status = Gtk.Label(xalign=0)
        self.detail_status.set_line_wrap(True)
        self.detail_status.set_max_width_chars(52)
        self.detail_status.set_justify(Gtk.Justification.LEFT)
        detail.pack_start(self.detail_status, False, False, 2)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.primary_button = Gtk.Button(label="Install & Apply")
        self.primary_button.connect("clicked", self.on_primary_clicked)
        actions.pack_start(self.primary_button, True, True, 0)
        detail.pack_start(actions, False, False, 0)

        operation_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        self.spinner = Gtk.Spinner()
        self.operation_label = Gtk.Label(xalign=0)
        self.operation_label.set_ellipsize(Pango.EllipsizeMode.END)
        operation_box.pack_start(self.spinner, False, False, 0)
        operation_box.pack_start(self.operation_label, True, True, 0)
        detail.pack_start(operation_box, False, False, 0)
        return detail

    # -- status refresh --------------------------------------------------

    def refresh_async(self) -> None:
        if self.refreshing:
            return
        self.refreshing = True
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self) -> None:
        repo_ok = packages.repo_configured()
        statuses = {design.id: packages.design_status(design) for design in DESIGNS}
        active = xfce.active_design() if xfce.xfconf_available() else None
        backup = xfce.has_backup()
        GLib.idle_add(
            self._on_refreshed,
            repo_ok,
            statuses,
            active.id if active else None,
            backup,
        )

    def _on_refreshed(
        self,
        repo_ok: bool,
        statuses: dict[str, dict],
        active_id: str | None,
        backup: bool,
    ) -> bool:
        self.repo_ok = repo_ok
        self.statuses = statuses
        self.active_id = active_id
        self.backup_available = backup
        self.refreshing = False

        if repo_ok:
            self.repo_label.set_markup(
                "<b>Athena repository:</b> ready"
            )
        else:
            self.repo_label.set_markup(
                "<b>Athena repository:</b> not enabled"
            )
        if not self.initial_selection_done:
            self.initial_selection_done = True
            if active_id and active_id in self.cards:
                self.flowbox.select_child(self.cards[active_id]["child"])
        self._update_cards()
        self._update_detail()
        self.restore_button.set_sensitive(backup and not self.busy)
        return False

    def _card_status_text(self, design: Design, status: dict | None) -> str:
        if self.active_id == design.id:
            return "Active"
        if status is None:
            return "Checking…"
        if status.get("installed"):
            version = status.get("installed_version") or ""
            return f"Installed {version}".strip()
        if status.get("available"):
            if status.get("missing_deps"):
                return "Available · needs AUR deps"
            version = status.get("repo_version") or ""
            return f"Available {version}".strip()
        if self.repo_ok is False:
            return "Athena repo not enabled"
        return "Unavailable"

    def _update_cards(self) -> None:
        for design in DESIGNS:
            card = self.cards[design.id]
            status = self.statuses.get(design.id)
            text = self._card_status_text(design, status)
            if self.active_id == design.id:
                card["status"].set_markup(f"<b>{html.escape(text)}</b>")
            else:
                card["status"].set_text(text)

    def on_selection_changed(self, _flowbox) -> None:
        selected = self.flowbox.get_selected_children()
        if not selected:
            return
        design_id = getattr(selected[0], "design_id", None)
        if design_id and design_id in DESIGNS_BY_ID:
            self.selected_id = design_id
            self._update_detail()

    def _update_detail(self) -> None:
        if not self.selected_id:
            return
        design = DESIGNS_BY_ID[self.selected_id]
        status = self.statuses.get(design.id)
        self.detail_image.set_from_pixbuf(
            self.previews.pixbuf(design, 430, 242)
        )
        self.detail_title.set_markup(
            f'<span size="x-large" weight="bold">{html.escape(design.name)}</span>'
        )
        self.detail_summary.set_text(design.summary)
        values = {
            "gtk": design.gtk_theme,
            "icons": design.icon_theme,
            "cursor": design.cursor_theme,
            "window": design.xfwm_theme,
            "wallpaper": design.background_name,
            "package": design.package,
        }
        for key, value in values.items():
            self.detail_values[key].set_text(value)

        lines: list[str] = []
        installed = bool(status and status.get("installed"))
        available = bool(status and status.get("available"))
        if self.active_id == design.id:
            lines.append("<b>Active on this XFCE4 desktop</b>")
        if status is None:
            lines.append("Checking repository status…")
        elif installed:
            lines.append(
                f"Installed ({status.get('installed_version') or 'unknown version'})"
            )
        elif available:
            lines.append(
                f"Available from Athena ({status.get('repo_version') or 'unknown version'})"
            )
            if status.get("download_total") is not None:
                lines.append(
                    f"Transaction download: {util.human_size(status['download_total'])} "
                    f"({status.get('package_count') or '?'} packages)"
                )
            if status.get("missing_deps"):
                lines.append(
                    "Missing AUR dependencies will be built automatically: "
                    + ", ".join(status["missing_deps"])
                )
        elif self.repo_ok is False:
            lines.append(
                "The Athena pacman repository is not enabled. "
                "Run scripts/setup-athena-repo.sh first."
            )
        else:
            error = status.get("error") if status else None
            lines.append(
                "Not available in configured repositories"
                + (f": {error}" if error else "")
            )
        self.detail_status.set_markup("\n".join(lines))

        if self.busy:
            self.primary_button.set_sensitive(False)
        elif installed:
            self.primary_button.set_label("Apply Theme")
            self.primary_button.set_sensitive(True)
        else:
            self.primary_button.set_label("Install & Apply")
            self.primary_button.set_sensitive(available)

    # -- operations ------------------------------------------------------

    def _append_log(self, line: str) -> bool:
        end_iter = self.log_buffer.get_end_iter()
        if self.log_buffer.get_char_count():
            self.log_buffer.insert(end_iter, "\n")
            end_iter = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end_iter, line)
        mark = self.log_buffer.get_insert()
        self.log_view.scroll_to_mark(mark, 0.0, True, 0.0, 0.0)
        return False

    def _clear_log(self) -> None:
        self.log_buffer.set_text("")

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.busy = busy
        self.flowbox.set_sensitive(not busy)
        self.restore_button.set_sensitive(
            self.backup_available and not busy
        )
        self.operation_label.set_text(message)
        if busy:
            self.spinner.start()
        else:
            self.spinner.stop()
        self._update_detail()

    def _start_operation(self, mode: str, design: Design) -> None:
        if self.busy:
            return
        self._clear_log()
        self.log_expander.set_expanded(True)
        label = (
            f"Installing {design.name} and applying it…"
            if mode == "install-apply"
            else f"Applying {design.name}…"
            if mode == "apply"
            else f"Restoring previous XFCE4 theme…"
        )
        self._set_busy(True, label)
        threading.Thread(
            target=self._operation_worker, args=(mode, design), daemon=True
        ).start()

    def _operation_worker(self, mode: str, design: Design | None) -> None:
        def log(line: str) -> None:
            GLib.idle_add(self._append_log, line)

        try:
            if mode == "restore":
                xfce.restore_backup(log=log)
                message = "Previous XFCE4 theme restored."
            else:
                assert design is not None
                if mode in ("install", "install-apply"):
                    packages.install_design(design, log=log)
                if mode in ("apply", "install-apply"):
                    xfce.apply_design(design, log=log)
                message = (
                    f"{design.name} applied to XFCE4."
                    if mode != "install"
                    else f"{design.name} installed."
                )
            GLib.idle_add(self._finish_operation, True, message)
        except Exception as exc:  # noqa: BLE001 - surfaced in the GUI
            log(f"ERROR: {exc}")
            GLib.idle_add(self._finish_operation, False, str(exc))

    def _finish_operation(self, success: bool, message: str) -> bool:
        self._set_busy(False, message if success else "Operation failed")
        if not success:
            self._show_error(message)
        self.refresh_async()
        return False

    def _show_error(self, message: str) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL | Gtk.DialogFlags.DESTROY_WITH_PARENT,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text="Reich Theme Manager could not complete the operation",
        )
        dialog.format_secondary_text(message)
        dialog.run()
        dialog.destroy()

    def _confirm(self, title: str, secondary: str, action: str) -> bool:
        dialog = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL | Gtk.DialogFlags.DESTROY_WITH_PARENT,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=title,
        )
        dialog.format_secondary_text(secondary)
        dialog.add_button("_Cancel", Gtk.ResponseType.CANCEL)
        accept = dialog.add_button(action, Gtk.ResponseType.OK)
        accept.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.OK

    def on_primary_clicked(self, _button) -> None:
        if self.busy or not self.selected_id:
            return
        design = DESIGNS_BY_ID[self.selected_id]
        status = self.statuses.get(design.id, {})
        if status.get("installed"):
            self._start_operation("apply", design)
            return

        secondary_lines = [f"Package: {design.package}"]
        if status.get("repo_version"):
            secondary_lines[0] += f"  {status['repo_version']}"
        if status.get("download_total") is not None:
            secondary_lines.append(
                f"Transaction download: {util.human_size(status['download_total'])} "
                f"({status.get('package_count') or '?'} packages)"
            )
        if status.get("missing_deps"):
            secondary_lines.append(
                "These AUR dependencies will be built from source: "
                + ", ".join(status["missing_deps"])
            )
        secondary_lines.append(
            "The theme will be applied to your XFCE4 desktop immediately."
        )
        if not self._confirm(
            f"Install {design.name} from Athena?",
            "\n".join(secondary_lines),
            "_Install & Apply",
        ):
            return
        self._start_operation("install-apply", design)

    def on_restore_clicked(self, _button) -> None:
        if self.busy or not self.backup_available:
            return
        if not self._confirm(
            "Restore the previous XFCE4 theme?",
            "This restores the GTK theme, icon theme, cursor, xfwm4 theme, "
            "wallpaper and touched config files saved before the first Athena "
            "theme was applied.",
            "_Restore",
        ):
            return
        self._start_operation("restore", None)  # type: ignore[arg-type]


class ThemeManagerApp(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id="org.reich.AthenaThemeManager")

    def do_activate(self) -> None:
        window = self.get_active_window()
        if window is None:
            window = ThemeManagerWindow(self)
        window.show_all()
        window.present()


def main() -> int:
    app = ThemeManagerApp()
    return app.run(sys.argv)
