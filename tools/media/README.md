# Audio tracks

`audio_tracks.py` requires Python 3, `ffmpeg` and `ffprobe` on the machine that
can access the media file. No Python packages are needed.

Show all streams, including their global IDs, languages, codecs and titles:

```sh
python3 tools/media/audio_tracks.py "/path/movie.mkv"
```

Create `movie.english.mkv`, keeping all English audio tracks:

```sh
python3 tools/media/audio_tracks.py "/path/movie.mkv" --keep-english
```

Replace the original and retain the untouched original as `movie.mkv.bak`:

```sh
python3 tools/media/audio_tracks.py "/path/movie.mkv" --keep-english --replace
```

When language tags are absent or wrong, inspect/listen to the tracks first, then
explicitly select their **global stream IDs** from the table:

```sh
python3 tools/media/audio_tracks.py "/path/movie.mkv" --keep-english --english-track 2
```

Repeat `--english-track ID` to keep multiple audio tracks. Explicit selection
overrides automatic language detection and labels the selected audio `eng`.
Automatic mode refuses files with unlabelled audio or without English audio.
It keeps every English track, including commentary and audio description; use
explicit IDs if only the main soundtrack is wanted. No language is inferred
from a track title or from the spoken audio.

Only audio is filtered. Video, all subtitles, attachments, chapters and metadata
are mapped into the result using FFmpeg stream copy, without re-encoding.
Writing supports MKV, MP4, M4V and MOV, retaining the container extension.
Container-specific FFmpeg limitations can cause a safe failure.

The output is remuxed into a temporary file in the destination directory and
checked for stream parameters, chapter count and duration before publication.
Existing output/backup files are never overwritten. Replacement retains a `.bak`
hard link to the original; this does not immediately free its disk space. Remove
that backup manually only after checking playback. Enough space for the new file
is needed during remuxing. Neither a successful remux nor the metadata checks
prove that every frame decodes or that language tags are correct. Dolby Vision,
HDR and unusual container metadata are not independently validated.

Tests (synthetic local fixtures only):

```sh
python3 -m unittest discover -s tests -p test_media_audio_tracks.py -v
```

FFmpeg references: [stream copy and mapping](https://ffmpeg.org/ffmpeg.html),
[ffprobe](https://ffmpeg.org/ffprobe.html).
