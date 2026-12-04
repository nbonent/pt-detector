#include <gst/gst.h>
#include <gst/video/gstvideofilter.h>
#include <gst/video/video.h>

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "rknn_api.h"

#define GST_TYPE_PTPEOPLE (gst_ptpeople_get_type())
G_DECLARE_FINAL_TYPE(GstPtPeople, gst_ptpeople, GST, PTPEOPLE, GstVideoFilter)

#define MODEL_WIDTH 640
#define MODEL_HEIGHT 640
#define MODEL_CHANNELS 3
#define MAX_DIMS 16

typedef struct {
    float x1, y1, x2, y2, score;
} Detection;

struct _GstPtPeople {
    GstVideoFilter parent;

    gchar *model;
    gchar *rknn_cores;
    gdouble confidence;
    gdouble iou;
    gboolean drop_empty;
    guint overlap;
    guint interval;
    guint frame_index;

    rknn_context context;
    gboolean context_ready;
    gchar *model_data;
    gsize model_size;
    guint input_size;
    guint output_size;
    guint output_channels_first;
    guint output_candidates;
    guint8 *input_buffer;
    guint width;
    guint height;
};

G_DEFINE_TYPE(GstPtPeople, gst_ptpeople, GST_TYPE_VIDEO_FILTER)

enum {
    PROP_0,
    PROP_MODEL,
    PROP_CONFIDENCE,
    PROP_IOU,
    PROP_RKNN_CORES,
    PROP_DROP_EMPTY,
    PROP_OVERLAP,
    PROP_INTERVAL,
};

static GstStaticPadTemplate sink_template =
    GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS,
                            GST_STATIC_CAPS("video/x-raw,format=(string)BGR"));
static GstStaticPadTemplate src_template =
    GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS,
                            GST_STATIC_CAPS("video/x-raw,format=(string)BGR"));

static rknn_core_mask
parse_core_mask(const gchar *cores)
{
    if (!cores || !*cores || g_ascii_strcasecmp(cores, "auto") == 0)
        return RKNN_NPU_CORE_AUTO;
    if (g_str_equal(cores, "0"))
        return RKNN_NPU_CORE_0;
    if (g_str_equal(cores, "1"))
        return RKNN_NPU_CORE_1;
    if (g_str_equal(cores, "2"))
        return RKNN_NPU_CORE_2;
    if (g_str_equal(cores, "0_1"))
        return RKNN_NPU_CORE_0_1;
    if (g_str_equal(cores, "0_1_2") || g_ascii_strcasecmp(cores, "all") == 0)
        return RKNN_NPU_CORE_0_1_2;
    return RKNN_NPU_CORE_AUTO;
}

