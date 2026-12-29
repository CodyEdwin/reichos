/*
 * ReichOS Installer — GTK 3 wizard front-end (C, no Python).
 *
 * Talks to the Rust `reichos-installer` CLI/backend for validation helpers,
 * partition operations, and the actual installation. Includes a guided
 * erase-disk mode and a manual partition manager (create/delete roles: EFI,
 * root, home, swap; format toggles) plus bootloader selection (GRUB/rEFInd).
 */
#include <gtk/gtk.h>
#include <json-c/json.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <errno.h>
#include <limits.h>

#define APP_VERSION "0.1.1"
#define N_PAGES 6

static const char *PAGE_NAMES[N_PAGES] = {"Welcome", "Disk & Partitions", "User & System", "Desktop & Login", "Summary", "Install"};

typedef struct {
    GtkWidget *window, *stack, *step_label, *title_label, *status_label;
    GtkWidget *back_button, *next_button, *quit_button;
    /* Disk page */
    GtkWidget *mode_guided, *mode_manual;
    GtkWidget *guided_box, *manual_box;
    GtkWidget *disk_combo, *disk_info_label, *boot_mode_label, *erase_check, *bootloader_combo;
    GtkWidget *part_disk_combo, *part_tree, *part_summary_label;
    GtkListStore *part_store;
    GHashTable *part_roles, *part_formats, *part_sizes, *part_fstypes;
    char *efi;
    /* User page */
    GtkWidget *e_fullname, *e_username, *e_password, *e_password2, *e_hostname, *e_timezone, *e_locale, *e_keymap;
    /* Desktop page */
    GtkWidget *desktop_combo, *dm_combo, *desktop_desc, *dm_desc;
    /* Summary / install */
    GtkWidget *summary_view;
    GtkWidget *progress_bar, *progress_label, *log_view, *finish_label;
    GtkTextBuffer *log_buffer;
    int page_index;
    gboolean installing, finished;
    char *cli_path;
    char *config_path;
} App;

static App app;

static const char *desktop_ids[] = {"xfce", "plasma", "gnome", "cinnamon", "mate", "lxqt", "budgie", "i3"};
static const char *desktop_names[] = {"XFCE 4 (included offline)", "KDE Plasma (download)", "GNOME (download)", "Cinnamon (download)", "MATE (download)", "LXQt (download)", "Budgie (download)", "i3 tiling (download)"};
static const char *desktop_default_dm[] = {"lightdm", "sddm", "gdm", "lightdm", "lightdm", "sddm", "lightdm", "lightdm"};
static const char *dm_ids[] = {"lightdm", "sddm", "gdm", "lxdm", "greetd"};
static const char *dm_names[] = {"LightDM (included offline)", "SDDM (download)", "GDM (download)", "LXDM (download)", "greetd + tuigreet (download)"};
static const int N_DESKTOPS = 8, N_DMS = 5;

/* ------------------------------------------------------------------ helpers */

static void set_status(const char *text) {
    gtk_label_set_text(GTK_LABEL(app.status_label), text ? text : "");
}

static void append_log(const char *line) {
    GtkTextIter end;
    gtk_text_buffer_get_end_iter(app.log_buffer, &end);
    gtk_text_buffer_insert(app.log_buffer, &end, line, -1);
    gtk_text_buffer_insert(app.log_buffer, &end, "\n", -1);
    gtk_text_buffer_get_end_iter(app.log_buffer, &end);
    GtkTextMark *mark = gtk_text_buffer_create_mark(app.log_buffer, NULL, &end, FALSE);
    gtk_text_view_scroll_mark_onscreen(GTK_TEXT_VIEW(app.log_view), mark);
    gtk_text_buffer_delete_mark(app.log_buffer, mark);
}

static gboolean log_idle(gpointer data) {
    char *line = (char *)data;
    append_log(line);
    g_free(line);
    return G_SOURCE_REMOVE;
}

/* Run a command captured (argv NULL-terminated). Returns exit status, sets *out. */
static int run_capture(char **argv, char **out) {
    int status = -1;
    char *stdout_buf = NULL;
    GError *err = NULL;
    if (!g_spawn_sync(NULL, argv, NULL, G_SPAWN_SEARCH_PATH, NULL, NULL, &stdout_buf, NULL, &status, &err)) {
        if (out) *out = g_strdup(err ? err->message : "spawn failed");
        if (err) g_error_free(err);
        return -1;
    }
    if (out) *out = stdout_buf; else g_free(stdout_buf);
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    return -1;
}

static int run_cli(const char *arg1, const char *arg2, const char *arg3, const char *arg4, char **out) {
    char *argv[8];
    int n = 0;
    argv[n++] = app.cli_path;
    if (arg1) argv[n++] = (char *)arg1;
    if (arg2) argv[n++] = (char *)arg2;
    if (arg3) argv[n++] = (char *)arg3;
    if (arg4) argv[n++] = (char *)arg4;
    argv[n] = NULL;
    return run_capture(argv, out);
}

static char *human_size(guint64 bytes) {
    const char *units[] = {"B", "KiB", "MiB", "GiB", "TiB"};
    double v = (double)bytes;
    int i = 0;
    while (v >= 1024.0 && i < 4) { v /= 1024.0; i++; }
    if (i == 0) return g_strdup_printf("%.0f %s", v, units[i]);
    return g_strdup_printf("%.1f %s", v, units[i]);
}

static gboolean efi_system(void) {
    return g_file_test("/sys/firmware/efi", G_FILE_TEST_IS_DIR);
}

static void show_error(const char *title, const char *msg) {
    GtkWidget *d = gtk_message_dialog_new(GTK_WINDOW(app.window), GTK_DIALOG_MODAL | GTK_DIALOG_DESTROY_WITH_PARENT, GTK_MESSAGE_ERROR, GTK_BUTTONS_OK, "%s", msg);
    gtk_window_set_title(GTK_WINDOW(d), title);
    gtk_dialog_run(GTK_DIALOG(d));
    gtk_widget_destroy(d);
}

static gboolean confirm_dialog(const char *title, const char *msg) {
    GtkWidget *d = gtk_message_dialog_new(GTK_WINDOW(app.window), GTK_DIALOG_MODAL | GTK_DIALOG_DESTROY_WITH_PARENT, GTK_MESSAGE_QUESTION, GTK_BUTTONS_YES_NO, "%s", msg);
    gtk_window_set_title(GTK_WINDOW(d), title);
    int r = gtk_dialog_run(GTK_DIALOG(d));
    gtk_widget_destroy(d);
    return r == GTK_RESPONSE_YES;
}

static GtkWidget *make_label(const char *text, gboolean bold, double scale) {
    GtkWidget *l = gtk_label_new(text);
    gtk_label_set_xalign(GTK_LABEL(l), 0.0f);
    gtk_label_set_line_wrap(GTK_LABEL(l), TRUE);
    PangoAttrList *attrs = pango_attr_list_new();
    if (bold) pango_attr_list_insert(attrs, pango_attr_weight_new(PANGO_WEIGHT_BOLD));
    if (scale != 1.0) pango_attr_list_insert(attrs, pango_attr_scale_new(scale));
    gtk_label_set_attributes(GTK_LABEL(l), attrs);
    pango_attr_list_unref(attrs);
    return l;
}

static GtkWidget *make_page(const char *name) {
    GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 10);
    gtk_container_set_border_width(GTK_CONTAINER(box), 20);
    gtk_stack_add_named(GTK_STACK(app.stack), box, name);
    return box;
}

/* --------------------------------------------------------- partition manager */

static json_object *parse_cli_json(const char *arg1, const char *arg2, const char *arg3, int *rc) {
    char *out = NULL;
    int r = run_cli(arg1, arg2, arg3, NULL, &out);
    if (rc) *rc = r;
    if (r != 0 || !out) { g_free(out); return NULL; }
    json_object *obj = json_tokener_parse(out);
    g_free(out);
    return obj;
}

