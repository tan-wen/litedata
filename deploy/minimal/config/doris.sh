#!/usr/bin/env bash
set -euo pipefail
umask 027
role="${1:?fe or be}"
case "$role" in
  fe) heap="${FE_HEAP:?}" ;;
  be) heap="${BE_HEAP:?}" ;;
  *) exit 2 ;;
esac
[[ "$heap" =~ ^[1-9][0-9]*[mgMG]$ ]] || exit 2

# Keep Doris' JDK flags but discard the image's CI defaults. Render from the
# original on every start, including a restart of an existing container.
home="/opt/apache-doris/$role"
conf="$home/conf/$role.conf"
if [[ ! -f "$conf.dist" ]]; then cp "$conf" "$conf.dist"; fi
sed -E -e '/#### appended by the all-in-one image/,$d' \
  -e "s/-Xm([sx])[0-9]+[mgMG]/-Xm\1$heap/g" \
  -e 's/\.gc\.log\.\$CUR_DATE:/.gc.log:/g; s/filecount=10,filesize=50M/filecount=5,filesize=20M/g' \
  "$conf.dist" > "$conf"
printf '\npriority_networks = %s/32\n' "$(hostname -i | awk '{print $1}')" >> "$conf"
cat /opt/litedata/doris.conf >> "$conf"
if [[ "$role" == fe ]]; then
  password="$(cat /run/keys/root)"
  [[ "$password" =~ ^[0-9a-f]{48}$ ]] || exit 1
  hash="$(printf %s "$password" | openssl dgst -sha1 -binary | openssl dgst -sha1 | awk '{print toupper($NF)}')"
  printf '\ninitial_root_password = *%s\n' "$hash" >> "$conf"
  unset password hash
fi

bash /opt/log-maintenance.sh "$role" &
"$home/bin/start_$role.sh" --console &
child=$!
stop() {
  trap - TERM INT
  "$home/bin/stop_$role.sh" --grace || kill -TERM "$child" 2>/dev/null || true
  wait "$child" || true
  exit 0
}
trap stop TERM INT
wait "$child"
