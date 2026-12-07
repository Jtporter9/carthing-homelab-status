#!/bin/bash
# Keep `adb reverse tcp:8770` applied to the Car Thing across boots/replugs.
# Never run `adb reverse --list`: it crashes adbd on this firmware.
adb start-server >/dev/null 2>&1
last=""
while true; do
  tid=$(adb devices -l 2>/dev/null | awk '/Car_Thing/ && $2=="device" {for(i=1;i<=NF;i++) if ($i ~ /^transport_id:/) print $i}')
  srv=$(pgrep -o -f 'adb .*fork-server' || true)
  key="$srv/$tid"
  if [ -n "$tid" ] && [ "$key" != "$last" ]; then
    sleep 3
    # -t: target the Car Thing only (other adb devices, such as a phone, may be attached too)
    if out=$(adb -t "${tid#transport_id:}" reverse tcp:8770 tcp:8770 2>&1); then
      last="$key"; logger -t carthing "adb reverse applied ($key)"
    else
      logger -t carthing "adb reverse FAILED ($key): $out"
    fi
  elif [ -z "$tid" ]; then
    last=""
  fi
  sleep 5
done
