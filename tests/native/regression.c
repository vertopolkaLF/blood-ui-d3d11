// Include the private implementation to control completion order without
// depending on driver timing. All render targets belong to this process.
#define COBJMACROS
#include <windows.h>
#include <d3d11_4.h>
#include <dxgi1_6.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d: %s\n", __func__, __LINE__, #x); exit(1); } } while (0)

static ID3D11Fence *scripted;
static unsigned wakes;
static UINT64 completed_value(ID3D11Fence *f) {
    if (f == scripted) return wakes >= 2 ? 9 : 8;
    return ID3D11Fence_GetCompletedValue(f);
}
static HRESULT arm(ID3D11Fence *f, UINT64 value, HANDLE event) {
    if (f != scripted) return ID3D11Fence_SetEventOnCompletion(f, value, event);
    CHECK(value == 9 && SetEvent(event));
    return S_OK;
}
static DWORD wait_event(HANDLE event, DWORD ms) {
    DWORD r = WaitForSingleObject(event, ms);
    if (scripted && r == WAIT_OBJECT_0 && ++wakes == 1) CHECK(SetEvent(event));
    return r;
}
static ID3D11Asynchronous *expected_query;
static HRESULT reply;
static HRESULT poll_query(ID3D11DeviceContext *ctx, ID3D11Asynchronous *q, void *data, UINT size, UINT flags) {
    if (!expected_query) return ID3D11DeviceContext_GetData(ctx,q,data,size,flags);
    CHECK(q == expected_query && flags == D3D11_ASYNC_GETDATA_DONOTFLUSH);
    return reply;
}
static int trace;
static unsigned bands, area;
static void scissor(ID3D11DeviceContext *ctx, UINT n, const D3D11_RECT *r) {
    if (trace && n == 1) {
        unsigned pixels = (r->right-r->left)*(r->bottom-r->top);
        if (pixels < 500*300) { ++bands; area += pixels; }
    }
    ID3D11DeviceContext_RSSetScissorRects(ctx,n,r);
}
#undef ID3D11DeviceContext_RSSetScissorRects
#undef ID3D11DeviceContext_GetData
#undef ID3D11Fence_GetCompletedValue
#undef ID3D11Fence_SetEventOnCompletion
#define ID3D11DeviceContext_RSSetScissorRects scissor
#define ID3D11DeviceContext_GetData poll_query
#define ID3D11Fence_GetCompletedValue completed_value
#define ID3D11Fence_SetEventOnCompletion arm
#define WaitForSingleObject wait_event
static int fail_view;
static HRESULT create_view(ID3D11Device *dev, ID3D11Resource *res,
                           const D3D11_SHADER_RESOURCE_VIEW_DESC *desc, ID3D11ShaderResourceView **out) {
    if (fail_view) return E_OUTOFMEMORY;
    return ID3D11Device_CreateShaderResourceView(dev,res,desc,out);
}
#undef ID3D11Device_CreateShaderResourceView
#define ID3D11Device_CreateShaderResourceView create_view
static int fail_rtv;
static HRESULT create_rtv(ID3D11Device *dev, ID3D11Resource *res,
                          const D3D11_RENDER_TARGET_VIEW_DESC *desc, ID3D11RenderTargetView **out) {
    if (fail_rtv) return E_OUTOFMEMORY;
    return ID3D11Device_CreateRenderTargetView(dev, res, desc, out);
}
#undef ID3D11Device_CreateRenderTargetView
#define ID3D11Device_CreateRenderTargetView create_rtv
// Count just the waitable handles acquired and closed by our renderer.
// The process also owns driver worker events that change during WARP draws.
static bool track_latency;
static HANDLE tracked;
static unsigned acquired, closed;
static HANDLE latency_handle(IDXGISwapChain3 *swap) {
    HANDLE handle = IDXGISwapChain3_GetFrameLatencyWaitableObject(swap);
    if (track_latency && handle && handle != INVALID_HANDLE_VALUE) {
        CHECK(!tracked);
        tracked = handle;
        ++acquired;
    }
    return handle;
}
static BOOL close_owned(HANDLE handle) {
    BOOL ok = CloseHandle(handle);
    if (track_latency && handle == tracked) {
        CHECK(ok);
        tracked = NULL;
        ++closed;
    }
    return ok;
}
#undef IDXGISwapChain3_GetFrameLatencyWaitableObject
#define IDXGISwapChain3_GetFrameLatencyWaitableObject latency_handle
#define CloseHandle close_owned
#include "d3d11_win.c"
#undef CloseHandle
#undef WaitForSingleObject

