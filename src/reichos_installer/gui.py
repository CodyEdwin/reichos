"""GTK 3 graphical wizard for reichos-installer."""

from __future__ import annotations

import threading
import traceback
from pathlib import Path

from . import __version__
from .backend import Installer
from .catalog import DESKTOPS, DISPLAY_MANAGERS
from .config import InstallConfig
from .system import list_disks

try:  # Import lazily enough that --help/--cli work without a display.
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk, Pango
except (ImportError, ValueError) as exc:  # pragma: no cover - GUI optional import guard
    raise ImportError(
        "the graphical installer needs GTK 3 and PyGObject (python-gobject)"
    ) from exc


def _human_size(n: int) -> str:
    value = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TiB"


def _label(text: str = "", *, bold: bool = False, size: str | None = None, wrap: bool = True) -> "Gtk.Label":
    lbl = Gtk.Label(label=text)
    lbl.set_halign(Gtk.Align.START)
    lbl.set_line_wrap(wrap)
    lbl.set_selectable(False)
    if bold or size:
        attrs = Pango.AttrList()
        if bold:
            attrs.insert(Pango.attr_weight_new(Pango.Weight.BOLD))
        if size == "title":
            attrs.insert(Pango.attr_scale_new(2.0))
        elif size == "subtitle":
            attrs.insert(Pango.attr_scale_new(1.25))
        lbl.set_attributes(attrs)
    return lbl