static void refresh_partitions(void) {
    const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo));
    gtk_list_store_clear(app.part_store);
    if (!disk) { gtk_label_set_text(GTK_LABEL(app.part_summary_label), "Select a disk to manage its partitions."); return; }
    json_object *arr = parse_cli_json("--list-partitions-json", disk, NULL, NULL);
    if (!arr || !json_object_is_type(arr, json_type_array)) {
        gtk_label_set_text(GTK_LABEL(app.part_summary_label), "No partitions yet. Use 'New GPT partition table' and 'Add partition'.");
        if (arr) json_object_put(arr);
        return;
    }
    int n = (int)json_object_array_length(arr);
    for (int i = 0; i < n; i++) {
        json_object *p = json_object_array_get_idx(arr, i);
        const char *path = json_object_get_string(json_object_object_get(p, "path"));
        guint64 size = (guint64)json_object_get_int64(json_object_object_get(p, "size"));
        const char *fstype = json_object_get_string(json_object_object_get(p, "fstype"));
        const char *parttype = json_object_get_string(json_object_object_get(p, "parttype"));
        if (!path) continue;
        if (!fstype) fstype = "raw";
        char *hs = human_size(size);
        const char *role = g_hash_table_lookup(app.part_roles, path);
        if (!role) {
            if (parttype && g_ascii_strncasecmp(parttype, "c12a7328", 8) == 0) {
                role = "efi";
                g_hash_table_replace(app.part_roles, g_strdup(path), g_strdup("efi"));
            } else {
                role = "none";
            }
        }
        /* Existing partitions are never formatted unless the user explicitly
         * asks for it; newly added partitions are marked format=true by on_part_add_ok. */
        gboolean fmt = GPOINTER_TO_INT(g_hash_table_lookup(app.part_formats, path));
        GtkTreeIter iter;
        gtk_list_store_append(app.part_store, &iter);
        gtk_list_store_set(app.part_store, &iter, 0, path, 1, hs, 2, fstype, 3, role, 4, fmt ? "yes" : "no", -1);
        g_free(hs);
    }
    json_object_put(arr);
    char *msg = g_strdup_printf("%d partition(s) on %s. Assign roles (EFI, root, home, swap) and format options, then choose Next.", n, disk);
    gtk_label_set_text(GTK_LABEL(app.part_summary_label), msg);
    g_free(msg);
}

static void refresh_part_disks(void) {
    const char *cur = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo));
    gtk_combo_box_text_remove_all(GTK_COMBO_BOX_TEXT(app.part_disk_combo));
    json_object *arr = parse_cli_json("--list-disks-json", NULL, NULL, NULL);
    if (arr && json_object_is_type(arr, json_type_array)) {
        int n = (int)json_object_array_length(arr);
        for (int i = 0; i < n; i++) {
            json_object *d = json_object_array_get_idx(arr, i);
            const char *path = json_object_get_string(json_object_object_get(d, "path"));
            const char *model = json_object_get_string(json_object_object_get(d, "model"));
            guint64 size = (guint64)json_object_get_int64(json_object_object_get(d, "size"));
            if (!path) continue;
            char *hs = human_size(size);
            char *label = g_strdup_printf("%s — %s%s%s", path, hs, (model && *model) ? " — " : "", (model && *model) ? model : "");
            gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(app.part_disk_combo), path, label);
            g_free(label); g_free(hs);
        }
        json_object_put(arr);
    }
    if (cur && !gtk_combo_box_set_active_id(GTK_COMBO_BOX(app.part_disk_combo), cur)) {
        if (gtk_tree_model_iter_n_children(GTK_TREE_MODEL(gtk_combo_box_get_model(GTK_COMBO_BOX(app.part_disk_combo))), NULL) > 0)
            gtk_combo_box_set_active(GTK_COMBO_BOX(app.part_disk_combo), 0);
    } else if (!cur) {
        gtk_combo_box_set_active(GTK_COMBO_BOX(app.part_disk_combo), 0);
    }
    refresh_partitions();
}

static void refresh_disks(void) {
    const char *cur = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.disk_combo));
    gtk_combo_box_text_remove_all(GTK_COMBO_BOX_TEXT(app.disk_combo));
    json_object *arr = parse_cli_json("--list-disks-json", NULL, NULL, NULL);
    if (arr && json_object_is_type(arr, json_type_array)) {
        int n = (int)json_object_array_length(arr);
        for (int i = 0; i < n; i++) {
            json_object *d = json_object_array_get_idx(arr, i);
            const char *path = json_object_get_string(json_object_object_get(d, "path"));
            const char *model = json_object_get_string(json_object_object_get(d, "model"));
            const char *tran = json_object_get_string(json_object_object_get(d, "transport"));
            guint64 size = (guint64)json_object_get_int64(json_object_object_get(d, "size"));
            if (!path) continue;
            char *hs = human_size(size);
            char *label = g_strdup_printf("%s — %s%s%s%s%s", path, hs, (model && *model) ? " — " : "", (model && *model) ? model : "", (tran && *tran) ? " (" : "", (tran && *tran) ? tran : "");
            if (tran && *tran) { char *tmp = g_strconcat(label, ")", NULL); g_free(label); label = tmp; }
            gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(app.disk_combo), path, label);
            g_free(label); g_free(hs);
        }
        json_object_put(arr);
    }
    if (cur) gtk_combo_box_set_active_id(GTK_COMBO_BOX(app.disk_combo), cur);
    if (gtk_combo_box_get_active(GTK_COMBO_BOX(app.disk_combo)) < 0)
        gtk_combo_box_set_active(GTK_COMBO_BOX(app.disk_combo), 0);
    app.efi = efi_system() ? "true" : "false";
    gtk_label_set_text(GTK_LABEL(app.boot_mode_label),
        efi_system() ? "Boot mode detected: UEFI (GPT + EFI system partition)" : "Boot mode detected: BIOS (GPT + BIOS boot partition)");
    /* Bootloader options depend on firmware mode. */
    GtkComboBox *bl = GTK_COMBO_BOX(app.bootloader_combo);
    const char *bl_cur = gtk_combo_box_get_active_id(bl);
    GtkListStore *bls = GTK_LIST_STORE(gtk_combo_box_get_model(bl));
    gtk_list_store_clear(bls);
    GtkTreeIter it;
    gtk_list_store_append(bls, &it); gtk_list_store_set(bls, &it, 0, "grub", 1, "GRUB (BIOS + UEFI)", -1);
    if (efi_system()) { gtk_list_store_append(bls, &it); gtk_list_store_set(bls, &it, 0, "refind", 1, "rEFInd (UEFI only)", -1); }
    if (!bl_cur || !gtk_combo_box_set_active_id(bl, bl_cur)) gtk_combo_box_set_active_id(bl, "grub");

    const char *dpath = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.disk_combo));
    if (dpath) {
        json_object *darr = parse_cli_json("--list-disks-json", NULL, NULL, NULL);
        char *info = g_strdup_printf("%s selected", dpath);
        if (darr) {
            int n = (int)json_object_array_length(darr);
            for (int i = 0; i < n; i++) {
                json_object *d = json_object_array_get_idx(darr, i);
                const char *p = json_object_get_string(json_object_object_get(d, "path"));
                if (p && strcmp(p, dpath) == 0) {
                    const char *model = json_object_get_string(json_object_object_get(d, "model"));
                    const char *tran = json_object_get_string(json_object_object_get(d, "transport"));
                    guint64 size = (guint64)json_object_get_int64(json_object_object_get(d, "size"));
                    char *hs = human_size(size);
                    g_free(info);
                    info = g_strdup_printf("%s: %s — %s (%s)", p, hs, (model && *model) ? model : "disk", (tran && *tran) ? tran : "unknown bus");
                    g_free(hs);
                }
            }
            json_object_put(darr);
        }
        gtk_label_set_text(GTK_LABEL(app.disk_info_label), info);
        g_free(info);
    } else {
        gtk_label_set_text(GTK_LABEL(app.disk_info_label), "No disks detected. Attach a disk or use Refresh.");
    }
    refresh_part_disks();
}

static void on_disk_changed(GtkComboBox *combo, gpointer data) {
    (void)combo; (void)data;
    const char *dpath = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.disk_combo));
    if (dpath && gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo)) &&
        strcmp(dpath, gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo))) != 0) {
        gtk_combo_box_set_active_id(GTK_COMBO_BOX(app.part_disk_combo), dpath);
    }
}

static void set_role(const char *device, const char *role, gboolean format) {
    g_hash_table_replace(app.part_roles, g_strdup(device), g_strdup(role));
    g_hash_table_replace(app.part_formats, g_strdup(device), GINT_TO_POINTER(format ? 1 : 0));
}

static gboolean selected_partition(char **device, char **role, gboolean *format, int *number) {
    GtkTreeSelection *sel = gtk_tree_view_get_selection(GTK_TREE_VIEW(app.part_tree));
    GtkTreeModel *model;
    GtkTreeIter iter;
    if (!gtk_tree_selection_get_selected(sel, &model, &iter)) return FALSE;
    gchar *dev = NULL, *r = NULL;
    gtk_tree_model_get(model, &iter, 0, &dev, 3, &r, -1);
    if (device) *device = dev; else g_free(dev);
    if (role) *role = r; else g_free(r);
    if (format) {
        const char *f = g_hash_table_lookup(app.part_formats, dev);
        *format = f ? GPOINTER_TO_INT(f) != 0 : FALSE;
    }
    if (number) *number = atoi(dev + strlen(dev));
    while (number && *number > 0 && g_ascii_isdigit(dev[strlen(dev) - 1])) {
        /* compute trailing number below */
        break;
    }
    if (number) {
        const char *p = dev + strlen(dev);
        while (p > dev && g_ascii_isdigit(*(p - 1))) p--;
        *number = atoi(p);
    }
    return TRUE;
}