static UiGpu *surface(void) {
    UiWinSurface s = {.kind=UI_WIN_SURFACE_HEADLESS, .prefer_warp=true};
    UiGpu *g = ui_gpu_create(&s, 31, 23, 1);
    CHECK(g && g->headless && g->shared->is_warp && !g->swapchain);
    CHECK(!(ID3D11Device_GetCreationFlags(g->shared->device) &
            D3D11_CREATE_DEVICE_PREVENT_INTERNAL_THREADING_OPTIMIZATIONS));
    return g;
}

static void frame(UiGpu *g, QuadInst *q, unsigned n, ImageInst *img, unsigned char *dst) {
    uint64_t prev = g->fence_next;
    ui_gpu_render(g,q,n,NULL,0,NULL,0,NULL,0,NULL,0,img,img ? 1 : 0,NULL,0,0,UI_PRESENT_OFFSCREEN);
    CHECK(!g->device_lost && g->fence_next == prev+1 && g->completed == prev+1);
    size_t bytes = (size_t)g->px_w*g->px_h*4;
    CHECK(ui_gpu_read_pixels(g,dst,bytes) == bytes);
}

static void synchronization(void) {
    UiGpu *g = surface();
    ID3D11Fence dummy = {0};
    scripted = &dummy;
    UiGpu simulated = {.shared=g->shared, .fence=scripted, .fence_next=9,
                       .fence_event=CreateEventW(NULL,FALSE,FALSE,NULL)};
    CHECK(simulated.fence_event && wait_headless(&simulated));
    CHECK(wakes == 2 && simulated.completed == 9);
    CloseHandle(simulated.fence_event);
    scripted = NULL;

    if (g->fence) {
        COM_RELEASE(g->fence);
        CloseHandle(g->fence_event);
        g->fence_event = NULL;
        ID3D11Device5 *saved = g->shared->device5;
        g->shared->device5 = NULL;
        CHECK(create_sync(g));
        g->shared->device5 = saved;
    }
    CHECK(!g->fence && g->events[2]);
    ID3D11Multithread_Enter(g->shared->guard);
    for (unsigned i=0; i<11; ++i) CHECK(signal_frame(g));
    ID3D11Multithread_Leave(g->shared->guard);
    expected_query = (ID3D11Asynchronous *)g->events[1];
    reply = S_FALSE;
    CHECK(ui_gpu_pending_fence(g,1) == 1 && g->completed == 0);
    reply = S_OK;
    CHECK(!ui_gpu_pending_fence(g,1) && g->completed == 10);
    expected_query = (ID3D11Asynchronous *)g->events[2];
    reply = S_FALSE;
    CHECK(ui_gpu_pending_fence(g,0) == 11);
    expected_query = NULL;
    CHECK(wait_headless(g) && g->completed == 11);
    CHECK(signal_frame(g));
    expected_query = (ID3D11Asynchronous *)g->events[0];
    reply = E_FAIL;
    CHECK(!wait_headless(g) && g->device_lost);
    expected_query = NULL;
    ui_gpu_destroy(g);
}

static void image_color(UiGpu *g, unsigned id, unsigned channel) {
    ImageInst img = {.image=id, .rect={0,0,31,23}, .uv={0,0,1,1}, .tint=ui_f16x4(1,1,1,1)};
    unsigned char pixels[31*23*4];
    frame(g,NULL,0,&img,pixels);
    unsigned char *p = pixels + (11*31+15)*4;
    for (unsigned i=0; i<4; ++i) CHECK(p[i] == (i==channel || i==3 ? 255 : 0));
}

