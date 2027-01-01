#!/usr/bin/env bash
# Laedt einzelne Dateien aus einem Hugging-Face-Repo und prueft die SHA-256-Summe. Braucht .venv, also einrichten.sh bis nach den Python-Paketen.
# Aufruf: [HF_REV=<commit>] [HF_KEEP_PATHS=1] hf_get.sh <org/repo> <zielordner> <datei> [<datei> ...]
#   HF_REV         fester Stand des Repos statt „main“
#   HF_KEEP_PATHS  Unterordner des Repos im Zielordner beibehalten
set -u
repo="$1"; dest="$2"; shift 2
rev="${HF_REV:-main}"
python="$(dirname "$0")/../.venv/Scripts/python.exe"
mkdir -p "$dest"
tree=$(curl -s --fail -m 40 "https://huggingface.co/api/models/$repo/tree/$rev?recursive=true") || { echo "FEHLER  Hugging Face antwortet nicht auf die Frage nach $repo. Geprueft und geladen ist davon nichts."; exit 1; }
rc=0
for f in "$@"; do
  want=$(printf '%s' "$tree" | "$python" -c "
import json, sys
found = next((entry for entry in json.load(sys.stdin) if entry['path'] == sys.argv[1]), None)
print('missing' if found is None else found.get('lfs', {}).get('oid', 'nolfs'))" "$f" | tr -d '\r')
  if [ -z "$want" ]; then echo "FEHLER  Die Liste von $repo ist nicht zu lesen."; exit 1; fi
  if [ "$want" = missing ]; then echo "FEHLT   $repo/$f"; rc=1; continue; fi
  if [ -n "${HF_KEEP_PATHS:-}" ]; then out="$dest/$f"; else out="$dest/$(basename "$f")"; fi
  mkdir -p "$(dirname "$out")"
  if [ -f "$out" ] && { [ "$want" = nolfs ] || [ "$(sha256sum "$out" | cut -d' ' -f1)" = "$want" ]; }; then
    echo "VORHANDEN $out"; continue
  fi
  # Erst daneben laden: Was schon da ist, bleibt ganz, bis die neue Datei vollstaendig und geprueft ist. Ein abgebrochener Lauf geht dort weiter.
  curl -sSL --fail --retry 5 --retry-delay 2 -C - -o "$out.part" "https://huggingface.co/$repo/resolve/$rev/$f?download=true" || { echo "FEHLER  $repo/$f"; rc=1; continue; }
  got=$(sha256sum "$out.part" | cut -d' ' -f1)
  if [ "$want" != nolfs ] && [ "$got" != "$want" ]; then
    echo "SUMME FALSCH $out, der naechste Lauf laedt sie neu"; rm "$out.part"; rc=1; continue
  fi
  mv "$out.part" "$out"; echo "OK      $out sha256=$got"
done
exit $rc
