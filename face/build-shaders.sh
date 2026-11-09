#!/usr/bin/env bash
# Compile the GLSL shaders to Qt's .qsb format (needs qsb from qt6.qtshadertools).
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/shaders"
for f in *.frag *.vert; do
  [[ -e "$f" ]] || continue
  qsb --glsl "100es,300es,120,150,330" --hlsl 50 --msl 12 -o "$f.qsb" "$f"
done