static void images(void) {
    UiGpu *g = surface();
    const uint8_t red[] = {255,0,0,255}, blue[] = {0,0,255,255,0,0,255,255};
    CHECK(ui_gpu_upload_image(g,0,red,4,1,1)==1);
    TexSlot saved = g->images[0];
    CHECK(!ui_gpu_upload_image(g,1,NULL,4,1,1));
    CHECK(!ui_gpu_upload_image(g,1,blue,7,2,1));
    CHECK(!ui_gpu_upload_image(g,1,blue,8,0,1));
    CHECK(!ui_gpu_upload_image(g,1,blue,8,UINT32_MAX,2));
    CHECK(!ui_gpu_upload_image(g,MAX_IMAGES+1,red,4,1,1));
    fail_view = 1;
    CHECK(!ui_gpu_upload_image(g,1,blue,8,2,1));
    fail_view = 0;
    CHECK(g->images[0].tex==saved.tex && g->images[0].srv==saved.srv);
    image_color(g,1,2);
    CHECK(ui_gpu_upload_image(g,1,blue,4,1,1)==1 && g->images[0].tex==saved.tex);
    image_color(g,1,0);
    CHECK(ui_gpu_upload_image(g,1,blue,8,2,1)==1 && g->images[0].w==2);
    image_color(g,1,0);
    ui_gpu_release_image(g,1);
    ui_gpu_release_image(g,1);
    CHECK(!g->images[0].tex && !g->images[0].srv && ui_gpu_upload_image(g,0,red,4,1,1)==1);
    CHECK(ui_gpu_upload_external_pixels(g,1,red,4,1,1,4,PixelOrder_Bgra8));
    CHECK(!ui_gpu_upload_external_pixels(g,1,blue,8,1,2,UINT32_MAX,PixelOrder_Bgra8));
    image_color(g,UI_IMAGE_EXTERNAL|1,0);
    CHECK(ui_gpu_upload_external_pixels(g,1,red,4,1,1,4,PixelOrder_Rgba8));
    image_color(g,UI_IMAGE_EXTERNAL|1,2);
    CHECK(ui_gpu_clear_external_texture(g,1) && !g->externals[0].srv);
    ui_gpu_destroy(g);
}

typedef struct { UiGpu *g; HANDLE start; unsigned channel; } Owner;
static DWORD WINAPI paint(void *arg) {
    Owner *o = arg;
    CHECK(WaitForSingleObject(o->start,5000)==WAIT_OBJECT_0);
    unsigned char pixels[31*23*4];
    for (unsigned i=0; i<96; ++i) {
        unsigned c = (o->channel+i)%3;
        QuadInst q = {.rect={0,0,31,23}, .fill=ui_f16x4(c==2,c==1,c==0,1)};
        frame(o->g,&q,1,NULL,pixels);
        for (unsigned j=0; j<31*23; ++j) CHECK(pixels[4*j+c]==255 && pixels[4*j+(c+1)%3]==0);
    }
    return 0;
}

