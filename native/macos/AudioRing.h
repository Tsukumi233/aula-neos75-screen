#pragma once
#include <CoreAudio/CoreAudio.h>

typedef struct AudioRing AudioRing;
AudioRing * _Nullable ringCreate(void);
OSStatus ringIO(AudioObjectID device, const AudioTimeStamp * _Nonnull now,
                const AudioBufferList * _Nonnull input, const AudioTimeStamp * _Nonnull inTime,
                AudioBufferList * _Nonnull output, const AudioTimeStamp * _Nonnull outTime, void * _Nullable context);
unsigned ringRead(AudioRing * _Nonnull r, float * _Nonnull dest, unsigned limit);
void watchSignals(void);
int stopRequested(void);
