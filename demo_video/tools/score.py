"""Writes the music and the interface sounds. Everything here is made from sine waves and noise, so there is nothing to license."""
import json, sys
import numpy as np
from scipy.io import wavfile
from scipy.signal import butter, fftconvolve, sosfilt

SR, BPM, BEATS = 48000, 110, 80
BEAT = 60 / BPM
N = int((BEATS * BEAT + 0.05) * SR)
rng = np.random.default_rng(7)
events = json.load(open(sys.argv[1]))
hz = lambda midi: 440 * 2 ** ((midi - 69) / 12)
band = lambda x, kind, f, order=2: sosfilt(butter(order, f, kind, fs=SR, output="sos"), x)


class Track:
    def __init__(self): self.x = np.zeros((N + SR * 6, 2))
    def add(self, beat, sound, gain=1.0, pan=0.0):
        i = int(round(beat * BEAT * SR))
        if i < 0: sound, i = sound[-i:], 0
        n = min(len(sound), len(self.x) - i)
        a = (pan + 1) * np.pi / 4
        self.x[i:i + n, 0] += sound[:n] * gain * np.cos(a) * 1.414; self.x[i:i + n, 1] += sound[:n] * gain * np.sin(a) * 1.414


def env(n, attack, decay): t = np.arange(n) / SR; return np.minimum(1, t / attack) * np.exp(-t / decay)
def pluck(m, long=0.42, bright=1.0):
    n = int(SR * long * 5); t = np.arange(n) / SR; f = hz(m)
    return (np.sin(2 * np.pi * f * t + 1.6 * bright * np.exp(-t / 0.07) * np.sin(2 * np.pi * 2 * f * t)) + 0.28 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-t / 0.14) + 0.1 * bright * np.sin(2 * np.pi * 5.01 * f * t) * np.exp(-t / 0.035)) * env(n, 0.003, long)
def pad(notes, beats, cut):
    n = int(SR * (beats * BEAT + 0.9)); t = np.arange(n) / SR; out = np.zeros(n)
    for m in notes:
        for d in (-0.07, 0.0, 0.06):
            f = hz(m + d); p = rng.random() * 6.28
            out += sum(np.sin(2 * np.pi * f * k * t + p * k) / k ** 1.25 for k in range(1, 9) if f * k < 9000)
    a = np.minimum(1, t / 0.35) * np.minimum(1, np.maximum(0, (beats * BEAT + 0.9 - t) / 0.9))
    return band(out, "lowpass", cut) * a / len(notes) / 3
def bass(m, beats):
    n = int(SR * beats * BEAT); t = np.arange(n) / SR; f = hz(m)
    return np.tanh(1.5 * (np.sin(2 * np.pi * f * t) + 0.35 * np.sin(4 * np.pi * f * t) + 0.12 * np.sin(6 * np.pi * f * t))) * np.minimum(1, t / 0.006) * np.minimum(1, np.maximum(0, (beats * BEAT - t) / 0.04)) * np.exp(-t / 0.9)
def kick():
    n = int(SR * 0.42); t = np.arange(n) / SR
    return np.tanh(1.6 * np.sin(2 * np.pi * (46 * t + 5.2 * (1 - np.exp(-t / 0.024))))) * np.exp(-t / 0.13) + 0.25 * band(rng.standard_normal(n), "highpass", 2500) * np.exp(-t / 0.003)
def clap():
    n = int(SR * 0.3); t = np.arange(n) / SR; x = band(rng.standard_normal(n), "bandpass", [900, 5200])
    return x * (sum(np.exp(-np.maximum(0, t - d) / 0.006) * (t >= d) for d in (0, 0.011, 0.021)) * 0.55 + np.exp(-t / 0.075) * 0.8)