static void on_part_wipe(GtkButton *b, gpointer d) {
    (void)b; (void)d;
    const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo));
    if (!disk) { show_error("No disk", "Select a disk in the partition manager first."); return; }
    if (geteuid() != 0) { show_error("Administrator privileges required", "Partitioning needs root privileges. Launch the installer from the desktop icon or with sudo."); return; }
    char *msg = g_strdup_printf("Create a new empty GPT partition table on %s?\n\nALL partitions and data on this disk will be destroyed.", disk);
    gboolean ok = confirm_dialog("Wipe disk", msg);
    g_free(msg);
    if (!ok) return;
    char *out = NULL;
    int rc = run_cli("--part-wipe", disk, NULL, NULL, &out);
    if (rc != 0) { show_error("Partitioning failed", out ? out : "wipe failed"); g_free(out); return; }
    g_free(out);
    g_hash_table_remove_all(app.part_roles);
    g_hash_table_remove_all(app.part_formats);
    refresh_partitions();
    set_status("New GPT partition table created. Add partitions with 'Add partition'.");
}

static void on_part_add_response(GtkDialog *dlg, gint resp, gpointer data);
static void on_part_edit_response(GtkDialog *dlg, gint resp, gpointer data);
static void on_refresh_clicked(GtkButton *b, gpointer data);
static void on_part_disk_changed(GtkComboBox *c, gpointer data);

static void on_part_add_ok(GtkButton *b, gpointer dialog) {
    (void)b;
    GtkWidget *dlg = GTK_WIDGET(dialog);
    GtkWidget *size_entry = g_object_get_data(G_OBJECT(dlg), "size_entry");
    GtkWidget *role_combo = g_object_get_data(G_OBJECT(dlg), "role_combo");
    const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo));
    const char *role = gtk_combo_box_get_active_id(GTK_COMBO_BOX(role_combo));
    const char *size_s = gtk_entry_get_text(GTK_ENTRY(size_entry));
    char *end = NULL;
    long mb = strtol(size_s, &end, 10);
    if (!disk || !role || mb < 0 || (end && *end != '\0')) {
        show_error("Invalid values", "Enter a size in MiB (0 = use all remaining space) and choose a role.");
        return;
    }
    char mbuf[32];
    snprintf(mbuf, sizeof(mbuf), "%ld", mb);
    char *out = NULL;
    int rc = run_cli("--part-add", disk, mbuf, role, &out);
    if (rc != 0) { show_error("Could not add partition", out ? out : "sfdisk failed"); g_free(out); return; }
    char *new_dev = NULL;
    json_object *o = out ? json_tokener_parse(out) : NULL;
    if (o) {
        json_object *dv = json_object_object_get(o, "device");
        if (dv && json_type_string == json_object_get_type(dv)) new_dev = g_strdup(json_object_get_string(dv));
        json_object_put(o);
    }
    g_free(out);
    gtk_widget_destroy(dlg);
    refresh_partitions();
    if (new_dev) {
        set_role(new_dev, strcmp(role, "linux") == 0 ? "none" : role, strcmp(role, "linux") != 0);
        g_free(new_dev);
    }
    refresh_partitions();
    set_status("Partition created.");
}

static void on_part_add(GtkButton *b, gpointer d) {
    (void)b; (void)d;
    const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo));
    if (!disk) { show_error("No disk", "Select a disk first."); return; }
    if (geteuid() != 0) { show_error("Administrator privileges required", "Partitioning needs root privileges. Launch the installer from the desktop icon or with sudo."); return; }
    GtkWidget *dlg = gtk_dialog_new_with_buttons("Add partition", GTK_WINDOW(app.window), GTK_DIALOG_MODAL | GTK_DIALOG_DESTROY_WITH_PARENT, "_Cancel", GTK_RESPONSE_CANCEL, "_Add", GTK_RESPONSE_OK, NULL);
    GtkWidget *grid = gtk_grid_new();
    gtk_grid_set_row_spacing(GTK_GRID(grid), 8);
    gtk_grid_set_column_spacing(GTK_GRID(grid), 10);
    gtk_container_set_border_width(GTK_CONTAINER(grid), 12);
    gtk_grid_attach(GTK_GRID(grid), gtk_label_new("Size in MiB (0 = rest of disk)"), 0, 0, 1, 1);
    GtkWidget *size_entry = gtk_entry_new();
    gtk_entry_set_text(GTK_ENTRY(size_entry), "0");
    gtk_grid_attach(GTK_GRID(grid), size_entry, 1, 0, 1, 1);
    gtk_grid_attach(GTK_GRID(grid), gtk_label_new("Role"), 0, 1, 1, 1);
    GtkWidget *role_combo = gtk_combo_box_text_new();
    gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(role_combo), "efi", "EFI system partition (UEFI)");
    gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(role_combo), "root", "Root filesystem (/)");
    gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(role_combo), "home", "Home partition (/home)");
    gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(role_combo), "swap", "Swap partition");
    gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(role_combo), "biosboot", "BIOS boot partition (8 MiB, BIOS + GPT)");
    gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(role_combo), "linux", "Linux partition (unused / assign later)");
    gtk_combo_box_set_active(GTK_COMBO_BOX(role_combo), 1);
    gtk_grid_attach(GTK_GRID(grid), role_combo, 1, 1, 1, 1);
    gtk_container_add(GTK_CONTAINER(gtk_dialog_get_content_area(GTK_DIALOG(dlg))), grid);
    g_object_set_data(G_OBJECT(dlg), "size_entry", size_entry);
    g_object_set_data(G_OBJECT(dlg), "role_combo", role_combo);
    g_signal_connect(dlg, "response", G_CALLBACK(on_part_add_response), NULL);
    gtk_widget_show_all(dlg);
}

static void on_part_edit_ok(GtkButton *b, gpointer dialog) {
    (void)b;
    GtkWidget *dlg = GTK_WIDGET(dialog);
    char *dev = g_object_get_data(G_OBJECT(dlg), "device");
    GtkWidget *role_combo = g_object_get_data(G_OBJECT(dlg), "role_combo");
    GtkWidget *fmt_check = g_object_get_data(G_OBJECT(dlg), "fmt_check");
    const char *role = gtk_combo_box_get_active_id(GTK_COMBO_BOX(role_combo));
    if (dev && role) set_role(dev, role, gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(fmt_check)));
    gtk_widget_destroy(dlg);
    refresh_partitions();
}

static void on_part_edit(GtkButton *b, gpointer d) {
    (void)b; (void)d;
    char *dev = NULL, *role = NULL; gboolean fmt = FALSE; int num = 0;
    if (!selected_partition(&dev, &role, &fmt, &num)) { show_error("No selection", "Select a partition in the list first."); return; }
    if (geteuid() != 0) { /* role mapping is local; still allowed */ }
    GtkWidget *dlg = gtk_dialog_new_with_buttons("Edit partition", GTK_WINDOW(app.window), GTK_DIALOG_MODAL | GTK_DIALOG_DESTROY_WITH_PARENT, "_Cancel", GTK_RESPONSE_CANCEL, "_Apply", GTK_RESPONSE_OK, NULL);
    GtkWidget *grid = gtk_grid_new();
    gtk_grid_set_row_spacing(GTK_GRID(grid), 8); gtk_grid_set_column_spacing(GTK_GRID(grid), 10);
    gtk_container_set_border_width(GTK_CONTAINER(grid), 12);
    char *title = g_strdup_printf("Partition %s", dev);
    gtk_grid_attach(GTK_GRID(grid), gtk_label_new(title), 0, 0, 2, 1);
    g_free(title);
    gtk_grid_attach(GTK_GRID(grid), gtk_label_new("Role"), 0, 1, 1, 1);
    GtkWidget *role_combo = gtk_combo_box_text_new();
    const char *rids[] = {"none", "efi", "root", "home", "swap", "biosboot"};
    const char *rnames[] = {"None (ignore)", "EFI system partition (UEFI)", "Root filesystem (/)", "Home partition (/home)", "Swap", "BIOS boot partition (BIOS + GPT)"};
    for (int i = 0; i < 6; i++) gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(role_combo), rids[i], rnames[i]);
    gtk_combo_box_set_active_id(GTK_COMBO_BOX(role_combo), role ? role : "none");
    gtk_grid_attach(GTK_GRID(grid), role_combo, 1, 1, 1, 1);
    GtkWidget *fmt_check = gtk_check_button_new_with_label("Format this partition during installation (erases its data)");
    gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(fmt_check), fmt);
    gtk_grid_attach(GTK_GRID(grid), fmt_check, 0, 2, 2, 1);
    gtk_container_add(GTK_CONTAINER(gtk_dialog_get_content_area(GTK_DIALOG(dlg))), grid);
    g_object_set_data_full(G_OBJECT(dlg), "device", dev, g_free);
    g_object_set_data(G_OBJECT(dlg), "role_combo", role_combo);
    g_object_set_data(G_OBJECT(dlg), "fmt_check", fmt_check);
    g_free(role);
    g_signal_connect(dlg, "response", G_CALLBACK(on_part_edit_response), NULL);
    gtk_widget_show_all(dlg);
}

