# shrink

**File too large? One command.** Make any video, image, audio file or PDF fit under a size limit.

```bash
pipx install git+https://github.com/prawalpokharel/shrink
```

```bash
shrink clip.mov --for whatsapp
```

![shrink clip.mov --for whatsapp: 180 MB to 55.9 MB](docs/demo.gif)

No flags to learn, nothing else to install, and your original file is never touched.

## What you can type

```bash
shrink clip.mov --for discord     # fit an app's upload limit
shrink clip.mov --for discord 8mb # an app's rules, your own size
shrink clip.mov 25mb              # or name a size
shrink photo.png 500kb            # images too
shrink podcast.wav 10mb           # and audio
shrink scan.pdf 2mb               # and PDFs
shrink *.mp4 --for email          # many files at once
```

Leave the size out and shrink asks you for one. The order doesn't matter, and `shrink clip.mov to 25mb` works too.

The smaller copy is saved next to the original as `name.small.mp4` (or `.jpg`, `.m4a`, `.pdf`). If that name is taken, you get `name.small-2.mp4`. Nothing is ever overwritten.

## Never used a terminal?

1. Open the terminal. On a Mac press Cmd+Space, type `Terminal` and press Enter. On Windows open the Start menu, type `PowerShell` and press Enter.
2. Install pipx, the tool that installs shrink. On a Mac with [Homebrew](https://brew.sh), paste `brew install pipx` and press Enter. On a Mac without Homebrew, paste `python3 -m pip install --user pipx` and then `python3 -m pipx ensurepath`. On Windows the same two lines start with `py` in place of `python3`. Then open a new terminal window. If it says Python is missing, install it from [python.org](https://www.python.org/downloads/) first.
3. Paste the install line from the top of this page and press Enter. Wait for it to finish.
4. Type `shrink` followed by a space. Do not press Enter yet.
5. Drag your file from Finder or Explorer into the terminal window. Its full name appears after `shrink`.
6. Type a space and a size such as `25mb`, or `--for whatsapp`. Press Enter.
7. The smaller copy appears in the same folder as the original, with `.small` in its name.

To stop a run, press Ctrl+C. Closing the window also stops it cleanly. Your original is safe either way.

## App limits

`shrink --presets` prints this list with sources. Each limit was read from the app's own help pages on the date shown.

| `--for` | Limit | Checked | Notes |
| --- | --- | --- | --- |
| `discord` | 20 MB | 2026-12-04 | Free tier. Raised from 10 MB in August 2026. Also `discord-nitro-basic` (50 MB) and `discord-nitro` (1 GB). |
| `whatsapp` | 64 MB | 2026-12-04 | Videos sent as media. PDFs go as documents, up to 2 GB. |
| `email` | 25 MB | 2026-12-04 | Gmail, Outlook.com and Yahoo all state 25 MB. |
| `email-safe` | 15 MB | 2026-12-04 | Our own cautious figure for when a 25 MB message bounces. |
| `icloud` | 20 MB | 2026-12-04 | iCloud Mail without Mail Drop. |
| `telegram` | 2 GB | 2026-12-04 | 4 GB with Premium. |
| `slack` | 1 GB | 2026-12-04 | |
| `imessage` | 100 MB | 2026-12-04 | **Unconfirmed.** Apple publishes no number. This is the commonly reported one. |
| `x` | 512 MB video, 5 MB image | 2026-12-04 | Free accounts. Videos also have a 140 second limit. |
| `instagram` | 300 MB video, 8 MB image | 2026-12-04 | **Unconfirmed for the app.** Instagram gives no size for in-app uploads. These are Meta's API limits. |

How sure are these? Discord's and X's help pages refuse automated readers (they answer HTTP 403), so a script cannot re-check them. Discord's figure was read through its help centre's own data feed, and X's in a normal browser. `imessage`, `instagram` and `email-safe` are not published limits at all, as the table says. Nobody has yet uploaded a shrunk file to each app to prove the numbers in practice.

Limits change. They are stored in one small data file, [presets.json](src/shrinkto/presets.json), with a `verified` date and a source link for each. Corrections are welcome.

Sizes are counted the cautious way: 1 MB is 1,000,000 bytes, so a file that fits here fits however the app counts.

## How it works

- **Video.** shrink works out the bitrate from the target size and the video's length, then encodes H.264 video and AAC audio in two passes so the size is accurate. When the bitrate is too low for the picture, it steps the resolution down (1080p, 720p, 480p and so on) and then the frame rate, so you get a clean smaller picture over a blocky big one. When there are bits to spare it uses your computer's hardware encoder for speed. It checks the result and tries again lower if the file is over. HDR video, which recent phones record by default, is converted to standard colour so the copy doesn't look washed out in apps that ignore HDR.
- **Images.** It searches for the highest quality that fits, and only then makes the picture smaller. PNG is kept as PNG and JPG as JPG. iPhone HEIC photos come out as JPG. Add `--to jpg` or `--to webp` to change format, which often keeps more detail.
- **Audio.** It picks the highest bitrate that fits. MP3 is kept as MP3. Other formats become M4A, or add `--to mp3`.
- **PDF.** It lowers the resolution of the images inside the PDF step by step. This needs Ghostscript (see below).

### What is left out of the smaller copy

shrink prints a one-line note whenever one of these applies.

- **Location.** The place stored inside a photo or video (GPS) is left out, so sharing the copy doesn't share where you were. The date it was taken is kept. Other details, such as the camera model, are left out. Add `--keep-details` to copy everything, or `--no-details` to copy nothing, not even the date. This works the same for iPhone and Android files. Audio files keep their tags (title, artist) unless you add `--no-details`. Details inside HEIC photos and PDFs are not handled: HEIC details are never copied, and a PDF keeps its own title and author.
- **Extra tracks in videos.** Only the picture and the first audio track are kept. Other audio tracks and subtitle tracks are dropped. Surround sound becomes stereo or mono.
- **Very high frame rates.** 120 and 240 fps clips come down to about 60 fps.
- **Animated pictures.** Animated GIFs are saved as MP4 video, which is far smaller (`name.small.mp4`). For an animated WebP only the first frame is kept, and shrink says so.
- **PNG** has no quality setting. To hit a small target shrink resizes the picture, or reduces it to 256 colours, and suggests `--to jpg` or `--to webp`, which keep more detail.
- **HDR video** becomes standard colour.
- **HEIC photos** become JPG.

When a target forces a big cut, for example 1080p down to 180p with mono sound, shrink prints a "Heads up" line saying what the copy will look like and what size would look better.

### Safety

- **Your original is never changed.** shrink works inside a private, randomly named folder (`.shrink-work-...`) that it creates next to your file and removes when done. The finished copy is given a name that is not in use. shrink never writes to a name that already exists, and never writes through a link.
- **Only the file you give it is opened.** Playlists and scripts that point to other files or to web addresses (HLS, DASH, concat lists, SDP) are refused, and ffmpeg is limited to reading local files.
- **Results are checked before they are saved.** A copy must have the same shape as the original, the same length for video and audio, and the same number of pages for a PDF. If not, shrink stops and saves nothing.
- **Stopping is clean.** Ctrl+C, closing the window or killing shrink stops ffmpeg and removes the work folder. If the computer loses power mid-run, the next run in that folder removes work folders older than a day.

If a target is impossible, such as a one hour video in 1 MB, shrink says so and tells you the smallest size it can reach.

Everything runs on your own computer. Nothing is uploaded, and there is no tracking.

## Install

You need Python 3.9 or newer and [pipx](https://pipx.pypa.io/stable/installation/).

```bash
pipx install git+https://github.com/prawalpokharel/shrink
```

Or run it once without installing, using [uv](https://docs.astral.sh/uv/):

```bash
uvx --from git+https://github.com/prawalpokharel/shrink shrink clip.mov 25mb
```

Python 3.10 or newer is the better choice. On Python 3.9 the copy of ffmpeg that gets installed is older: HDR video and HEIC photos still work on a Mac, and on other systems shrink may tell you to export a HEIC photo as JPG first.

You do not need to install ffmpeg. If it is already on your computer shrink uses it. Otherwise it uses a copy that is installed along with shrink.

### PDFs need Ghostscript

PDF shrinking uses Ghostscript, which has to be installed separately:

```bash
brew install ghostscript
```

On Windows use `winget install ArtifexSoftware.GhostScript`, and on Linux `sudo apt install ghostscript`. Without it, shrink still handles video, images and audio, and tells you what to do when you give it a PDF.

PDFs that are mostly text barely shrink, and shrink says so when it cannot reach the target.

## Known limits

- **Windows** has not been tested. Neither have the NVIDIA, Intel and AMD hardware encoders. If one fails, shrink falls back to the software encoder.
- **PDFs** are the least tested part. The Ghostscript path has been run by the author on macOS (Ghostscript 10.08) and in a Debian Linux container (Ghostscript 10.05), on synthetic scanned pages only. No outside tester has run it yet.
- **MKV files that link to other MKV files** ("segment linking") have not been tested. ffmpeg is limited to the one local file it is given, so a linked file should not be pulled in, but nobody has checked a real one.
- **Real phone HDR footage** has not been tried. The HDR conversion was checked on synthetic HLG and PQ clips.
- **App limits** come from help pages. No shrunk file has been uploaded to each app to confirm them.
- **Size typed with a comma**: `1,500kb` means 1,500 KB. `1,5mb` means 1.5 MB.

## Licences

shrink's own code is under the [MIT licence](LICENSE). It relies on these separate programs and libraries:

| What | Licence | How it is used |
| --- | --- | --- |
| [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) | BSD-2-Clause | Installed as a dependency. Its downloads include a prebuilt ffmpeg program. |
| [FFmpeg](https://ffmpeg.org/legal.html) (the program inside imageio-ffmpeg) | GPL, because the build includes x264 | Run as a separate program. shrink does not contain or link to FFmpeg code. |
| [Pillow](https://github.com/python-pillow/Pillow) | MIT-CMU | Image reading and writing. |
| [Rich](https://github.com/Textualize/rich) | MIT | The progress bar. |
| [Ghostscript](https://www.ghostscript.com/licensing/) | AGPL | Optional, never bundled. Run as a separate program if you installed it. |

Running FFmpeg as a separate program keeps shrink's code MIT. This repository contains no FFmpeg binary. If you repackage shrink together with an FFmpeg binary, for example in a single-file app, the GPL's terms apply to that FFmpeg copy and you must pass on its licence and source offer.

H.264 and AAC are covered by patents in some countries. That matters to companies that distribute encoders, and is unlikely to matter to someone shrinking their own files.

## For the curious

| Setting | What it does |
| --- | --- |
| `--keep-details` / `--no-details` | Copy every stored detail, or none. The default keeps only the date. |
| `SHRINK_ENCODER=x264` | Always use the precise two-pass software encoder. `hw` forces the hardware encoder. |
| `SHRINK_FFMPEG=/path/to/ffmpeg` | Use a specific ffmpeg. |
| `SHRINK_GS=/path/to/gs` | Use a specific Ghostscript. |
| `SHRINK_DEBUG=1` | Show ffmpeg's own error text when something fails. |

## Development

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

The tests make short synthetic clips, images and audio with ffmpeg, shrink them, and check that every result is under its target and plays. They run on macOS (Apple silicon) with Python 3.9 and 3.12, and on Linux (arm64, in a container with no ffmpeg installed). Windows has not been tested yet, and neither have the NVIDIA, Intel and AMD hardware encoders.

The demo GIF is a real run, recorded with [docs/make_demo.py](docs/make_demo.py).