static gboolean
gst_ptpeople_start(GstBaseTransform *base)
{
    GstPtPeople *self = GST_PTPEOPLE(base);
    rknn_input_output_num io = {0};
    rknn_tensor_attr input_attr = {0};
    rknn_tensor_attr output_attr = {0};
    rknn_sdk_version sdk = {0};
    gint ret;

    if (!self->model || !*self->model) {
        GST_ELEMENT_ERROR(self, RESOURCE, NOT_FOUND,
                          ("The model property is required"),
                          ("Set model=/path/to/model.rknn"));
        return FALSE;
    }

    if (!g_file_get_contents(self->model, &self->model_data,
                             &self->model_size, NULL)) {
        GST_ELEMENT_ERROR(self, RESOURCE, OPEN_READ,
                          ("Could not read RKNN model"),
                          ("model=%s", self->model));
        return FALSE;
    }
    if (self->model_size > G_MAXUINT32) {
        GST_ELEMENT_ERROR(self, RESOURCE, READ,
                          ("RKNN model file is too large"), (NULL));
        goto fail;
    }

    ret = rknn_init(&self->context, self->model_data,
                    (uint32_t)self->model_size, 0, NULL);
    if (ret != RKNN_SUCC) {
        GST_ELEMENT_ERROR(self, RESOURCE, FAILED,
                          ("rknn_init failed"),
                          ("return code=%d; model=%s", ret, self->model));
        goto fail;
    }
    self->context_ready = TRUE;

    ret = rknn_set_core_mask(self->context, parse_core_mask(self->rknn_cores));
    if (ret != RKNN_SUCC) {
        GST_ELEMENT_ERROR(self, RESOURCE, FAILED,
                          ("rknn_set_core_mask failed"),
                          ("return code=%d; rknn-cores=%s",
                           ret, self->rknn_cores ? self->rknn_cores : "auto"));
        goto fail;
    }

    ret = rknn_query(self->context, RKNN_QUERY_IN_OUT_NUM, &io, sizeof(io));
    if (ret != RKNN_SUCC || io.n_input != 1 || io.n_output != 1) {
        GST_ELEMENT_ERROR(self, RESOURCE, FAILED,
                          ("This plugin requires a one-input, one-output RKNN model"),
                          ("query=%d inputs=%u outputs=%u", ret, io.n_input, io.n_output));
        goto fail;
    }

    input_attr.index = 0;
    ret = rknn_query(self->context, RKNN_QUERY_INPUT_ATTR,
                     &input_attr, sizeof(input_attr));
    if (ret != RKNN_SUCC || input_attr.n_dims != 4 ||
        input_attr.dims[0] != 1 ||
        input_attr.dims[1] != MODEL_HEIGHT ||
        input_attr.dims[2] != MODEL_WIDTH ||
        input_attr.dims[3] != MODEL_CHANNELS) {
        GST_ELEMENT_ERROR(self, RESOURCE, FAILED,
                          ("Expected fixed NHWC input [1,640,640,3]"),
                          ("query=%d dims=[%u,%u,%u,%u]", ret,
                           input_attr.dims[0], input_attr.dims[1],
                           input_attr.dims[2], input_attr.dims[3]));
        goto fail;
    }

    output_attr.index = 0;
    ret = rknn_query(self->context, RKNN_QUERY_OUTPUT_ATTR,
                     &output_attr, sizeof(output_attr));
    if (ret != RKNN_SUCC || output_attr.n_dims != 3 ||
        output_attr.dims[0] != 1 ||
        (output_attr.dims[1] != 5 && output_attr.dims[2] != 5)) {
        GST_ELEMENT_ERROR(self, RESOURCE, FAILED,
                          ("Expected YOLO output shaped [1,5,N] or [1,N,5]"),
                          ("query=%d dims=[%u,%u,%u]", ret,
                           output_attr.dims[0], output_attr.dims[1],
                           output_attr.dims[2]));
        goto fail;
    }

    self->output_channels_first = output_attr.dims[1] == 5;
    self->output_candidates = self->output_channels_first
                                  ? output_attr.dims[2]
                                  : output_attr.dims[1];
    self->input_size = MODEL_WIDTH * MODEL_HEIGHT * MODEL_CHANNELS;
    self->output_size = self->output_candidates * 5;
    self->input_buffer = g_malloc(self->input_size);

    if (rknn_query(self->context, RKNN_QUERY_SDK_VERSION, &sdk, sizeof(sdk)) == RKNN_SUCC) {
        GST_INFO_OBJECT(self, "RKNN runtime API %s; driver %s",
                        sdk.api_version, sdk.drv_version);
    }
    GST_INFO_OBJECT(self,
                    "RKNN model loaded: %s (%u candidates), core=%s",
                    self->model, self->output_candidates,
                    self->rknn_cores ? self->rknn_cores : "auto");
    return TRUE;

fail:
    if (self->context_ready) {
        rknn_destroy(self->context);
        self->context_ready = FALSE;
    }
    g_clear_pointer(&self->model_data, g_free);
    self->model_size = 0;
    g_clear_pointer(&self->input_buffer, g_free);
    return FALSE;
}

static gboolean
gst_ptpeople_stop(GstBaseTransform *base)
{
    GstPtPeople *self = GST_PTPEOPLE(base);

    if (self->context_ready) {
        rknn_destroy(self->context);
        self->context_ready = FALSE;
    }
    g_clear_pointer(&self->model_data, g_free);
    self->model_size = 0;
    g_clear_pointer(&self->input_buffer, g_free);
    self->input_size = 0;
    self->output_size = 0;
    return TRUE;
}