static void on_part_add_response(GtkDialog *dlg, gint resp, gpointer data) {
    (void)data;
    if (resp == GTK_RESPONSE_OK) on_part_add_ok(NULL, dlg);
    else gtk_widget_destroy(GTK_WIDGET(dlg));
}

static void on_part_edit_response(GtkDialog *dlg, gint resp, gpointer data) {
    (void)data;
    if (resp == GTK_RESPONSE_OK) on_part_edit_ok(NULL, dlg);
    else gtk_widget_destroy(GTK_WIDGET(dlg));
}

static void on_refresh_clicked(GtkButton *b, gpointer data) { (void)b; (void)data; refresh_disks(); }
static void on_part_disk_changed(GtkComboBox *c, gpointer data) { (void)c; (void)data; refresh_partitions(); }

static void on_part_delete(GtkButton *b, gpointer d) {
    (void)b; (void)d;
    char *dev = NULL; int num = 0;
    if (!selected_partition(&dev, NULL, NULL, &num)) { show_error("No selection", "Select a partition in the list first."); return; }
    if (geteuid() != 0) { show_error("Administrator privileges required", "Partitioning needs root privileges. Launch the installer from the desktop icon or with sudo."); g_free(dev); return; }
    const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo));
    char *msg = g_strdup_printf("Delete partition %s?\n\nAll data on this partition will be destroyed.", dev);
    gboolean ok = confirm_dialog("Delete partition", msg);
    g_free(msg);
    if (!ok) { g_free(dev); return; }
    char nbuf[32]; snprintf(nbuf, sizeof(nbuf), "%d", num);
    char *out = NULL;
    int rc = run_cli("--part-delete", disk, nbuf, NULL, &out);
    if (rc != 0) { show_error("Could not delete partition", out ? out : "sfdisk failed"); g_free(out); g_free(dev); return; }
    g_free(out);
    g_hash_table_remove(app.part_roles, dev);
    g_hash_table_remove(app.part_formats, dev);
    g_free(dev);
    refresh_partitions();
    set_status("Partition deleted.");
}

static gboolean manual_mode_active(void) {
    return gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(app.mode_manual));
}

static void update_mode_sensitivity(void) {
    gboolean manual = manual_mode_active();
    gtk_widget_set_sensitive(app.guided_box, !manual);
    gtk_widget_set_sensitive(app.manual_box, manual);
}

static void on_mode_toggled(GtkToggleButton *b, gpointer d) {
    (void)d;
    if (!gtk_toggle_button_get_active(b)) return;
    update_mode_sensitivity();
    set_status("");
}

/* --------------------------------------------------------------- desktop UI */

static void update_desktop_desc(void) {
    const char *did = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.desktop_combo));
    const char *mid = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.dm_combo));
    const char *dtext = "Desktop";
    const char *mtext = "Display manager";
    if (did) {
        for (int i = 0; i < N_DESKTOPS; i++) if (strcmp(did, desktop_ids[i]) == 0) dtext = desktop_names[i];
    }
    if (mid) {
        for (int i = 0; i < N_DMS; i++) if (strcmp(mid, dm_ids[i]) == 0) mtext = dm_names[i];
    }
    char *dt = g_strdup_printf("Desktop: %s", dtext);
    char *mt = g_strdup_printf("Display manager: %s", mtext);
    gtk_label_set_text(GTK_LABEL(app.desktop_desc), dt);
    gtk_label_set_text(GTK_LABEL(app.dm_desc), mt);
    g_free(dt); g_free(mt);
}

static void on_desktop_changed(GtkComboBox *combo, gpointer d) {
    (void)d;
    const char *did = gtk_combo_box_get_active_id(combo);
    if (did) {
        for (int i = 0; i < N_DESKTOPS; i++) {
            if (strcmp(did, desktop_ids[i]) == 0) { gtk_combo_box_set_active_id(GTK_COMBO_BOX(app.dm_combo), desktop_default_dm[i]); break; }
        }
    }
    update_desktop_desc();
}

static void on_dm_changed(GtkComboBox *c, gpointer d) { (void)c; (void)d; update_desktop_desc(); }

/* ------------------------------------------------------------- validation */

static gboolean valid_username(const char *s) {
    if (!s || !*s) return FALSE;
    size_t n = strlen(s);
    if (n > 32) return FALSE;
    if (!((*s >= 'a' && *s <= 'z') || *s == '_')) return FALSE;
    for (size_t i = 1; i < n; i++) if (!((s[i] >= 'a' && s[i] <= 'z') || (s[i] >= '0' && s[i] <= '9') || s[i] == '_' || s[i] == '-')) return FALSE;
    const char *reserved[] = {"root", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news", "uucp", "proxy", "nobody", "dbus", "avahi", "colord", "polkitd", "rtkit", "sddm", "lightdm", "gdm", "geoclue", "flatpak", "tss", "uuidd", "greetd", "tor", "git", "http", "postgres", "redis", "reich", NULL};
    for (int i = 0; reserved[i]; i++) if (strcmp(s, reserved[i]) == 0) return FALSE;
    return TRUE;
}

static gboolean valid_hostname(const char *s) {
    if (!s || !*s) return FALSE;
    size_t n = strlen(s);
    if (n > 63) return FALSE;
    if (!g_ascii_isalnum(s[0]) || !g_ascii_isalnum(s[n - 1])) return FALSE;
    for (size_t i = 0; i < n; i++) if (!(g_ascii_isalnum(s[i]) || s[i] == '-')) return FALSE;
    return TRUE;
}

static gboolean valid_simple_chars(const char *s, const char *extra) {
    if (!s || !*s) return FALSE;
    for (const char *p = s; *p; p++) {
        if (!(g_ascii_isalnum(*p) || strchr(extra, *p))) return FALSE;
    }
    return TRUE;
}

static int manual_partition_count(const char *role) {
    int count = 0;
    GHashTableIter iter;
    gpointer k, v;
    g_hash_table_iter_init(&iter, app.part_roles);
    while (g_hash_table_iter_next(&iter, &k, &v)) {
        if (strcmp((const char *)v, role) == 0) count++;
    }
    return count;
}

static const char *validate_current(void) {
    const char *name = PAGE_NAMES[app.page_index];
    if (strcmp(name, "Welcome") == 0) return NULL;
    if (strcmp(name, "Disk & Partitions") == 0) {
        if (app.page_index == 1) {
            const char *did = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.desktop_combo));
            (void)did;
        }
        const char *bl = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.bootloader_combo));
        if (bl && strcmp(bl, "refind") == 0 && !efi_system()) return "rEFInd requires UEFI boot mode. Choose GRUB or boot the installer in UEFI mode.";
        if (!manual_mode_active()) {
            if (!gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.disk_combo))) return "Select a target disk.";
            if (!gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(app.erase_check))) return "Tick the confirmation box to allow erasing the selected disk.";
            return NULL;
        }
        if (!gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo))) return "Select a disk in the partition manager.";
        if (manual_partition_count("root") != 1) return "Manual partitioning needs exactly one partition with role 'Root filesystem (/)'.";
        {
            GHashTableIter it; gpointer k, v; gboolean root_fmt = FALSE;
            g_hash_table_iter_init(&it, app.part_roles);
            while (g_hash_table_iter_next(&it, &k, &v)) {
                if (strcmp((const char *)v, "root") == 0)
                    root_fmt = GPOINTER_TO_INT(g_hash_table_lookup(app.part_formats, (const char *)k)) != 0;
            }
            if (!root_fmt) return "The root partition must be marked for formatting (select it and use 'Edit role/format…').";
        }
        if (efi_system() && manual_partition_count("efi") < 1) return "UEFI manual partitioning needs an EFI system partition (set a partition's role to EFI).";
        if (!efi_system() && manual_partition_count("biosboot") < 1) return "BIOS manual partitioning on GPT needs a BIOS boot partition (role 'BIOS boot partition', 8 MiB).";
        return NULL;
    }
    if (strcmp(name, "User & System") == 0) {
        const char *user = gtk_entry_get_text(GTK_ENTRY(app.e_username));
        const char *pw = gtk_entry_get_text(GTK_ENTRY(app.e_password));
        const char *pw2 = gtk_entry_get_text(GTK_ENTRY(app.e_password2));
        const char *host = gtk_entry_get_text(GTK_ENTRY(app.e_hostname));
        if (!*user) return "Username is required.";
        if (!valid_username(user)) return "Username must be lowercase letters, digits, '_' or '-', starting with a letter or '_' (not a reserved name).";
        if (!*pw) return "Password is required.";
        if (strcmp(pw, pw2) != 0) return "Passwords do not match.";
        if (!valid_hostname(host)) return "Invalid hostname (letters, digits and '-', not starting or ending with '-').";
        if (!valid_simple_chars(gtk_entry_get_text(GTK_ENTRY(app.e_timezone)), "/_+-.")) return "Invalid timezone (e.g. Europe/Berlin or UTC).";
        if (!valid_simple_chars(gtk_entry_get_text(GTK_ENTRY(app.e_locale)), "_.@-")) return "Invalid locale (e.g. en_US.UTF-8).";
        if (!valid_simple_chars(gtk_entry_get_text(GTK_ENTRY(app.e_keymap)), "_.-")) return "Invalid keyboard layout.";
        return NULL;
    }
    if (strcmp(name, "Desktop & Login") == 0) return NULL;
    if (strcmp(name, "Summary") == 0) {
        const char *root_err = NULL;
        /* Reuse previous page validators for a complete sanity check. */
        int saved = app.page_index;
        app.page_index = 1; root_err = validate_current();
        if (root_err) { app.page_index = saved; return root_err; }
        app.page_index = 2; root_err = validate_current();
        app.page_index = saved;
        if (root_err) return root_err;
        return NULL;
    }
    return NULL;
}

