"""Run the optional forced aligner locally, producing a temporary JSON result."""
import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.plugins.word_lyrics.engine import align_lines


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--audio', required=True)
    p.add_argument('--lines', required=True)
    p.add_argument('--model', required=True)
    p.add_argument('--output', required=True)
    p.add_argument('--language', choices=['ja','en','zh'], default='ja')
    args = p.parse_args()
    output, model_path = Path(args.output), Path(args.model)
    if output.exists(): p.error('output already exists')
    if not (model_path/'config.json').is_file(): p.error('local model is missing')
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    import numpy as np
    import soundfile as sf
    import torch
    from qwen_asr import Qwen3ForcedAligner
    audio, rate = sf.read(args.audio, dtype='float32', always_2d=True)
    audio = np.mean(audio, axis=1, dtype=np.float32)
    if not len(audio): raise ValueError('empty audio')
    hop = max(1, round(rate*.02))
    energy = [float(np.sqrt(np.mean(audio[i:i+hop]**2))) for i in range(0, len(audio), hop)]
    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    model = Qwen3ForcedAligner.from_pretrained(str(model_path.resolve()),
             dtype=torch.float16 if device == 'cuda' else torch.float32,
             device_map='cuda:0' if device == 'cuda' else 'cpu')
    lines = json.loads(Path(args.lines).read_text(encoding='utf-8'))
    data, lrc = align_lines(audio, rate, lines, model, args.language, energy,
                            lambda i,n: print(f'{i}/{n}', flush=True))
    data.update({'model':'Qwen/Qwen3-ForcedAligner-0.6B',
                 'model_revision':'c7cbfc2048c462b0d63a45797104fc9db3ad62b7',
                 'qwen_asr_version':importlib.metadata.version('qwen-asr'),
                 'device':device, 'lrc':lrc})
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, allow_nan=False)

if __name__ == '__main__':
    main()