static gboolean
gst_ptpeople_set_info(GstVideoFilter *filter,
                      GstCaps *incaps, GstVideoInfo *in_info,
                      GstCaps *outcaps, GstVideoInfo *out_info)
{
    GstPtPeople *self = GST_PTPEOPLE(filter);
    (void)incaps;
    (void)outcaps;
    (void)out_info;

    if (GST_VIDEO_INFO_FORMAT(in_info) != GST_VIDEO_FORMAT_BGR) {
        GST_ERROR_OBJECT(self, "Only BGR video is supported");
        return FALSE;
    }
    self->width = GST_VIDEO_INFO_WIDTH(in_info);
    self->height = GST_VIDEO_INFO_HEIGHT(in_info);
    return self->width > 0 && self->height > 0;
}

static inline float
channel_value(const float *values, guint candidates,
              gboolean channels_first, guint channel, guint index)
{
    return channels_first ? values[channel * candidates + index]
                          : values[index * 5 + channel];
}

static void
prepare_input(GstPtPeople *self, const guint8 *src, gint stride,
              guint frame_width, guint tile_x, guint tile_y,
              guint tile_width, guint tile_height,
              float *ratio_out, guint *pad_x_out, guint *pad_y_out)
{
    const float ratio = MIN((float)MODEL_WIDTH / tile_width,
                            (float)MODEL_HEIGHT / tile_height);
    guint resized_w = (guint)floorf(tile_width * ratio + 0.5f);
    guint resized_h = (guint)floorf(tile_height * ratio + 0.5f);
    guint pad_x = (MODEL_WIDTH - resized_w) / 2;
    guint pad_y = (MODEL_HEIGHT - resized_h) / 2;
    guint y, x;

    memset(self->input_buffer, 114, self->input_size);

    for (y = 0; y < resized_h; ++y) {
        float sy = ((y + 0.5f) * tile_height / resized_h) - 0.5f;
        gint y0 = (gint)floorf(sy);
        float fy = sy - y0;
        gint y1;
        if (y0 < 0) { y0 = 0; fy = 0.0f; }
        y1 = MIN(y0 + 1, (gint)tile_height - 1);
        if (y0 >= (gint)tile_height - 1) { y0 = tile_height - 1; y1 = y0; fy = 0.0f; }

        for (x = 0; x < resized_w; ++x) {
            float sx = ((x + 0.5f) * tile_width / resized_w) - 0.5f;
            gint x0 = (gint)floorf(sx);
            float fx = sx - x0;
            gint x1;
            const guint8 *p00, *p01, *p10, *p11;
            guint8 *dst;
            guint c;

            if (x0 < 0) { x0 = 0; fx = 0.0f; }
            x1 = MIN(x0 + 1, (gint)tile_width - 1);
            if (x0 >= (gint)tile_width - 1) { x0 = tile_width - 1; x1 = x0; fx = 0.0f; }

            p00 = src + (tile_y + y0) * stride + (tile_x + x0) * 3;
            p01 = src + (tile_y + y0) * stride + (tile_x + x1) * 3;
            p10 = src + (tile_y + y1) * stride + (tile_x + x0) * 3;
            p11 = src + (tile_y + y1) * stride + (tile_x + x1) * 3;
            dst = self->input_buffer +
                  ((pad_y + y) * MODEL_WIDTH + pad_x + x) * 3;

            /* RKNN model was exported with BGR->RGB and /255 preprocessing. */
            for (c = 0; c < 3; ++c) {
                guint src_c = 2 - c;
                float a = p00[src_c] * (1.0f - fx) + p01[src_c] * fx;
                float b = p10[src_c] * (1.0f - fx) + p11[src_c] * fx;
                dst[c] = (guint8)CLAMP((gint)lrintf(a * (1.0f - fy) + b * fy),
                                       0, 255);
            }
        }
    }

    *ratio_out = ratio;
    *pad_x_out = pad_x;
    *pad_y_out = pad_y;
    (void)frame_width;
}