/* --------------------------------------------------------------- summary */

static void refresh_summary(void) {
    GString *s = g_string_new("");
    const char *boot_mode = efi_system() ? "UEFI" : "BIOS";
    const char *bl = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.bootloader_combo));
    const char *did = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.desktop_combo));
    const char *mid = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.dm_combo));
    g_string_append_printf(s, "ReichOS 0.1 \"Genesis\" installation plan\n\n");
    g_string_append_printf(s, "Boot mode:          %s\n", boot_mode);
    g_string_append_printf(s, "Bootloader:         %s\n", (bl && strcmp(bl, "refind") == 0) ? "rEFInd (UEFI)" : "GRUB");
    if (manual_mode_active()) {
        const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo));
        g_string_append_printf(s, "Partitioning:       Manual partitioning on %s\n\n", disk ? disk : "?");
        GtkTreeIter iter;
        gboolean valid = gtk_tree_model_get_iter_first(GTK_TREE_MODEL(app.part_store), &iter);
        while (valid) {
            gchar *dev = NULL, *hs = NULL, *fs = NULL, *role = NULL, *fmt = NULL;
            gtk_tree_model_get(GTK_TREE_MODEL(app.part_store), &iter, 0, &dev, 1, &hs, 2, &fs, 3, &role, 4, &fmt, -1);
            if (role && strcmp(role, "none") != 0)
                g_string_append_printf(s, "  %-12s %-9s %-8s role=%-5s format=%s\n", dev, hs, fs, role, fmt);
            g_free(dev); g_free(hs); g_free(fs); g_free(role); g_free(fmt);
            valid = gtk_tree_model_iter_next(GTK_TREE_MODEL(app.part_store), &iter);
        }
    } else {
        const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.disk_combo));
        g_string_append_printf(s, "Target disk:        %s\n", disk ? disk : "?");
        g_string_append_printf(s, "Partitioning:       wipe disk, GPT, %s + ext4 root\n", efi_system() ? "EFI system" : "BIOS boot");
    }
    g_string_append_printf(s, "\nFull name:          %s\n", gtk_entry_get_text(GTK_ENTRY(app.e_fullname)));
    g_string_append_printf(s, "Username:           %s\n", gtk_entry_get_text(GTK_ENTRY(app.e_username)));
    g_string_append_printf(s, "Password:           %s\n", *gtk_entry_get_text(GTK_ENTRY(app.e_password)) ? "(set)" : "(empty!)");
    g_string_append_printf(s, "Hostname:           %s\n", gtk_entry_get_text(GTK_ENTRY(app.e_hostname)));
    g_string_append_printf(s, "Timezone:           %s\n", gtk_entry_get_text(GTK_ENTRY(app.e_timezone)));
    g_string_append_printf(s, "Locale:             %s\n", gtk_entry_get_text(GTK_ENTRY(app.e_locale)));
    g_string_append_printf(s, "Keyboard layout:    %s\n", gtk_entry_get_text(GTK_ENTRY(app.e_keymap)));
    g_string_append_printf(s, "\nDesktop:            %s (%s)\n", did ? did : "?", mid ? mid : "?");
    g_string_append_printf(s, "\nIncluded on the live image: XFCE 4, Athena Sweet theme, Reich Theme Manager,\nOpenCode with the reichos MCP system bridge, rpkg, pacman, NetworkManager.\n");
    if ((did && strcmp(did, "xfce") != 0) || (mid && strcmp(mid, "lightdm") != 0))
        g_string_append(s, "\nNote: the selected desktop/display manager will be downloaded with pacman during installation (internet required).\n");
    g_string_append(s, "\nWARNING: partitions/disk selected above will be erased. This cannot be undone.\n");
    gtk_text_buffer_set_text(gtk_text_view_get_buffer(GTK_TEXT_VIEW(app.summary_view)), s->str, -1);
    g_string_free(s, TRUE);
}

/* --------------------------------------------------------------- install */

static char *shell_quote(const char *s) {
    GString *g = g_string_new("'");
    for (const char *p = s; *p; p++) {
        if (*p == '\'') g_string_append(g, "'\\''"); else g_string_append_c(g, *p);
    }
    g_string_append_c(g, '\'');
    return g_string_free(g, FALSE);
}

static char *write_config_file(void) {
    json_object *root = json_object_new_object();
    json_object_object_add(root, "username", json_object_new_string(gtk_entry_get_text(GTK_ENTRY(app.e_username))));
    json_object_object_add(root, "password", json_object_new_string(gtk_entry_get_text(GTK_ENTRY(app.e_password))));
    json_object_object_add(root, "fullname", json_object_new_string(gtk_entry_get_text(GTK_ENTRY(app.e_fullname))));
    json_object_object_add(root, "hostname", json_object_new_string(gtk_entry_get_text(GTK_ENTRY(app.e_hostname))));
    json_object_object_add(root, "timezone", json_object_new_string(gtk_entry_get_text(GTK_ENTRY(app.e_timezone))));
    json_object_object_add(root, "locale", json_object_new_string(gtk_entry_get_text(GTK_ENTRY(app.e_locale))));
    json_object_object_add(root, "keymap", json_object_new_string(gtk_entry_get_text(GTK_ENTRY(app.e_keymap))));
    const char *did = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.desktop_combo));
    const char *mid = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.dm_combo));
    const char *bl = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.bootloader_combo));
    json_object_object_add(root, "desktop", json_object_new_string(did ? did : "xfce"));
    json_object_object_add(root, "display_manager", json_object_new_string(mid ? mid : "lightdm"));
    json_object_object_add(root, "bootloader", json_object_new_string(bl ? bl : "grub"));
    json_object_object_add(root, "efi", json_object_new_boolean(efi_system()));
    json_object_object_add(root, "offline", json_object_new_boolean(FALSE));
    json_object_object_add(root, "skip_bootloader", json_object_new_boolean(FALSE));
    if (manual_mode_active()) {
        const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.part_disk_combo));
        if (disk) json_object_object_add(root, "disk", json_object_new_string(disk));
        json_object *parts = json_object_new_array();
        GtkTreeIter iter;
        gboolean valid = gtk_tree_model_get_iter_first(GTK_TREE_MODEL(app.part_store), &iter);
        while (valid) {
            gchar *dev = NULL, *role = NULL, *fmt = NULL;
            gtk_tree_model_get(GTK_TREE_MODEL(app.part_store), &iter, 0, &dev, 3, &role, 4, &fmt, -1);
            if (role && strcmp(role, "none") != 0 && dev) {
                json_object *p = json_object_new_object();
                json_object_object_add(p, "device", json_object_new_string(dev));
                json_object_object_add(p, "role", json_object_new_string(role));
                json_object_object_add(p, "format", json_object_new_boolean(fmt && strcmp(fmt, "yes") == 0));
                json_object_array_add(parts, p);
            }
            g_free(dev); g_free(role); g_free(fmt);
            valid = gtk_tree_model_iter_next(GTK_TREE_MODEL(app.part_store), &iter);
        }
        json_object_object_add(root, "manual_partitions", parts);
    } else {
        const char *disk = gtk_combo_box_get_active_id(GTK_COMBO_BOX(app.disk_combo));
        if (disk) json_object_object_add(root, "disk", json_object_new_string(disk));
    }
    const char *json_text = json_object_to_json_string_ext(root, JSON_C_TO_STRING_PRETTY);
    char tmpl[] = "/tmp/reichos-installer-XXXXXX.json";
    int fd = g_mkstemp(tmpl);
    if (fd < 0) { json_object_put(root); return NULL; }
    fchmod(fd, 0600);
    ssize_t wr = write(fd, json_text, strlen(json_text));
    (void)wr;
    close(fd);
    json_object_put(root);
    return g_strdup(tmpl);
}

