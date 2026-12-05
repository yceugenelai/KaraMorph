# Depth background animation (experimental)

[English](DEPTH_ANIMATION.md) · [繁體中文](DEPTH_ANIMATION.zh-TW.md) · [日本語](DEPTH_ANIMATION.ja.md)

Back to the [README](../README.md)

Depth estimation picks part of a still background image to drift slowly during karaoke or MV export, instead of leaving it fully static. This is an experimental, heuristic effect, and quality varies with the image.

An optional character mode first detects people and anime characters. Reliable head and hand pose points drive local movement in different directions, using the same strength and speed settings; a person mask without pose uses the existing depth motion. If models or usable people are unavailable, the depth method remains the fallback.

<!-- TODO screenshot: singing window header showing the background mode / processing state -->

## Set up

1. In **Settings → Model and component management**, select **Depth background animation** and download (or repair/import) the Depth Anything V2 Small weights (about 100 MB, Apache-2.0 per its [model card](https://huggingface.co/depth-anything/Depth-Anything-V2-Small-hf)). Deselect other models you don't need.
2. Prepare the styling runtime; the ACE-Step model itself isn't required. Expand **Background animation settings**, enable **Gentle background motion** and **Depth background animation (experimental)**, and save. (New settings enable depth animation by default.)
3. To use character motion, select **Character background animation models** in model management and download approximately 191 MiB of models. **Prefer character masks and pose animation** is enabled by default. For an older installation, update the styling runtime in **Settings → Manage installation** first. Restart playback or prepare the images again after installing the models.

## Using it while singing

Start singing as usual. The window header reports the current mode, processing state, selected method and mask coverage. Each image is prepared in a separate process; ordinary background motion stays in use while an image is being prepared, or if preparation fails.

## Preparing images ahead of time

To avoid waiting during playback:

1. Stop playback, select songs on **Process songs**, and choose **Prepare background animation** (also available by right-click on a song or version).
2. This processes whatever the current background setting would use — song images, shared images and embedded covers.
3. A green status icon means everything is prepared; amber means some are. Hover to see the count. Progress, failures and cancellation appear in the work area.

Results are cached in `.app_data/cache/depth-motion`. Each new image needs its own processing pass, so a large batch takes a while; cached results are reused, and re-running preprocessing can also index caches made by older app versions.

## Adjusting the effect

**Background animation settings** controls the following (defaults for new settings shown):

| Setting | Default |
| --- | --- |
| Motion strength | 30% |
| Motion speed | 40% |
| Mask coverage | 2%–70% |
| Person mask expansion | 18 px |
| Landscape mask expansion | 4 px |
| Solid masks | Enabled |

Changing **strength** or **speed** reuses existing masks. Changing **coverage**, **expansion**, **solid masks** or the character-animation setting requires re-preparing the affected images. Character masks are solid; pose mode also caches an inpainted background and a person layer.

## Using it in an MV export

Enable **Use depth background animation** in the MV export settings; add **Image motion** too to combine it with whole-image pan and zoom. Missing masks are prepared automatically before export. If the model or runtime is unavailable, or preparation fails, export stops with a message — disable depth animation and export again if needed. See [Create an MV](MV_EXPORT.md).

## Limitations

Detection can miss or duplicate people, mistake animals for people, and estimate poses incorrectly, especially in anime or groups. Inpainting and mask edges can create artifacts. Character preprocessing uses CPU; depth estimation prefers CUDA. First-time processing and high-resolution playback can be slow, so consider preprocessing images.

See [Backgrounds](BACKGROUNDS.md) for where background images come from and how rotation works.
