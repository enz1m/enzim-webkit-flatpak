#include <stdio.h>
#include <string.h>
#include <wpe/webkit.h>
#include <wpe/wpe-platform.h>
static GMainLoop* loop;
static WebKitPolicyDecision* held;
static gboolean failed;
static gboolean document_case;
static gboolean allow_case;
static gboolean replacement_started;
static const char* expected;
static gboolean deadline(gpointer data)
{
    (void)data;
    failed = TRUE;
    g_main_loop_quit(loop);
    return G_SOURCE_REMOVE;
}
static gboolean wait_done(void)
{
    guint id = g_timeout_add_seconds(5, deadline, NULL);
    g_main_loop_run(loop);
    if (!failed)
        g_source_remove(id);
    return !failed;
}
static gboolean policy(WebKitWebView* view, WebKitPolicyDecision* decision, WebKitPolicyDecisionType type, gpointer data)
{
    (void)view;
    (void)data;
    if (type != WEBKIT_POLICY_DECISION_TYPE_NAVIGATION_ACTION)
        return FALSE;
    WebKitNavigationAction* action = webkit_navigation_policy_decision_get_navigation_action(WEBKIT_NAVIGATION_POLICY_DECISION(decision));
    const char* uri = webkit_uri_request_get_uri(webkit_navigation_action_get_request(action));
    if (!g_str_has_suffix(uri, "/replacement"))
        return FALSE;
    held = g_object_ref(decision);
    puts("replacement policy held before navigation starts");
    fflush(stdout);
    g_main_loop_quit(loop);
    return TRUE;
}
static void answered(GObject* object, GAsyncResult* result, gpointer data)
{
    (void)data;
    GError* error = NULL;
    WebKitUserMessage* reply = webkit_web_view_send_message_to_page_finish(WEBKIT_WEB_VIEW(object), result, &error);
    const char* name = reply ? webkit_user_message_get_name(reply) : "missing";
    printf("probe: %s (expected %s)\n", name, expected);
    fflush(stdout);
    if (error || strcmp(name, expected))
        failed = TRUE;
    if (reply)
        g_object_unref(reply);
    if (error) {
        fprintf(stderr, "probe failed: %s\n", error->message);
        g_error_free(error);
    }
    g_main_loop_quit(loop);
}
static gboolean probe(WebKitWebView* view, const char* name)
{
    expected = name;
    webkit_web_view_send_message_to_page(view, webkit_user_message_new("enzui-document-probe-v1", NULL), NULL, answered, NULL);
    return wait_done();
}
static void synchronized(GObject* object, GAsyncResult* result, gpointer data)
{
    (void)data;
    GError* error = NULL;
    JSCValue* value = webkit_web_view_call_async_javascript_function_finish(WEBKIT_WEB_VIEW(object), result, &error);
    char* text = value ? jsc_value_to_string(value) : NULL;
    if (error || !text || strcmp(text, "complete"))
        failed = TRUE;
    if (value)
        g_object_unref(value);
    if (error)
        g_error_free(error);
    g_free(text);
    g_main_loop_quit(loop);
}
static void committed(WebKitWebView* view, WebKitLoadEvent event, gpointer data)
{
    (void)view;
    (void)data;
    if ((document_case && event == WEBKIT_LOAD_COMMITTED) || (replacement_started && event == WEBKIT_LOAD_FINISHED))
        g_main_loop_quit(loop);
}
int main(int argc, char** argv)
{
    if (argc != 3 && argc != 4)
        return 2;
    document_case = argc == 4 && !strcmp(argv[3], "document");
    allow_case = argc == 4 && !strcmp(argv[3], "allow");
    loop = g_main_loop_new(NULL, FALSE);
    WPEDisplay* display = wpe_display_get_default();
    if (!display)
        return 2;
    WebKitWebContext* context = webkit_web_context_new();
    webkit_web_context_add_path_to_sandbox(context, argv[2], TRUE);
    webkit_web_context_set_web_process_extensions_directory(context, argv[2]);
    WebKitNetworkSession* session = webkit_network_session_new_ephemeral();
    WebKitWebView* view = WEBKIT_WEB_VIEW(g_object_new(WEBKIT_TYPE_WEB_VIEW, "web-context", context, "network-session", session, "display", display, NULL));
    g_object_ref_sink(view);
    g_signal_connect(view, "decide-policy", G_CALLBACK(policy), NULL);
    g_signal_connect(view, "load-changed", G_CALLBACK(committed), NULL);
    webkit_web_view_load_uri(view, argv[1]);
    if (!wait_done())
        return 1;
    if (document_case) {
        if (!probe(view, "enzui-document-busy-v1"))
            return 1;
        webkit_web_view_stop_loading(view);
        puts("PASS an unfinished document is busy");
        g_object_unref(view);
        g_object_unref(session);
        g_object_unref(context);
        g_main_loop_unref(loop);
        return 0;
    }
    if (!held)
        return 1;
    if (webkit_web_view_is_loading(view)) {
        fputs("fixture must hold policy before native loading starts\n", stderr);
        return 1;
    }
    webkit_web_view_call_async_javascript_function(view, "return document.readyState === 'complete' && performance.getEntriesByType('navigation')[0].loadEventEnd > 0 ? 'complete' : 'pending';", -1, NULL, NULL, NULL, NULL, synchronized, NULL);
    if (!wait_done())
        return 1;
    if (!probe(view, "enzui-document-busy-v1"))
        return 1;
    if (allow_case) {
        replacement_started = TRUE;
        webkit_policy_decision_use(held);
    } else
        webkit_policy_decision_ignore(held);
    g_object_unref(held);
    held = NULL;
    if (allow_case && !wait_done())
        return 1;
    replacement_started = FALSE;
    webkit_web_view_call_async_javascript_function(view, "return document.readyState === 'complete' && performance.getEntriesByType('navigation')[0].loadEventEnd > 0 ? 'complete' : 'pending';", -1, NULL, NULL, NULL, NULL, synchronized, NULL);
    if (!wait_done())
        return 1;
    if (!probe(view, "enzui-document-ready-v1"))
        return 1;
    if (allow_case) {
        const char* uri = webkit_web_view_get_uri(view);
        if (!uri || !g_str_has_suffix(uri, "/replacement"))
            return 1;
        puts("PASS allowed replacement becomes the ready document");
    } else
        puts("PASS pending navigation is busy; cancelled navigation leaves a ready document");
    g_object_unref(view);
    g_object_unref(session);
    g_object_unref(context);
    g_main_loop_unref(loop);
    return 0;
}