static void owners(void) {
    UiGpu *a=surface(), *b=surface();
    CHECK(a->shared==b->shared && a->shared->ref_count==2);
    CHECK(ID3D11Multithread_GetMultithreadProtected(a->shared->guard));
    HANDLE start=CreateEventW(NULL,TRUE,FALSE,NULL);
    Owner jobs[]={{a,start,0},{b,start,1}};
    HANDLE threads[2];
    for (int i=0;i<2;++i) {
        threads[i]=CreateThread(NULL,0,paint,&jobs[i],0,NULL);
        CHECK(threads[i]);
    }
    CHECK(SetEvent(start));
    CHECK(WaitForMultipleObjects(2,threads,TRUE,30000)==WAIT_OBJECT_0);
    for (int i=0;i<2;++i) CloseHandle(threads[i]);
    CloseHandle(start);
    uint64_t gen=b->dev_gen, token=a->fence_next;
    ui_gpu_test_force_recover_fail(true);
    CHECK(!ui_gpu_recover_device_removed(a));
    CHECK(!a->shared && !a->target_tex && !a->readback_buf && !a->streams[0].buffer);
    CHECK(a->recover_backoff_us==RECOVER_BACKOFF_MIN_US && b->shared->ref_count==1);
    a->next_recover_us=UINT64_MAX;
    CHECK(!check_device_ok(a) && a->device_removed_count==1);
    CHECK(!ui_gpu_recover_device_removed(a) && a->recover_backoff_us==2*RECOVER_BACKOFF_MIN_US);
    ui_gpu_test_force_recover_fail(false);
    a->next_recover_us=0;
    CHECK(check_device_ok(a) && a->dev_gen>gen && b->dev_gen==gen);
    CHECK(check_device_ok(b) && b->shared==a->shared && a->shared->ref_count==2);
    CHECK(!ui_gpu_pending_fence(a,token));
    ui_gpu_destroy(b);
    unsigned char pixels[31*23*4];
    for (int i=0;i<4;++i) {
        frame(a,NULL,0,NULL,pixels);
        CHECK((a->recover_backoff_us!=0)==(i<3));
    }
    CHECK(a->fence_next==token+4 && a->shared->ref_count==1);
    ui_gpu_destroy(a);
    CHECK(!g_current[1]);
}
// A window can fail its local setup even while another owner is rendering.
// Its retry must rejoin the healthy generation without replacing that device.
static void recovering_owners(void) {
    UiGpu *a = surface(), *b = surface();
    uint8_t red[] = {255,0,0,255}, blue[] = {0,0,255,255};
    UINT first = ui_gpu_upload_image(b, 0, red, sizeof red, 1, 1);
    CHECK(first == 1);
    image_color(b, first, 2);
    CHECK(ui_gpu_recover_device_removed(a));
    CHECK(check_device_ok(b) && a->shared == b->shared);
    UINT second = ui_gpu_upload_image(b, 0, blue, sizeof blue, 1, 1);
    CHECK(second && second != first && !b->images[first-1].tex);
    CHECK(ui_gpu_upload_image(b, first, red, sizeof red, 1, 1) == first);
    image_color(b, first, 2);
    ui_gpu_release_image(b, first);
    image_color(b, second, 0);
    CHECK(ui_gpu_upload_image(b, 0, red, sizeof red, 1, 1) == first);

    CHECK(ui_gpu_recover_device_removed(a));
    uint64_t healthy = a->dev_gen;
    fail_rtv = 1;
    CHECK(!check_device_ok(b) && !b->shared);
    fail_rtv = 0;
    b->next_recover_us = 0;
    CHECK(check_device_ok(b) && check_device_ok(a));
    CHECK(a->dev_gen == healthy && b->shared == a->shared);
    ui_gpu_destroy(a);
    ui_gpu_destroy(b);
}

static void presented_snapshot(void) {
    // The composition swap chain is never attached to an HWND.
    UiWinSurface surf = {.kind=UI_WIN_SURFACE_DCOMP, .prefer_warp=true};
    UiGpu *g = ui_gpu_create(&surf, 31, 23, 1);
    uint8_t pixels[31*23*4], color[] = {255,0,0,255};
    CHECK(g && !ui_gpu_read_pixels(g, pixels, sizeof pixels));
    UINT id = ui_gpu_upload_image(g, 0, color, sizeof color, 1, 1);
    CHECK(id);
    ImageInst m = {.image=id, .rect={0,0,31,23}, .uv={0,0,1,1}, .tint=ui_f16x4(1,1,1,1)};
    for (unsigned i=0; i<8; ++i) {
        bool offscreen = i == 1 || i == 6;
        color[0] = (uint8_t)(25 * (i+1));
        CHECK(ui_gpu_upload_image(g, id, color, sizeof color, 1, 1) == id);
        CHECK(ui_gpu_render(g, NULL,0,NULL,0,NULL,0,NULL,0,NULL,0,&m,1,NULL,0,0,
                            offscreen ? UI_PRESENT_OFFSCREEN : 0));
        CHECK(read_latest_frame(g, pixels, sizeof pixels) == sizeof pixels);
        CHECK(pixels[2] == color[0] && pixels[3] == 255);
        uint64_t read = ui_gpu_read_pixels(g, pixels, sizeof pixels);
        if (i == 0) CHECK(!read);
        else CHECK(read == sizeof pixels && pixels[2] == (i < 6 ? 50 : 175));
    }
    CHECK(ui_gpu_resize(g, 28, 20, 1));
    CHECK(!read_latest_frame(g, pixels, sizeof pixels));
    CHECK(!ui_gpu_debug_error_count(g));
    ui_gpu_destroy(g);
}