static gboolean
infer_tile(GstPtPeople *self, const guint8 *src, gint stride,
           guint frame_width, guint tile_x, guint tile_y,
           guint tile_width, guint tile_height, GArray *boxes)
{
    rknn_input input = {0};
    rknn_output output = {0};
    float ratio;
    guint pad_x, pad_y, i;
    gint ret;
    float *values;

    prepare_input(self, src, stride, frame_width, tile_x, tile_y,
                  tile_width, tile_height, &ratio, &pad_x, &pad_y);

    input.index = 0;
    input.buf = self->input_buffer;
    input.size = self->input_size;
    input.pass_through = 0;
    input.type = RKNN_TENSOR_UINT8;
    input.fmt = RKNN_TENSOR_NHWC;
    ret = rknn_inputs_set(self->context, 1, &input);
    if (ret != RKNN_SUCC) {
        GST_ELEMENT_ERROR(self, STREAM, FAILED,
                          ("rknn_inputs_set failed"), ("return code=%d", ret));
        return FALSE;
    }
    ret = rknn_run(self->context, NULL);
    if (ret != RKNN_SUCC) {
        GST_ELEMENT_ERROR(self, STREAM, FAILED,
                          ("rknn_run failed"), ("return code=%d", ret));
        return FALSE;
    }

    output.index = 0;
    output.want_float = 1;
    ret = rknn_outputs_get(self->context, 1, &output, NULL);
    if (ret != RKNN_SUCC || !output.buf ||
        output.size < self->output_size * sizeof(float)) {
        GST_ELEMENT_ERROR(self, STREAM, FAILED,
                          ("rknn_outputs_get failed or returned a short tensor"),
                          ("return code=%d size=%u expected>=%u", ret,
                           output.size, self->output_size * (guint)sizeof(float)));
        if (ret == RKNN_SUCC && output.buf)
            rknn_outputs_release(self->context, 1, &output);
        return FALSE;
    }

    values = (float *)output.buf;
    for (i = 0; i < self->output_candidates; ++i) {
        const float score = channel_value(values, self->output_candidates,
                                          self->output_channels_first, 4, i);
        const float cx = channel_value(values, self->output_candidates,
                                       self->output_channels_first, 0, i);
        const float cy = channel_value(values, self->output_candidates,
                                       self->output_channels_first, 1, i);
        const float bw = channel_value(values, self->output_candidates,
                                       self->output_channels_first, 2, i);
        const float bh = channel_value(values, self->output_candidates,
                                       self->output_channels_first, 3, i);
        Detection d;

        if (!isfinite(score) || score < self->confidence ||
            !isfinite(cx) || !isfinite(cy) || !isfinite(bw) || !isfinite(bh))
            continue;

        d.x1 = tile_x + MAX(0.0f, (cx - bw * 0.5f - pad_x) / ratio);
        d.y1 = tile_y + MAX(0.0f, (cy - bh * 0.5f - pad_y) / ratio);
        d.x2 = tile_x + MIN((float)tile_width, (cx + bw * 0.5f - pad_x) / ratio);
        d.y2 = tile_y + MIN((float)tile_height, (cy + bh * 0.5f - pad_y) / ratio);
        d.score = score;
        if (d.x2 > d.x1 && d.y2 > d.y1)
            g_array_append_val(boxes, d);
    }

    ret = rknn_outputs_release(self->context, 1, &output);
    if (ret != RKNN_SUCC) {
        GST_WARNING_OBJECT(self, "rknn_outputs_release returned %d", ret);
    }
    return TRUE;
}

static gint
compare_score_desc(const void *left, const void *right)
{
    const Detection *a = left;
    const Detection *b = right;
    return (a->score < b->score) - (a->score > b->score);
}

static float
box_iou(const Detection *a, const Detection *b)
{
    const float left = MAX(a->x1, b->x1);
    const float top = MAX(a->y1, b->y1);
    const float right = MIN(a->x2, b->x2);
    const float bottom = MIN(a->y2, b->y2);
    const float iw = MAX(0.0f, right - left);
    const float ih = MAX(0.0f, bottom - top);
    const float intersection = iw * ih;
    const float area_a = MAX(0.0f, a->x2 - a->x1) * MAX(0.0f, a->y2 - a->y1);
    const float area_b = MAX(0.0f, b->x2 - b->x1) * MAX(0.0f, b->y2 - b->y1);
    const float total = area_a + area_b - intersection;
    return total > 0.0f ? intersection / total : 0.0f;
}

