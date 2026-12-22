#!/bin/sh
# Runs the daily jobs in order (bank import and own transfers, PEA valuation, backup, Firefly III cron), each at
# most once every 20 hours. It is started with the container and every hour, so a day missed while
# the machine was off is caught up as soon as it is back on. A failed job is retried about 2 hours
# later.
set -u

STATE=/backups/.state
mkdir -p "$STATE"

# One run at a time (container start and the hourly schedule can overlap).
exec 9>"$STATE/.lock"
flock -n 9 || exit 0

due() {
  [ -z "$(find "$STATE/$1" -mmin -1200 2>/dev/null)" ]
}

run() {
  name=$1
  shift
  due "$name" || return 0
  echo "== $name"
  if "$@"; then
    touch "$STATE/$name"
    rm -f "$STATE/$name.failed"
  else
    echo "$name failed, retrying in about 2 hours"
    # Marker for watchdog/watchdog.py: it alerts when a job keeps failing.
    [ -e "$STATE/$name.failed" ] || touch "$STATE/$name.failed"
    # Pretend it ran 18 hours ago, so it is due again in 2.
    touch -d "$(date -d "@$(($(date +%s) - 64800))" '+%Y-%m-%d %H:%M:%S')" "$STATE/$name"
  fi
}

# Moves between the user's own accounts arrive from the bank as income or spending (and twice
# between two synced banks): Cairn turns them into transfers (dashboard/owntransfers.py).
own_transfers() {
  wget -qO- -T 120 --header 'Host: localhost' --header 'X-Requested-With: dashboard' \
    --header 'Content-Type: application/json' --post-data '{"action":"run"}' \
    http://dashboard:8787/api/own-transfers && echo
}

firefly_cron() {
  wget -qO- "http://app:8080/api/v1/cron/$STATIC_CRON_TOKEN" && echo
}

# After a boot, give Firefly III and the importer up to 10 minutes to come up.
for _ in $(seq 60); do
  wget -q -T 5 -O /dev/null http://app:8080/login && wget -q -T 5 -O /dev/null http://importer:8080/ && break
  sleep 10
done

run import /usr/local/bin/import.sh
# right after each import attempt, whatever its result (no state file: cheap and idempotent)
[ -n "$(find "$STATE/import" -mmin -2 2>/dev/null)" ] && { echo "== own transfers"; own_transfers || echo "own transfers failed"; }
run valuation /usr/local/bin/valuation.sh
run backup /usr/local/bin/backup.sh
run firefly firefly_cron

chown -R "${BACKUP_OWNER:-root}" "$STATE"
