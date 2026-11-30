# Guitar practice (optional plugin)

[English](GUITAR.md) · [繁體中文](GUITAR.zh-TW.md) · [日本語](GUITAR.ja.md)

Back to the [README](../README.md)

Generate a chord chart aligned with the lyrics, then play along with the original recording or the separated backing.

## Enable the plugin

Guitar practice is disabled on a fresh installation, and nothing is downloaded automatically.

1. In **Settings → Plugin management**, enable **Guitar practice** and save. Its tab then appears between **MV export** and **Settings**.
2. Before first use, click **Install / repair guitar plugin** in the same section. This downloads LV-Chordia and a CPU runtime into `.runtime/guitar`, separate from the existing separation and styling environments. It needs network access and disk space; recognition then runs locally.

If you installed the plugin before, it stays enabled unless you explicitly turned it off.

## Generate a chord chart

![The Guitar practice tab with a generated chord chart](images/en/guitar-1.png)

1. Choose a song and version, then click **Generate**.
   - For the original recording or the separated backing, that audio is analyzed directly; separate the song first if it isn't yet.
   - Every other version (speed/key adjustment, style version) is analyzed from its own audio and keeps its own chart.
2. Chord diagrams appear above the matching lyrics. Strings run from low E (left) to high E (right); `×` means muted, `○` means open, `1`–`4` are fingers, and the number on the left is the starting fret relative to the capo.
3. During playback, the current chord is highlighted in gold, including chord-free sections such as the intro. Click a diagram to jump playback to that point.

Choose **small / medium / large** diagrams (saved with the chart); once there's room for two rows, the view scrolls ahead a little early so the next section is already visible.

## Chart style and capo

- Choose **raw**, **smoothed**, **standard** or **simple** charts, and adjust smoothing strength without rerunning the model.
- **Capo 0–7** changes only the displayed shapes (for example, F# with capo 2 shows an E shape) — it never changes the audio or the saved concert-pitch chords.
- Recognition is approximate, so verify what you see by listening.

## Fixing a chord or its position

- **Wrong chord**: in **Edit chords**, double-click a chord and enter the correct concert-pitch chord. The fix is saved for the current chart style.
- **Wrong position relative to the lyrics**: select the chord in **Edit chords**, choose **Align chord with lyrics…** (pick the line first if the chord spans more than one line), then move the `|` markers in the lyric text to place the chords listed above the editor — for example, `|lyrics|end|||` puts the last three chords after the lyrics. Keep the lyric text and marker count unchanged; a literal `|` or `\` in the lyrics shows escaped as `\|` / `\\`. Use **Restore automatic placement** to reset the line.
- Or right-click a chord diagram and choose **Edit all chord positions in this line…** to jump straight to that line's editor (left-click still seeks playback).

![The "Align chord with lyrics…" editor, showing the `|` marker syntax](images/en/guitar-2.png)

This only changes how the chart is laid out, never when chords or lyrics actually play. If a whole lyric line is mistimed, fix that in the Assets timing tool instead. Regenerating a chart that has manual edits backs it up first — use **Restore previous chart** to bring one back.

## Chart info and PDF export

Expand **Edit chart information** to set a title, artist, note and a chart-specific image for this song version (falls back to the song's thumbnail or embedded cover); this never changes the music file itself.

Click **Export PDF…** to save the current chart, capo shapes, lyrics and header as a paginated A4 PDF (generate a chart first). The playback highlight is not included.

## Good to know

- Chords without a built-in shape are generated automatically where possible and labelled **Generated**. These checks don't guarantee a comfortable or musically fitting fingering, so verify them yourself; unsupported chords show **No diagram available**.
- Chord and lyric timing follow the saved LRC and version speed; positions within a line are estimated, not word-accurate.
- Guitar recording isn't supported yet.
- Charts are stored per song under `songs/<song ID>/guitar/` in the output folder.
