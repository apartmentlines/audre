#!/usr/bin/env bash
set -euo pipefail
umask 077

readonly retention_days=30
readonly archive_pattern='^([0-9]{8})T([01][0-9]|2[0-3])[0-5][0-9][0-5][0-9]-audre-backup\.tar\.gz$'

usage() {
  cat <<EOF
Usage: ${0} [DIRECTORY]

Run in the active AUDRE virtualenv to create a data-only backup.
DIRECTORY defaults to backups/ under AUDRE's configured data directory.

After a successful backup, keep ${retention_days} calendar days including today.
Only older files named YYYYMMDDTHHMMSS-audre-backup.tar.gz in DIRECTORY
are deleted. Retention uses the local date in the filename and GNU date.
EOF
}

default_backup_directory() {
  python -c 'from audre.config.paths import PathResolver; print(PathResolver().resolve().paths.data_dir / "backups")'
}

prune_backups() {
  local directory=${1} backup_date=${2}
  local oldest_date archive archive_date
  oldest_date=$(date --date="${backup_date} $((retention_days - 1)) days ago" +%Y%m%d)
  for archive in "${directory}"/*-audre-backup.tar.gz; do
    [[ -f ${archive} && ! -L ${archive} && ${archive##*/} =~ ${archive_pattern} ]] || continue
    archive_date=${BASH_REMATCH[1]}
    [[ ${archive_date} < ${oldest_date} ]] || continue
    date --date="${archive_date}" >/dev/null 2>&1 || continue
    printf 'Removing expired backup %s\n' "${archive}"
    rm -- "${archive}"
  done
}

main() {
  local directory timestamp output
  if [[ ${1-} == --help || ${1-} == -h ]]; then
    usage
    return 0
  fi
  directory=${1-$(default_backup_directory)}
  if (( ${#} > 1 )) || [[ -z ${directory} || ${directory} == -* ]]; then
    usage >&2
    return 2
  fi
  if [[ ${directory} != /* ]]; then
    directory="${PWD}/${directory}"
  fi
  timestamp=$(date +%Y%m%dT%H%M%S)
  output="${directory}/${timestamp}-audre-backup.tar.gz"
  printf 'Backing up AUDRE to %s\n' "${output}"
  mkdir -p -- "${directory}"
  audre backup --non-interactive "${output}"
  prune_backups "${directory}" "${timestamp:0:8}"
}

main "${@}"