static GArray *
non_max_suppression(GArray *input, gdouble threshold)
{
    GArray *kept = g_array_new(FALSE, FALSE, sizeof(Detection));
    const guint count = input->len;
    guint8 *suppressed;
    guint i, j;

    if (count < 2) {
        if (count)
            g_array_append_val(kept, g_array_index(input, Detection, 0));
        g_array_unref(input);
        return kept;
    }

    qsort(input->data, count, sizeof(Detection), compare_score_desc);
    suppressed = g_new0(guint8, count);
    for (i = 0; i < count; ++i) {
        Detection current;
        if (suppressed[i])
            continue;
        current = g_array_index(input, Detection, i);
        g_array_append_val(kept, current);
        for (j = i + 1; j < count; ++j) {
            if (!suppressed[j] &&
                box_iou(&current, &g_array_index(input, Detection, j)) > threshold)
                suppressed[j] = 1;
        }
    }

    g_free(suppressed);
    g_array_unref(input);
    return kept;
}

static const guint8 *
glyph_rows(gchar c)
{
    static const guint8 blank[7] = {0, 0, 0, 0, 0, 0, 0};
    static const guint8 glyphs[13][7] = {
        {0x1e,0x11,0x11,0x1e,0x10,0x10,0x10}, /* P */
        {0x1f,0x10,0x10,0x1e,0x10,0x10,0x1f}, /* E */
        {0x1e,0x11,0x11,0x1e,0x14,0x12,0x11}, /* R */
        {0x0f,0x10,0x10,0x0e,0x01,0x01,0x1e}, /* S */
        {0x0e,0x11,0x11,0x11,0x11,0x11,0x0e}, /* O */
        {0x11,0x19,0x19,0x15,0x13,0x13,0x11}, /* N */
        {0x0e,0x11,0x13,0x15,0x19,0x11,0x0e}, /* 0 */
        {0x04,0x0c,0x04,0x04,0x04,0x04,0x0e}, /* 1 */
        {0x0e,0x11,0x01,0x02,0x04,0x08,0x1f}, /* 2 */
        {0x1e,0x01,0x01,0x0e,0x01,0x01,0x1e}, /* 3 */
        {0x02,0x06,0x0a,0x12,0x1f,0x02,0x02}, /* 4 */
    };
    static const guint8 five[7] = {0x1f,0x10,0x10,0x1e,0x01,0x01,0x1e};
    static const guint8 six[7] = {0x0e,0x10,0x10,0x1e,0x11,0x11,0x0e};
    static const guint8 seven[7] = {0x1f,0x01,0x02,0x04,0x08,0x08,0x08};
    static const guint8 eight[7] = {0x0e,0x11,0x11,0x0e,0x11,0x11,0x0e};
    static const guint8 nine[7] = {0x0e,0x11,0x11,0x0f,0x01,0x01,0x0e};
    static const guint8 percent[7] = {0x19,0x19,0x02,0x04,0x08,0x13,0x13};

    switch (c) {
    case 'P': return glyphs[0];
    case 'E': return glyphs[1];
    case 'R': return glyphs[2];
    case 'S': return glyphs[3];
    case 'O': return glyphs[4];
    case 'N': return glyphs[5];
    case '0': return glyphs[6];
    case '1': return glyphs[7];
    case '2': return glyphs[8];
    case '3': return glyphs[9];
    case '4': return glyphs[10];
    case '5': return five;
    case '6': return six;
    case '7': return seven;
    case '8': return eight;
    case '9': return nine;
    case '%': return percent;
    default: return blank;
    }
}

static void
set_pixel(guint8 *data, gint stride, guint width, guint height,
          gint x, gint y, guint8 b, guint8 g, guint8 r)
{
    guint8 *p;
    if (x < 0 || y < 0 || x >= (gint)width || y >= (gint)height)
        return;
    p = data + y * stride + x * 3;
    p[0] = b; p[1] = g; p[2] = r;
}

static void
fill_rect(guint8 *data, gint stride, guint width, guint height,
          gint x1, gint y1, gint x2, gint y2,
          guint8 b, guint8 g, guint8 r)
{
    gint x, y;
    x1 = CLAMP(x1, 0, (gint)width - 1);
    x2 = CLAMP(x2, 0, (gint)width - 1);
    y1 = CLAMP(y1, 0, (gint)height - 1);
    y2 = CLAMP(y2, 0, (gint)height - 1);
    for (y = y1; y <= y2; ++y)
        for (x = x1; x <= x2; ++x)
            set_pixel(data, stride, width, height, x, y, b, g, r);
}

