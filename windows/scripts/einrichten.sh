#!/usr/bin/env bash
# Laedt alles, was nicht zum Repo gehoert: Python-Pakete, Sprachmodelle, Spracherkennung, Stimmen und llama.cpp (zusammen rund 39 GB).
# Vorhandene Dateien werden nur geprueft. Aufruf in Git Bash aus dem Ordner windows: bash scripts/einrichten.sh [--nur-python]
# Die Modelle landen im Datenordner: in NOVA_DATEN, wenn es gesetzt ist, sonst in windows/daten.
set -eu
cd "$(dirname "$0")/.."
if [ -z "${NOVA_DATEN:-}" ] && [ -f lokal.cmd ]; then  # Derselbe Ordner, den auch start.cmd nimmt
  NOVA_DATEN=$(MSYS2_ARG_CONV_EXCL='*' cmd.exe /d /c "call .\\lokal.cmd >nul & call echo %NOVA_DATEN%" | tr -d '\r')
fi
data=$(cygpath -u "${NOVA_DATEN:-daten}")
models="$data/models" runtime="$data/runtime"
get() { bash scripts/hf_get.sh "$@"; }

[ -d .venv ] || uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
if [ "${1:-}" = --nur-python ]; then echo "Die Python-Umgebung ist fertig."; exit; fi
echo "Modelle und Programme kommen nach $data"

get unsloth/gemma-4-26B-A4B-it-qat-GGUF "$models/gemma-4-26b-a4b-qat" gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf mmproj-BF16.gguf
# Muse (20 GB): Modell, Helfer und Bildteil. Es antwortet in den Modi, fuer die es eingestellt ist, vorgegeben ist Agent. Fehlt eine der Dateien, antwortet Gemma.
get unsloth/Muse-Glimmer-1.5-30B-GGUF "$models/muse" Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf dflash-Muse-Glimmer-1.5-30B-Q4_K_M.gguf mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf
get handy-computer/cohere-transcribe-2.0-gguf "$models/stt" cohere-transcribe-2.0-Q8_0.gguf
get handy-computer/cohere-transcribe-2.0-nano-gguf "$models/stt" cohere-transcribe-2.0-nano-Q8_0.gguf
get handy-computer/silero-vad-v6.2-gguf "$models/stt" silero-vad-v6.2-F32.gguf
get handy-computer/sava-gguf "$models/stt" sava-Q8_0.gguf
get Thorsten-Voice/Piper-Thorsten-CC0 "$models/tts/piper" onnx/de_DE-thorsten_cc0-medium.onnx onnx/de_DE-thorsten_cc0-medium.onnx.json
get rhasspy/piper-voices "$models/tts/piper" de/de_DE/kerstin/medium/de_DE-kerstin-medium.onnx de/de_DE/kerstin/medium/de_DE-kerstin-medium.onnx.json

# Hier gehoert Programmcode dazu. Deshalb wird genau der gepruefte Stand geladen.
voice=SebastianBodza/Kartoffel-TinyVoca-Nano
export HF_REV=fe5ae11e83c24ca3f5fd30f23a6337f861838108
files=$(curl -sf "https://huggingface.co/api/models/$voice/tree/$HF_REV?recursive=true" | .venv/Scripts/python.exe -c "
import json, sys
wanted = ('src/dizione/', 'src/tiny_voca/__init__.py', 'src/tiny_voca/config.py', 'src/tiny_voca/text.py', 'onnx/', 'config.json', 'README.md')
print(*(f['path'] for f in json.load(sys.stdin) if f['type'] == 'file' and f['path'].startswith(wanted)))" | tr -d '\r')
HF_KEEP_PATHS=1 get "$voice" "$models/tts/kartoffel-nano" $files
unset HF_REV

# Jette, die vorgegebene Stimme. Ihr Modell gibt es erst nach einer Zustimmung auf der Seite, hf_get.sh kann es deshalb nicht laden. Fehlt es, spricht f01.
jette="$models/tts/phonon-40m-de"
if [ ! -f "$jette/model.q8.gguf" ] || [ ! -f "$jette/config.json" ] || [ ! -f "$jette/tokenizer.json" ] || [ ! -f "$jette/stimmen/Jette.safetensors" ]; then
  cat <<HINT
Die Stimme Jette fehlt noch. Stimme auf https://huggingface.co/gradium/phonon-40m-de den Bedingungen zu (nicht kommerziell) und lade sie dann selbst:
  hf auth login
  hf download gradium/phonon-40m-de model.q8.gguf config.json tokenizer.json README.md --local-dir "$jette"
  hf download gradium/phonon-voices voices/4Mn9VfG2wsLLEzi5.safetensors --local-dir "$jette"
  mkdir -p "$jette/stimmen" && mv "$jette/voices/4Mn9VfG2wsLLEzi5.safetensors" "$jette/stimmen/Jette.safetensors"
Bis dahin spricht f01.
HINT
fi

if [ ! -f "$runtime/llama-vulkan/llama-server.exe" ]; then
  mkdir -p "$runtime/llama-vulkan"
  curl -fL -o "$runtime/llama.zip" https://github.com/ggml-org/llama.cpp/releases/download/b13735/llama-b13735-bin-win-vulkan-x64.zip
  unzip -q "$runtime/llama.zip" -d "$runtime/llama-vulkan"
  rm "$runtime/llama.zip"
fi

# Novas eigener Browser. Auch hier genau der gepruefte Stand, ohne Skripte beim Einrichten.
engine="$runtime/browser"
if command -v npm >/dev/null; then
  if ! grep -q '"version": "1.17.0"' "$engine/node_modules/chrome-devtools-mcp/package.json" 2>/dev/null; then
    mkdir -p "$engine"
    npm install --prefix "$(cygpath -m "$engine")" --save-exact --ignore-scripts --no-audit --no-fund chrome-devtools-mcp@1.17.0
  fi
else
  echo "Node.js fehlt. Nova laeuft auch so, nur ihr eigener Browser nicht. Wer ihn moechte, installiert https://nodejs.org und ruft dieses Skript noch einmal auf."
fi
echo "Fertig. Nova startet mit start.cmd und endet mit stop.cmd."
