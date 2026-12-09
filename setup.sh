#!/bin/bash
set -e
npm ci --ignore-scripts
# Pas d'écrasement : npm refuse de remplacer un binaire beemmvision/visionboard existant.
if ! npm link; then
  echo "npm link a refusé de remplacer une commande existante. Retirez-la, puis relancez ./setup.sh." >&2
  exit 1
fi
echo "CLI Beemm Vision installé. Commandes disponibles : 'beemmvision' (canonique) et 'visionboard' (alias)."
echo "Vérification : $(beemmvision --version 2>/dev/null || echo 'relancez votre shell puis tapez beemmvision --version')"