static void
draw_detection(guint8 *data, gint stride, guint width, guint height,
               const Detection *detection)
{
    gint x1 = CLAMP((gint)floorf(detection->x1), 0, (gint)width - 1);
    gint y1 = CLAMP((gint)floorf(detection->y1), 0, (gint)height - 1);
    gint x2 = CLAMP((gint)ceilf(detection->x2), 0, (gint)width - 1);
    gint y2 = CLAMP((gint)ceilf(detection->y2), 0, (gint)height - 1);
    const gint thickness = MAX(1, MIN(width, height) / 320);
    const gint scale = MAX(1, MIN(width, height) / 240);
    gchar label[32];
    const gint label_w = ((gint)strlen("PERSON 100%") * 6 - 1) * scale + 4;
    const gint label_h = 7 * scale + 4;
    gint tx = CLAMP(x1, 0, MAX(0, (gint)width - label_w));
    gint ty = y1 - label_h;
    gint row, col;
    gsize k;

    /* Green rectangle, two rasterized edges on each side. */
    fill_rect(data, stride, width, height, x1, y1, x2, MIN(y2, y1 + thickness - 1), 0,255,0);
    fill_rect(data, stride, width, height, x1, MAX(y1, y2 - thickness + 1), x2, y2, 0,255,0);
    fill_rect(data, stride, width, height, x1, y1, MIN(x2, x1 + thickness - 1), y2, 0,255,0);
    fill_rect(data, stride, width, height, MAX(x1, x2 - thickness + 1), y1, x2, y2, 0,255,0);

    if (ty < 0)
        ty = MIN((gint)height - label_h, y1 + 2);
    ty = MAX(0, ty);
    fill_rect(data, stride, width, height, tx, ty,
              tx + label_w - 1, ty + label_h - 1, 0,255,0);
    g_snprintf(label, sizeof(label), "PERSON %.0f%%",
               CLAMP(detection->score, 0.0f, 1.0f) * 100.0f);

    for (k = 0; label[k]; ++k) {
        const guint8 *rows = glyph_rows(label[k]);
        for (row = 0; row < 7; ++row) {
            for (col = 0; col < 5; ++col) {
                if (rows[row] & (1u << (4 - col))) {
                    gint sx, sy;
                    for (sy = 0; sy < scale; ++sy)
                        for (sx = 0; sx < scale; ++sx)
                            set_pixel(data, stride, width, height,
                                      tx + 2 + (gint)k * 6 * scale + col * scale + sx,
                                      ty + 2 + row * scale + sy,
                                      0, 0, 0);
                }
            }
        }
    }
}

static void
post_detections(GstPtPeople *self, GstVideoFrame *frame, const GArray *boxes)
{
    GString *encoded = g_string_new("[");
    GstClockTime pts = frame->buffer ? GST_BUFFER_PTS(frame->buffer)
                                     : GST_CLOCK_TIME_NONE;
    guint i;

    for (i = 0; i < boxes->len; ++i) {
        const Detection *d = &g_array_index(boxes, Detection, i);
        if (i)
            g_string_append_c(encoded, ',');
        g_string_append_printf(encoded, "[%.2f,%.2f,%.2f,%.2f,%.5f]",
                               d->x1, d->y1, d->x2, d->y2, d->score);
    }
    g_string_append_c(encoded, ']');

    gst_element_post_message(
        GST_ELEMENT(self),
        gst_message_new_element(
            GST_OBJECT(self),
            gst_structure_new("ptpeople-detections",
                              "pts", G_TYPE_UINT64, (guint64)pts,
                              "boxes", G_TYPE_STRING, encoded->str,
                              NULL)));
    g_string_free(encoded, TRUE);
}