typedef struct { App *app; int ok; char *message; } InstallDone;

static gboolean finish_idle(gpointer data) {
    InstallDone *done = (InstallDone *)data;
    app.installing = FALSE;
    app.finished = TRUE;
    gtk_progress_bar_set_fraction(GTK_PROGRESS_BAR(app.progress_bar), done->ok ? 1.0 : 0.0);
    gtk_label_set_text(GTK_LABEL(app.progress_label), done->ok ? "Installation complete" : "Installation failed");
    gtk_label_set_text(GTK_LABEL(app.finish_label), done->message);
    append_log(done->ok ? "SUCCESS: installation finished." : "ERROR: installation failed.");
    gtk_widget_set_sensitive(app.next_button, TRUE);
    gtk_button_set_label(GTK_BUTTON(app.next_button), "Close");
    gtk_widget_set_sensitive(app.back_button, FALSE);
    gtk_widget_set_sensitive(app.quit_button, TRUE);
    g_free(done->message);
    g_free(done);
    return G_SOURCE_REMOVE;
}

static gpointer install_thread(gpointer data) {
    (void)data;
    char *cli_q = shell_quote(app.cli_path);
    char *cfg_q = shell_quote(app.config_path);
    char *cmd = g_strdup_printf("%s --cli --config %s --yes 2>&1", cli_q, cfg_q);
    g_free(cli_q); g_free(cfg_q);
    FILE *fp = popen(cmd, "r");
    g_free(cmd);
    int status = 1;
    if (fp) {
        char *line = NULL;
        size_t cap = 0;
        ssize_t n;
        while ((n = getline(&line, &cap, fp)) != -1) {
            if (n > 0 && line[n - 1] == '\n') line[n - 1] = '\0';
            g_idle_add(log_idle, g_strdup(line));
        }
        free(line);
        int st = pclose(fp);
        status = WIFEXITED(st) ? WEXITSTATUS(st) : 1;
    }
    unlink(app.config_path);
    InstallDone *done = g_new0(InstallDone, 1);
    done->app = &app;
    done->ok = (status == 0);
    done->message = done->ok ? g_strdup("ReichOS was installed successfully. You can close this window and reboot.") : g_strdup_printf("The installer exited with status %d. Review the log above.", status);
    g_idle_add(finish_idle, done);
    return NULL;
}

static gboolean pulse_cb(gpointer data) {
    (void)data;
    if (app.installing) { gtk_progress_bar_pulse(GTK_PROGRESS_BAR(app.progress_bar)); return G_SOURCE_CONTINUE; }
    return G_SOURCE_REMOVE;
}

static void start_install(void) {
    app.config_path = write_config_file();
    if (!app.config_path) { set_status("Could not write temporary configuration file."); return; }
    app.installing = TRUE;
    app.page_index = 5;
    gtk_stack_set_visible_child_name(GTK_STACK(app.stack), PAGE_NAMES[5]);
    gtk_label_set_text(GTK_LABEL(app.step_label), "Installation");
    gtk_label_set_text(GTK_LABEL(app.title_label), "Installing ReichOS");
    gtk_widget_set_sensitive(app.back_button, FALSE);
    gtk_widget_set_sensitive(app.next_button, FALSE);
    gtk_widget_set_sensitive(app.quit_button, FALSE);
    set_status("");
    gtk_label_set_text(GTK_LABEL(app.progress_label), "Installing ReichOS — please wait…");
    gtk_label_set_text(GTK_LABEL(app.finish_label), "");
    gtk_progress_bar_pulse(GTK_PROGRESS_BAR(app.progress_bar));
    g_timeout_add(120, pulse_cb, NULL);
    GThread *th = g_thread_new("install", install_thread, NULL);
    g_thread_unref(th);
}

/* -------------------------------------------------------------- navigation */

static void update_chrome(void) {
    const char *name = PAGE_NAMES[app.page_index];
    gtk_label_set_text(GTK_LABEL(app.title_label), app.page_index == 5 ? "Installing ReichOS" : name);
    if (app.page_index < 5) {
        char *s = g_strdup_printf("Step %d of 5", app.page_index + 1);
        gtk_label_set_text(GTK_LABEL(app.step_label), s);
        g_free(s);
    } else {
        gtk_label_set_text(GTK_LABEL(app.step_label), "Installation");
    }
    gtk_stack_set_visible_child_name(GTK_STACK(app.stack), name);
    gtk_widget_set_sensitive(app.back_button, app.page_index > 0 && !app.installing && !app.finished);
    gtk_widget_set_sensitive(app.next_button, !app.installing);
    gtk_widget_set_sensitive(app.quit_button, !app.installing);
    if (app.page_index == 4) gtk_button_set_label(GTK_BUTTON(app.next_button), "Install");
    else if (app.finished) gtk_button_set_label(GTK_BUTTON(app.next_button), "Close");
    else gtk_button_set_label(GTK_BUTTON(app.next_button), "Next");
}

static void on_back(GtkButton *b, gpointer d) {
    (void)b; (void)d;
    if (app.installing || app.page_index <= 0) return;
    app.page_index--;
    set_status("");
    update_chrome();
}

static void on_next(GtkButton *b, gpointer d) {
    (void)b; (void)d;
    if (app.installing) return;
    if (app.finished) { gtk_widget_destroy(app.window); return; }
    const char *name = PAGE_NAMES[app.page_index];
    if (strcmp(name, "Summary") == 0) {
        const char *err = validate_current();
        if (err) { set_status(err); return; }
        start_install();
        return;
    }
    const char *err = validate_current();
    if (err) { set_status(err); return; }
    set_status("");
    if (strcmp(name, "Desktop & Login") == 0) refresh_summary();
    if (app.page_index < 4) app.page_index++;
    update_chrome();
}

static void on_quit(GtkButton *b, gpointer d) { (void)b; (void)d; gtk_widget_destroy(app.window); }
static void on_window_destroy(GtkWidget *w, gpointer d) { (void)w; (void)d; gtk_main_quit(); }

/* ---------------------------------------------------------------- UI build */

static GtkWidget *build_welcome(void) {
    GtkWidget *p = make_page("Welcome");
    gtk_widget_set_valign(p, GTK_ALIGN_CENTER);
    gtk_box_pack_start(GTK_BOX(p), make_label("Welcome to ReichOS 0.1.1 \"Genesis\"", TRUE, 1.9), FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(p), make_label("An Arch-based, AI-native desktop with XFCE 4, the Athena Sweet theme, the Reich Theme Manager, the rpkg package manager and OpenCode wired into the system through the reichos agent bridge.", FALSE, 1.0), FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(p), make_label("This wizard installs ReichOS to a disk. The selected disk or partitions will be erased completely: back up anything important before continuing.", TRUE, 1.0), FALSE, FALSE, 8);
    gtk_box_pack_start(GTK_BOX(p), make_label("You can erase a whole disk (guided partitioning) or open the built-in partition manager to create/delete partitions and assign roles (EFI, root, home, swap). Choose XFCE 4 (preinstalled, works offline) or another desktop such as KDE Plasma, GNOME, Cinnamon, MATE, LXQt, Budgie or i3, a display manager (LightDM, SDDM, GDM, LXDM, greetd), and a bootloader (GRUB or rEFInd on UEFI).", FALSE, 1.0), FALSE, FALSE, 0);
    return p;
}

