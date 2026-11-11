#include <gst/gst.h>
static unsigned int critical_count;
static void critical_log(const gchar *domain, GLogLevelFlags level, const gchar *message, gpointer data)
{
    (void)domain; (void)level; (void)data;
    ++critical_count;
    g_printerr("GStreamer critical: %s\n", message);
}
int main(int argc, char **argv)
{
    gst_init(&argc, &argv);
    g_log_set_handler("GStreamer", G_LOG_LEVEL_CRITICAL, critical_log, NULL);
    GstElement *sync = gst_element_factory_make("streamsynchronizer", NULL);
    g_assert_nonnull(sync);
    GstPad *first = gst_element_request_pad_simple(sync, "sink_%u");
    g_assert_nonnull(first);
    g_assert_cmpint(gst_element_set_state(sync, GST_STATE_READY), !=, GST_STATE_CHANGE_FAILURE);
    g_assert_cmpint(gst_element_set_state(sync, GST_STATE_NULL), !=, GST_STATE_CHANGE_FAILURE);
    GstPad *second = gst_element_request_pad_simple(sync, "sink_%u");
    if (critical_count || !second) {
        g_printerr("Retained request pad name was reused across READY to NULL\n");
        return 1;
    }
    g_assert_cmpstr(GST_PAD_NAME(first), !=, GST_PAD_NAME(second));
    g_print("Retained request pads remain distinct: %s, %s\n", GST_PAD_NAME(first), GST_PAD_NAME(second));
    gst_element_release_request_pad(sync, second);
    gst_object_unref(second);
    gst_element_release_request_pad(sync, first);
    gst_object_unref(first);
    gst_object_unref(sync);
    return 0;
}