static GstFlowReturn
gst_ptpeople_transform_frame_ip(GstVideoFilter *filter, GstVideoFrame *frame)
{
    GstPtPeople *self = GST_PTPEOPLE(filter);
    guint8 *data = GST_VIDEO_FRAME_PLANE_DATA(frame, 0);
    gint stride = GST_VIDEO_FRAME_PLANE_STRIDE(frame, 0);
    const guint width = GST_VIDEO_FRAME_WIDTH(frame);
    const guint height = GST_VIDEO_FRAME_HEIGHT(frame);
    const guint step = MODEL_WIDTH - self->overlap;
    const guint last_x = width > MODEL_WIDTH ? width - MODEL_WIDTH : 0;
    const guint last_y = height > MODEL_HEIGHT ? height - MODEL_HEIGHT : 0;
    GArray *all = g_array_new(FALSE, FALSE, sizeof(Detection));
    guint y = 0;
    gboolean ok = TRUE;

    if (self->frame_index++ % self->interval != 0) {
        post_detections(self, frame, all);
        g_array_unref(all);
        return GST_BASE_TRANSFORM_FLOW_DROPPED;
    }

    for (;;) {
        guint x = 0;
        for (;;) {
            const guint tile_w = MIN(MODEL_WIDTH, width - x);
            const guint tile_h = MIN(MODEL_HEIGHT, height - y);
            GArray *tile = g_array_new(FALSE, FALSE, sizeof(Detection));
            GArray *tile_kept;
            guint i;

            if (!infer_tile(self, data, stride, width, x, y,
                            tile_w, tile_h, tile)) {
                g_array_unref(tile);
                ok = FALSE;
                goto done;
            }
            tile_kept = non_max_suppression(tile, self->iou);
            for (i = 0; i < tile_kept->len; ++i) {
                Detection d = g_array_index(tile_kept, Detection, i);
                g_array_append_val(all, d);
            }
            g_array_unref(tile_kept);

            if (x == last_x)
                break;
            x = MIN(x + step, last_x);
        }
        if (y == last_y)
            break;
        y = MIN(y + step, last_y);
    }

    if (all->len == 0 && self->drop_empty) {
        post_detections(self, frame, all);
        g_array_unref(all);
        return GST_BASE_TRANSFORM_FLOW_DROPPED;
    }

    all = non_max_suppression(all, self->iou);
    post_detections(self, frame, all);
    for (guint i = 0; i < all->len; ++i)
        draw_detection(data, stride, width, height,
                       &g_array_index(all, Detection, i));
    g_array_unref(all);

done:
    if (!ok) {
        g_array_unref(all);
        return GST_FLOW_ERROR;
    }
    return GST_FLOW_OK;
}

static void
gst_ptpeople_set_property(GObject *object, guint prop_id,
                          const GValue *value, GParamSpec *pspec)
{
    GstPtPeople *self = GST_PTPEOPLE(object);
    switch (prop_id) {
    case PROP_MODEL:
        g_free(self->model);
        self->model = g_value_dup_string(value);
        break;
    case PROP_CONFIDENCE:
        self->confidence = g_value_get_double(value);
        break;
    case PROP_IOU:
        self->iou = g_value_get_double(value);
        break;
    case PROP_RKNN_CORES:
        g_free(self->rknn_cores);
        self->rknn_cores = g_value_dup_string(value);
        break;
    case PROP_DROP_EMPTY:
        self->drop_empty = g_value_get_boolean(value);
        break;
    case PROP_OVERLAP:
        self->overlap = g_value_get_uint(value);
        break;
    case PROP_INTERVAL:
        self->interval = g_value_get_uint(value);
        break;
    default:
        G_OBJECT_WARN_INVALID_PROPERTY_ID(object, prop_id, pspec);
    }
}

static void
gst_ptpeople_get_property(GObject *object, guint prop_id,
                          GValue *value, GParamSpec *pspec)
{
    GstPtPeople *self = GST_PTPEOPLE(object);
    switch (prop_id) {
    case PROP_MODEL:
        g_value_set_string(value, self->model);
        break;
    case PROP_CONFIDENCE:
        g_value_set_double(value, self->confidence);
        break;
    case PROP_IOU:
        g_value_set_double(value, self->iou);
        break;
    case PROP_RKNN_CORES:
        g_value_set_string(value, self->rknn_cores);
        break;
    case PROP_DROP_EMPTY:
        g_value_set_boolean(value, self->drop_empty);
        break;
    case PROP_OVERLAP:
        g_value_set_uint(value, self->overlap);
        break;
    case PROP_INTERVAL:
        g_value_set_uint(value, self->interval);
        break;
    default:
        G_OBJECT_WARN_INVALID_PROPERTY_ID(object, prop_id, pspec);
    }
}

static void
gst_ptpeople_finalize(GObject *object)
{
    GstPtPeople *self = GST_PTPEOPLE(object);
    g_free(self->model);
    g_free(self->rknn_cores);
    G_OBJECT_CLASS(gst_ptpeople_parent_class)->finalize(object);
}

