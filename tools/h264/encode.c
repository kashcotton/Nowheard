#include <stdint.h>
#include <stdlib.h>
#include <wasm_simd128.h>

#define H264E_SVC_API 0
#define H264E_MAX_THREADS 0
#define MINIH264_IMPLEMENTATION
#include "minih264e.h"

#define EXPORT(name) __attribute__((export_name(#name))) name

static H264E_create_param_t create;
static H264E_persist_t *enc;
static H264E_scratch_t *scratch;
static uint8_t *rgba;
static uint8_t *yuv;
static uint8_t *coded;
static int coded_size;
static int width;
static int height;

static uint8_t *aligned(size_t size) {
    return aligned_alloc(64, (size + 64 + 63) & ~(size_t)63);
}

int EXPORT(setup)(int w, int h, int level_bytes) {
    int persist_size;
    int scratch_size;
    width = w;
    height = h;
    create.width = w;
    create.height = h;
    create.gop = 0;
    create.vbv_size_bytes = level_bytes;
    create.const_input_flag = 1;
    int error = H264E_sizeof(&create, &persist_size, &scratch_size);
    if (error) return error;
    enc = (H264E_persist_t *)aligned(persist_size);
    scratch = (H264E_scratch_t *)aligned(scratch_size);
    rgba = aligned((size_t)w * h * 4);
    yuv = aligned((size_t)w * h * 3 / 2);
    if (!enc || !scratch || !rgba || !yuv) return 100;
    return 0;
}

int EXPORT(restart)(void) {
    return H264E_init(enc, &create);
}

uint8_t *EXPORT(pixels)(void) {
    return rgba;
}

uint8_t *EXPORT(output)(void) {
    return coded;
}

int EXPORT(output_size)(void) {
    return coded_size;
}

static void convert(void) {
    uint8_t *luma = yuv;
    uint8_t *cb = yuv + width * height;
    uint8_t *cr = cb + width * height / 4;
    for (int y = 0; y < height; y++) {
        const uint8_t *p = rgba + y * width * 4;
        uint8_t *out = luma + y * width;
        for (int x = 0; x < width; x++) {
            out[x] = (uint8_t)((47 * p[x * 4] + 157 * p[x * 4 + 1] + 16 * p[x * 4 + 2] + 4224) >> 8);
        }
    }
    for (int y = 0; y < height; y += 2) {
        const uint8_t *a = rgba + y * width * 4;
        const uint8_t *b = a + width * 4;
        uint8_t *u = cb + (y / 2) * (width / 2);
        uint8_t *v = cr + (y / 2) * (width / 2);
        for (int x = 0; x < width / 2; x++) {
            int r = a[x * 8] + a[x * 8 + 4] + b[x * 8] + b[x * 8 + 4];
            int g = a[x * 8 + 1] + a[x * 8 + 5] + b[x * 8 + 1] + b[x * 8 + 5];
            int l = a[x * 8 + 2] + a[x * 8 + 6] + b[x * 8 + 2] + b[x * 8 + 6];
            u[x] = (uint8_t)((-26 * r - 86 * g + 112 * l + 131584) >> 10);
            v[x] = (uint8_t)((112 * r - 102 * g - 10 * l + 131584) >> 10);
        }
    }
}

int EXPORT(encode)(int key, int quality, int speed) {
    H264E_run_param_t run = {0};
    H264E_io_yuv_t frame;
    convert();
    frame.yuv[0] = yuv;
    frame.yuv[1] = yuv + width * height;
    frame.yuv[2] = frame.yuv[1] + width * height / 4;
    frame.stride[0] = width;
    frame.stride[1] = width / 2;
    frame.stride[2] = width / 2;
    run.encode_speed = speed;
    run.frame_type = key ? H264E_FRAME_TYPE_KEY : H264E_FRAME_TYPE_P;
    run.qp_min = quality;
    run.qp_max = quality;
    return H264E_encode(enc, scratch, &run, &frame, &coded, &coded_size);
}
