# Third-party notices and redistribution review

The MIT license covers KaraMorph-owned code only. Preserve model notices under `docs/licenses/`, upstream ACE-Step LICENSE, runtime Python LICENSE and all wheel `*.dist-info/licenses` / LICENSE files. The lightweight ZIP inventory records distributed file hashes. Runtime lockfiles identify packages downloaded after launch; their installed notices remain with those packages.

## Reviewed components

- Optional word-timed lyrics downloads **Qwen3-ForcedAligner-0.6B** at revision `c7cbfc2048c462b0d63a45797104fc9db3ad62b7` and installs the `qwen-asr` package in `.runtime/word_lyrics`. Its [model card](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B) and [upstream repository](https://github.com/QwenLM/Qwen3-ASR) declare Apache-2.0. The lightweight application does not bundle these weights; preserve upstream notices when redistributing an initialized installation.

- Optional guitar practice installs **LV-Chordia 1.1.0**, its bundled weights, and dependencies separately in `.runtime/guitar`. The package's [upstream project](https://github.com/openmirlab/lv-chordia) identifies its code and bundled weights as MIT; preserve applicable notices for the package, PyTorch and their dependencies when redistributing an initialized runtime. The lightweight application does not bundle the weights.

- Optional depth background motion uses **Depth Anything V2 Small** Transformers weights, whose [official model card](https://huggingface.co/depth-anything/Depth-Anything-V2-Small-hf) declares Apache-2.0. Only the pinned Small variant is used; other variants may have different terms. Weights are downloaded or imported separately, not included in the lightweight package.

- Optional character background motion downloads [deepghs anime person detection](https://huggingface.co/deepghs/anime_person_detection) (model card: MIT), [MediaPipe SSD MobileNet V2](https://huggingface.co/litert-community/MediaPipe-ObjectDetector-SSD-MobileNet-V2), [MediaPipe Selfie Segmentation ONNX](https://huggingface.co/onnx-community/mediapipe_selfie_segmentation), [SkyTNT ISNet anime segmentation](https://huggingface.co/skytnt/anime-seg/discussions/4), and [MediaPipe Pose Landmarker Lite](https://huggingface.co/litert-community/MediaPipe-PoseLandmarker-Lite) (model cards/author: Apache-2.0). Preserve applicable license notices; the anime detector's training and upstream weight provenance warrants review before redistributing. The separate experimental Mixed Detector is not shipped or downloaded by the application.

- Live playback speed/key uses **SoundTouch 2.3.3** (LGPL-2.1-or-later) through a replaceable x64 DLL. The lightweight ZIP includes the binding, preparation script and [upstream license](docs/licenses/SoundTouch-LICENSE), but no SoundTouch binary. Setup downloads the official archive and verifies its pinned SHA-256; installed copyright/license files stay beside the DLL. Upstream source: https://codeberg.org/soundtouch/soundtouch. Redistributing an initialized installation needs a separate review of LGPL source/replacement obligations.

- BS-RoFormer architecture and the selected **Kim model** are separate works. Use only the pinned Kim snapshot in `docs/model-assets.lock.json`; its stored model card declares MIT. Do not assume every BS-RoFormer weight has the same license.
- ACE-Step 1.5 pinned source and weight snapshot declare MIT; bundled Qwen embedding declares Apache-2.0. Preserve each notice. htdemucs is not included.
- The unused Demucs-only `diffq-fixed` dependency declares CC BY-NC 4.0; it is excluded from KaraMorph locks and binaries. Only the pinned Kim MDXC architecture is supported.
- TinyTag is MIT. The previous direct Mutagen dependency (GPL-2.0-or-later) was replaced; it is excluded from UI build locks.
- PySide6/Qt are LGPLv3/GPL/commercial licensed. The downloaded runtime uses shared libraries. Preserve notices, provide applicable corresponding Qt source and replacement/relinking rights; do not impose restrictions on reverse engineering for debugging modifications. A package metadata label does not clear every Qt plugin.
- `imageio-ffmpeg` wrapper is BSD-2-Clause, but its bundled Windows FFmpeg 7.1 binary reports `--enable-gpl --enable-version3 --enable-static`: **GPLv3**. Rubber Band in that build also carries GPL/commercial terms. Before distributing that binary, supply its complete corresponding source, configuration, patches and build materials under an appropriate GPLv3 distribution method. A link to generic FFmpeg source is insufficient.
- Styling dependencies include LGPL packages such as frozendict and soxr. Retain their notices and satisfy their own source/replacement obligations. NumPy/SciPy wheels embed additional third-party notices; assess their native components individually.
- PyTorch CUDA wheels contain NVIDIA libraries. Check the actual redistributable files against the applicable CUDA/cuDNN license lists and preserve their EULAs/notices; CUDA tooling as a whole is not automatically redistributable.
- Python and the remaining pinned distributions retain their original licenses. Package metadata alone does not establish the terms of every downloaded native component.

## Primary references

[Qt licensing](https://doc.qt.io/qtforpython-6/licenses.html), [FFmpeg legal](https://www.ffmpeg.org/legal.html), [Rubber Band licensing](https://breakfastquay.com/technology/license.html), [CUDA EULA](https://docs.nvidia.com/cuda/eula/), [GNU GPL FAQ](https://www.gnu.org/licenses/gpl-faq.html.en), [TinyTag MIT](https://github.com/tinytag/tinytag/blob/master/LICENSE), [ACE weights](https://huggingface.co/ACE-Step/Ace-Step1.5/blob/19671f406d603126926c1b7e2adc169acbcade22/README.md).

KaraMorph provides only the lightweight bootstrap ZIP, excluding runtimes, native dependency binaries and model weights. First-run setup downloads them from upstream. Keep the installed notices with those components; the release ZIP review does not grant permission to redistribute an initialized installation. See [distribution scope](docs/DISTRIBUTION.md).

First-run setup downloads uv 0.12.21 from upstream. It is licensed MIT OR Apache-2.0; both license texts are retained in docs/licenses/. The release ZIP does not include its binary.

Metadata gaps: llvmlite packages retain BSD-style LICENSE and LLVM third-party notices; torchao 0.16.0 retains BSD-3-Clause LICENSE ([upstream](https://github.com/pytorch/ao/blob/v0.16.0/LICENSE)). pytorch-wavelets distinguishes its MIT DWT code from DTCWT provenance restrictions; ACE uses DWT1D, retain the installed wheel notices and review their scope before any separate redistribution.

## Project visual assets

The four named generated backgrounds use the project MIT license. The three generated icons are rights-reserved KaraMorph branding and may be distributed with this project; they are not covered by the MIT grant. Screenshots have separate embedded-content status. See [visual asset license scope](assets/ASSET_LICENSE.md) and [provenance review](docs/ASSET_CREDITS.md).