static void
gst_ptpeople_class_init(GstPtPeopleClass *klass)
{
    GObjectClass *object_class = G_OBJECT_CLASS(klass);
    GstElementClass *element_class = GST_ELEMENT_CLASS(klass);
    GstBaseTransformClass *base_class = GST_BASE_TRANSFORM_CLASS(klass);
    GstVideoFilterClass *video_class = GST_VIDEO_FILTER_CLASS(klass);

    object_class->set_property = gst_ptpeople_set_property;
    object_class->get_property = gst_ptpeople_get_property;
    object_class->finalize = gst_ptpeople_finalize;

    g_object_class_install_property(
        object_class, PROP_MODEL,
        g_param_spec_string("model", "RKNN model", "Path to a fixed 640x640 YOLO RKNN model",
                            NULL, G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS |
                                      GST_PARAM_MUTABLE_READY));
    g_object_class_install_property(
        object_class, PROP_CONFIDENCE,
        g_param_spec_double("confidence", "Confidence threshold",
                            "Minimum person confidence score", 0.0, 1.0, 0.25,
                            G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS |
                                GST_PARAM_MUTABLE_READY));
    g_object_class_install_property(
        object_class, PROP_IOU,
        g_param_spec_double("iou", "IoU threshold", "NMS overlap threshold",
                            0.01, 1.0, 0.45,
                            G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS |
                                GST_PARAM_MUTABLE_READY));
    g_object_class_install_property(
        object_class, PROP_RKNN_CORES,
        g_param_spec_string("rknn-cores", "NPU cores",
                            "auto, 0, 1, 2, 0_1, or 0_1_2",
                            "auto", G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS |
                                        GST_PARAM_MUTABLE_READY));
    g_object_class_install_property(
        object_class, PROP_DROP_EMPTY,
        g_param_spec_boolean("drop-empty", "Drop empty frames",
                             "Drop frames with no person detections",
                             TRUE, G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS |
                                       GST_PARAM_MUTABLE_READY));
    g_object_class_install_property(
        object_class, PROP_OVERLAP,
        g_param_spec_uint("overlap", "Tile overlap",
                          "Pixel overlap between adjacent 640x640 tiles",
                          0, 320, 96,
                          G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS |
                              GST_PARAM_MUTABLE_READY));
    g_object_class_install_property(
        object_class, PROP_INTERVAL,
        g_param_spec_uint("interval", "Frame interval",
                          "Run inference on every Nth input frame",
                          1, 100000, 1,
                          G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS |
                              GST_PARAM_MUTABLE_READY));

    gst_element_class_set_static_metadata(
        element_class,
        "RKNN person detector",
        "Filter/Video",
        "Native GStreamer element for YOLO person detection on Rockchip NPU",
        "pt-detector");
    gst_element_class_add_static_pad_template(element_class, &sink_template);
    gst_element_class_add_static_pad_template(element_class, &src_template);

    base_class->start = gst_ptpeople_start;
    base_class->stop = gst_ptpeople_stop;
    video_class->set_info = gst_ptpeople_set_info;
    video_class->transform_frame_ip = gst_ptpeople_transform_frame_ip;
}

static void
gst_ptpeople_init(GstPtPeople *self)
{
    self->model = NULL;
    self->rknn_cores = g_strdup("auto");
    self->confidence = 0.25;
    self->iou = 0.45;
    self->drop_empty = TRUE;
    self->overlap = 96;
    self->interval = 1;
    self->frame_index = 0;
    self->context = 0;
    self->context_ready = FALSE;
    self->model_data = NULL;
    self->model_size = 0;
    self->input_size = 0;
    self->output_size = 0;
    self->input_buffer = NULL;
    self->width = self->height = 0;
    gst_base_transform_set_in_place(GST_BASE_TRANSFORM(self), TRUE);
    gst_base_transform_set_passthrough(GST_BASE_TRANSFORM(self), FALSE);
}

static gboolean
plugin_init(GstPlugin *plugin)
{
    return gst_element_register(plugin, "ptpeople", GST_RANK_NONE,
                                GST_TYPE_PTPEOPLE);
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, ptpeople,
                  "Native YOLO person detector for RK3588 NPU",
                  plugin_init, "1.0.0", "LGPL", "pt-detector",
                  "local")
