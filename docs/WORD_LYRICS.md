# Word-timed lyrics plugin

[English](WORD_LYRICS.md) · [繁體中文](WORD_LYRICS.zh-TW.md) · [日本語](WORD_LYRICS.ja.md)

![Generate, adjust and preview word-timed lyrics](images/en/word-lyrics.png)

Enable and install the plugin under Settings → Plugin management, then save settings. Installation downloads an isolated Python runtime and the Qwen3-ForcedAligner model.

Select and save a line-timed LRC in the song's assets and separate its vocals first. Generate lyrics for one song on the Word-timed lyrics tab, or select several songs in song management and run a batch. Plain text lyrics and songs without separated vocals are skipped with a reason. Successful results become the playback source; the original lyrics remain available. Regeneration keeps only the latest successful result.

The default language is automatic: kana and Latin-only text identify Japanese and English respectively. Select a language in Settings when it cannot be reliably inferred, such as text containing only Chinese characters. A manual selection applies to the entire batch.

Timing is estimated from the original lyrics, vocals and model output; listen and adjust it. On the same tab, select a line, edit segment start and end times, set them to the playback position, or split a segment. Preview from the selected line and continue through the song. Save word adjustments to update both JSON and LRC.

Playback and MV export use the selected lyrics source. Playback speed changes preserve timing against the original track; rearranged audio with a different rhythm may still drift. The highlight color and optional distinction between model and estimated timing are configurable in plugin settings. Song and playlist icons indicate availability and selection; hover for details.

Results are stored separately in `assets/word_lyrics.json` and `assets/word_lyrics.lrc`; export Enhanced LRC from the assets dialog. JSON retains segment end times and timing provenance. Playback may correct early timestamps in older results using the original line times; regenerate to write corrected times to LRC. If the source changes during generation, the result is discarded. For errors, see `.app_data/logs/word-lyrics-*.log`.