def hat(decay=0.03): n = int(SR * 0.2); return band(rng.standard_normal(n), "highpass", 7600, 4) * env(n, 0.001, decay)
def key(space=False):
    n = int(SR * 0.09); t = np.arange(n) / SR; f = (150 if space else 235) * rng.uniform(0.93, 1.08)
    return band(rng.standard_normal(n), "bandpass", [1700, 5200]) * np.exp(-t / 0.0045) * 0.9 + np.sin(2 * np.pi * f * t) * np.exp(-t / 0.012) * 0.55
def press():
    n = int(SR * 0.16); t = np.arange(n) / SR
    return np.sin(2 * np.pi * (210 * t + 1.5 * (1 - np.exp(-t / 0.012)))) * np.exp(-t / 0.028) + 0.35 * band(rng.standard_normal(n), "bandpass", [2200, 6500]) * np.exp(-t / 0.004)
def pop(m): n = int(SR * 0.25); t = np.arange(n) / SR; return np.sin(2 * np.pi * (hz(m) * t - 1.1 * np.exp(-t / 0.02))) * env(n, 0.002, 0.05)
def sweep(beats, low, high, up=False):
    n = int(SR * beats * BEAT); x = rng.standard_normal(n); out = np.zeros(n); size = 1024; win = np.hanning(size)
    for i in range(0, n - size, size // 2):
        p = i / n; c = low * (high / low) ** (p if up else 1 - abs(2 * p - 1)); f = np.fft.rfftfreq(size, 1 / SR)
        out[i:i + size] += np.fft.irfft(np.fft.rfft(x[i:i + size] * win) * np.exp(-((np.log(f + 1) - np.log(c)) ** 2) / 0.32)) * win
    p = np.linspace(0, 1, n); return out / (np.abs(out).max() + 1e-9) * (p ** 2.2 if up else np.sin(np.pi * p) ** 2)

chords = [([50, 57, 61, 64, 66], 38), ([47, 57, 62, 66, 69], 35), ([43, 59, 62, 66, 69], 43), ([45, 57, 59, 62, 64], 45)]
pads, keys, low, drums, tops, ui, air = (Track() for _ in range(7))
hits = []
for bar in range(18):
    at, (notes, root) = bar * 4, chords[bar % 4]
    if at >= 72: break
    full = 36 <= at < 64; start = at < 8
    pads.add(at, pad(notes, 4 if at < 68 else 2.2, 520 if start else 1500 if full else 900 + bar * 30), 0.5 if start else 0.62 if full else 0.5)
    order = [0, 2, 4, 3, 1, 3, 4, 2] if bar % 2 == 0 else [0, 3, 4, 2, 4, 3, 2, 1]
    for i in range(8):
        b = at + i / 2
        if b < 4 and i % 2: continue
        if b >= 70: continue
        gain = (0.2 if b < 8 else 0.3 if not full else 0.36) * (1.0 if i % 4 == 0 else 0.72)
        keys.add(b, pluck(notes[order[i]] + (12 if notes[order[i]] < 62 else 0) + 12 * (full and i in (3, 6)), 0.26 if full else 0.34, 0.5 if b < 8 else 0.9), gain, [-0.35, 0.3, -0.15, 0.4, -0.4, 0.2, -0.25, 0.35][i])
    if 16 <= at < 68:
        for b, l in (((0, 1.4), (1.5, 0.45), (2.5, 0.9), (3.5, 0.45)) if full else ((0, 1.9), (2.5, 1.4))):
            if at + b < 70: low.add(at + b, bass(root if root > 40 else root, l), 0.5 if full else 0.4)
for b in range(BEATS):
    if 12 <= b < 70 and b not in (35, 64, 69): drums.add(b, kick(), 0.92 if 36 <= b < 64 else 0.6); hits.append(b)
    if (20 <= b < 35 or 36 <= b < 68) and b % 2: drums.add(b, clap(), 0.36 if 36 <= b < 64 else 0.2)
    if 8 <= b < 69:
        for q in range(4):
            if q == 2 or b >= 36 or (b >= 20 and q in (1, 3)): tops.add(b + q / 4 + (0.02 if q % 2 else 0), hat(0.055 if q == 2 and b >= 36 else 0.022), (0.17 if q == 2 else 0.07) * (1 if b >= 36 else 0.7), 0.25 if q % 2 else -0.2)
for i, (b, space) in enumerate(events["keys"]): ui.add(b, key(space), 0.26 if b < 8 else 0.12, -0.12 + 0.24 * rng.random())
for b in events["taps"]: ui.add(b, press(), 0.5)
for b, m in events["pops"]: ui.add(b, pop(m), 0.24)
for b, m in events["chimes"]: keys.add(b, pluck(m, 0.55, 0.5), 0.5, 0.15)
for b, l, g in events["whooshes"]: air.add(b - l / 2, sweep(l, 260, 2600), g)
for b, l, g in events["risers"]: air.add(b - l, sweep(l, 300, 7000, True), g)
for b in (36, 72):
    n = int(SR * 2.6); t = np.arange(n) / SR
    drums.add(b, np.sin(2 * np.pi * (38 * t + 3 * (1 - np.exp(-t / 0.05)))) * np.exp(-t / 0.5), 0.7 if b == 36 else 0.45); air.add(b, band(rng.standard_normal(n), "highpass", 3800) * np.exp(-t / 0.55), 0.09 if b == 36 else 0.05)
for i, m in enumerate([38, 50, 57, 62, 66, 69, 73, 76]): keys.add(72 + i * 0.09, pluck(m, 1.1, 0.55), 0.24, -0.4 + i * 0.12)
pads.add(72, pad([50, 57, 62, 66, 69, 73], 5.2, 1500), 0.42)

t = np.arange(len(pads.x)) / SR; duck = np.ones(len(t))
for b in hits:
    i = int(b * BEAT * SR); n = int(0.36 * SR); duck[i:i + n] = np.minimum(duck[i:i + n], 1 - (0.62 if 36 <= b < 64 else 0.35) * np.exp(-np.arange(n) / SR / 0.1))
wet = np.zeros((int(SR * 2.8), 2)); r = np.arange(len(wet)) / SR
for c in (0, 1): wet[:, c] = band(rng.standard_normal(len(wet)), "lowpass", 5200) * np.exp(-r / 0.55) * np.minimum(1, r / 0.012)
wet /= np.sqrt((wet ** 2).sum(0))
send = keys.x * 0.5 + pads.x * 0.3 + drums.x * 0.05 + ui.x * 0.12 + air.x * 0.3; send = band(send.T, "highpass", 240).T
room = np.stack([fftconvolve(send[:, c], wet[:, c])[:len(send)] for c in (0, 1)], 1)
echo = np.zeros_like(keys.x); d = int(0.75 * BEAT * SR)
for k in range(1, 4): echo[d * k:] += np.roll(keys.x, k % 2, 1)[:-d * k] * 0.3 ** k
mixed = (pads.x * 0.72 + keys.x + echo + room * 0.5) * duck[:, None] * 0.8 + low.x * duck[:, None] + drums.x + tops.x + ui.x + air.x
mixed = band(mixed.T, "highpass", 28).T[:N]; fade = np.ones(N); f = int(1.1 * SR); fade[-f:] = np.linspace(1, 0, f) ** 1.5
mixed = band(mixed.T, "highpass", 28).T + 0.7 * band(mixed.T, "highpass", 2500).T
mixed *= fade[:, None] * float(sys.argv[3]); peak = np.abs(mixed).max(); mixed = np.where(np.abs(mixed) < 0.6, mixed, np.sign(mixed) * (0.6 + 0.22 * np.tanh((np.abs(mixed) - 0.6) / 0.22)))
wavfile.write(sys.argv[2], SR, (mixed * 0.9 * 32767).astype(np.int16)); print("peak before", round(float(peak), 3), "seconds", round(N / SR, 2))