static GtkWidget *build_disk(void) {
    GtkWidget *page = make_page("Disk & Partitions");
    gtk_box_pack_start(GTK_BOX(page), make_label("Choose how to partition the target disk.", TRUE, 1.15), FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(page), app.boot_mode_label = make_label("", FALSE, 1.0), FALSE, FALSE, 0);

    /* Mode selection */
    GtkWidget *mode_row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 16);
    app.mode_guided = gtk_radio_button_new_with_label(NULL, "Guided: erase disk and install ReichOS");
    app.mode_manual = gtk_radio_button_new_with_label_from_widget(GTK_RADIO_BUTTON(app.mode_guided), "Manual partitioning (partition manager)");
    gtk_box_pack_start(GTK_BOX(mode_row), app.mode_guided, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(mode_row), app.mode_manual, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(page), mode_row, FALSE, FALSE, 4);

    /* Bootloader selection */
    GtkWidget *bl_row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 10);
    gtk_box_pack_start(GTK_BOX(bl_row), gtk_label_new("Bootloader:"), FALSE, FALSE, 0);
    app.bootloader_combo = gtk_combo_box_text_new();
    gtk_box_pack_start(GTK_BOX(bl_row), app.bootloader_combo, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(page), bl_row, FALSE, FALSE, 0);

    /* Guided box */
    app.guided_box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 8);
    GtkWidget *row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
    app.disk_combo = gtk_combo_box_text_new();
    gtk_widget_set_hexpand(app.disk_combo, TRUE);
    GtkWidget *refresh = gtk_button_new_with_label("Refresh disks");
    gtk_box_pack_start(GTK_BOX(row), app.disk_combo, TRUE, TRUE, 0);
    gtk_box_pack_start(GTK_BOX(row), refresh, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(app.guided_box), row, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(app.guided_box), app.disk_info_label = make_label("", FALSE, 1.0), FALSE, FALSE, 0);
    app.erase_check = gtk_check_button_new_with_label("Erase the selected disk and install ReichOS on it");
    gtk_box_pack_start(GTK_BOX(app.guided_box), app.erase_check, FALSE, FALSE, 6);
    gtk_box_pack_start(GTK_BOX(app.guided_box), make_label("Guided mode creates a GPT partition table with an EFI system partition (UEFI) or an 8 MiB BIOS boot partition (BIOS), plus an ext4 root partition filling the rest of the disk.", FALSE, 1.0), FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(page), app.guided_box, FALSE, FALSE, 0);

    /* Manual partition manager */
    app.manual_box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 8);
    GtkWidget *prow = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
    gtk_box_pack_start(GTK_BOX(prow), gtk_label_new("Disk:"), FALSE, FALSE, 0);
    app.part_disk_combo = gtk_combo_box_text_new();
    gtk_widget_set_hexpand(app.part_disk_combo, TRUE);
    gtk_box_pack_start(GTK_BOX(prow), app.part_disk_combo, TRUE, TRUE, 0);
    gtk_box_pack_start(GTK_BOX(app.manual_box), prow, FALSE, FALSE, 0);
    app.part_store = gtk_list_store_new(5, G_TYPE_STRING, G_TYPE_STRING, G_TYPE_STRING, G_TYPE_STRING, G_TYPE_STRING);
    app.part_tree = gtk_tree_view_new_with_model(GTK_TREE_MODEL(app.part_store));
    const char *cols[] = {"Partition", "Size", "Filesystem", "Role", "Format"};
    for (int i = 0; i < 5; i++) {
        GtkCellRenderer *r = gtk_cell_renderer_text_new();
        GtkTreeViewColumn *c = gtk_tree_view_column_new_with_attributes(cols[i], r, "text", i, NULL);
        gtk_tree_view_column_set_resizable(c, TRUE);
        gtk_tree_view_column_set_expand(c, i == 0);
        gtk_tree_view_append_column(GTK_TREE_VIEW(app.part_tree), c);
    }
    GtkWidget *scroll = gtk_scrolled_window_new(NULL, NULL);
    gtk_widget_set_vexpand(scroll, TRUE);
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(scroll), GTK_POLICY_AUTOMATIC, GTK_POLICY_AUTOMATIC);
    gtk_container_add(GTK_CONTAINER(scroll), app.part_tree);
    gtk_widget_set_size_request(scroll, -1, 150);
    gtk_box_pack_start(GTK_BOX(app.manual_box), scroll, TRUE, TRUE, 0);

    GtkWidget *btns = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
    GtkWidget *wipe = gtk_button_new_with_label("New GPT partition table");
    GtkWidget *add = gtk_button_new_with_label("Add partition…");
    GtkWidget *edit = gtk_button_new_with_label("Edit role/format…");
    GtkWidget *del = gtk_button_new_with_label("Delete partition");
    gtk_box_pack_start(GTK_BOX(btns), wipe, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(btns), add, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(btns), edit, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(btns), del, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(app.manual_box), btns, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(app.manual_box), app.part_summary_label = make_label("", FALSE, 1.0), FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(app.manual_box), make_label("Create a new GPT table, add partitions (sizes in MiB, 0 = rest of disk), then assign roles: EFI system (UEFI), root (/) — required, optional home (/home) and swap. Existing partitions can be assigned roles and formatted, or left untouched. New partitions are formatted during installation.", FALSE, 1.0), FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(page), app.manual_box, TRUE, TRUE, 0);

    g_signal_connect(app.mode_manual, "toggled", G_CALLBACK(on_mode_toggled), NULL);
    g_signal_connect(app.disk_combo, "changed", G_CALLBACK(on_disk_changed), NULL);
    g_signal_connect(refresh, "clicked", G_CALLBACK(on_refresh_clicked), NULL);
    g_signal_connect(wipe, "clicked", G_CALLBACK(on_part_wipe), NULL);
    g_signal_connect(add, "clicked", G_CALLBACK(on_part_add), NULL);
    g_signal_connect(edit, "clicked", G_CALLBACK(on_part_edit), NULL);
    g_signal_connect(del, "clicked", G_CALLBACK(on_part_delete), NULL);
    g_signal_connect(app.part_disk_combo, "changed", G_CALLBACK(on_part_disk_changed), NULL);
    update_mode_sensitivity();
    return page;
}

static GtkWidget *add_entry_row(GtkWidget *grid, int row, const char *caption, const char *def, gboolean password) {
    GtkWidget *l = gtk_label_new(caption);
    gtk_widget_set_halign(l, GTK_ALIGN_END);
    GtkWidget *e = gtk_entry_new();
    gtk_widget_set_hexpand(e, TRUE);
    gtk_entry_set_text(GTK_ENTRY(e), def);
    if (password) gtk_entry_set_visibility(GTK_ENTRY(e), FALSE);
    gtk_grid_attach(GTK_GRID(grid), l, 0, row, 1, 1);
    gtk_grid_attach(GTK_GRID(grid), e, 1, row, 1, 1);
    return e;
}

static GtkWidget *build_user(void) {
    GtkWidget *page = make_page("User & System");
    gtk_box_pack_start(GTK_BOX(page), make_label("Create your account and configure the system.", TRUE, 1.1), FALSE, FALSE, 0);
    GtkWidget *grid = gtk_grid_new();
    gtk_grid_set_row_spacing(GTK_GRID(grid), 8);
    gtk_grid_set_column_spacing(GTK_GRID(grid), 12);
    app.e_fullname = add_entry_row(grid, 0, "Full name", "", FALSE);
    app.e_username = add_entry_row(grid, 1, "Username", "", FALSE);
    app.e_password = add_entry_row(grid, 2, "Password", "", TRUE);
    app.e_password2 = add_entry_row(grid, 3, "Confirm password", "", TRUE);
    app.e_hostname = add_entry_row(grid, 4, "Hostname", "reichos", FALSE);
    app.e_timezone = add_entry_row(grid, 5, "Timezone", "UTC", FALSE);
    app.e_locale = add_entry_row(grid, 6, "Locale", "en_US.UTF-8", FALSE);
    app.e_keymap = add_entry_row(grid, 7, "Keyboard layout", "us", FALSE);
    gtk_box_pack_start(GTK_BOX(page), grid, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(page), make_label("The username is lowercase letters, digits, '_' or '-'. The first user is added to wheel, reichos-agent, audio, video, storage, optical, network and rfkill. The root account stays locked by default; use sudo for administration.", FALSE, 1.0), FALSE, FALSE, 8);
    return page;
}

