"""Looks for frames that jump: a change far larger than the frames on both sides of it, which would show as a flash or a stutter."""
import subprocess, sys, numpy as np
ff, *files = sys.argv[1:]; W, H = 240, 135; frames = []
for f in files: frames.append(np.frombuffer(subprocess.run([ff, "-v", "error", "-i", f, "-vf", f"scale={W}:{H}", "-pix_fmt", "gray", "-f", "rawvideo", "-"], capture_output=True).stdout, np.uint8).reshape(-1, H, W).astype(np.int16))
x = np.concatenate(frames); d = np.abs(np.diff(x, axis=0)).mean((1, 2)); print("frames", len(x), "median change", round(float(np.median(d)), 3))
for i in range(2, len(d) - 2):
    near = np.median(d[max(0, i - 4):i + 5]); 
    if d[i] > 1.2 and d[i] > 3 * near + 0.5: print(f"jump at frame {i + 1}  beat {(i + 1) / 60 / (60 / 110):.2f}  {d[i]:.2f} against {near:.2f}")
