#!/usr/bin/env bash
# Only side logs without native rolling policies are handled here.
set -u
umask 027

rotate() {
  local file="$1" size i
  [[ -f "$file" && ! -L "$file" ]] || return 0
  size="$(stat -c %s "$file")" || return 1
  (( size >= 20 * 1024 * 1024 )) || return 0
  for i in 4 3 2 1; do
    if [[ -f "$file.$i" ]]; then
      mv -f "$file.$i" "$file.$((i + 1))" || return 1
    fi
  done
  if [[ "$file" == /var/log/mysql/error.log ]]; then
    # Reopen only the error log, leaving MySQL binary/replication logs alone.
    mv "$file" "$file.1" || return 1
    if ! MYSQL_PWD="$(cat /run/keys/MYSQL_ROOT_PASSWORD)" mysql --protocol=socket -uroot -e 'FLUSH ERROR LOGS'; then
      [[ -e "$file" ]] || mv "$file.1" "$file"
      return 1
    fi
  else
    # Doris launchers keep append descriptors open for the life of the process.
    cp "$file" "$file.1" && : > "$file"
  fi
}

case "$1" in
  mysql)
    while sleep 60; do rotate /var/log/mysql/error.log; done ;;
  fe|be)
    while sleep 60; do
      rotate "/opt/apache-doris/$1/log/$1.out"
      if [[ "$1" == be ]]; then rotate /opt/apache-doris/be/log/jni.log; fi
    done ;;
  dolphinscheduler)
    # Standalone writes one file per task below the main Logback directory.
    while true; do
      find /opt/dolphinscheduler/logs -mindepth 2 -type f -name '*.log' -mtime +6 -delete
      find /opt/dolphinscheduler/logs -mindepth 1 -depth -type d -empty -mtime +6 -delete
      sleep 3600
    done ;;
  *) exit 2 ;;
esac
