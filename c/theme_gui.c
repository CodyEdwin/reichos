/*
 * Reich Theme Manager — GTK 3 front-end for the Rust `reich-theme` backend.
 * No Python. Lists the eight Athena designs, previews them, and installs/applies
 * them via the Athena pacman repository; supports restoring the previous theme.
 */
#include <gtk/gtk.h>
#include <json-c/json.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <limits.h>
#include <sys/wait.h>

#define APP_VERSION "0.1.1"

typedef struct {
    GtkWidget *window, *list, *preview, *name_label, *summary_label, *meta_label, *status_label, *log_view;
    GtkWidget *apply_btn, *restore_btn, *refresh_btn;
    GtkTextBuffer *log_buffer;
    char *cli_path, *previews_dir;
    json_object *designs; /* array */
    int selected;
    gboolean busy;
} ThemeApp;

static ThemeApp app;

static char *find_sibling(const char *name) {
    char exe[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
    if (n > 0) {
        exe[n] = '\0';
        char *slash = strrchr(exe, '/');
        if (slash) {
            *slash = '\0';
            char cand[PATH_MAX];
            snprintf(cand, sizeof(cand), "%s/%s", exe, name);
            if (g_file_test(cand, G_FILE_TEST_IS_EXECUTABLE)) return g_strdup(cand);
        }
    }
    const char *path = g_getenv("PATH");
    if (path) {
        char **parts = g_strsplit(path, ":", -1);
        for (int i = 0; parts[i]; i++) {
            char *cand = g_build_filename(parts[i], name, NULL);
            if (g_file_test(cand, G_FILE_TEST_IS_EXECUTABLE)) { g_strfreev(parts); return cand; }
            g_free(cand);
        }
        g_strfreev(parts);
    }
    return g_strdup(name);
}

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
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

static void log_append(const char *text) {
    GtkTextIter end;
    gtk_text_buffer_get_end_iter(app.log_buffer, &end);
    gtk_text_buffer_insert(app.log_buffer, &end, text, -1);
    gtk_text_buffer_insert(app.log_buffer, &end, "\n", -1);
    gtk_text_buffer_get_end_iter(app.log_buffer, &end);
    GtkTextMark *m = gtk_text_buffer_create_mark(app.log_buffer, NULL, &end, FALSE);
    gtk_text_view_scroll_mark_onscreen(GTK_TEXT_VIEW(app.log_view), m);
    gtk_text_buffer_delete_mark(app.log_buffer, m);
}

static char *preview_path(const char *preview) {
    if (!preview || !*preview) return NULL;
    char *p = g_build_filename(app.previews_dir, preview, NULL);
    if (g_file_test(p, G_FILE_TEST_IS_REGULAR)) return p;
    g_free(p);
    return NULL;
}

static const char *jstr(json_object *o, const char *key) {
    json_object *v = json_object_object_get(o, key);
    return v && json_type_string == json_object_get_type(v) ? json_object_get_string(v) : "";
}

static gboolean jbool(json_object *o, const char *key) {
    json_object *v = json_object_object_get(o, key);
    return v && json_type_boolean == json_object_get_type(v) && json_object_get_boolean(v);
}

static void show_design(int idx) {
    if (!app.designs || idx < 0 || idx >= (int)json_object_array_length(app.designs)) return;
    app.selected = idx;
    json_object *d = json_object_array_get_idx(app.designs, idx);
    gtk_label_set_text(GTK_LABEL(app.name_label), jstr(d, "name"));
    gtk_label_set_text(GTK_LABEL(app.summary_label), jstr(d, "summary"));
    char *meta = g_strdup_printf("Package: %s\nStatus: %s\nBackground: %s", jstr(d, "package"), jstr(d, "status"), jstr(d, "background"));
    gtk_label_set_text(GTK_LABEL(app.meta_label), meta);
    g_free(meta);
    gboolean installed = jbool(d, "installed");
    gtk_button_set_label(GTK_BUTTON(app.apply_btn), installed ? "Apply Theme" : "Install & Apply");
    char *pp = preview_path(jstr(d, "preview"));
    if (pp) {
        GdkPixbuf *pb = gdk_pixbuf_new_from_file_at_scale(pp, 520, 300, TRUE, NULL);
        gtk_image_set_from_pixbuf(GTK_IMAGE(app.preview), pb);
        if (pb) g_object_unref(pb);
        g_free(pp);
    } else {
        gtk_image_clear(GTK_IMAGE(app.preview));
        /* Try the design's own background image when no preview exists. */
        const char *bg = jstr(d, "background");
        if (bg && *bg && g_file_test(bg, G_FILE_TEST_IS_REGULAR)) {
            GdkPixbuf *pb = gdk_pixbuf_new_from_file_at_scale(bg, 520, 300, TRUE, NULL);
            if (pb) { gtk_image_set_from_pixbuf(GTK_IMAGE(app.preview), pb); g_object_unref(pb); }
        }
    }
}

static void on_row_selected(GtkListBox *box, GtkListBoxRow *row, gpointer data) {
    (void)box; (void)data;
    if (row) show_design(gtk_list_box_row_get_index(row));
}

static void rebuild_list(void) {
    GList *children = gtk_container_get_children(GTK_CONTAINER(app.list));
    for (GList *l = children; l; l = l->next) gtk_widget_destroy(GTK_WIDGET(l->data));
    g_list_free(children);
    if (!app.designs) return;
    int n = (int)json_object_array_length(app.designs);
    int active_idx = -1, first_installed = -1;
    for (int i = 0; i < n; i++) {
        json_object *d = json_object_array_get_idx(app.designs, i);
        GtkWidget *box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
        gtk_container_set_border_width(GTK_CONTAINER(box), 8);
        GtkWidget *name = gtk_label_new(jstr(d, "name"));
        gtk_label_set_xalign(GTK_LABEL(name), 0.0f);
        gtk_widget_set_hexpand(name, TRUE);
        GtkWidget *status = gtk_label_new(jbool(d, "active") ? "● active" : (jbool(d, "installed") ? "installed" : (jbool(d, "available") ? "available" : "unavailable")));
        gtk_style_context_add_class(gtk_widget_get_style_context(status), "dim-label");
        gtk_box_pack_start(GTK_BOX(box), name, TRUE, TRUE, 0);
        gtk_box_pack_start(GTK_BOX(box), status, FALSE, FALSE, 0);
        gtk_list_box_insert(GTK_LIST_BOX(app.list), box, -1);
        gtk_widget_show_all(box);
        if (jbool(d, "active")) active_idx = i;
        if (jbool(d, "installed") && first_installed < 0) first_installed = i;
    }
    int pick = active_idx >= 0 ? active_idx : (first_installed >= 0 ? first_installed : 0);
    if (pick >= 0 && pick < n) {
        GtkListBoxRow *row = gtk_list_box_get_row_at_index(GTK_LIST_BOX(app.list), pick);
        if (row) gtk_list_box_select_row(GTK_LIST_BOX(app.list), row);
    }
}

static void refresh_all(void) {
    char *out = NULL;
    char *argv[] = {app.cli_path, "list", "--json", NULL};
    int rc = run_capture(argv, &out);
    if (app.designs) { json_object_put(app.designs); app.designs = NULL; }
    if (rc == 0 && out) app.designs = json_tokener_parse(out);
    g_free(out);
    if (!app.designs) {
        gtk_label_set_text(GTK_LABEL(app.status_label), "Could not read design list from reich-theme.");
        return;
    }
    rebuild_list();
    /* Status line from `reich-theme status` */
    char *sout = NULL;
    char *sargv[] = {app.cli_path, "status", NULL};
    if (run_capture(sargv, &sout) == 0 && sout) {
        char *line = strstr(sout, "Active Athena design:");
        char *end = line ? strchr(line, '\n') : NULL;
        char *summary = line ? g_strndup(line, end ? (gsize)(end - line) : strlen(line)) : g_strdup("");
        char *bak = strstr(sout, "Backup available for restore:");
        char *bend = bak ? strchr(bak, '\n') : NULL;
        char *bakline = bak ? g_strndup(bak, bend ? (gsize)(bend - bak) : strlen(bak)) : g_strdup("");
        char *msg = g_strdup_printf("%s · %s", summary, bakline);
        gtk_label_set_text(GTK_LABEL(app.status_label), msg);
        g_free(msg); g_free(summary); g_free(bakline);
    }
    g_free(sout);
}

typedef struct { ThemeApp *app; char *cmd; } ActionJob;

static gboolean action_done(gpointer data) {
    ActionJob *job = (ActionJob *)data;
    app.busy = FALSE;
    gtk_widget_set_sensitive(app.apply_btn, TRUE);
    gtk_widget_set_sensitive(app.restore_btn, TRUE);
    gtk_widget_set_sensitive(app.refresh_btn, TRUE);
    gtk_widget_set_sensitive(app.list, TRUE);
    refresh_all();
    g_free(job->cmd);
    g_free(job);
    return G_SOURCE_REMOVE;
}

static gboolean log_idle(gpointer data) {
    char *line = (char *)data;
    log_append(line);
    g_free(line);
    return G_SOURCE_REMOVE;
}

static gpointer action_thread(gpointer data) {
    ActionJob *job = (ActionJob *)data;
    FILE *fp = popen(job->cmd, "r");
    if (fp) {
        char *line = NULL; size_t cap = 0; ssize_t n;
        while ((n = getline(&line, &cap, fp)) != -1) {
            if (n > 0 && line[n - 1] == '\n') line[n - 1] = '\0';
            g_idle_add(log_idle, g_strdup(line));
        }
        free(line);
        pclose(fp);
    }
    g_idle_add(action_done, job);
    return NULL;
}

static void start_action(const char *args) {
    if (app.busy) return;
    app.busy = TRUE;
    gtk_widget_set_sensitive(app.apply_btn, FALSE);
    gtk_widget_set_sensitive(app.restore_btn, FALSE);
    gtk_widget_set_sensitive(app.refresh_btn, FALSE);
    gtk_widget_set_sensitive(app.list, FALSE);
    char *quoted = g_shell_quote(app.cli_path);
    char *cmd = g_strdup_printf("%s %s 2>&1", quoted, args);
    g_free(quoted);
    log_append("$ reich-theme ");
    GtkTextIter end;
    gtk_text_buffer_get_end_iter(app.log_buffer, &end);
    gtk_text_buffer_insert(app.log_buffer, &end, args, -1);
    gtk_text_buffer_insert(app.log_buffer, &end, "\n", -1);
    ActionJob *job = g_new0(ActionJob, 1);
    job->app = &app;
    job->cmd = cmd;
    GThread *th = g_thread_new("theme-action", action_thread, job);
    g_thread_unref(th);
}

static const char *selected_id(void) {
    if (!app.designs) return NULL;
    json_object *d = json_object_array_get_idx(app.designs, app.selected);
    return d ? jstr(d, "id") : NULL;
}

static void on_apply(GtkButton *b, gpointer d) {
    (void)b; (void)d;
    const char *id = selected_id();
    if (!id || !*id) return;
    char *args = g_strdup_printf("use '%s'", id);
    start_action(args);
    g_free(args);
}

static void on_restore(GtkButton *b, gpointer d) { (void)b; (void)d; start_action("restore"); }
static void on_refresh(GtkButton *b, gpointer d) { (void)b; (void)d; refresh_all(); }

static void on_destroy(GtkWidget *w, gpointer d) { (void)w; (void)d; gtk_main_quit(); }

int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    memset(&app, 0, sizeof(app));
    app.selected = 0;
    const char *cli_env = g_getenv("REICHOS_THEME_CLI");
    app.cli_path = g_strdup(cli_env && *cli_env ? cli_env : NULL);
    if (!app.cli_path) app.cli_path = find_sibling("reich-theme");
    const char *prev_env = g_getenv("REICHOS_THEME_PREVIEWS");
    if (prev_env && *prev_env) app.previews_dir = g_strdup(prev_env);
    else {
        char exe[PATH_MAX];
        ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
        char *rel = NULL;
        if (n > 0) {
            exe[n] = '\0';
            char *slash = strrchr(exe, '/');
            if (slash) { *slash = '\0'; rel = g_build_filename(exe, "..", "share", "reich-theme-manager", "previews", NULL); }
        }
        if (rel && g_file_test(rel, G_FILE_TEST_IS_DIR)) app.previews_dir = rel;
        else {
            g_free(rel);
            app.previews_dir = g_strdup("/usr/share/reich-theme-manager/previews");
        }
    }

    app.window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(app.window), "Reich Theme Manager " APP_VERSION);
    gtk_window_set_default_size(GTK_WINDOW(app.window), 1000, 700);
    gtk_window_set_position(GTK_WINDOW(app.window), GTK_WIN_POS_CENTER);
    g_signal_connect(app.window, "destroy", G_CALLBACK(on_destroy), NULL);

    GtkWidget *outer = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
    gtk_container_add(GTK_CONTAINER(app.window), outer);

    GtkWidget *header = gtk_box_new(GTK_ORIENTATION_VERTICAL, 2);
    gtk_container_set_border_width(GTK_CONTAINER(header), 16);
    GtkWidget *title = gtk_label_new("Reich Theme Manager");
    gtk_label_set_xalign(GTK_LABEL(title), 0.0f);
    PangoAttrList *attrs = pango_attr_list_new();
    pango_attr_list_insert(attrs, pango_attr_weight_new(PANGO_WEIGHT_BOLD));
    pango_attr_list_insert(attrs, pango_attr_scale_new(1.8));
    gtk_label_set_attributes(GTK_LABEL(title), attrs);
    pango_attr_list_unref(attrs);
    GtkWidget *subtitle = gtk_label_new("Athena designs for XFCE 4 — install, preview and apply complete looks");
    gtk_label_set_xalign(GTK_LABEL(subtitle), 0.0f);
    gtk_box_pack_start(GTK_BOX(header), title, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(header), subtitle, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(outer), header, FALSE, FALSE, 0);

    GtkWidget *content = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 14);
    gtk_container_set_border_width(GTK_CONTAINER(content), 16);
    gtk_box_pack_start(GTK_BOX(outer), content, TRUE, TRUE, 0);

    GtkWidget *left_scroll = gtk_scrolled_window_new(NULL, NULL);
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(left_scroll), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    gtk_widget_set_size_request(left_scroll, 270, -1);
    app.list = gtk_list_box_new();
    gtk_list_box_set_selection_mode(GTK_LIST_BOX(app.list), GTK_SELECTION_SINGLE);
    gtk_container_add(GTK_CONTAINER(left_scroll), app.list);
    gtk_box_pack_start(GTK_BOX(content), left_scroll, FALSE, FALSE, 0);

    GtkWidget *right = gtk_box_new(GTK_ORIENTATION_VERTICAL, 10);
    gtk_box_pack_start(GTK_BOX(content), right, TRUE, TRUE, 0);
    app.name_label = gtk_label_new("");
    gtk_label_set_xalign(GTK_LABEL(app.name_label), 0.0f);
    PangoAttrList *nattrs = pango_attr_list_new();
    pango_attr_list_insert(nattrs, pango_attr_weight_new(PANGO_WEIGHT_BOLD));
    pango_attr_list_insert(nattrs, pango_attr_scale_new(1.5));
    gtk_label_set_attributes(GTK_LABEL(app.name_label), nattrs);
    pango_attr_list_unref(nattrs);
    gtk_box_pack_start(GTK_BOX(right), app.name_label, FALSE, FALSE, 0);
    app.preview = gtk_image_new();
    gtk_widget_set_size_request(app.preview, 520, 260);
    gtk_box_pack_start(GTK_BOX(right), app.preview, FALSE, FALSE, 0);
    app.summary_label = gtk_label_new("");
    gtk_label_set_xalign(GTK_LABEL(app.summary_label), 0.0f);
    gtk_label_set_line_wrap(GTK_LABEL(app.summary_label), TRUE);
    gtk_box_pack_start(GTK_BOX(right), app.summary_label, FALSE, FALSE, 0);
    app.meta_label = gtk_label_new("");
    gtk_label_set_xalign(GTK_LABEL(app.meta_label), 0.0f);
    gtk_label_set_line_wrap(GTK_LABEL(app.meta_label), TRUE);
    gtk_box_pack_start(GTK_BOX(right), app.meta_label, FALSE, FALSE, 0);
    app.status_label = gtk_label_new("");
    gtk_label_set_xalign(GTK_LABEL(app.status_label), 0.0f);
    gtk_label_set_line_wrap(GTK_LABEL(app.status_label), TRUE);
    gtk_box_pack_start(GTK_BOX(right), app.status_label, FALSE, FALSE, 0);

    GtkWidget *btns = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
    app.apply_btn = gtk_button_new_with_label("Install & Apply");
    app.restore_btn = gtk_button_new_with_label("Restore Previous XFCE Theme");
    app.refresh_btn = gtk_button_new_with_label("Refresh");
    gtk_box_pack_start(GTK_BOX(btns), app.apply_btn, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(btns), app.restore_btn, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(btns), app.refresh_btn, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(right), btns, FALSE, FALSE, 4);

    GtkWidget *log_scroll = gtk_scrolled_window_new(NULL, NULL);
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(log_scroll), GTK_POLICY_AUTOMATIC, GTK_POLICY_AUTOMATIC);
    gtk_widget_set_vexpand(log_scroll, TRUE);
    app.log_view = gtk_text_view_new();
    gtk_text_view_set_editable(GTK_TEXT_VIEW(app.log_view), FALSE);
    gtk_text_view_set_monospace(GTK_TEXT_VIEW(app.log_view), TRUE);
    gtk_text_view_set_wrap_mode(GTK_TEXT_VIEW(app.log_view), GTK_WRAP_WORD_CHAR);
    app.log_buffer = gtk_text_view_get_buffer(GTK_TEXT_VIEW(app.log_view));
    gtk_container_add(GTK_CONTAINER(log_scroll), app.log_view);
    gtk_box_pack_start(GTK_BOX(right), log_scroll, TRUE, TRUE, 0);

    g_signal_connect(app.list, "row-selected", G_CALLBACK(on_row_selected), NULL);
    g_signal_connect(app.apply_btn, "clicked", G_CALLBACK(on_apply), NULL);
    g_signal_connect(app.restore_btn, "clicked", G_CALLBACK(on_restore), NULL);
    g_signal_connect(app.refresh_btn, "clicked", G_CALLBACK(on_refresh), NULL);

    refresh_all();
    gtk_widget_show_all(app.window);
    gtk_main();
    return 0;
}
