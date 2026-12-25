#!/usr/bin/env bash
# Holt die aktuellen Image-Versionen der docker-compose.yaml von Docker Hub und ghcr.io.
#
# Aufruf:
#   ./update.sh            Nur anzeigen (Dry-Run)
#   ./update.sh --apply    Neue Tags in die docker-compose.yaml schreiben
#
# Es zählen nur Versions-Tags (z. B. 3.7.11, v1.22.0 oder 1.38.0-glibc) mit
# demselben Präfix, derselben Anzahl Versionsteile und demselben Suffix wie der
# aktuelle Tag. Images ohne Tag und Images anderer Registries (außer ghcr.io)
# werden übersprungen.

set -euo pipefail

cd "$(dirname "$0")"

COMPOSE="${COMPOSE_FILE:-docker-compose.yaml}"
APPLY=0
[[ "${1:-}" == "--apply" ]] && APPLY=1

for tool in curl jq sort; do
  command -v "$tool" >/dev/null || { echo "Fehlt: $tool" >&2; exit 1; }
done

regex_escape() {
  sed 's/[][\\.^$*+?(){}|]/\\&/g' <<<"$1"
}

latest_tag() {
  local repo="$1" current="$2" prefix rest version suffix parts regex json
  # Tag zerlegen: Präfix (z. B. "v"), Versionsnummer und Suffix (z. B. "-glibc").
  prefix="${current%%[0-9]*}"
  rest="${current#"$prefix"}"
  version="${rest%%[!0-9.]*}"
  suffix="${rest#"$version"}"
  parts=$(awk -F. '{print NF}' <<<"$version")
  regex="^$(regex_escape "$prefix")[0-9]+(\\.[0-9]+){$((parts - 1))}$(regex_escape "$suffix")\$"

  if [[ "$repo" == ghcr.io/* ]]; then
    local path="${repo#ghcr.io/}" token
    token=$(curl -fsSL "https://ghcr.io/token?scope=repository:${path}:pull" | jq -r .token) || return 1
    curl -fsSL -H "Authorization: Bearer $token" "https://ghcr.io/v2/${path}/tags/list?n=1000" \
      | jq -r '.tags[]' | grep -E "$regex" | sort -V | tail -n 1
    return
  fi

  # Nightly-/Branch-Tags (main-...) verdrängen die Releases von der ersten Seite,
  # daher nach Versionsanfang filtern und bis zu 5 Seiten lesen.
  local url="https://hub.docker.com/v2/repositories/${repo}/tags?page_size=100&ordering=last_updated&name=${prefix}${rest%%.*}."
  local page=0
  while [[ -n "$url" && "$url" != null && $((++page)) -le 5 ]]; do
    json=$(curl -fsSL "$url") || return 1
    jq -r '.results[].name' <<<"$json"
    url=$(jq -r '.next' <<<"$json")
  done | grep -E "$regex" | sort -V | tail -n 1
}

changed=0
while read -r image; do
  name="${image%%:*}"
  tag="${image#*:}"

  if [[ "$name" == "$image" ]]; then
    printf '%-40s übersprungen (kein Tag)\n' "$name"
    continue
  fi
  if [[ "$name" == *.*/* && "$name" != ghcr.io/* ]]; then
    printf '%-40s übersprungen (weder Docker Hub noch ghcr.io)\n' "$name"
    continue
  fi
  [[ "$name" == */* ]] || repo="library/$name"
  [[ "$name" == */* ]] && repo="$name"

  if ! new=$(latest_tag "$repo" "$tag") || [[ -z "$new" ]]; then
    printf '%-40s %s: kein Ergebnis von Docker Hub\n' "$name" "$tag" >&2
    continue
  fi

  # Präfix und Suffix sind bei beiden Tags gleich, sort -V vergleicht also nur die Versionsnummer.
  newest=$(printf '%s\n%s\n' "$tag" "$new" | sort -V | tail -n 1)
  if [[ "$newest" == "$tag" ]]; then
    printf '%-40s %s (aktuell)\n' "$name" "$tag"
    continue
  fi

  printf '%-40s %s -> %s\n' "$name" "$tag" "$new"
  changed=1
  if ((APPLY)); then
    sed -i "s|image: ${name}:${tag}\$|image: ${name}:${new}|" "$COMPOSE"
  fi
done < <(sed -nE 's/^[[:space:]]*image:[[:space:]]*([^[:space:]#]+).*/\1/p' "$COMPOSE")

if ((changed && !APPLY)); then
  echo
  echo "Mit './update.sh --apply' in $COMPOSE übernehmen."
fi