static void parallel_resize(void) {
    UiWinSurface surf = {.kind=UI_WIN_SURFACE_DCOMP, .prefer_warp=true};
    track_latency = true;
    for (unsigned round=0; round<4; ++round) {
        UiGpu *g = ui_gpu_create(&surf, 320, 200, 1);
        CHECK(g && g->shared->is_warp && g->swapchain);
        CHECK(!(ID3D11Device_GetCreationFlags(g->shared->device) &
                D3D11_CREATE_DEVICE_PREVENT_INTERNAL_THREADING_OPTIMIZATIONS));
        HANDLE initial = g->frame_waitable;
        CHECK(initial == tracked);
        unsigned total = acquired;
        uint64_t gen = g->swapchain_gen;
        for (unsigned i=0; i<128; ++i) {
            uint64_t token = g->fence_next;
            ui_gpu_render(g,NULL,0,NULL,0,NULL,0,NULL,0,NULL,0,NULL,0,NULL,0,0,0);
            CHECK(g->fence_next == token + 1 && !g->device_lost);
            CHECK(ui_gpu_resize(g, (i & 1) ? 320 : 400, (i & 1) ? 200 : 280, 1));
            CHECK(g->swapchain_gen == gen && g->frame_waitable == initial);
            CHECK(acquired == total && tracked == initial);
            DWORD flags = 0;
            if (initial) CHECK(GetHandleInformation(initial, &flags));
        }
        CHECK(!ui_gpu_debug_error_count(g) && !ui_gpu_device_removed_count(g));
        ui_gpu_destroy(g);
        CHECK(!tracked && closed == acquired);
    }
    track_latency = false;
    printf("PASS 512 parallel WARP resizes, latency handles acquired=%u closed=%u\n",acquired,closed);
}

