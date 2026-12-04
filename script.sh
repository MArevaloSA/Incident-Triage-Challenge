#!/usr/bin/env bash
# Reescribe el autor/committer de los commits locales hechos con el correo personal
# y los pasa al usuario de la empresa. Ejecutar desde la raíz del repositorio.
# Solo toca commits que NO están en ningún remoto (los que aún no hiciste push).
# Nota: los commits reescritos pierden su firma GPG/SSH si la tenían.
#
# Uso:
#   ./cambiar-autor.sh <correo_personal> "<Nombre Empresa>" <correo_empresa>
#
# Ejemplo:
#   ./cambiar-autor.sh santiago@gmail.com "Santiago Arévalo" santiago.arevalo@empresa.com

set -euo pipefail

if [ "$#" -ne 3 ]; then
  echo "Uso: $0 <correo_personal> \"<Nombre Empresa>\" <correo_empresa>"
  exit 1
fi

OLD_EMAIL="$1"
NEW_NAME="$2"
NEW_EMAIL="$3"

# --- Comprobaciones previas ---------------------------------------------------
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || {
  echo "Error: no estás dentro de un repositorio git."; exit 1; }

if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "Error: tienes cambios sin commitear. Haz commit o 'git stash' primero."
  exit 1
fi

COUNT=$(git log --branches --tags --not --remotes --format='%ae%n%ce' | grep -cxF "$OLD_EMAIL" || true)
if [ "$COUNT" -eq 0 ]; then
  echo "No se encontró ningún commit con el correo '$OLD_EMAIL'. Nada que hacer."
  exit 0
fi

echo "Commits que se van a reescribir (autor o committer = $OLD_EMAIL):"
git log --branches --tags --not --remotes --format='  %h  %an <%ae>  |  %s' \
  | grep -F "<$OLD_EMAIL>" || true

echo
read -r -p "¿Continuar y reescribir a '$NEW_NAME <$NEW_EMAIL>'? [s/N] " ans
[[ "$ans" =~ ^[sS]$ ]] || { echo "Cancelado."; exit 0; }

# --- Respaldo -----------------------------------------------------------------
# Se guarda fuera de refs/heads y refs/tags para que filter-branch no lo toque
BACKUP="refs/backup/antes-de-cambiar-autor-$(date +%Y%m%d%H%M%S)"
CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)
git update-ref "$BACKUP" HEAD
echo "Respaldo de '$CURRENT_BRANCH' creado en: $BACKUP"

# --- Reescritura --------------------------------------------------------------
export OLD_EMAIL NEW_NAME NEW_EMAIL
export FILTER_BRANCH_SQUELCH_WARNING=1

git filter-branch -f --env-filter '
if [ "$GIT_AUTHOR_EMAIL" = "$OLD_EMAIL" ]; then
  export GIT_AUTHOR_NAME="$NEW_NAME"
  export GIT_AUTHOR_EMAIL="$NEW_EMAIL"
fi
if [ "$GIT_COMMITTER_EMAIL" = "$OLD_EMAIL" ]; then
  export GIT_COMMITTER_NAME="$NEW_NAME"
  export GIT_COMMITTER_EMAIL="$NEW_EMAIL"
fi
' --tag-name-filter cat -- --branches --tags --not --remotes

# --- Configura el usuario correcto en este repo para los próximos commits -----
git config user.name  "$NEW_NAME"
git config user.email "$NEW_EMAIL"

echo
echo "Listo. Resultado:"
git log --branches --format='  %h  %an <%ae> / %cn <%ce>  |  %s' | head -20
echo
echo "Si todo se ve bien, limpia los respaldos con:"
echo "  git for-each-ref --format='%(refname)' refs/original/ refs/backup/ | xargs -r -n1 git update-ref -d"
echo
echo "Si algo salió mal, vuelve atrás con:"
echo "  git reset --hard $BACKUP"
