#!/usr/bin/env bash
# MySQL sources non-executable init scripts. Keep shell options local either way.
(
set -euo pipefail
export DOLPHINSCHEDULER_DB_PASSWORD="$(cat /run/keys/DOLPHINSCHEDULER_DB_PASSWORD)"
bash /opt/platform/01-scheduler.sh
admin="$(cat /run/keys/DOLPHINSCHEDULER_ADMIN_PASSWORD)"
[[ "$admin" =~ ^[0-9a-f]{48}$ ]] || exit 1
MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot dolphinscheduler <<SQL
UPDATE t_ds_user SET user_password=MD5('$admin') WHERE user_name='admin';
SQL
)
