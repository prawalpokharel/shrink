"""Record docs/demo.gif from a real run of shrink.

Needs: pip install pyte pillow, and ffmpeg (shrink's own copy is used).
Run:   python docs/make_demo.py

It makes a synthetic clip in a temp folder, runs `shrink clip.mov --for whatsapp`
inside a pseudo-terminal, and draws what the terminal showed into a GIF.
macOS and Linux only.
"""

import fcntl
import os
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

import pyte
from PIL import Image, ImageDraw, ImageFont

from shrinkto.ffmpeg import ffmpeg_exe

COLS, ROWS = 72, 6
COMMAND = "shrink clip.mov --for whatsapp"
MAX_RUN_SECONDS = 8.0
PROMPT = "$ "
FONT_SIZE = 24
PAD = 28
BG, FG, DIM = (24, 26, 33), (220, 223, 228), (128, 134, 148)
COLOURS = {
    "black": (60, 64, 75), "red": (240, 98, 110), "green": (120, 220, 140), "brown": (240, 200, 110),
    "blue": (110, 160, 250), "magenta": (240, 110, 180), "cyan": (110, 210, 230), "white": FG,
}
FONTS = [
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]
OUT = Path(__file__).with_name("demo.gif")


def make_clip(folder: Path) -> Path:
    clip = folder / "clip.mov"
    subprocess.run(
        [
            ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "mandelbrot=s=1920x1080:r=30",
            "-f", "lavfi", "-i", "sine=frequency=220",
            "-t", "20", "-vf", "noise=alls=3:allf=t",
            "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "72M", "-maxrate", "72M", "-bufsize", "144M",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(clip),
        ],
        check=True,
    )
    return clip


def record(folder: Path):
    """Run the command in a pseudo-terminal. Returns [(seconds, bytes), ...]."""
    env = dict(os.environ, TERM="xterm-256color", COLUMNS=str(COLS), LINES=str(ROWS))
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(folder)
        os.execvpe(sys.executable, [sys.executable, "-m", "shrinkto", "clip.mov", "--for", "whatsapp"], env)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
    chunks, start = [], time.time()
    while True:
        ready, _, _ = select.select([fd], [], [], 0.05)
        if ready:
            try:
                data = os.read(fd, 65536)
            except OSError:
                break
            if not data:
                break
            chunks.append((time.time() - start, data))
        elif os.waitpid(pid, os.WNOHANG)[0]:
            break
    return chunks


def colour(char):
    name = char.fg
    if name == "default":
        rgb = FG
    elif name in COLOURS:
        rgb = COLOURS[name]
    elif name.startswith("bright") and name[6:] in COLOURS:
        rgb = COLOURS[name[6:]]
    elif len(name) == 6:
        rgb = tuple(int(name[i:i + 2], 16) for i in (0, 2, 4))
    else:
        rgb = FG
    return rgb


def draw(lines, font, bold, cell):
    """lines: list of rows, each a list of (text, rgb, is_bold)."""
    width, height = PAD * 2 + cell[0] * COLS, PAD * 2 + cell[1] * ROWS
    image = Image.new("RGB", (width, height), BG)
    pen = ImageDraw.Draw(image)
    for row, cells in enumerate(lines):
        for col, (text, rgb, is_bold) in enumerate(cells):
            if text.strip():
                pen.text((PAD + col * cell[0], PAD + row * cell[1]), text, font=bold if is_bold else font, fill=rgb)
    return image


def screen_rows(screen, offset):
    rows = [[(" ", FG, False)] * COLS for _ in range(ROWS)]
    for y in range(ROWS - offset):
        line = screen.buffer[y]
        rows[y + offset] = [(line[x].data, colour(line[x]), line[x].bold) for x in range(COLS)]
    return rows


def main():
    path = next(p for p in FONTS if os.path.exists(p))
    font = ImageFont.truetype(path, FONT_SIZE, index=0)
    bold = ImageFont.truetype(path, FONT_SIZE, index=1) if path.endswith(".ttc") else font
    cell = (round(font.getlength("M")), round(FONT_SIZE * 1.45))

    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        print("making the clip...")
        make_clip(folder)
        print("recording...")
        chunks = record(folder)

    def prompt_row(typed, cursor=True):
        text = PROMPT + typed + ("█" if cursor else "")
        return [(c, DIM if i < len(PROMPT) else FG, False) for i, c in enumerate(text.ljust(COLS))]

    blank = [(" ", FG, False)] * COLS
    frames = []  # (image, milliseconds)

    def add(rows, ms):
        frames.append((draw(rows, font, bold, cell), ms))

    add([prompt_row("")] + [blank] * (ROWS - 1), 700)
    for count in range(1, len(COMMAND) + 1):
        add([prompt_row(COMMAND[:count])] + [blank] * (ROWS - 1), 55)
    add([prompt_row(COMMAND)] + [blank] * (ROWS - 1), 450)

    screen = pyte.Screen(COLS, ROWS - 1)
    stream = pyte.ByteStream(screen)
    step, clock, index = 0.1, 0.0, 0
    end = chunks[-1][0]
    # On a busy machine the run can drag. Keep the GIF short by playing it faster, and say so.
    speed = max(1.0, end / MAX_RUN_SECONDS)
    if speed > 1:
        print(f"note: the run took {end:.1f} s and is played back {speed:.1f}x faster")
    chunks = [(t / speed, data) for t, data in chunks]
    end /= speed
    last = None
    while clock <= end + step:
        while index < len(chunks) and chunks[index][0] <= clock:
            stream.feed(chunks[index][1])
            index += 1
        rows = [prompt_row(COMMAND, cursor=False)] + screen_rows(screen, 0)[: ROWS - 1]
        key = repr(rows)
        if key == last:
            frames[-1] = (frames[-1][0], frames[-1][1] + int(step * 1000))
        else:
            add(rows, int(step * 1000))
            last = key
        clock += step
    frames[-1] = (frames[-1][0], 3500)

    images = [f[0].quantize(colors=48, dither=Image.Dither.NONE) for f in frames]
    images[0].save(
        OUT, save_all=True, append_images=images[1:], duration=[f[1] for f in frames], loop=0, optimize=True,
    )
    total = sum(f[1] for f in frames) / 1000
    print(f"{OUT.name}: {len(frames)} frames, {total:.1f} s, {OUT.stat().st_size / 1000:.0f} KB")


if __name__ == "__main__":
    main()
