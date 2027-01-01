"""Puts redrawn frames into the film and writes it at full size and at 1080p: splice.py ffmpeg film.mp4 folder out4k.mp4 out1080.mp4"""
import glob, os, subprocess, sys
ff, film, folder, big, small = sys.argv[1:]; frames = sorted(int(os.path.basename(f)[:-4]) for f in glob.glob(f"{folder}/*.png"))
cmd = [ff, "-v", "error", "-y", "-i", film]; steps, last = [], "0:v"
for k, n in enumerate(frames, 1):
    cmd += ["-i", f"{folder}/{n}.png"]  # The film is BT.709 in video range. A picture is neither, so it is converted, or the frame would flash.
    steps.append(f"[{k}:v]scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p[p{k}];[{last}][p{k}]overlay=format=yuv420:eof_action=repeat:enable='eq(n,{n})'[v{k}]"); last = f"v{k}"
steps.append(f"[{last}]split[a][b];[b]scale=1920:1080:flags=lanczos[s]")
color = ["-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv", "-movflags", "+faststart", "-c:a", "copy"]
cmd += ["-filter_complex", ";".join(steps), "-map", "[a]", "-map", "0:a", "-c:v", "libx264", "-crf", "15", "-preset", "medium", *color, big, "-map", "[s]", "-map", "0:a", "-c:v", "libx264", "-crf", "17", "-preset", "slow", *color, small]
subprocess.run(cmd, check=True); print("put back", *frames)
