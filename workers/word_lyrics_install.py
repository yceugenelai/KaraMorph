"""Prepare the optional word-lyrics environment and explicitly download weights."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_config import worker_env

REVISION = 'c7cbfc2048c462b0d63a45797104fc9db3ad62b7'

def run(args, env):
    print(' '.join(str(x) for x in args), flush=True)
    subprocess.run([str(x) for x in args], cwd=ROOT, env=env, check=True)

def main():
    env = os.environ.copy()
    env.update(worker_env())
    env.update(HF_HUB_OFFLINE='0', TRANSFORMERS_OFFLINE='0')
    env.pop('PIP_REQUIRE_VIRTUALENV', None)
    folder = ROOT/'.runtime'/'word_lyrics'
    marker = folder/'karamorph-word-lyrics.ready'
    marker.unlink(missing_ok=True)
    python = folder/('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    base = ROOT/'.runtime/python/cpython-3.11.16-windows-x86_64-none/python.exe'
    if not base.is_file():
        if getattr(sys, 'frozen', False): raise RuntimeError('Python 3.11 runtime is missing; prepare KaraMorph runtime first')
        base = Path(sys.executable)
    if not python.is_file(): run([base, '-m', 'venv', folder], env)
    run([python, '-m', 'pip', 'install', '--upgrade', 'pip==26.2.2'], env)
    run([python, '-m', 'pip', 'install', '--index-url', 'https://download.pytorch.org/whl/cu128', 'torch==2.11.0+cu128'], env)
    run([python, '-m', 'pip', 'install', 'qwen-asr==0.0.6'], env)
    run([python, '-m', 'pip', 'check'], env)
    model = ROOT/'models'/'word_lyrics'/'Qwen3-ForcedAligner-0.6B'
    run([python, '-c', 'import sys; from huggingface_hub import snapshot_download; snapshot_download("Qwen/Qwen3-ForcedAligner-0.6B", revision=sys.argv[1], local_dir=sys.argv[2])', REVISION, model], env)
    run([python, '-c', 'import torch,soundfile,qwen_asr; print("word lyrics runtime ready")'], env)
    if not (model/'config.json').is_file(): raise RuntimeError('model download incomplete')
    marker.write_text(f'qwen-asr==0.0.6\nmodel_revision={REVISION}\n', encoding='utf-8')

if __name__ == '__main__': main()
