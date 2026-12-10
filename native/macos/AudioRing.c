// Single producer (HAL IOProc), single consumer (stdout worker). Full ring drops new frames.
// C11 atomics also work on macOS versions predating Swift Synchronization.Atomic.
#include "AudioRing.h"
#include <stdatomic.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>

enum { ringFrames = 32768 };
_Static_assert(ATOMIC_INT_LOCK_FREE == 2, "IOProc requires lock-free cursors");
struct AudioRing {
    _Atomic unsigned head, tail;
    float samples[ringFrames * 2];
};

AudioRing *ringCreate(void) {
    AudioRing *r = calloc(1, sizeof(*r));
    if (r) { atomic_init(&r->head, 0); atomic_init(&r->tail, 0); }
    return r;
}

OSStatus ringIO(AudioObjectID device, const AudioTimeStamp *now,
                             const AudioBufferList *input, const AudioTimeStamp *inTime,
                             AudioBufferList *output, const AudioTimeStamp *outTime, void *context) {
    AudioRing *r = context;
    unsigned head = atomic_load_explicit(&r->head, memory_order_relaxed);
    unsigned space = ringFrames - (head - atomic_load_explicit(&r->tail, memory_order_acquire));
    if (!input || !input->mNumberBuffers || !space) return noErr;
    const AudioBuffer *a = input->mBuffers;
    if (!a->mData) return noErr;
    unsigned offset = head % ringFrames;
    unsigned count;
    if (input->mNumberBuffers == 1 && a->mNumberChannels == 2) {
        count = a->mDataByteSize / (2 * sizeof(float));
        if (count > space) count = space;
        unsigned first = count < ringFrames - offset ? count : ringFrames - offset;
        memcpy(r->samples + 2 * offset, a->mData, first * 2 * sizeof(float));
        memcpy(r->samples, (const float *)a->mData + 2 * first, (count - first) * 2 * sizeof(float));
    } else if (input->mNumberBuffers == 2 && a[0].mNumberChannels == 1 &&
               a[1].mNumberChannels == 1 && a[1].mData) {
        count = (a[0].mDataByteSize < a[1].mDataByteSize ? a[0].mDataByteSize : a[1].mDataByteSize) / sizeof(float);
        if (count > space) count = space;
        for (unsigned i = 0; i < count; i++) {
            unsigned j = 2 * ((offset + i) % ringFrames);
            r->samples[j] = ((const float *)a[0].mData)[i];
            r->samples[j + 1] = ((const float *)a[1].mData)[i];
        }
    } else return noErr;
    atomic_store_explicit(&r->head, head + count, memory_order_release);
    return noErr;
}

unsigned ringRead(AudioRing *r, float *dest, unsigned limit) {
    unsigned tail = atomic_load_explicit(&r->tail, memory_order_relaxed);
    unsigned count = atomic_load_explicit(&r->head, memory_order_acquire) - tail;
    unsigned offset = tail % ringFrames;
    if (count > limit) count = limit;
    if (count > ringFrames - offset) count = ringFrames - offset;
    memcpy(dest, r->samples + 2 * offset, count * 2 * sizeof(float));
    atomic_store_explicit(&r->tail, tail + count, memory_order_release);
    return count;
}

static volatile sig_atomic_t helperStopped;
static void helperStop(int sig) { helperStopped = 1; }
void watchSignals(void) {
    signal(SIGTERM, helperStop);
    signal(SIGINT, helperStop);
    signal(SIGPIPE, SIG_IGN);
}
int stopRequested(void) { return helperStopped; }