class InstallerWindow(Gtk.Window):
    PAGES = ["Welcome", "Disk", "User & System", "Desktop & Login", "Summary", "Install"]

    def __init__(self) -> None:
        super().__init__(title=f"ReichOS Installer {__version__}")
        self.set_default_size(960, 700)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_border_width(0)
        self.connect("destroy", Gtk.main_quit)

        self.page_index = 0
        self.installing = False
        self.finished = False
        self.install_error: str | None = None
        self.disks: list[dict] = []

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(outer)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        header.set_border_width(18)
        header.get_style_context().add_class("reichos-header")
        self.step_label = _label("", bold=True)
        self.title_label = _label("", size="title")
        header.pack_start(self.step_label, False, False, 0)
        header.pack_start(self.title_label, False, False, 0)
        outer.pack_start(header, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.stack.set_border_width(20)
        outer.pack_start(self.stack, True, True, 0)
        self._build_pages()

        self.status_label = Gtk.Label(label="")
        self.status_label.set_halign(Gtk.Align.START)
        self.status_label.set_line_wrap(True)
        self.status_label.set_margin_start(20)
        self.status_label.set_margin_end(20)
        outer.pack_start(self.status_label, False, False, 6)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_border_width(16)
        buttons.set_halign(Gtk.Align.END)
        self.back_button = Gtk.Button.new_with_label("Back")
        self.back_button.connect("clicked", self.on_back)
        self.next_button = Gtk.Button.new_with_label("Next")
        self.next_button.connect("clicked", self.on_next)
        self.cancel_button = Gtk.Button.new_with_label("Quit")
        self.cancel_button.connect("clicked", self.on_cancel)
        buttons.pack_start(self.cancel_button, False, False, 0)
        buttons.pack_start(self.back_button, False, False, 0)
        buttons.pack_start(self.next_button, False, False, 0)
        outer.pack_start(buttons, False, False, 0)

        css = Gtk.CssProvider()
        css.load_from_data(
            b".reichos-header { background-color: #1b1426; color: #f4e9ff; }"
            b".reichos-header label { color: #f4e9ff; }"
            b".warning { color: #b00020; }"
        )
        self.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.update_chrome()
        self.show_all()

    # ------------------------------------------------------------------ pages
    def _page(self, title: str) -> "Gtk.Box":
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.stack.add_named(box, title)
        return box

    def _build_pages(self) -> None:
        # Welcome
        page = self._page("Welcome")
        page.set_valign(Gtk.Align.CENTER)
        page.pack_start(_label(f"Welcome to ReichOS {__version__} \"Genesis\"", size="title"), False, False, 0)
        page.pack_start(_label(
            "An Arch-based, AI-native desktop with XFCE 4, the Athena Sweet theme, "
            "the Reich Theme Manager, the rpkg package manager and OpenCode wired "
            "into the system through the reichos agent bridge."
        ), False, False, 0)
        page.pack_start(_label(
            "This wizard installs ReichOS to a disk. The selected disk will be erased "
            "completely: all partitions and data on it are destroyed. Back up anything "
            "important before continuing.",
            bold=True,
        ), False, False, 8)
        page.pack_start(_label(
            "You can choose XFCE 4 (preinstalled, works offline) or install another "
            "desktop such as KDE Plasma, GNOME, Cinnamon, MATE, LXQt, Budgie or i3, and "
            "pick LightDM, SDDM, GDM, LXDM or greetd as the display manager. Additional "
            "desktops and display managers are downloaded during installation."
        ), False, False, 0)

        # Disk
        page = self._page("Disk")
        page.pack_start(_label("Select the disk to erase and install ReichOS onto.", bold=True), False, False, 0)
        self.boot_mode_label = _label("")
        page.pack_start(self.boot_mode_label, False, False, 0)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.disk_combo = Gtk.ComboBoxText()
        self.disk_combo.set_hexpand(True)
        self.disk_combo.connect("changed", lambda *_: self._update_disk_info())
        refresh = Gtk.Button.new_with_label("Refresh")
        refresh.connect("clicked", lambda *_: self.refresh_disks())
        row.pack_start(self.disk_combo, True, True, 0)
        row.pack_start(refresh, False, False, 0)
        page.pack_start(row, False, False, 0)
        self.disk_info_label = _label("")
        page.pack_start(self.disk_info_label, False, False, 0)
        self.erase_check = Gtk.CheckButton.new_with_label(
            "Erase the selected disk and install ReichOS on it"
        )
        page.pack_start(self.erase_check, False, False, 12)
        page.pack_start(_label(
            "ReichOS creates a GPT partition table with an EFI system partition "
            "(UEFI) or a small BIOS boot partition (BIOS), plus an ext4 root partition "
            "that fills the rest of the disk. GRUB is installed as the bootloader."
        ), False, False, 0)
        self.refresh_disks()

        # User & System
        page = self._page("User & System")
        page.pack_start(_label("Create your account and configure the system.", bold=True), False, False, 0)
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        self.entries: dict[str, Gtk.Entry] = {}

        def add_row(row_idx: int, key: str, caption: str, default: str = "", *, password: bool = False) -> None:
            lbl = Gtk.Label(label=caption)
            lbl.set_halign(Gtk.Align.END)
            entry = Gtk.Entry()
            entry.set_hexpand(True)
            entry.set_text(default)
            if password:
                entry.set_visibility(False)
                entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            grid.attach(lbl, 0, row_idx, 1, 1)
            grid.attach(entry, 1, row_idx, 1, 1)
            self.entries[key] = entry

        add_row(0, "fullname", "Full name")
        add_row(1, "username", "Username")
        add_row(2, "password", "Password", password=True)
        add_row(3, "password_confirm", "Confirm password", password=True)
        add_row(4, "hostname", "Hostname", "reichos")
        add_row(5, "timezone", "Timezone", "UTC")
        add_row(6, "locale", "Locale", "en_US.UTF-8")
        add_row(7, "keymap", "Keyboard layout", "us")
        page.pack_start(grid, False, False, 0)
        page.pack_start(_label(
            "The username is lowercase letters, digits, '_' or '-'. The first user is added "
            "to wheel, reichos-agent, audio, video, storage, optical, network and rfkill. "
            "The root account stays locked by default; use sudo for administration."
        ), False, False, 8)

        # Desktop & login
        page = self._page("Desktop & Login")
        page.pack_start(_label("Choose the desktop environment and display manager.", bold=True), False, False, 0)
        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        grid.attach(Gtk.Label(label="Desktop"), 0, 0, 1, 1)
        self.desktop_combo = Gtk.ComboBoxText()
        for d in DESKTOPS.values():
            self.desktop_combo.append(d.id, f"{d.name}{' (included offline)' if d.included else ' (download)'}")
        self.desktop_combo.set_active_id("xfce")
        self.desktop_combo.connect("changed", self._on_desktop_changed)
        grid.attach(self.desktop_combo, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Display manager"), 0, 1, 1, 1)
        self.dm_combo = Gtk.ComboBoxText()
        for m in DISPLAY_MANAGERS.values():
            self.dm_combo.append(m.id, f"{m.name}{' (included offline)' if m.included else ' (download)'}")
        self.dm_combo.set_active_id("lightdm")
        self.dm_combo.connect("changed", lambda *_: self._update_desktop_description())
        grid.attach(self.dm_combo, 1, 1, 1, 1)
        page.pack_start(grid, False, False, 0)
        self.desktop_desc = _label("")
        self.dm_desc = _label("")
        page.pack_start(self.desktop_desc, False, False, 6)
        page.pack_start(self.dm_desc, False, False, 0)
        page.pack_start(_label(
            "XFCE 4, its Sweet theme, the Reich Theme Manager, LightDM, OpenCode and rpkg are "
            "already on the live image and install offline. Selecting another desktop or "
            "display manager downloads packages with pacman during installation; connect to "
            "the internet first. You can keep XFCE alongside the new desktop and pick the "
            "session at the login screen."
        ), False, False, 12)
        self._update_desktop_description()

        # Summary
        page = self._page("Summary")
        page.pack_start(_label("Review the installation plan.", bold=True), False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.summary_view = Gtk.TextView()
        self.summary_view.set_editable(False)
        self.summary_view.set_cursor_visible(False)
        self.summary_view.set_wrap_mode(Gtk.WrapMode.WORD)
        scroll.add(self.summary_view)
        page.pack_start(scroll, True, True, 0)
        page.pack_start(_label(
            "Click Install to erase the selected disk and install ReichOS. This cannot be undone."
        ), False, False, 8)

        # Progress / finish
        page = self._page("Install")
        self.progress_label = _label("Ready to install.", bold=True)
        page.pack_start(self.progress_label, False, False, 0)
        self.progress_bar = Gtk.ProgressBar()
        page.pack_start(self.progress_bar, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_monospace(True)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_buffer = self.log_view.get_buffer()
        scroll.add(self.log_view)
        page.pack_start(scroll, True, True, 0)

    # ------------------------------------------------------------- form logic
    def refresh_disks(self) -> None:
        self.disk_combo.remove_all()
        self.disks = list_disks(include_loops=False)
        for d in self.disks:
            label = f"{d['path']} — {_human_size(d['size'])}"
            if d.get("model"):
                label += f" — {d['model']}"
            self.disk_combo.append(d["path"], label)
        if self.disks:
            self.disk_combo.set_active(0)
        efi = Path("/sys/firmware/efi").is_dir()
        self.boot_mode_label.set_text(
            "Boot mode detected: " + ("UEFI (GPT + EFI system partition)" if efi else "BIOS (GPT + BIOS boot partition)")
        )
        self._update_disk_info()

    def _update_disk_info(self) -> None:
        path = self.disk_combo.get_active_id()
        disk = next((d for d in self.disks if d["path"] == path), None)
        if disk is None:
            self.disk_info_label.set_text("No disks detected. Use Refresh or attach a disk.")
        else:
            self.disk_info_label.set_text(
                f"{disk['path']}: {_human_size(disk['size'])} — {disk.get('model') or 'disk'} "
                f"({disk.get('transport') or 'unknown bus'})"
            )

    def _on_desktop_changed(self, *_args) -> None:
        did = self.desktop_combo.get_active_id()
        desktop = DESKTOPS.get(did)
        if desktop is not None:
            self.dm_combo.set_active_id(desktop.default_dm)
        self._update_desktop_description()

    def _update_desktop_description(self) -> None:
        desktop = DESKTOPS.get(self.desktop_combo.get_active_id())
        dm = DISPLAY_MANAGERS.get(self.dm_combo.get_active_id())
        self.desktop_desc.set_text("Desktop: " + (desktop.description if desktop else ""))
        self.dm_desc.set_text("Display manager: " + (dm.description if dm else ""))

    def _form_config(self) -> InstallConfig:
        e = self.entries
        return InstallConfig(
            disk=self.disk_combo.get_active_id() or "",
            username=e["username"].get_text().strip(),
            fullname=e["fullname"].get_text().strip(),
            password=e["password"].get_text(),
            hostname=e["hostname"].get_text().strip(),
            timezone=e["timezone"].get_text().strip(),
            locale=e["locale"].get_text().strip(),
            keymap=e["keymap"].get_text().strip(),
            desktop=self.desktop_combo.get_active_id() or "xfce",
            display_manager=self.dm_combo.get_active_id() or "lightdm",
        )

    def _validate_current(self) -> str | None:
        name = self.PAGES[self.page_index]
        if name == "Welcome":
            return None
        if name == "Disk":
            if not self.disk_combo.get_active_id():
                return "Select a target disk."
            if not self.erase_check.get_active():
                return "Tick the confirmation box to allow erasing the selected disk."
            return None
        if name == "User & System":
            cfg = self._form_config()
            errors = [e for e in cfg.validate() if "desktop" not in e and "display manager" not in e
                      and "target disk" not in e and "boot mode" not in e]
            if not cfg.password:
                errors.append("password is required")
            if self.entries["password"].get_text() != self.entries["password_confirm"].get_text():
                errors.append("passwords do not match")
            return errors[0] if errors else None
        if name == "Desktop & Login":
            return None
        if name == "Summary":
            cfg = self._form_config()
            errors = cfg.validate()
            return errors[0] if errors else None
        return None

    def _refresh_summary(self) -> None:
        cfg = self._form_config()
        efi = Path("/sys/firmware/efi").is_dir()
        desktop = DESKTOPS[cfg.desktop]
        dm = DISPLAY_MANAGERS[cfg.display_manager]
        extra = []
        if not desktop.included or not dm.included:
            extra.append("Additional packages will be downloaded with pacman during installation.")
        lines = [
            "ReichOS 0.1 \"Genesis\" installation plan",
            "",
            f"Target disk:        {cfg.disk}",
            f"Boot mode:          {'UEFI' if efi else 'BIOS'}",
            "Partitioning:       wipe disk, GPT, " + ("EFI system + " if efi else "BIOS boot + ") + "ext4 root",
            "Bootloader:         GRUB",
            "",
            f"Full name:          {cfg.fullname or '(none)'}",
            f"Username:           {cfg.username}",
            "Password:           " + ("*" * len(cfg.password) if cfg.password else "(empty!)"),
            f"Hostname:           {cfg.hostname}",
            f"Timezone:           {cfg.timezone}",
            f"Locale:             {cfg.locale}",
            f"Keyboard layout:    {cfg.keymap}",
            "",
            f"Desktop:            {desktop.name} ({cfg.desktop})",
            f"Display manager:    {dm.name} ({cfg.display_manager})",
            f"Session:            {desktop.session_candidates[0]}",
            "",
            "Included on the live image: XFCE 4, Athena Sweet theme, Reich Theme Manager,",
            "OpenCode with the reichos MCP system bridge, rpkg, pacman, NetworkManager.",
        ]
        if extra:
            lines += ["", *extra]
        lines += ["", "WARNING: everything on the target disk will be erased."]
        self.summary_view.get_buffer().set_text("\n".join(lines) + "\n")

    # --------------------------------------------------------------- navigation
    def update_chrome(self) -> None:
        name = self.PAGES[self.page_index]
        self.title_label.set_text(name if name != "Install" else "Installing ReichOS")
        if self.page_index < 5:
            self.step_label.set_text(f"Step {self.page_index + 1} of 5")
        else:
            self.step_label.set_text("Installation")
        self.stack.set_visible_child_name(name)
        self.back_button.set_sensitive(self.page_index > 0 and not self.installing and not self.finished)
        if self.page_index == 4:
            self.next_button.set_label("Install")
        elif self.finished:
            self.next_button.set_label("Close")
        else:
            self.next_button.set_label("Next")
        self.next_button.set_sensitive(not self.installing)
        self.cancel_button.set_label("Quit" if not self.finished else "Close")
        self.cancel_button.set_sensitive(not self.installing)

    def on_back(self, *_args) -> None:
        if self.installing:
            return
        if self.page_index > 0:
            self.page_index -= 1
            self.status_label.set_text("")
            self.update_chrome()

    def on_next(self, *_args) -> None:
        if self.installing:
            return
        if self.finished:
            self.destroy()
            return
        name = self.PAGES[self.page_index]
        if name == "Summary":
            error = self._validate_current()
            if error:
                self.status_label.set_text(error)
                return
            self.start_install()
            return
        error = self._validate_current()
        if error:
            self.status_label.set_text(error)
            return
        self.status_label.set_text("")
        if name == "Desktop & Login":
            self._refresh_summary()
        self.page_index = min(self.page_index + 1, len(self.PAGES) - 1)
        self.update_chrome()

    def on_cancel(self, *_args) -> None:
        self.destroy()

    # ----------------------------------------------------------------- install
    def append_log(self, line: str) -> None:
        end = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end, line + "\n")
        mark = self.log_buffer.create_mark(None, self.log_buffer.get_end_iter(), False)
        self.log_view.scroll_mark_onscreen(mark)
        self.log_buffer.delete_mark(mark)

    def start_install(self) -> None:
        cfg = self._form_config()
        errors = cfg.validate()
        if errors:
            self.status_label.set_text(errors[0])
            return
        self.installing = True
        self.page_index = 5
        self.update_chrome()
        self.progress_label.set_text("Installing ReichOS — please wait…")
        self.progress_bar.pulse()
        self._pulse_id = GLib.timeout_add(120, self._pulse)

        def worker() -> None:
            def log(line: str) -> None:
                GLib.idle_add(self.append_log, line)

            try:
                installer = Installer(cfg, log=log)
                result = installer.install()
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                GLib.idle_add(self._install_finished, False, message)
            else:
                GLib.idle_add(
                    self._install_finished,
                    True,
                    f"ReichOS was installed successfully ({result['desktop']} + "
                    f"{result['display_manager']}). You can close this window and reboot.",
                )

        threading.Thread(target=worker, daemon=True).start()

    def _pulse(self) -> bool:
        if self.installing:
            self.progress_bar.pulse()
            return True
        return False

    def _install_finished(self, ok: bool, message: str) -> bool:
        self.installing = False
        self.finished = True
        if hasattr(self, "_pulse_id"):
            try:
                GLib.source_remove(self._pulse_id)
            except Exception:  # noqa: BLE001
                pass
        if ok:
            self.progress_bar.set_fraction(1.0)
            self.progress_label.set_text("Installation complete")
        else:
            self.progress_label.set_text("Installation failed")
        self.append_log(("SUCCESS: " if ok else "ERROR: ") + message)
        self.status_label.set_text(message)
        self.update_chrome()
        self.next_button.set_label("Close")
        self.next_button.set_sensitive(True)
        return False


def run() -> int:
    InstallerWindow()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