static void render_text(UiGpu *g, unsigned pt, uint8_t *dst, size_t bytes) {
    static const uint8_t text[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
    TextRun run = {.rect={3,0,16000,180}, .rgba={250,200,160,255}, .byte_len=sizeof(text)-1,
                   .size_milli=pt*16, .shift={.25f,.5f}, .loose=.5f};
    CHECK(ui_gpu_render(g,NULL,0,NULL,0,&run,1,text,sizeof(text)-1,NULL,0,
                        NULL,0,NULL,0,0,UI_PRESENT_OFFSCREEN));
    CHECK(ui_gpu_read_pixels(g,dst,bytes) == bytes);
    CHECK(g->atlas.h >= 128 && g->atlas.h <= UI_ATLAS_DIM && !(g->atlas.h & (g->atlas.h-1)));
}

static void scene_memory(void) {
    UiGpu *g = surface();
    CHECK(!g->glyphs && !g->quads && !g->tris && !g->clips && !g->imgs);
    CHECK(reserve_scene(g, UINT_MAX,UINT_MAX,UINT_MAX,UINT_MAX,UINT_MAX));
    CHECK(g->quad_cap==MAX_QUADS && g->clip_cap==MAX_CLIPS &&
          g->tri_cap==MAX_TRIS && g->image_cap==MAX_IMAGE_INSTS);
    ui_gpu_destroy(g);
    g = surface();
    CHECK(ui_gpu_resize(g,512,180,1));
    static uint8_t a[512*180*4], b[sizeof a];
    render_text(g,12,a,sizeof a);
    CHECK(g->atlas.h == 128 && g->quad_cap < MAX_QUADS && !g->tris && !g->imgs);
    ID3D11Texture2D *old = g->atlas.tex;
    g->glyphs[0].uv_pos = ui_f16x2(0,.25f);
    g->glyphs[0].uv_size = ui_f16x2(.01f,.01f);
    ui_text_mark_all_dirty(g->text);
    fail_view = 1;
    CHECK(!update_atlas(g,1) && g->atlas.tex == old && g->atlas.h == 128);
    fail_view = 0;
    uint32_t lo, hi;
    CHECK(ui_text_take_dirty(g->text,&lo,&hi) && !lo && hi == UI_ATLAS_DIM);
    ui_text_mark_all_dirty(g->text);
    for (unsigned pt=18;pt<=66;pt+=6) render_text(g,pt,a,sizeof a);
    CHECK(g->atlas.h > 128);
    g->device_lost = true;
    render_text(g,12,b,sizeof b);
    render_text(g,66,b,sizeof b);
    CHECK(!memcmp(a,b,sizeof a));
    for (unsigned pt=72;pt<=132;pt+=6) render_text(g,pt,a,sizeof a);
    ui_text_set_scale(g->text,1.25f);
    ui_text_set_scale(g->text,1);
    render_text(g,12,a,sizeof a);
    CHECK(ui_gpu_recover_device_removed(g));
    render_text(g,12,b,sizeof b);
    CHECK(!memcmp(a,b,sizeof a) && !ui_gpu_debug_error_count(g));
    ui_gpu_destroy(g);
}

static void outlines(void) {
    UiGpu *g=surface();
    CHECK(ui_gpu_resize(g,400,240,1.25f));
    CHECK(g->px_w==500 && g->px_h==300);
    static unsigned char fast[500*300*4], reference[sizeof fast];
    QuadInst q[2]={
        {.rect={8.5f,9.25f,380,220}, .border=ui_f16x4(3,0,0,0),
         .radii=ui_f16x4(4,17,32,9), .second_ink=ui_f16x4(1,0,0,.8f)},
        {.rect={170,100,40,40}, .fill=ui_f16x4(0,1,0,1)}
    };
    CHECK(outline_inset(q)==34);
    trace=1;
    frame(g,q,2,NULL,fast);
    trace=0;
    // The conservative interior spans [54,443) x [55,244) in pixels.
    CHECK(bands==4 && area==500*300-389*189);
    CHECK(fast[(150*500+230)*4+1]==255);
    CHECK(fast[(13*500+230)*4+2]>100);
    q[0].shadow=ui_f16x4(0,0,1,0);
    CHECK(!outline_inset(q));
    frame(g,q,2,NULL,reference);
    CHECK(!memcmp(fast,reference,sizeof fast));
    q[0].shadow=ui_f16x4(0,0,0,0);
    q[0].radii=ui_f16x4(0,0,0,33);
    CHECK(!outline_inset(q));
    q[0].radii=ui_f16x4(0,0,0,16);
    CHECK(outline_inset(q)==18);
    q[0].fill=ui_f16x4(0,0,0,.01f);
    CHECK(!outline_inset(q));
    ui_gpu_destroy(g);
}

int main(void) {
    CHECK(SUCCEEDED(CoInitializeEx(NULL,COINIT_MULTITHREADED)));
    synchronization(); puts("PASS delayed fence wake and wrapped event queries");
    images(); puts("PASS invalid uploads, replacement failure and channel order");
    owners(); puts("PASS concurrent owners, recovery and resource lifetime");
    recovering_owners(); puts("PASS image handles and recovery isolation");
    presented_snapshot(); puts("PASS interleaved presentation and offscreen readback");
    parallel_resize();
    scene_memory(); puts("PASS scene growth, atlas failure and cached text after reset");
    outlines(); puts("PASS outline scissor area and pixel equivalence");
    CoUninitialize();
    return 0;
}