static GtkWidget *build_desktop(void) {
    GtkWidget *page = make_page("Desktop & Login");
    gtk_box_pack_start(GTK_BOX(page), make_label("Choose the desktop environment and display manager.", TRUE, 1.1), FALSE, FALSE, 0);
    GtkWidget *grid = gtk_grid_new();
    gtk_grid_set_row_spacing(GTK_GRID(grid), 10);
    gtk_grid_set_column_spacing(GTK_GRID(grid), 12);
    gtk_grid_attach(GTK_GRID(grid), gtk_label_new("Desktop"), 0, 0, 1, 1);
    app.desktop_combo = gtk_combo_box_text_new();
    for (int i = 0; i < N_DESKTOPS; i++) gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(app.desktop_combo), desktop_ids[i], desktop_names[i]);
    gtk_combo_box_set_active_id(GTK_COMBO_BOX(app.desktop_combo), "xfce");
    gtk_grid_attach(GTK_GRID(grid), app.desktop_combo, 1, 0, 1, 1);
    gtk_grid_attach(GTK_GRID(grid), gtk_label_new("Display manager"), 0, 1, 1, 1);
    app.dm_combo = gtk_combo_box_text_new();
    for (int i = 0; i < N_DMS; i++) gtk_combo_box_text_append(GTK_COMBO_BOX_TEXT(app.dm_combo), dm_ids[i], dm_names[i]);
    gtk_combo_box_set_active_id(GTK_COMBO_BOX(app.dm_combo), "lightdm");
    gtk_grid_attach(GTK_GRID(grid), app.dm_combo, 1, 1, 1, 1);
    gtk_box_pack_start(GTK_BOX(page), grid, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(page), app.desktop_desc = make_label("", FALSE, 1.0), FALSE, FALSE, 6);
    gtk_box_pack_start(GTK_BOX(page), app.dm_desc = make_label("", FALSE, 1.0), FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(page), make_label("XFCE 4, its Sweet theme, the Reich Theme Manager, LightDM, OpenCode and rpkg are already on the live image and install offline. Selecting another desktop or display manager downloads packages with pacman during installation; connect to the internet first. You can keep XFCE alongside the new desktop and pick the session at the login screen.", FALSE, 1.0), FALSE, FALSE, 12);
    g_signal_connect(app.desktop_combo, "changed", G_CALLBACK(on_desktop_changed), NULL);
    g_signal_connect(app.dm_combo, "changed", G_CALLBACK(on_dm_changed), NULL);
    return page;
}

static GtkWidget *build_summary(void) {
    GtkWidget *page = make_page("Summary");
    gtk_box_pack_start(GTK_BOX(page), make_label("Review the installation plan.", TRUE, 1.1), FALSE, FALSE, 0);
    GtkWidget *scroll = gtk_scrolled_window_new(NULL, NULL);
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(scroll), GTK_POLICY_AUTOMATIC, GTK_POLICY_AUTOMATIC);
    app.summary_view = gtk_text_view_new();
    gtk_text_view_set_editable(GTK_TEXT_VIEW(app.summary_view), FALSE);
    gtk_text_view_set_cursor_visible(GTK_TEXT_VIEW(app.summary_view), FALSE);
    gtk_text_view_set_wrap_mode(GTK_TEXT_VIEW(app.summary_view), GTK_WRAP_WORD);
    gtk_container_add(GTK_CONTAINER(scroll), app.summary_view);
    gtk_box_pack_start(GTK_BOX(page), scroll, TRUE, TRUE, 0);
    gtk_box_pack_start(GTK_BOX(page), make_label("Click Install to erase the selected disk/partitions and install ReichOS. This cannot be undone.", FALSE, 1.0), FALSE, FALSE, 8);
    return page;
}

static GtkWidget *build_install(void) {
    GtkWidget *page = make_page("Install");
    app.progress_label = make_label("Ready to install.", TRUE, 1.05);
    gtk_box_pack_start(GTK_BOX(page), app.progress_label, FALSE, FALSE, 0);
    app.progress_bar = gtk_progress_bar_new();
    gtk_box_pack_start(GTK_BOX(page), app.progress_bar, FALSE, FALSE, 0);
    GtkWidget *scroll = gtk_scrolled_window_new(NULL, NULL);
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(scroll), GTK_POLICY_AUTOMATIC, GTK_POLICY_AUTOMATIC);
    app.log_view = gtk_text_view_new();
    gtk_text_view_set_editable(GTK_TEXT_VIEW(app.log_view), FALSE);
    gtk_text_view_set_cursor_visible(GTK_TEXT_VIEW(app.log_view), FALSE);
    gtk_text_view_set_monospace(GTK_TEXT_VIEW(app.log_view), TRUE);
    gtk_text_view_set_wrap_mode(GTK_TEXT_VIEW(app.log_view), GTK_WRAP_WORD_CHAR);
    app.log_buffer = gtk_text_view_get_buffer(GTK_TEXT_VIEW(app.log_view));
    gtk_container_add(GTK_CONTAINER(scroll), app.log_view);
    gtk_box_pack_start(GTK_BOX(page), scroll, TRUE, TRUE, 0);
    app.finish_label = make_label("", TRUE, 1.0);
    gtk_box_pack_start(GTK_BOX(page), app.finish_label, FALSE, FALSE, 4);
    return page;
}

static void find_cli(char *buf, size_t len) {
    const char *env = g_getenv("REICHOS_INSTALLER_CLI");
    if (env && *env) { g_strlcpy(buf, env, len); return; }
    char exe[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
    if (n > 0) {
        exe[n] = '\0';
        char *slash = strrchr(exe, '/');
        if (slash) {
            *slash = '\0';
            char cand[PATH_MAX];
            snprintf(cand, sizeof(cand), "%s/reichos-installer", exe);
            if (g_file_test(cand, G_FILE_TEST_IS_EXECUTABLE)) { g_strlcpy(buf, cand, len); return; }
        }
    }
    g_strlcpy(buf, "reichos-installer", len);
}

int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    memset(&app, 0, sizeof(app));
    app.part_roles = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    app.part_formats = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
    app.part_sizes = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    app.part_fstypes = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    char cli[PATH_MAX];
    find_cli(cli, sizeof(cli));
    app.cli_path = g_strdup(cli);

    app.window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(app.window), "ReichOS Installer " APP_VERSION);
    gtk_window_set_default_size(GTK_WINDOW(app.window), 980, 720);
    gtk_window_set_position(GTK_WINDOW(app.window), GTK_WIN_POS_CENTER);
    g_signal_connect(app.window, "destroy", G_CALLBACK(on_window_destroy), NULL);

    GtkWidget *outer = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
    gtk_container_add(GTK_CONTAINER(app.window), outer);
    GtkWidget *header = gtk_box_new(GTK_ORIENTATION_VERTICAL, 2);
    gtk_container_set_border_width(GTK_CONTAINER(header), 18);
    app.step_label = make_label("", TRUE, 1.0);
    app.title_label = make_label("", FALSE, 2.0);
    gtk_box_pack_start(GTK_BOX(header), app.step_label, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(header), app.title_label, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(outer), header, FALSE, FALSE, 0);

    app.stack = gtk_stack_new();
    gtk_stack_set_transition_type(GTK_STACK(app.stack), GTK_STACK_TRANSITION_TYPE_SLIDE_LEFT_RIGHT);
    gtk_container_set_border_width(GTK_CONTAINER(app.stack), 8);
    gtk_box_pack_start(GTK_BOX(outer), app.stack, TRUE, TRUE, 0);
    build_welcome(); build_disk(); build_user(); build_desktop(); build_summary(); build_install();

    app.status_label = gtk_label_new("");
    gtk_label_set_xalign(GTK_LABEL(app.status_label), 0.0f);
    gtk_label_set_line_wrap(GTK_LABEL(app.status_label), TRUE);
    gtk_widget_set_margin_start(app.status_label, 20);
    gtk_widget_set_margin_end(app.status_label, 20);
    gtk_box_pack_start(GTK_BOX(outer), app.status_label, FALSE, FALSE, 4);

    GtkWidget *buttons = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 10);
    gtk_container_set_border_width(GTK_CONTAINER(buttons), 14);
    gtk_widget_set_halign(buttons, GTK_ALIGN_END);
    app.quit_button = gtk_button_new_with_label("Quit");
    app.back_button = gtk_button_new_with_label("Back");
    app.next_button = gtk_button_new_with_label("Next");
    gtk_box_pack_start(GTK_BOX(buttons), app.quit_button, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(buttons), app.back_button, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(buttons), app.next_button, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(outer), buttons, FALSE, FALSE, 0);
    g_signal_connect(app.quit_button, "clicked", G_CALLBACK(on_quit), NULL);
    g_signal_connect(app.back_button, "clicked", G_CALLBACK(on_back), NULL);
    g_signal_connect(app.next_button, "clicked", G_CALLBACK(on_next), NULL);

    GtkCssProvider *css = gtk_css_provider_new();
    gtk_css_provider_load_from_data(css, ".reichos-header { background-color: #1b1426; }", -1, NULL);
    GtkStyleContext *hctx = gtk_widget_get_style_context(header);
    gtk_style_context_add_class(hctx, "reichos-header");
    GdkRGBA fg = {0.96f, 0.91f, 1.0f, 1.0f};
    gtk_widget_override_color(header, GTK_STATE_FLAG_NORMAL, &fg);
    GtkStyleContext *sctx = gtk_widget_get_style_context(app.window);
    gtk_style_context_add_provider(sctx, GTK_STYLE_PROVIDER(css), GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
    gtk_widget_override_color(app.step_label, GTK_STATE_FLAG_NORMAL, &fg);
    gtk_widget_override_color(app.title_label, GTK_STATE_FLAG_NORMAL, &fg);
    g_object_unref(css);

    refresh_disks();
    update_desktop_desc();
    update_chrome();
    gtk_widget_show_all(app.window);
    gtk_main();
    return 0;
}
